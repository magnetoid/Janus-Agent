# Curiosity mode — design

Date: 2026-12-20. Status: draft; all questions answered, waiting for approval.

## Intent

When Janus works on a task, it often has useful material close by that it
never looks at: a past session that solved the same thing, a lesson, a skill,
a log line in the working folder, a page on the web. Curiosity mode is a
switch. When it is on, Janus widens the circle around the task, in rings,
weighs what it finds, and hands the useful part to the model so it can solve
the task or take the next step.

In Marko's words: "a mode where the agent learns and evaluates around its
topic so that it can find some useful information for solving or proceeding
further — an extended ring of learning, in case there is any data there."

## Goals

- A mode Marko switches on and off: per session, with a default in config.
- At two moments: a short look before a non-trivial task starts, and a wider
  look when Janus gets stuck.
- Rings, nearest first, stopping as soon as something useful is found:
  1. What Janus already knows: memory, lessons, skills, past sessions.
  2. Around the task: files in the working folder, git history.
  3. The web.
- What it finds reaches the model as one short, fenced note marked as found
  material, never as an instruction.
- Every look is logged, so we can tell later whether it helps.

## Non-goals

- Learning from what it finds. Saving findings into memory or skills stays
  with the existing paths (memory tool, skill mining, sleep).
- A tool the model calls itself, and a research sub-agent (approaches B and
  C below). A "deep" sub-agent level may come later as its own design.
- Changing anything when the mode is off.

## Anti-goals (a failure even if it works)

- Breaking the prompt cache: no change to the system prompt or the tool list
  mid-session, no edits to past messages.
- Flooding the context: notes are short and capped; nothing is injected twice
  in one session.
- Found text steering the agent: everything is fenced as untrusted.
- Leaking secrets: queries sent outside (ring 3) are redacted first.
- Slowing every task: the start look is local only and has a time limit.

## Constraints

- New behaviour behind a flag that defaults off (`curiosity.enabled: false`).
- Prompt caching: only the sanctioned injection points (below).
- Never hardcode `~/.janus`; tests never write to the real home.
- Real model calls in tests are faked; the background-model call uses the
  existing auxiliary client and its timeout/fallback chain.
- One PR per step, no stacking.

## Approaches considered

- **A. Janus runs the search itself (chosen).** At the trigger moments Janus
  searches the rings, one cheap background-model call condenses the hits, and
  the note is attached where notes already go. Cache-safe, model-agnostic,
  cost capped by Janus, works when switched mid-session. Weakness: Janus
  builds the query from the task text and the error, so it can search for the
  wrong thing.
- **B. A `look_around` tool the model calls.** The model asks for what it
  misses, but the tool would have to sit in every session's tool list (cost
  even when off; cannot be added mid-session), and models often don't call it.
- **C. A research sub-agent per stuck moment.** Best results, but a whole
  extra agent run at every hiccup: too slow and costly for this mode.

Marko picked A on 2026-12-20.

## Design

### The switch

- Config: `curiosity.enabled` (default `false`) is the default for new
  sessions. Other keys below, all under `curiosity:` in `DEFAULT_CONFIG`.
- Slash command `/curiosity [on|off|status]` via a `CommandDef` in
  `COMMAND_REGISTRY`, handled in `cli.py` and `gateway/runner.py`. The TUI and
  desktop app run slash commands in a separate `JanusCLI` worker
  (`_SlashWorker` in `tui_gateway/server.py`), so the change must also be
  mirrored to the live agent there, as `/fast` does in
  `_mirror_slash_side_effects`. In the gateway, set it under both the session
  key and `entry.session_id`, as `/plan` does. It changes only the session's
  state; the next turn uses it.
- How long the switch lasts: see the last section. `status` shows on/off and this session's
  counts (looks, notes added, web calls).
- No change to the system prompt or tool list when switched (cache).

### When it looks

1. **Start look** (on every user turn while on), if the task is not trivial.
   Use `agent/task_complexity.py` (levels `simple`, `mid`, `hard`) and skip
   `simple`. Rings 1 and 2 only, no web. The time limit `start_timeout_s`
   (default 12 s, my call) covers the searches and the condensing call; a look
   that runs out injects nothing and is logged, so the limit can be tuned.
2. **Stuck look**, at the two places `reasoning_raise.raise_effort` is called
   today: a failed completion check (`conversation_loop.py`) and a guardrail
   warn note (`run_agent._append_guardrail_observation`). Rings 1–3, time
   limit `stuck_timeout_s` (default 30 s). At most `max_stuck_per_turn`
   (default 2) stuck looks per turn.
   - The failed-check trigger only exists with `completion.mode: enforce`
     (Marko's live config has it; the shipped default is `off`, where the
     guardrail warning is the only stuck trigger). No extra trigger is added.
   - Not on a guardrail **halt**: the turn stops and the note would never be
     read (my call).
   - The look runs on the tool-result path and blocks it; it checks the
     agent's interrupt flag between rings and stops at once when the user
     interrupts (my call).

### Building the query (my calls)

- Start look: the user's message, cut to 500 characters.
- Stuck look: the task (the turn's user message, cut to 300 characters) plus
  the failure: the failing tool's name and the first lines of its error, or
  the completion check's reason (cut to 300 characters).
- Secrets are removed with `agent.redact.redact_sensitive_text(..., force=True)`
  before any query leaves the process or reaches a model.

### The rings

Each ring returns candidate items `{ring, source, title, text, ref}` with
`text` cut to 1,200 characters. Janus moves outward only while the rings so far
returned nothing useful (see condensing). All reads are local and read-only
except ring 3.

1. **Known** — only what the model does not already have (my call):
   MEMORY.md and USER.md entries, the skills index and the lessons already in
   `<lessons-context>` are in context, so they are left out. Searched:
   the daily journal (the journal part of `agent.memory_recall.recall`),
   lessons not yet shown this session (`agent.lessons.recall_lessons`, checked
   against the lessons recall state), skill **bodies** of skills that match
   the query, and past sessions through the session-search discovery path
   (`tools/session_search_tool.py`, given `current_session_id` so the current
   session and its lineage are skipped). Up to 3 items per source.
2. **Around** — the session's working folder (the terminal's cwd). Skipped
   when that folder is the home folder, the filesystem root or the Janus
   home, and when the terminal backend is not `local` (docker, modal, ssh,
   daytona, singularity: the files are not on this disk) (my call). File names
   and contents matched with ripgrep if present, else a bounded Python walk
   (skip `.git`, `node_modules`, `.venv`, binaries, files over 1 MB; at most
   2,000 files and 5 hits), plus `git log` subjects matching the query (last
   200 commits) when it is a git repo. No folder outside the working folder,
   never the Janus home, never `.env`-like files.
3. **Web** — stuck looks only, only when rings 1–2 gave nothing useful, and
   only when the session's toolsets include web (my call): one
   `web_search_tool(query, limit=5)` call, then at most `max_web_pages`
   (default 2) page reads through the async `web_extract_tool` with
   `use_llm_processing=False`, so no extra model call summarises each page
   (it uses the direct-fetch fallback when `web.extract_direct_fallback` is
   on). Counted against `max_web_calls_per_session` (default 10). The
   redacted query goes to the search provider; that is the point of ring 3.

### Condensing ("weighing")

One background-model call, new auxiliary task `curiosity`, through the
existing auxiliary client (provider, timeout and `fallback_chain` per task,
like `compression`). Input: the query and the candidate items. Output, as
JSON: the items that help with this task, each with one or two sentences on
what it says and why it matters, or `none`. Candidate text is redacted with
`redact_sensitive_text(..., force=True)` before it reaches the model, not only
the query (my call). Ring 1–2 items are judged before
deciding whether to go to ring 3. If the call fails or times out, nothing is
injected (fail quiet, logged).

The note is at most `max_note_chars` (default 1,500), wrapped in
`fence_untrusted(..., source="curiosity")` with a first line such as "Found
while looking around this task (check before relying on it):", and lists each
item's source (`session 2026-12-12 …`, `skill deploy-staging`, `file
src/x.py`, `web: example.com`).

### Where the note goes (cache-safe)

- Start look: appended to the current user message, the same way
  `<lessons-context>` is added in `conversation_loop.py` (persisted, so the
  gateway's rebuilt history stays byte-identical).
- Stuck look: appended to the tool result that triggered it (guardrail case),
  or to the completion-check feedback message (failed-check case), the same
  places the guardrail note and the check feedback already go.
- Per-session dedup: an item (by `ref`) is never injected twice in a session.

### Cost and limits

- Per turn: at most 1 start look and `max_stuck_per_turn` stuck looks.
- Model cost: one auxiliary call per look; on the ChatGPT login this is plan
  quota. `call_llm` records nothing itself, so curiosity calls
  `cost_ledger.record_auxiliary_call(response, "curiosity", session_id=...)`
  and adds the cost to `agent.session_estimated_cost_usd`, as the verifier
  does, so the session cost limit sees it.
- Web: capped per session as above.
- Every look is bounded by its timeout; a look that runs out injects nothing.

### Measuring

Each look appends one line to `$JANUS_HOME/learning/curiosity.jsonl`:
time, session, trigger (`start`/`failed_check`/`guardrail`), rings searched,
items found per ring, items kept, note length, web calls, duration, and
and a look id. The completion check's result is not known yet when the line
is written, so a second line `{look_id, check: pass|fail|none}` is appended at
the end of the turn (my call; `none` when completion mode is off).
`/curiosity status` reads
it for the session. A later `janus insights` view can compare turns with and
without notes; not in this design.

### Config keys (all under `curiosity:`)

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `false` | Default for new sessions |
| `start_look` | `true` | Look before non-trivial tasks |
| `web` | `true` | Allow ring 3 on stuck looks |
| `start_timeout_s` | `8` | Time limit of a start look |
| `stuck_timeout_s` | `30` | Time limit of a stuck look |
| `max_stuck_per_turn` | `2` | Stuck looks per turn |
| `max_web_pages` | `2` | Page reads per web look |
| `max_web_calls_per_session` | `10` | Search + page reads per session |
| `max_note_chars` | `1500` | Length of one note |

Plus `auxiliary.curiosity` (provider/model/timeout), like other auxiliary tasks.

## Left to the builder

- Exact helper for the skills-index match and for the session-search call.
- Whether the start look runs before or in parallel with lesson recall.
- Test layout; fakes for the auxiliary call and the web tools.

## Delivery (my call)

1. The switch, config, rings 1–2, condensing, start look, logging.
2. Stuck looks and ring 3 (web).
Each step its own PR, flag off.

## How long the switch lasts (decided by Marko, 2026-12-20)

Per conversation. The switch stays on through compression (same lineage).
`/new` starts again from `curiosity.enabled`. In the gateway it is saved per
chat in the session database, so a gateway restart does not turn it off; the
CLI and TUI keep it for the session (resuming a session restores it).
