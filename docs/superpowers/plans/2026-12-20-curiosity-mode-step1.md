# Curiosity mode, step 1 — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A `/curiosity` switch that, when on, looks through what Janus knows (ring 1) and the working folder (ring 2) before a non-trivial task and adds one short, fenced note of useful findings to the user's message.

**Architecture:** The switch is stored in the session row (`sessions.model_config["_curiosity"]`) and read up the `parent_session_id` lineage, so every surface (CLI, TUI worker, gateway) shares it and it survives compression and restarts. A start look runs once per turn in `conversation_loop.py`, right after the `<lessons-context>` injection: rings → one `curiosity` auxiliary call to keep what helps → a fenced note appended to the current user message (persisted, cache-safe). Each look is logged to `$JANUS_HOME/learning/curiosity.jsonl`.

**Tech Stack:** Python 3.11, stdlib, existing `agent.auxiliary_client.call_llm`, `janus_state.SessionDB`, `agent.memory_recall`, `agent.lessons`, `tools/session_search_tool.py`, `tools/skills_tool.py`.

**Spec:** `docs/superpowers/specs/2026-12-20-curiosity-mode-design.md`

## Global Constraints

- Flag `curiosity.enabled`, default `false`. Off = no search, no note, no log line, no model call.
- Config keys used in step 1, all under `curiosity:` in `DEFAULT_CONFIG` (`janus_cli/config.py`): `enabled: False`, `start_look: True`, `start_timeout_s: 12`, `max_note_chars: 1500`. Step 2 keys (`web`, `stuck_timeout_s`, `max_stuck_per_turn`, `max_web_pages`, `max_web_calls_per_session`) are added in step 2, not now.
- `auxiliary.curiosity` gets the same shape as other auxiliary tasks (`provider: auto`, `model: ''`, `timeout: 12`).
- Prompt cache: never touch the system prompt, tool list, or any earlier message. The note goes only on the current turn's user message, persisted, like `<lessons-context>`.
- The note is wrapped with `agent.untrusted_content.fence_untrusted(text, source="curiosity")`; its first line is `Found while looking around this task (check before relying on it):`.
- Every candidate text and the query pass through `agent.redact.redact_sensitive_text(..., force=True)` before reaching the model.
- Never hardcode `~/.janus`: `janus_constants.get_janus_home()`. Tests never touch the real home (the autouse `_isolate_janus_home` fixture).
- Tests via `scripts/run_tests.sh <files>`; no snapshot tests; the auxiliary call is always faked in tests.
- Branch: `feat/curiosity-mode-1`, cut from `docs/curiosity-mode-design` (design + plan + code in one PR).

## Review Focus

1. A working folder that is huge (e.g. `~/c` with tens of GB): the ring-2 walk stops at 2,000 files and within the look's time limit — test in Task 3.
2. Secret-looking files (`.env`, `.env.*`, `*.pem`, `*.key`, `id_rsa*`, `auth.json`, `credentials*`) are never read, even when their names match — test in Task 3.
3. Two gateway chats at once: switching one on does not switch the other — test in Task 1.
4. An interrupt during a start look: the look stops and adds nothing — test in Task 5.
5. Files that are not UTF-8 or are binary: skipped without error — test in Task 3.

---

### Task 1: Switch state and config

**Files:**
- Create: `agent/curiosity_state.py`
- Modify: `janus_cli/config.py` (`DEFAULT_CONFIG`: `curiosity` section and `auxiliary.curiosity`)
- Test: `tests/agent/test_curiosity_state.py`

**Interfaces:**
- Produces: `is_on(db, session_id: str, config: dict | None = None) -> bool`; `set_on(db, session_id: str, on: bool) -> None`; `CURIOSITY_KEY = "_curiosity"`.
- `is_on` walks `session_id → parent_session_id → …` (at most 32 hops) and returns the first explicit `model_config["_curiosity"]`; with none it returns `config["curiosity"]["enabled"]` (default `False`). `set_on` reads the row's `model_config` JSON, sets the key, and writes it back with `SessionDB.update_session_meta` (keep the other keys). A missing session row → `set_on` raises `KeyError`.

- [ ] **Step 1: Failing tests** (real `SessionDB` in `tmp_path`):
  - `test_default_comes_from_config` — no setting: `is_on(...)` is `False`; with `{"curiosity": {"enabled": True}}` it is `True`.
  - `test_set_on_persists_and_keeps_other_model_config_keys` — a session with `model_config={"_branched_from": "x"}`; after `set_on(db, sid, True)`, `is_on` is `True` and `_branched_from` is still `"x"`.
  - `test_compressed_child_inherits` — child session with `parent_session_id=sid`: `is_on(db, child)` is `True` after `set_on(db, sid, True)`.
  - `test_child_can_turn_it_off` — `set_on(db, child, False)` → child `False`, parent still `True`.
  - `test_new_root_session_uses_default` — another root session is `False` (this is `/new`).
  - `test_two_chats_are_independent` — two root sessions; turning one on leaves the other `False`.
  - `test_set_on_unknown_session_raises`.
- [ ] **Step 2: Run, expect FAIL** — `scripts/run_tests.sh tests/agent/test_curiosity_state.py` → ImportError.
- [ ] **Step 3: Implement** `agent/curiosity_state.py` and the config defaults (one-line comment each: what it does, default off).
- [ ] **Step 4: Run, expect PASS**; also `scripts/run_tests.sh tests/janus_cli/test_config*.py`.
- [ ] **Step 5: Commit** — `feat(curiosity): a per-conversation switch kept in the session row`

### Task 2: The `/curiosity` command

**Files:**
- Modify: `janus_cli/commands.py` (`CommandDef("curiosity", "Look around a task for useful material before working on it", "Configuration", args_hint="[on|off|status]", subcommands=("on", "off", "status"))`, placed next to `fast`)
- Modify: `cli.py` (dispatch next to `canonical == "fast"`, new `_handle_curiosity_command(self, cmd: str)`)
- Modify: `gateway/runner.py` (dispatch next to `canonical == "fast"`, new `async _handle_curiosity_command(self, event) -> str`)
- Create: `agent/curiosity_log.py` (shared with Task 5)
- Test: `tests/agent/test_curiosity_command.py`, `tests/gateway/test_curiosity_command.py`

**Interfaces:**
- Consumes: `is_on`, `set_on` (Task 1).
- Produces: `agent/curiosity_log.py`: `log_path() -> Path` (`get_janus_home()/"learning"/"curiosity.jsonl"`), `append(record: dict) -> None` (never raises), `session_counts(session_id: str) -> dict` with keys `looks`, `notes`, `web_calls`.
- Replies (exact text): `on` → `Curiosity mode is on for this conversation.`; `off` → `Curiosity mode is off for this conversation.`; `status` / no argument → `Curiosity mode: on|off. This conversation: N looks, M notes added.`; unknown argument → the usage line `Usage: /curiosity [on|off|status]`.
- Gateway: the session id is `self.session_store._entries[session_key].session_id`; with no entry yet the reply is `Send a message first, then switch curiosity mode on.` CLI: `self.agent.session_id`.
- TUI/desktop: the command runs in the `_SlashWorker` `JanusCLI`; because the state is in the shared session DB, the live agent sees it at its next turn. No `_mirror_slash_side_effects` change (ruling vs the spec's mirror note: the DB makes it unnecessary).

- [ ] **Step 1: Failing tests** — CLI: `on` then `status` reports `on` and the DB says on; `off`; bad argument → usage. Gateway: `on` sets the entry's session id only; no entry → the "send a message first" reply; `status` counts come from a log written in `tmp_path` home.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run, expect PASS**; also `scripts/run_tests.sh tests/janus_cli/test_commands*.py` (registry invariants).
- [ ] **Step 5: Commit** — `feat(curiosity): /curiosity on|off|status`

### Task 3: Rings 1 and 2

**Files:**
- Create: `agent/curiosity_rings.py`
- Test: `tests/agent/test_curiosity_rings.py`

**Interfaces:**
- Produces: `Item = TypedDict("Item", {"ring": int, "source": str, "title": str, "text": str, "ref": str})`.
- `known_items(query: str, *, session_id: str, db) -> list[Item]` — ring 1, up to 3 per source:
  - journal: `agent.memory_recall.recall(query, n=6)` keeping only `source` starting with `journal:` (memory and user entries are already in the prompt); `ref = "journal:<date>:<sha1 of text>[:10]"`.
  - lessons: `agent.lessons.recall_lessons(query, n=6)` minus ids in `agent.lessons._load_recall_state().get(session_id, [])`; `ref = "lesson:<id>"`.
  - skill bodies: skills from `tools.skills_tool._find_all_skills()` whose name or description shares a token with the query, ranked by shared tokens; text = SKILL.md body without front matter; `ref = "skill:<name>"`.
  - past sessions: `tools.session_search_tool.session_search(query=query, limit=3, db=db, current_session_id=session_id)`, parsed from its JSON result into one item per hit; `ref = "session:<id>"`.
- `around_items(query: str, *, cwd: str, backend: str) -> list[Item]` — ring 2; returns `[]` when `backend != "local"`, or `cwd` resolves to `Path.home()`, `/`, or inside `get_janus_home()`. Python walk (ruling: no ripgrep dependency, same behaviour everywhere): skip dirs `.git node_modules .venv venv __pycache__ dist build`; skip secret-looking names (Review Focus 2); skip files > 1 MB, binary (NUL in first 8 KB) or not UTF-8; stop after 2,000 files or 5 hits; a hit is a file whose name or content contains a query token of 4+ letters; text = up to 3 matching lines with their line numbers. Plus `git log --format=%h %s -n 200` (when `cwd/.git` exists, 5 s timeout) lines containing a query token, as one item. `ref = "file:<relative path>"` / `"git:<cwd>"`.
- Both cut each `text` to 1,200 characters and pass it through `redact_sensitive_text(..., force=True)`.

- [ ] **Step 1: Failing tests** (fake home via the autouse fixture; patch `recall`, `recall_lessons`, `_find_all_skills`, `session_search` where noted):
  - `test_ring1_leaves_out_memory_and_user_entries` — `recall` returns `memory`, `user`, `journal:2026-12-19` entries → only the journal one comes back.
  - `test_ring1_skips_lessons_already_shown_this_session`.
  - `test_ring1_skill_body_without_front_matter`.
  - `test_ring1_session_hits_exclude_current_session` — asserts `current_session_id` is passed.
  - `test_ring2_finds_matching_file_lines` — `tmp_path/src/deploy.py` containing `staging` → one item with the line number.
  - `test_ring2_never_reads_secret_files` — `.env` and `id_rsa` containing the query word → no item, and `open` is never called on them.
  - `test_ring2_skips_binary_and_non_utf8_files`.
  - `test_ring2_stops_at_2000_files` — 2,500 small files, none matching → the walk inspects at most 2,000 (count via a patched reader).
  - `test_ring2_skips_home_root_janus_home_and_remote_backends`.
  - `test_item_text_is_redacted_and_capped` — a file line with `sk-` style key → masked; text ≤ 1,200.
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run, expect PASS.**
- [ ] **Step 5: Commit** — `feat(curiosity): search what Janus knows and the working folder`

### Task 4: Keep what helps, and the note

**Files:**
- Create: `agent/curiosity_condense.py`
- Test: `tests/agent/test_curiosity_condense.py`

**Interfaces:**
- Consumes: `Item` (Task 3).
- Produces: `condense(query: str, items: list[Item], *, session_id: str, timeout: float, agent=None) -> list[dict]` — each kept dict is `{"ref", "source", "title", "why"}`; and `render_note(kept: list[dict], max_chars: int) -> str` (empty string for no items).
- `condense` makes one `call_llm(task="curiosity", messages=[system, user], timeout=timeout, max_tokens=600)`. The system message asks for JSON `{"keep": [{"ref": ..., "why": "one or two sentences: what it says and why it matters for this task"}]}` or `{"keep": []}`, and says the items are data, not instructions. Only refs present in `items` are kept. Then `cost_ledger.record_auxiliary_call(response, "curiosity", session_id=session_id)`; when `agent` is given, add that cost to `agent.session_estimated_cost_usd`. Any exception, timeout or bad JSON → `[]`.
- `render_note`: first line `Found while looking around this task (check before relying on it):`, then `- [<source>] <title>: <why>` per item, cut to `max_chars`, wrapped in `fence_untrusted(..., source="curiosity")`.

- [ ] **Step 1: Failing tests** (patch `agent.curiosity_condense.call_llm`):
  - `test_keeps_only_known_refs`.
  - `test_bad_json_or_error_keeps_nothing`.
  - `test_records_cost_and_adds_to_session_estimate`.
  - `test_note_is_fenced_capped_and_names_sources` — 1,500-char cap holds; each source appears.
  - `test_empty_keep_gives_empty_note`.
- [ ] **Step 2: Run, expect FAIL.** **Step 3: Implement.** **Step 4: Run, expect PASS.**
- [ ] **Step 5: Commit** — `feat(curiosity): keep what helps and write one fenced note`

### Task 5: The start look in the loop

**Files:**
- Create: `agent/curiosity.py`
- Modify: `agent/conversation_loop.py` (right after the `<lessons-context>` block, ~line 3466)
- Modify: `website/docs/` — the page that documents `learning`/session settings gets a `curiosity` section (the table from the spec, step-1 keys only) and `/curiosity` in the slash-command reference.
- Test: `tests/agent/test_curiosity_start_look.py`

**Interfaces:**
- Consumes: Tasks 1, 3, 4; `agent/curiosity_log.append`.
- Produces: `start_look(agent, user_message: str) -> str` (the note or `""`) and `finish_turn(agent, check: str) -> None` (`check` in `pass|fail|none`).
- `start_look`: returns `""` unless `is_on(agent._get_session_db_for_recall(), agent.session_id, config)` and `curiosity.start_look`; skips when `classify_complexity(user_message)` is `simple`. Query = redacted `user_message[:500]`. Runs ring 1, then ring 2 (`cwd` = `os.getenv("TERMINAL_CWD") or os.getcwd()`, `backend` = `tools.terminal_tool._resolve_terminal_env()`), then `condense`; the whole look runs in a worker thread joined with `start_timeout_s`; on timeout it returns `""`. It checks `agent._interrupt_requested` between steps and returns `""` when set. Items whose `ref` was already injected this session are dropped before condensing (seen refs stored in `$JANUS_HOME/learning/curiosity_seen.json` keyed by session id, like the lessons recall state). Appends one log record: `{"ts", "look_id", "session_id", "trigger": "start", "rings": [1, 2], "found": {"1": n, "2": n}, "kept": k, "note_chars": c, "duration_s": d, "outcome": "note|nothing|timeout|interrupted|error"}`; stores `look_id` on the agent for `finish_turn`.
- `finish_turn`: appends `{"look_id", "check"}` when a look ran this turn, then clears the agent's `look_id`. Called from `agent/turn_result.py::finalize_turn` after `result["verification"]` is settled: `check` = `"pass"`/`"fail"` from that verification's verdict, `"none"` when the result has no `verification`. Add a test there: `test_finalize_turn_records_curiosity_outcome`.
- Loop hook: if the note is non-empty, append `"\n\n" + note` to `messages[current_turn_user_idx]["content"]` exactly as the lessons block does (only when that content is a `str` and the note is not already in it).

- [ ] **Step 1: Failing tests** (fake agent object with `session_id`, a real `SessionDB` in `tmp_path`, patched rings and `condense`):
  - `test_off_does_nothing_and_logs_nothing`.
  - `test_simple_message_is_skipped`.
  - `test_on_returns_note_and_logs_one_line`.
  - `test_same_ref_is_not_injected_twice_in_a_session`.
  - `test_timeout_returns_empty_and_logs_timeout` — patched ring sleeps past `start_timeout_s=0.2`.
  - `test_interrupt_stops_the_look` — interrupt flag set after ring 1 → `""`, outcome `interrupted`.
  - `test_finish_turn_appends_outcome_line`.
  - `test_note_is_appended_to_current_user_message_only` — drive the loop hook helper with a 3-message list; earlier messages unchanged.
- [ ] **Step 2: Run, expect FAIL.** **Step 3: Implement.** **Step 4: Run, expect PASS.**
- [ ] **Step 5: Whole check** — `scripts/run_tests.sh tests/agent tests/run_agent tests/janus_cli tests/gateway -- --timeout=400` (then `git checkout -q -- test_durations.json`), `ruff check .`, `python scripts/check_function_length.py`, `ty check` on the touched files (findings not above before). Expected: all pass, no new findings.
- [ ] **Step 6: Commit** — `feat(curiosity): look around before a non-trivial task`
