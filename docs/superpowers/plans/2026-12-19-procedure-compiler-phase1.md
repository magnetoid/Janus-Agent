# Procedure Compiler, Phase 1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** During sleep, Janus turns the gateway health check into a read-only Python tool with tests built from real logs, checks it without trusting the writer, and leaves it as a proposal Marko reviews with `janus self-improve show`. Nothing is installed.

**Architecture:** A new sleep step 9 runs `compile_gateway_check()`: gather redacted log snapshots → the sleep model writes `tool.py` + `cases.json` → scan, capability check, and cases plus mutations run in Docker by a harness Janus owns → a bundle folder under `$JANUS_HOME/learning/compile/` and a `self_improve` proposal of kind `tool` pointing at it. `self-improve show` prints the review entry and runs the tool once on the host. Approve/apply is phase 2 and stays refused.

**Tech Stack:** Python 3.11, stdlib `ast`/`subprocess`/`json`, Docker CLI (`python:3.11-slim`), existing `agent/sleep.py`, `agent/self_improve.py`, `tools/skills_guard.py`, `agent/redact.py`.

**Spec:** `docs/superpowers/specs/2026-12-19-procedure-compiler-design.md`

## Global Constraints

- Flag `learning.compile.enabled`, default `false`; `learning.compile.sandbox`, default `docker` (`none` = never run tests = never propose).
- Phase 1 tools are read-only by construction: the capability check rejects anything outside the allowlist.
- No model-written code runs on the host during sleep. The first host run is in `janus self-improve show <id>` only.
- Promotion of kind `tool` is refused in phase 1 (`can_promote` → False, "applying compiled tools comes in phase 2").
- No Docker, or Docker daemon not answering → nothing is proposed (fail closed), report says why.
- Model cost goes through sleep's metered caller (`sleep.max_cost_usd`); one compile per cycle.
- Never hardcode `~/.janus`: use `get_janus_home()`. Tests must not write to the real home.
- Secrets are redacted with `agent.redact.redact_sensitive_text(text, force=True)` before any text reaches the model or a fixture.
- No snapshot/change-detector tests. Tests via `scripts/run_tests.sh`.
- Ship on branch `feat/procedure-compiler-phase1` cut from `docs/procedure-compiler-design` (design + plan + code in one PR).

## Review Focus

1. Docker installed but the daemon stopped (true on this Mac today) → step reports "sandbox unavailable", proposes nothing, cycle continues. Test in Task 4.
2. Model reply that is not JSON, lacks `tool.py`/`cases.json`, or has `cases.json` that isn't a list → rejected with a reason, no bundle, no crash. Test in Task 5.
3. A tool that loops forever or prints megabytes inside the container → 60 s timeout, output capped, rejected. Test in Task 4.
4. Log lines carrying a token (Telegram bot URL `bot123456:ABC...`) → redacted in what the model sees and in `cases.json`. Test in Task 2.
5. `self-improve show` on a tool whose `gather()` raises or hangs → prints the error or "timed out after 30 s", exit code 0, CLI fine. Test in Task 7.

---

### Task 1: `self_improve` accepts kind `tool`, refuses to apply it; config and docs

**Files:**
- Modify: `agent/self_improve.py` (`ALLOWED_KINDS`, `resolve_target`, `propose`, `can_promote`)
- Modify: `janus_cli/config.py` (`learning` block, after `self_improve`)
- Modify: `website/docs/reference/settings.md` (rows after `learning.self_improve.*`)
- Test: `tests/agent/test_self_improve.py`

**Interfaces:**
- Produces: `resolve_target(target: str, kind: str = "skill") -> Optional[Path]`; kind `tool` accepts only `plugins/compiled-<name>` (one level, name `[a-z0-9-]+`); every other kind keeps today's roots. `propose("tool", "plugins/compiled-gateway-health", <bundle path>, rationale=...)` returns a record. `can_promote(id)` for kind `tool` → `(False, "applying compiled tools comes in phase 2")`.

- [ ] **Step 1: Write the failing tests**

```python
def test_tool_kind_targets_only_compiled_plugin_dirs(si_home):
    assert si.resolve_target("plugins/compiled-gateway-health", kind="tool") is not None
    assert si.resolve_target("plugins/other", kind="tool") is None
    assert si.resolve_target("plugins/compiled-x/../../agent", kind="tool") is None
    assert si.resolve_target("skills/.drafts/x", kind="tool") is None

def test_skill_kind_cannot_target_plugins(si_home):
    assert si.resolve_target("plugins/compiled-gateway-health") is None

def test_tool_proposal_is_recorded_but_never_promotable(si_home, enabled_cfg):
    rec = si.propose("tool", "plugins/compiled-gateway-health", "/b/1", config=enabled_cfg)
    assert rec and rec["kind"] == "tool"
    ok, reason = si.can_promote(rec["id"], config=enabled_cfg)
    assert not ok and "phase 2" in reason
```

(Use the file's existing home/config fixtures; name them as they are.)

- [ ] **Step 2: Run, expect FAIL** — `scripts/run_tests.sh tests/agent/test_self_improve.py` → the three tests fail (`resolve_target` has no `kind`).
- [ ] **Step 3: Implement.** `propose` passes `kind` to `resolve_target`. `can_promote` checks kind `tool` before the status check. Config: `"compile": {"enabled": False, "sandbox": "docker"}` under `learning`, with a one-line comment. Docs: two rows, plain words, defaults `false` / `docker`.
- [ ] **Step 4: Run, expect PASS** — same command, all pass.
- [ ] **Step 5: Commit** — `feat(learning): self_improve records compiled-tool proposals (not applied yet)`

### Task 2: Gateway evidence snapshots

**Files:**
- Create: `agent/compile_evidence.py`
- Test: `tests/agent/test_compile_evidence.py`

**Interfaces:**
- Produces: `gateway_snapshots(home: Path, *, max_snapshots: int = 40) -> list[dict]`. Each snapshot: `{"at": "<iso>", "pidfile_pid": int|None, "processes": [{"pid": int, "age_s": int, "command": str}], "log_lines": [str], "exit_diag": [dict], "api_status": int|None}` (same fields as the spike's `Evidence`, `now` → `at`).

Algorithm (the tests pin it): read `logs/gateway.log` and `logs/gateway-exit-diag.log`. Take moments: 60 s after each `Starting Janus Gateway...`, the line of each `Gateway stopped`, and each exit-diag record tagged `asyncio.run.returned` / `gateway.exit_clean` / `gateway.exit_nonzero`. For each moment: `log_lines` = the last 200 log lines at or before it, `exit_diag` = records at or before it, `processes` = one real-gateway entry (`... -m janus_cli.main gateway run`) for the pid whose `gateway.start` is latest before the moment and has no `atexit.hook` before the moment, `api_status` = 200 if that run logged `✓ api_server connected` else None. Every line passes through `redact_sensitive_text(..., force=True)`. Newest moments first, capped.

- [ ] **Step 1: Failing tests** (fixture home built in `tmp_path` from the spike's real-shaped lines):
  - `test_snapshot_after_each_start_sees_that_run_only_up_to_its_moment` — a log with two starts gives ≥2 snapshots; the first snapshot's `log_lines` contain no line later than its `at`.
  - `test_clean_exit_record_gives_a_snapshot_with_live_pid` — exit-diag `asyncio.run.returned` for pid 94480 with no `atexit.hook` → a snapshot whose `processes[0]["pid"] == 94480` and whose `exit_diag[-1]["tag"] == "asyncio.run.returned"`.
  - `test_bot_token_is_redacted` — a log line containing `https://api.telegram.org/bot123456:ABCdefGHIjklMNOpqrSTUvwxYZ012345678/getUpdates` → no snapshot contains `ABCdefGHI`.
  - `test_missing_logs_give_no_snapshots` — empty home → `[]`.
- [ ] **Step 2: Run, expect FAIL** — `scripts/run_tests.sh tests/agent/test_compile_evidence.py` → ImportError.
- [ ] **Step 3: Implement** `gateway_snapshots` as above.
- [ ] **Step 4: Run, expect PASS.**
- [ ] **Step 5: Commit** — `feat(learning): gather redacted gateway snapshots for compiling`

### Task 3: Static checks — capability allowlist and security scan

**Files:**
- Create: `agent/compile_checks.py`
- Test: `tests/agent/test_compile_checks.py`

**Interfaces:**
- Produces: `GATEWAY_CAPS = Caps(commands=frozenset({"ps", "lsof"}), url_prefixes=("http://127.0.0.1:8642/",))`; `capability_findings(source: str, caps: Caps) -> list[str]`; `scan_findings(bundle_dir: Path) -> list[str]` (every `skills_guard.scan_skill(bundle_dir, source="agent-created")` finding as `"<severity> <category>: <description>"`; empty means clean).

Rules for `capability_findings` (each violation one string naming line and reason):
- Imports only from `json, re, datetime, dataclasses, typing, pathlib, subprocess, urllib.request, collections, os.path, sys, time`.
- `subprocess.run` / `check_output` only with a literal list whose first item is in `caps.commands`; no `shell=`.
- `urllib.request.urlopen` only with a string literal starting with a `caps.url_prefixes` entry.
- `open()` only with no mode or a literal mode in `{"r", "rb"}`; no `.write_text`, `.write_bytes`, `.unlink`, `.rename`, `.mkdir`, `.chmod`.
- No names `eval, exec, compile, __import__, getattr, setattr, globals, locals` and no attribute starting with `__`.
- Must define `gather()`, `assess(evidence)` and a tuple `VERDICTS` at module level.

- [ ] **Step 1: Failing tests**
  - `test_spike_tool_passes` — the spike's `gateway_health.py` (copied into `tests/agent/fixtures/compile/gateway_health.py`, with `gather = collect` alias and `VERDICTS` added) → `[]`.
  - `test_each_forbidden_thing_is_named` — parametrized sources: `import socket`; `subprocess.run(["rm","-rf","x"])`; `subprocess.run(cmd)`; `subprocess.run(["ps"], shell=True)`; `urlopen("https://evil.example/")`; `open(p, "w")`; `Path(p).write_text("x")`; `eval("1")`; `x.__class__` → each returns ≥1 finding.
  - `test_missing_entry_points_are_findings` — source without `VERDICTS` → a finding mentioning `VERDICTS`.
  - `test_scan_flags_credential_reads` — bundle with a tool reading `~/.janus/.env` → non-empty `scan_findings`.
- [ ] **Step 2: Run, expect FAIL.** `scripts/run_tests.sh tests/agent/test_compile_checks.py`
- [ ] **Step 3: Implement** with `ast.walk`.
- [ ] **Step 4: Run, expect PASS.**
- [ ] **Step 5: Commit** — `feat(learning): static capability and security checks for compiled tools`

### Task 4: The case harness and the Docker runner

**Files:**
- Create: `agent/compile_harness.py` (stand-alone script, stdlib only; copied into each bundle)
- Modify: `agent/compile_checks.py` (add runner)
- Test: `tests/agent/test_compile_harness.py`

**Interfaces:**
- Produces: `compile_harness.main(argv) -> int`; `python compile_harness.py cases` prints one JSON object `{"cases": [{"i": int, "expected": str, "got": str, "ok": bool}], "pinned": [{"i": int, "ok": bool}], "sensitive": [{"i": int, "ok": bool}], "ok": bool}`; `python compile_harness.py live` prints `json.dumps(assess(gather()))`.
- Produces: `class SandboxUnavailable(Exception)`; `docker_probe() -> None` (runs `docker info`, raises `SandboxUnavailable`); `docker_runner(bundle_dir: Path, mode: str = "cases", *, timeout: int = 60) -> tuple[int, str]`; `run_cases(bundle_dir: Path, runner=docker_runner) -> dict` (the harness JSON, or `{"ok": False, "error": "<why>"}` on timeout, non-zero exit or bad JSON).

Harness rules:
- `cases.json` is a list of `{"evidence": {...}, "expected": "<one of VERDICTS>"}`; evidence is turned into whatever `assess` takes by `tool.evidence_from_dict(d)` if the tool defines it, else passed as the dict.
- `cases[i].ok` = `assess(evidence)["verdict"] == expected`.
- `pinned[i].ok` = for every other verdict `v` in `VERDICTS`, `assess(evidence)["verdict"] != v` (true whenever the case passes and `VERDICTS` has ≥2 entries — a structural guard that `expected` is one exact value).
- `sensitive[i].ok` = removing at least one top-level key of `evidence` (set to its empty value: `[]`, `None`, `{}`) changes the verdict or makes `assess` raise.
- Overall `ok` = every case ok, every pinned ok, every sensitive ok, and at least one case per distinct expected verdict ≥ 2 distinct verdicts.
- Docker command: `docker run --rm --network none --read-only --memory 256m --pids-limit 64 -v <bundle>:/w:ro -w /w python:3.11-slim python -I compile_harness.py cases`. Output capped at 1 MB. `docker_probe()`: `docker info` with a 5 s timeout; missing binary or non-zero → `SandboxUnavailable("docker is not running")`. `docker_runner` calls it first.

- [ ] **Step 1: Failing tests** (harness run with `sys.executable` directly via a test runner `local_runner`, never Docker):
  - `test_spike_cases_pass_all_checks` — bundle = spike tool + a `cases.json` of 4 spike cases → `ok is True`.
  - `test_wrong_expected_fails` — one case's expected flipped → `ok is False`, that `cases[i].ok is False`.
  - `test_tool_that_ignores_evidence_fails_sensitivity` — `assess` returns `{"verdict": "healthy"}` always, one case → `sensitive[0].ok is False`.
  - `test_single_verdict_suite_is_rejected` — all cases expect `healthy` → `ok is False`.
  - `test_timeout_is_a_rejection` — `assess` loops forever, runner timeout 2 → `run_cases(...)["ok"] is False` and `"timed out"` in `error`.
  - `test_docker_down_raises_sandbox_unavailable` — `PATH` without `docker`, or a fake `docker` script exiting 1 for `info` → `SandboxUnavailable`.
  - `test_real_docker_round_trip` — `@pytest.mark.skipif(docker not answering)`; spike bundle → `ok is True`.
- [ ] **Step 2: Run, expect FAIL.** `scripts/run_tests.sh tests/agent/test_compile_harness.py`
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run, expect PASS** (the Docker test skips today: daemon is off).
- [ ] **Step 5: Commit** — `feat(learning): run compiled-tool cases and mutation checks in Docker`

### Task 5: The writer

**Files:**
- Create: `agent/compile_writer.py`
- Test: `tests/agent/test_compile_writer.py`

**Interfaces:**
- Consumes: snapshots (Task 2), `GATEWAY_CAPS` (Task 3).
- Produces: `write_tool(snapshots: list[dict], skill_text: str, *, llm_caller, caps: Caps) -> tuple[dict[str, str] | None, str]` → `({"tool.py": ..., "cases.json": ..., "skill_note.md": ...}, "")` or `(None, "<why>")`.

Prompt (`_PROMPT`, one constant) tells the model: the procedure text; the allowlist in words; the required shape (`gather()`, pure `assess(evidence) -> {"verdict","why",...}`, `VERDICTS`, optional `evidence_from_dict`); write `cases.json` from the given snapshots only, labelling each with the verdict the procedure text implies, at least one per distinct outcome; write `skill_note.md`, the 3–5 lines that replace the procedure in the skill; reply with one JSON object `{"tool.py": str, "cases.json": list, "skill_note.md": str}`. Calls `llm_caller(task="compile", messages=[...], max_tokens=12000, timeout=300)` and reads `resp.choices[0].message.content` (as `agent/proposer.py` does). Strip a ```json fence if present.

- [ ] **Step 1: Failing tests** (fake `llm_caller` returning a `SimpleNamespace` response):
  - `test_good_reply_returns_three_files` — `cases.json` comes back as a JSON string of a list.
  - `test_reply_problems_are_reasons_not_crashes` — parametrized: `"not json"`, `{}`, `{"tool.py": "x"}`, `{"tool.py": "x", "cases.json": {}, "skill_note.md": ""}`, caller raises → `(None, reason)` with a non-empty reason each time.
  - `test_prompt_contains_snapshots_and_allowlist` — the captured message text contains a snapshot's log line and `127.0.0.1:8642`.
- [ ] **Step 2: Run, expect FAIL.** `scripts/run_tests.sh tests/agent/test_compile_writer.py`
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run, expect PASS.**
- [ ] **Step 5: Commit** — `feat(learning): sleep model drafts a compiled tool and its cases`

### Task 6: Orchestrator, bundle, review entry, sleep step 9

**Files:**
- Create: `agent/procedure_compiler.py`
- Modify: `agent/sleep.py` (after step 8's `try` block, before `except CycleStopped`; add `"compiled": None` to the report dict)
- Test: `tests/agent/test_procedure_compiler.py`

**Interfaces:**
- Consumes: Tasks 1–5.
- Produces: `enabled(config=None) -> bool`; `compile_gateway_check(*, llm_caller, home: Path | None = None, runner=docker_runner, probe=docker_probe) -> dict` → `{"proposed": "<id>" | None, "rejected": "<why>" | None, "bundle": "<path>" | None}`.

Order: flag off → `{"proposed": None, "rejected": "disabled"}`. Skip (`"rejected": "proposal pending or rejected recently"`) if the archive has a kind-`tool` record for the same target with status `proposed`/`evaluated`, or `rejected` within 30 days. `sandbox == "none"` or `SandboxUnavailable` → rejected with that reason, *before* the model call (no spend). Fewer than 2 snapshots → "not enough evidence". Then write → bundle dir `get_janus_home()/learning/compile/<UTC yyyymmdd-HHMMSS>-gateway-health/` with `tool.py`, `cases.json`, `skill_note.md`, `compile_harness.py` → `capability_findings` + `scan_findings` → `run_cases`. Any failure: keep the bundle, write `REJECTED.md` with the reason, return rejected. Success: write `REVIEW.md` (what it replaces: skill `autonomous-ai-agents/janus-gateway-operations` sections 1 and 3d; what it does: the `VERDICTS`; never does: restart, kill, send, write; case count and per-verdict counts; `skill_note.md`; "run `janus self-improve show <id>` to try it once on this Mac"), then `si.propose("tool", "plugins/compiled-gateway-health", str(bundle), rationale=<first line of REVIEW.md>)`.

Skill text: `get_janus_home()/skills/autonomous-ai-agents/janus-gateway-operations/SKILL.md` if it exists, else "" (the writer still gets the snapshots).

- [ ] **Step 1: Failing tests** (`tmp_path` home, fake caller returning the spike tool, `local_runner` from Task 4 tests moved to `tests/agent/compile_helpers.py`):
  - `test_flag_off_does_nothing` — no bundle dir, caller never called.
  - `test_good_run_leaves_bundle_and_proposal` — `proposed` set, `REVIEW.md` exists, archive record kind `tool`.
  - `test_sandbox_down_spends_nothing` — `probe` raising `SandboxUnavailable` → caller never called, `rejected` mentions docker.
  - `test_capability_violation_rejects_and_keeps_bundle` — caller returns a tool importing `socket` → `rejected`, `REJECTED.md` exists, no proposal.
  - `test_pending_proposal_blocks_a_second_one` — run twice → second `rejected` mentions pending, caller called once.
  - `test_sleep_cycle_reports_compile_result` — `run_sleep_cycle(store, llm_caller=fake, ...)` with the flag on and `compile_gateway_check` patched → `report["compiled"]` equals the patched return.
- [ ] **Step 2: Run, expect FAIL.** `scripts/run_tests.sh tests/agent/test_procedure_compiler.py`
- [ ] **Step 3: Implement.** Call `probe()` before the model call. Sleep step 9: `if not dry_run and enabled(): metered.check(); report["compiled"] = compile_gateway_check(llm_caller=llm_caller)` in its own `try`, logging at debug like step 8.
- [ ] **Step 4: Run, expect PASS**, then `scripts/run_tests.sh tests/agent/test_sleep*.py` → still green.
- [ ] **Step 5: Commit** — `feat(learning): sleep step 9 proposes a compiled gateway check`

### Task 7: `janus self-improve show` runs a tool proposal once

**Files:**
- Modify: `janus_cli/main.py` (`cmd_self_improve`, the `show` branch)
- Test: `tests/janus_cli/test_self_improve_tool_show.py`

**Interfaces:**
- Consumes: a kind-`tool` record whose `content` is the bundle path.
- Produces: for kind `tool`, `show` prints the header lines it prints today, then `REVIEW.md`, then `Running the proposed tool once on this Mac (read-only)…`, then the live result: `subprocess.run([sys.executable, "-I", "compile_harness.py", "live"], cwd=bundle, timeout=30, capture_output=True)`; prints stdout JSON indented, or `failed: <last stderr line>`, or `timed out after 30 s`. `--no-run` skips the run. Missing bundle → `bundle missing: <path>`, exit 1. Other kinds unchanged.

- [ ] **Step 1: Failing tests** (`tmp_path` home, bundles written by hand):
  - `test_show_tool_prints_review_and_live_result` — tool whose `gather()` returns fixed evidence → output contains the review's first line and `"verdict"`.
  - `test_show_tool_reports_crash_and_hang` — parametrized `gather` raising `RuntimeError("boom")` / sleeping 60 (timeout patched to 1) → output has `failed: ... boom` / `timed out`, exit 0.
  - `test_show_no_run_does_not_execute` — tool that writes a marker file when imported → marker absent with `--no-run`.
  - `test_show_skill_proposal_unchanged` — a kind-`skill` record still prints `--- proposed content ---`.
- [ ] **Step 2: Run, expect FAIL.** `scripts/run_tests.sh tests/janus_cli/test_self_improve_tool_show.py`
- [ ] **Step 3: Implement** in a helper `_show_tool_proposal(rec, run: bool) -> int` beside `cmd_self_improve`; add `--no-run` to the `show` parser.
- [ ] **Step 4: Run, expect PASS**; then the whole change: `scripts/run_tests.sh -j 6 tests/agent tests/janus_cli`, `ruff check .`, `python scripts/check_function_length.py`, `ty check agent/procedure_compiler.py agent/compile_*.py`.
- [ ] **Step 5: Commit** — `feat(cli): self-improve show tries a compiled tool once`

## After the tasks

- Manual check on this Mac, with Marko's OK for model spend (one sleep model call, well under $0.50): start Docker Desktop, set `learning.compile.enabled: true` in a scratch home copy with no secrets, run the step once, and open the proposal with `janus self-improve show`. Nothing touches the live `~/.janus` without a separate OK.
- Open the PR; merge only on Marko's word.
