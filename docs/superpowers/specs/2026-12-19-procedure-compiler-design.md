# Procedure compiler: Janus turns repeated procedures into tested Python

Status: design, approved approach A (2026-12-19). Not built.

## Why

Skills are prose a model must read and follow. They behave differently on a
different or weaker model, cannot be tested before use, and fail quietly (a
skipped check, a claimed success). On 2026-12-19 the drafts folder held 72
drafts that were mostly the same few procedures re-learned with new names
(gateway restart and check ×7, Webflow audits ×12, model switching ×5). Code
behaves the same on every model, can be tested before it is trusted, and fails
loudly.

The goal: when Janus has done the same procedure several times, it writes the
fixed part as Python with tests built from what really happened, and the skill
shrinks to "when to use it". Marko approves each tool before it runs.

## Goals

- Weekly, find procedures worth compiling and turn the best one or two into a
  tool with tests.
- Build tests from real evidence on this Mac (logs, session transcripts, tool
  results), so the tool is judged against reality, not against what the model
  imagines.
- Nothing runs in a session until Marko approves it; approval shows a short
  summary, test results and a live dry run, not only raw code.
- After approval, the matching skill section is rewritten to call the tool.

## Non-goals

- Janus changing its own core code (`agent/`, `tools/`, `gateway/`, ...).
  That stays with Marko through pull requests.
- Tools that act (restart, publish, send, delete, pay, change config) in the
  first version. Phase 1 compiles read-only checks only.
- Replacing the model for judgment or writing. Article text stays model work.

## Anti-goals (a failure even if it works)

- A tool that passes tests the model wrote to fit the tool (DGM failure mode:
  a harness that grades itself).
- A tool that silently does something the skill never did (network calls to
  new hosts, reading secrets, writing outside its own folder).
- A review queue so noisy Marko stops reading it.

## What exists and is reused

| Need | Existing piece |
|---|---|
| Weekly offline run, cost cap | `agent/sleep.py::run_sleep_cycle`, `sleep.max_cost_usd` (2.0 live) |
| Proposal queue: propose → evaluate → approve → promote, backup, rollback, lineage | `agent/self_improve.py`, `janus self-improve list/show/approve/reject/rollback` |
| Never-promote-while-degrading | `agent/self_improvement_governor.py` |
| Security scan of agent-written files | `tools/skills_guard.py`, `agent/draft_scan.py` |
| Where a tool lives | a plugin under `$JANUS_HOME/plugins/<name>/`, `ctx.register_tool(...)` (`janus_cli/plugins.py`) |
| Isolated execution | Docker is installed; `self_challenge` already refuses to run generated code without an isolated backend |
| Repeated procedures | skill drafts, the skill graph's usage trajectories, session transcripts in `state.db` |

## Approaches considered

- **A. Weekly in sleep, review queue (chosen).** Builds on sleep, the
  proposal queue, the scan and the governor; never interrupts sessions;
  nothing runs before approval; cost stays under the sleep cap. Slow (about a
  week from repetition to tool).
- B. In the session, right after a task. Fast and in context, but slows
  sessions and depends on that session's model. Possible later add-on.
- C. Pull requests to a separate tools repository. Real CI and history, but
  heaviest and needs GitHub per change.

## Design

### Pipeline (new sleep step 9, `learning.compile.enabled`, default off)

1. **Pick.** Rank candidate procedures: skill sections or drafts used or
   re-drafted at least 3 times in the last 30 days, whose steps are mostly
   commands and checks (not writing). Skip any with a pending or rejected
   proposal in the last 30 days. Take at most `learning.compile.max_per_cycle`
   (default 1).
2. **Gather evidence.** From transcripts and logs, collect the real inputs
   and outputs of each time the procedure ran: commands run, files and log
   lines read, the conclusion reached and whether it held. Secrets are
   redacted with the existing redaction helpers before anything reaches the
   model. Phase 1 uses a gatherer written for the gateway check (which log
   files, how a past check's time maps to log lines); a general gatherer
   comes in phase 3 (my call). Redacted fixtures are stored in the proposal
   bundle (step 5) and nowhere else.
3. **Write.** The sleep model writes `tool.py` in two parts, as in the spike
   (my call): `gather()` collects evidence from the machine using only
   allowlisted read-only commands, files and hosts; `assess(evidence)` is a
   pure function returning a JSON-serialisable result with `verdict` and
   `why`. The registered tool runs `assess(gather())`. It also writes
   `cases.json`, one entry per recorded run: `{"evidence": ..., "expected":
   "<verdict>"}`, at least one entry per distinct outcome seen in the
   evidence. The harness, not the model, owns the test runner: it calls
   `assess` on every case and compares verdicts. The model may add extra
   pytest tests, but only `cases.json` counts for the gate.
4. **Check, without trusting the writer.**
   - Security scan (`skills_guard`, agent-created policy plus the
     `draft_scan` categories). Any finding → rejected.
   - Static capability check: AST scan of imports and calls against a
     read-only allowlist (stdlib parsing, `subprocess` only for a fixed list
     of read-only commands such as `ps`, `git status`, `lsof`; HTTP only to
     hosts the procedure already used). Anything else → rejected.
   - Tests run in Docker: no network, no secrets in the environment, the
     evidence fixtures mounted read-only, a 60 s limit. All must pass.
   - Mutation check: for each case the harness replaces `expected` with
     every other verdict the tool can return and re-runs; if any mutated
     case still passes, the case does not pin the verdict → rejected. The
     harness also perturbs the evidence (drops each field in turn) and
     requires the verdict to change for at least one perturbation per case;
     a tool whose verdict ignores its evidence is rejected. This is the guard
     against tests written to fit the tool.
   - No run on the host during sleep. The first real run happens when Marko
     opens the proposal with `janus self-improve show <id>`: it runs
     `assess(gather())` once, read-only, and prints the result next to the
     review entry (as in the spike: `healthy`, pid, Telegram up, API 200).
     Nothing model-written runs on this Mac without him present (decided
     2026-12-19).
5. **Propose.** Write a bundle to `$JANUS_HOME/learning/compile/<id>/`
   (`tool.py`, `cases.json`, extra tests, `plugin.yaml` + `__init__.py` that
   calls `register_tool`, the skill-section rewrite as a patch, test and scan
   results). Record a `self_improve` proposal of new kind `tool` whose
   `content` is the bundle path and whose target is `plugins/compiled-<name>/`
   (my call: a pointer instead of changing the single-file archive schema).
   `janus self-improve show` prints the review entry: what it replaces, what
   it does and never does, test results, dry run, numbers the prose left open.
6. **Approve.** `janus self-improve approve <id>` applies the bundle as one
   unit: it backs up the target plugin directory and the skill's `SKILL.md`,
   copies the plugin, applies the skill patch, and records both backups on
   the proposal. `rollback` restores both together. The skill is rewritten
   in place, not via a draft (my call): a tool live while the skill still
   carries the old prose would have two sources of truth. This needs a
   second allowlisted target, limited to `skills/**/SKILL.md` named in the
   proposal. The tool joins a `compiled` toolset for new sessions only
   (prompt cache rule). Approve also adds the plugin to `plugins.enabled`
   and the `compiled` toolset to the CLI and Telegram platforms in
   `config.yaml` (backup first), then asks before restarting the gateway;
   until Marko says yes, the gateway keeps running without the tool and
   approve says so (decided 2026-12-19).
7. **Watch (phase 3, own design).** Tool errors are counted from the start.
   What counts as a verdict "contradicted by later evidence", and which
   outcome store records it, is decided in phase 3's design; phases 1–2 do
   not depend on it.

### Guardrails

- `self_improve` guardrail 1 is widened by two targets for kind `tool` only:
  `plugins/compiled-*` and the `SKILL.md` the proposal names; core code
  stays refused.
- Phase 1 tools are read-only by construction (capability check), not by
  promise.
- Human approval is required regardless of
  `learning.self_improve.require_human_approval`; compiled tools never
  auto-promote.
- No Docker → step 4 cannot run → nothing is proposed (fail closed).
- Cost: counted against `sleep.max_cost_usd`; one tool per cycle by default.

### Config (all new, all off or conservative)

```yaml
learning:
  compile:
    enabled: false
    max_per_cycle: 1
    min_repeats: 3
    sandbox: docker      # none = never run tests = never propose
```

## Evidence from the spike (2026-12-19)

Done by hand on the gateway check: `gateway_health` (about 200 lines), 10 tests
from real log lines, live verdict `healthy`. Lessons:
- The skill's prose rule "exactly one gateway process" miscounts on this Mac
  (a leftover test fake also matches); code made the rule precise.
- Prose leaves numbers open (startup grace, drop grace); the proposal must
  show them so Marko can change them.
- Good tests needed real log lines; without evidence the step should not run.
- Read-only checks are easy to judge; acting tools need their own design.

## Decided with Marko (2026-12-19)

1. First real run of a proposed tool: only when Marko opens it with
   `janus self-improve show`, never unattended.
2. Approve enables the tool for the CLI and Telegram in `config.yaml`, then
   asks before restarting the gateway.

## Left to the builder

- Ranking formula for candidates beyond the minimums above.
- Exact read-only command allowlist and host-derivation rule.
- Format of the review entry, within the content listed in step 5.
- Docker image (a slim Python matching the live venv's version).

## Phases

1. Pipeline steps 1–5 with a fixed candidate (gateway check), proposals only.
2. Approve/rollback writing plugins and rewriting skills; `compiled` toolset.
3. Automatic candidate picking and the watch step.
4. (Later, separate design) acting tools with a person-in-the-loop call.
