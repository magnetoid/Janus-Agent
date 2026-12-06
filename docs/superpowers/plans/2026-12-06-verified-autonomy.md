# Plan: Janus that checks its own work, learns while asleep, and runs for hours

Status: approved 2026-12-06. Step 0 (the `/goal` fix below) lands with this file; each later step is its own PR.

## Context

**The request.** Add features to the agent core and its learning algorithms so Janus gets closer to AGI. You picked all four goals: finish long jobs alone, get better with use, handle unfamiliar things, and improve its own code. You then added two: proactive learning, and a sleep mode that uses a model to learn from its own earlier work.

**What "closer to AGI" can mean here.** The model comes from a provider and is fixed, so no harness feature makes it smarter. The harness decides four things, and each can be measured on one model at a fixed cost:

1. the longest task it finishes without a person;
2. how often "done" is true;
3. whether it gets better at kinds of task it has done before;
4. how it copes with a project or tool it has never seen.

Outside evidence points the same way. METR's November 2026 update puts frontier models at about 27 hours on verifiable tasks, and says agents show worse judgment than experts where a task gives no clear feedback ([METR](https://metr.org/blog/2026-11-20-q4-2026-capability-update/)). Anthropic's long-running harness work found that agents overrate their own output, so grading has to be separate from doing ([Anthropic](https://www.anthropic.com/engineering/harness-design-long-running-apps)).

**Is sleep-mode learning smart?** Yes, on three conditions.

1. **It learns only from work whose result is known.** Learning from its own unchecked work repeats its mistakes with more confidence.
2. **What it learns is tested before it takes effect.**
3. **Its spend is metered and capped.**

Janus already has a sleep cycle (`agent/sleep.py`: on by default, at most weekly, reads the last 10 CLI sessions). It meets none of the three today. It does not know which sessions went well, it writes mined facts straight into memory, and its model calls are neither metered nor capped. So the plan fixes and extends that cycle; it does not add a second one. On the model: sleep runs rarely and its output is reused many times, so a stronger model than the daytime one is the right choice there, under a cost cap per cycle.

**What I found** in `main` at `46e58410` (three read-only passes, then a design pass; key claims re-read by me).

- **Nothing checks the work.** The first text-only reply ends the turn (`agent/conversation_loop.py`, text branch near line 4183). The only related code appends a note about failed file edits.
- **Long runs are the opt-in `/goal` loop**, and its judge reads only the last 4,000 characters of the reply, passes "blocked" as "done", and fails open (`janus_cli/goals.py:95-109`, `371`).
- **`/goal` stops at the first context compression.** Goal state is keyed by session id (`goals.py:202`), and compression rotates the id without moving the state (`agent/conversation_compression.py:560-595`). Found by reading; the Step 0 tests reproduce it.
- **Sub-agents are trusted.** A child is "completed" whenever its reply is non-empty (`tools/delegate_tool.py:1750-1763`), and model routing learns from that.
- **The learning signal is off by default** (`learning.track_outcomes`, `janus_cli/config.py:1967`). When on, it is an LLM reading the last 8,000 characters of a transcript. Lessons, skill promotion, routing and the governor all inherit it.
- **Proactive learning exists in pieces, mostly off:** a gap finder (`agent/gap_seeker.py`, CLI only), self-practice (`agent/self_challenge.py`, off), tracked interests and long-term goals (`agent/interests.py`, `agent/aspirations.py`, opt in by use).
- **No number exists for how capable Janus is.** The bundled evals are 33 string checks ("create a markdown table"), each estimated at 20 minutes or less, with no workspace and no command checks. The A/B tool can flip only a few flags.
- **`docs/agi-roadmap-2026.md` says "all 10 moves shipped".** The headline of each did ship; about half the concrete items did not (execution checks, held-out evals, learning from successes, the verifier, memory recall pushed into turns, the vector index, the external benchmark).
- **Some named features do nothing yet:** synthesized tools are never loaded (`tool_synthesis.load_dynamic_tools` has no caller), sleep's "forget" step never forgets, and two self-improve artifact kinds are read by nothing.

**Intended outcome.** One trustworthy signal, a verified outcome, produced by the core loop and used by the goal loop, sub-agent acceptance, sleep-mode learning, routing and the evals. Every step is judged by a benchmark of real tasks. No new subsystem where an existing one can be extended.

## How the work is delivered

- One PR per step, merged only on your word. Each PR leaves behaviour unchanged unless its flag is on.
- Test first for every change; tests run through `scripts/run_tests.sh`; `tests-full` stays a hard gate. No snapshot tests.
- Work in a new worktree cut from `origin/main`. The checkout at `/Users/magnetoid/c/janus` is 105 commits behind on a merged branch.
- A benchmark run uses real model calls and spends your API credits. Before each run I state the model and a rough cost and wait for your OK.
- Phases 0 and 1 are specified step by step. Phase 2 is specified at step level. Phases 3 to 6 are outlines; each gets a short design when it starts, because the Phase 0 numbers will show where the gains are.
- Line numbers are from `46e58410`. Find by function name if they have moved.

## Phase 0: measure real work

**Step 0. Commit this plan and fix the goal loop.**
- Save this plan as `docs/superpowers/plans/2026-12-06-verified-autonomy.md` and replace the "all 10 moves shipped" header in `docs/agi-roadmap-2026.md` with the verified status table. The last plan kept only at this path was lost.
- Bug fix, no flag: add `SessionDB.rekey_meta(prefixes, old_id, new_id) -> int` beside `set_meta` (`janus_state.py:3740`) and call it with `("goal:",)` in the rotation block (`conversation_compression.py:560-595`), right after the id changes and before `create_session`, so a failed insert can't strand the goal. `load_goal`/`save_goal` resolve an earlier id of the same conversation through `SessionDB.get_compression_tip`, because the gateway and TUI keep the old id until the turn that compressed ends and accept `/goal pause` and `/goal clear` mid-turn.
- Tests first: `tests/janus_cli/test_goals.py::test_goal_follows_session_rotation`; `tests/run_agent/test_compression_persistence.py::test_rotation_rekeys_goal_meta` through the real `compress_context`. If the first test passes before the fix, the bug is not real and this part is dropped.

**0.1 Cost and false-done columns.**
- Eval result rows (`agent/evals.py:337-346`) gain `cost_usd`, token counts, `api_calls`, `est_minutes`, `claimed_done`. The summary adds `false_done_rate` (claimed done but checks failed) and `cost_per_pass`; `janus evals run` prints both (`janus_cli/evals.py:74-110`).
- Tests in `tests/agent/test_evals.py`: `test_false_done_counts_only_claimed_done_rows`, `test_cost_per_pass_none_when_nothing_passes`, `test_rows_tolerate_runner_without_cost_fields`.

**0.2 Executable checks.**
- `CHECK_TYPES` (`evals.py:52`) adds `command {run, expect_exit, timeout}`, `file_exists`, `file_contains`. `evaluate_checks(..., *, workspace=None)`. `EvalSpec` adds `fixture`, `followups`, `family`.
- Checks run in the harness with `subprocess.run(cwd=workspace)`, never through agent tools. Paths must stay inside the workspace. No workspace means the check fails.
- `agent/eval_miner.py` gets an explicit allow-list without `command`, so LLM-drafted evals cannot run commands.
- Tests: `test_command_nonzero_fails_with_tail`, `test_command_timeout_is_failure_not_exception`, `test_file_checks_reject_escaping_paths`, `test_workspace_checks_fail_closed_without_workspace`, `tests/agent/test_eval_miner.py::test_drafts_reject_command_checks`.

**0.3 One child process per task.**
- New `agent/eval_worker.py`: `prepare_home(base_home, *, overrides=None) -> Path` and `run_spec_isolated(spec, *, home, timeout_s, child_argv=None) -> dict`. Launch the way cron does (`cron/scheduler.py:255-356`): throwaway `JANUS_HOME`, `TERMINAL_CWD` and `JANUS_WRITE_SAFE_ROOT` set to the workspace, `chdir` only in the child, parent kills the process group on timeout. This avoids the in-process cwd races the repo has hit before.
- `followups` run as further turns on the same history, or as later sessions in the same throwaway home. Grader files enter the workspace only after the child exits.
- `run_evals(..., isolated=False)`; an injected runner may return `workspace`, so unit tests need no subprocess.
- Tests in `tests/agent/test_eval_worker.py`: `test_override_visible_through_real_load_config`, `test_base_home_untouched`, `test_child_writes_land_in_workspace_parent_cwd_and_env_unchanged`, `test_grader_absent_during_run`, `test_timeout_kills_child_and_yields_error_row`.

**0.4 A suite of real tasks, and specs the agent cannot edit.**
- Layout `evals/tasks/<name>/{task.yaml, fixture/, grader/, solution.patch}`, found recursively by `load_eval_specs`, packaged with the wheel, not synced into the home.
- New key `evals.gate_source: "bundled"`: `regression_gate` (`agent/eval_trend.py:346`) and `evaluate_proposal` (`agent/eval_orchestrator.py:176`) load from `get_bundled_evals_dir()` (`janus_constants.py:224`). `_suite_hash` v2 covers prompt, followups, fixture and grader, only for specs that use the new fields.
- Ten to twelve hermetic tasks (no network) in 5, 15, 30, 60 and 120-minute buckets, including two whose right answer is "blocked", one memory family across sessions, and one unfamiliar-toolchain family. Two tasks per family are held out and never used for tuning.
- Tests in `tests/agent/test_bundled_evals.py`: `test_untouched_fixture_fails_grader`, `test_reference_solution_passes_grader`, `test_gate_ignores_home_specs_when_bundled`.

**0.5 A/B on any config key.**
- `compare_config(overrides, specs, *, trials=1)` beside `compare_feature` (`eval_trend.py:181`); `janus evals ab --set key=value`. Each arm gets its own home.
- Test: `test_each_arm_has_own_home_and_sees_only_its_override`.
- Then the first baseline run: pass rate, pass^k, false-done rate, cost per pass, longest bucket passed.

## Phase 1: check the work before saying done

**1.1 Evidence ledger (bookkeeping, always on, no model call).**
- New `agent/evidence.py`: `TurnEvidence.record(tool_name, args, raw_result, *, is_error)`, `.findings()`, `.did_work()`, `.digest(max_chars=6000)`, `.fingerprint()`.
- Record at the raw tool-result seam, next to both `_record_file_mutation_result` calls (`agent/tool_executor.py:687`, `1331`); reset at turn start (`conversation_loop.py:818`). Stored messages are not used, because large outputs are truncated there and lose their exit codes.
- Reuse `_detect_tool_failure` (`agent/display.py:837`), `MUTATING_TOOL_NAMES` (`agent/tool_guardrails.py:41`), `file_mutation_result_landed`, `fence_untrusted` (`agent/untrusted_content.py:92`).
- Findings v1: a failed edit never superseded; the last test or build command exited non-zero; a file changed after the last passing check.
- Tests in `tests/agent/test_evidence.py`: `test_nonzero_exit_is_failure_with_error_none`, `test_exit_code_survives_oversized_output`, `test_later_successful_patch_clears_finding`, `test_edit_after_green_check_is_stale`, `test_read_only_turn_is_not_work`, `test_digest_bounded_and_fenced`, `test_both_executor_paths_record`.

**1.2 Verifier.**
- New `agent/verifier.py`: `verify(*, task, criteria, evidence, final_response, judge=False, llm_caller=None, session_id="") -> Verdict(status, gaps, source, criteria_source, cost_usd)`. Status is `pass`, `fail`, `blocked` or `unverified`.
- A finding gives `fail` with no model call. A command criterion is met only when the ledger shows that command exiting 0 after the last edit; the verifier never runs commands itself. No met criterion means `unverified`, never `pass`.
- The LLM judge is optional and off. It sees the task, criteria, fenced evidence digest and reply. An error, timeout or unparseable answer gives `unverified`. Its cost goes to `cost_ledger.record_turn` (`agent/cost_ledger.py:57`), because auxiliary calls are not metered today.
- Register the `verifier` auxiliary task in `DEFAULT_CONFIG["auxiliary"]` and `_AUX_TASKS` (`janus_cli/main.py:3019`).
- Tests in `tests/agent/test_verifier.py`: `test_finding_short_circuits_judge`, `test_judge_error_is_unverified_never_pass`, `test_no_criteria_is_unverified`, `test_blocked_distinct_from_pass`, `test_fenced_evidence_cannot_set_verdict`, `test_cost_reaches_ledger`.

**1.3 Completion gate in the loop.**
- Config: `"completion": {"mode": "off", "max_verify_rounds": 1, "judge": False}`. Modes: `off`, `advise` (status line and result key only), `enforce`.
- Insert after `messages.append(final_msg)` in the text branch (`conversation_loop.py:~4513`). On `fail` in `enforce` with rounds left: append a user-role message `[System: completion check] <gaps>` and `continue`. This is the same shape as the existing Codex "continue now" message at `conversation_loop.py:4461-4485`. It only appends, so the prompt cache holds, and the interrupt, cost and iteration checks at the top of the loop still apply.
- `_turn_exit_reason` stays `text_response`. Rounds and gaps go in `result["verification"]`. Display uses `_emit_status`, which reaches CLI, gateway and TUI; a footer would not show once the reply has streamed.
- Not gated: read-only turns, plan-approval and clarify turns, the Codex app-server path, sub-agents without criteria.
- Tests in `tests/run_agent/test_completion_gate.py`: `test_off_is_identical_and_calls_no_verifier`, `test_enforce_rejects_once_then_accepts_with_alternating_roles`, `test_rounds_never_exceed_max_when_verifier_always_fails`, `test_round_consumes_iteration_budget`, `test_interrupt_during_verifier_ends_turn`, `test_cost_cap_stops_round`, `test_advise_leaves_messages_and_response_untouched`, `test_read_only_turn_not_gated`, `test_prefix_append_only_across_gate`, `test_gate_rows_not_counted_as_user_turns`.
- Measure: `janus evals ab --set completion.mode=enforce`. The gate should lower the false-done rate; the cost per pass says whether it is worth it.

**1.4 Every exit reports a result.**
- Rename the loop body to `_run_conversation_inner`; a new `run_conversation` with the same signature calls it and then `_finalize_turn(agent, result)`, which fills `turn_exit_reason`, `session_id`, cost fields and `verification: unverified` when missing, and records one outcome per turn.
- The existing post-turn steps stay where they are and never run twice. The 23 early returns are error exits that already persist; they only gain the missing fields.
- Tests in `tests/run_agent/test_turn_finalize.py`: `test_each_exit_path_emits_exactly_one_outcome`, `test_early_return_gains_reason_and_session_id`, `test_side_effect_call_counts_unchanged`.

**1.5 One signal for learning.**
- `record_outcome(..., source="classifier", verification="")` (`agent/outcome_tracker.py:62`). When `learning.track_outcomes` is on, a verified pass or fail is recorded directly and `auto_mine` skips the LLM classifier for it. `unverified` earns nothing.
- Credit counts only when the criteria came from the user, a parent agent or a grader. Criteria the agent set for itself still drive the gate but earn no credit.
- Tests: `test_verified_overrides_classifier`, `test_unverified_never_counts_as_success`, `test_legacy_rows_load`, plus one for a session whose turns disagree.

**1.6 Goal judge uses the verifier.**
- `evaluate_after_turn(last_response, *, user_initiated=True, verification=None)` (`goals.py:620`). A `fail` continues with the gaps and no judge call. "Blocked" pauses the goal with the reason instead of reporting "Goal achieved". All four callers pass the result's `verification` (`cli.py:10133`, `gateway/runner.py:10440`, `tui_gateway/server.py:4851`, the kanban loop).
- Flag `goals.verified_judge: False`.
- Tests: `test_failed_verification_continues_without_judge`, `test_blocked_pauses_not_done`, `test_missing_verification_uses_legacy_judge`.

**1.7 Criteria for plans and sub-agents.**
- `propose_plan` and `delegate_task` gain an optional `done_when`. A child's status reflects its verification, and routing uses the verified status when one exists (today's rule otherwise).
- Tests: `test_unverified_child_does_not_train_routing`, `test_done_when_optional_roundtrip`.

**Decision point.** With the A/B numbers from 1.3, you choose the default for `completion.mode`.

## Phase 2: sleep mode that learns from verified work, and proactive learning

This extends `agent/sleep.py`, `agent/gap_seeker.py` and `agent/self_challenge.py`. It needs Phase 1.5 (the verified signal) and 0.3 (the isolated worker).

**2.1 Sleep reads results, not just transcripts.**
- `_fetch_recent_sessions` (`sleep.py:577`) joins each session with its outcome rows. Then, by result:
  - **verified pass:** mine "what worked" into a procedure draft;
  - **failed check, then passing check in the same session:** one lesson about what changed between them, through the existing `lessons.record_lesson` screen;
  - **verified fail with no fix:** a gap entry, no lesson;
  - **unverified:** facts only, through the existing red-team gate, and flagged in the digest.
- Sessions from untrusted sources stay excluded (`sleep.graduate_sources`, as today).
- Tests in `tests/agent/test_sleep.py`: `test_verified_pass_session_yields_procedure_draft`, `test_fail_then_pass_yields_one_contrastive_lesson`, `test_unverified_session_writes_no_lesson`, `test_untrusted_source_sessions_still_excluded`.

**2.2 A sleep model and a sleep budget.**
- New keys `sleep.provider` and `sleep.model` (empty means today's per-task auxiliary slots). `maybe_run_sleep` passes them to `run_sleep_cycle(provider=, model=)`, which already accepts them.
- Every sleep model call is written to the cost ledger. `sleep.max_cost_usd` stops a cycle. The cycle honours the autonomy freeze and the rolling spend caps (`agent/autonomy_guard.py`).
- `sleep.interval_hours` stays weekly by default and can be set to 24 for a nightly cycle.
- Tests: `test_sleep_model_override_reaches_every_step`, `test_cycle_stops_at_cost_cap`, `test_frozen_autonomy_skips_cycle`, `test_sleep_calls_reach_ledger`.

**2.3 Proactive practice.**
- `gap_seeker` builds its gap list from verified failures instead of LLM topic labels.
- `self_challenge` turns the top gaps into practice tasks with executable checks and runs the attempts in the isolated worker, inside the sleep budget. A passed practice task yields a draft lesson or skill. A failed one stays a gap.
- Tests: `test_gaps_come_from_verified_failures`, `test_practice_runs_in_isolated_home`, `test_practice_respects_budget`, `test_failed_practice_writes_nothing`.

**2.4 Nothing learned in sleep goes live untested.**
- Lessons and skills from sleep start as drafts with provenance (cycle id, source sessions). A draft goes live when a later verified session used it and passed, or when the learning-gain eval improves. Otherwise it expires.
- Skills written by background review follow the same rule: drafts unless their turn verified.
- Mined facts keep today's path but carry provenance, so a whole cycle can be undone.
- Tests: `test_sleep_output_starts_as_draft`, `test_draft_promotes_after_verified_reuse`, `test_stale_draft_expires`.

**2.5 Tell the user, and make it undoable.**
- At the next session start, one display-only line: what the last cycle learned, what it cost, and `janus sleep undo <cycle>` to revert it. The line never enters the prompt, so the cache is untouched. `memories/DREAMS.md` keeps the full digest.
- Sleep snapshots the files it will change before a cycle; undo restores them.
- Tests: `test_notice_shown_once_per_cycle`, `test_notice_never_enters_prompt`, `test_undo_restores_previous_state`.

**2.6 Measure it.**
- Learning-gain eval: for each task family, run the training tasks, run one sleep cycle, then run the held-out siblings. Compare with a home where learning is off. Report gain per family and cost. This number says whether sleep mode works.

**2.7 Housekeeping in the same area.**
- Session-end learning also runs on CLI exit and gateway shutdown, synchronously and time-capped, with no thread left running at exit.
- Make names true: give the forget step real scores (lesson efficacy, recall counts), count playbook uses, and load or delete the unread self-improve kinds.
- Only if the memory tasks show misses: let recall match a paraphrase (an optional extra, not a core dependency).

## Phases 3 to 6 (outlines)

| Phase | Goal it serves | Steps | Main risk | How we know it helped |
|---|---|---|---|---|
| 3. Long jobs | Finish long jobs alone | (a) `GoalState` gains criteria status, last gaps, fingerprints and a run budget (cost, hours); the continuation prompt is built from that state. (b) Planned context handoff: `evaluate_after_turn` writes a `handoff:<sid>` row and the next turn compresses with it as `focus_topic`, reusing the existing rotation, so no call site changes. (c) A fixed state block is re-injected beside the todo snapshot after compression. (d) Three identical evidence fingerprints pause the goal with a precise question. (e) Remove the dead "grace call" code. | The handoff drops the fact that mattered | Pass rate in the 60 and 120-minute buckets, handoff on vs off |
| 4. Try harder | Finish long jobs alone | (a) After two failed checks with the same gaps, one critique-and-replan round (`agent/reflexion.py`). (b) A stronger model from `route()` only at a session rotation, where the prompt is rebuilt anyway. (c) Two or three parallel attempts through `delegate_task(isolation="worktree")`, chosen by executable checks, never by vote. | Cost multiplier | Pass rate on tasks the baseline failed, against cost per pass |
| 5. Unfamiliar ground | Handle unfamiliar things | (a) An environment card per workspace: build, test and run commands that actually exited 0, saved from the evidence ledger and loaded into `build_environment_hints()` at the next session start. (b) Load synthesized tools at startup behind `tool_synthesis.enabled` with an end-to-end test, or delete the feature and its promise. | Running saved code; probe time | The held-out unfamiliar-toolchain family |
| 6. Its own code | Improve its own code | (a) `janus contribute`: take one finding (a failing bundled task or a recurring failure in Janus's own tools), work in a git worktree of the Janus checkout, write the failing test, then the fix. (b) A path check on the diff, run by the harness: no monoliths, eval definitions, CI workflows, governor, spend guard, self-improve gate or audit log. (c) The result is a local branch and a drafted PR text; pushing and opening the PR needs your go-ahead each time, and you merge everything. (d) A CI job that fails agent-authored PRs touching denied paths. | A change that games its own check | Merged vs reverted PRs. Auto-merge is out of scope |

Order after Phase 1: 2, 3, 4, 5, 6. Phases 2 and 3 do not depend on each other, so they can swap if you want long jobs first. Phase 5 (b) can go at any time. Phase 6 follows the existing rules in `docs/self-improvement-evaluation-2026.md` section 6.

## Defaults and cost

Token figures are estimates, not measurements.

| Behaviour | Ships as | Extra cost | Bound |
|---|---|---|---|
| Goal fix, exit wrapper, evidence ledger | on | none | size caps |
| Eval changes | only when evals run | none in normal use | suite size, trials |
| Completion gate | off; you decide after the A/B | none when clean; one extra round per finding | `max_verify_rounds: 1`, iteration budget, cost cap |
| LLM judge | off | one auxiliary call, about 2-3k input tokens | only turns that changed something; metered |
| Verified outcomes | follows `learning.track_outcomes` (off) | none; saves the classifier call | - |
| Sleep cycle | on, weekly (as today) | as today, now metered | `sleep.max_cost_usd`; default set from the first metered cycles |
| Sleep model | empty (auxiliary slots, as today) | the chosen model's price | the cycle cap |
| Proactive practice | off (as `self_challenge` today) | one isolated attempt per practice task | the cycle cap, task count |
| Handoff, critique, stronger model, parallel attempts | off | one compression call; one auxiliary call; tier price; N times | only after repeated failed checks; N at most 3 |

A default that should later depend on context ships as an `"auto"` sentinel, per AGENTS.md ("A context-sensitive config default MUST be a sentinel").

## Rules that stay in force

- Prompt cache: append only; never change past context, the toolset or the system prompt mid-conversation; switch models only at a rotation.
- The hard invariants in `docs/self-improvement-evaluation-2026.md` section 6: the agent never writes eval definitions, CI workflows, the governor, the spend guard, the self-improve gate or the audit log; human approval cannot be switched off by an autonomous path.
- A signal the agent can influence never decides promotion of a self-made change on its own. Executable evals and your approval still do.
- Earlier rejections stand: interrupts as a reward, deleting lessons, an async rewrite of the loop, fine-tuning, classifier-based injection defences.
- No new core dependency. No thread left running at interpreter exit. No hardcoded `~/.janus`.

## Verification

- Each step: write the named tests, watch them fail, make them pass, then `scripts/run_tests.sh <those files>`; CI runs the full suite.
- After 0.5: one baseline benchmark run on the bundled tasks (with your OK on model and cost).
- After 1.3: `janus evals ab --set completion.mode=enforce` and compare false-done rate and cost per pass with the baseline.
- After 2.2: `janus sleep --now --dry-run`, then a real cycle in a throwaway home; check the ledger rows, the cost cap and the digest.
- After 2.6: the learning-gain run, learning on vs off.
- By hand, in a scratch repo with `completion.mode: enforce`: break a test, ask Janus to fix it, and check for the "Checking the work before finishing" status line and the `verification` field in the result.
- By hand: start a `/goal`, force a compression, and confirm the goal is still active afterwards.

## Risks and open points

- The `/goal` rotation bug was found by reading the code; Step 0's tests reproduce it through the real compression path.
- How credentials resolve in a throwaway home is unconfirmed (step 0.3). Secrets are not to be copied into temp folders; the child should inherit the parent's environment.
- Not traced: whether `execute_code`'s inner tool calls reach the evidence seam; the result keys of browser tools; how non-chat-completions transports treat the gate's marker key.
- Task-length estimates are mine, and a suite of ten to twelve tasks is noisy. A difference of one or two tasks is not a result.
- The auxiliary model defaults to the main model, so an LLM judge is independent only in context. That is why it ships off.
- Sleep learning can overfit to the graders. The held-out tasks in 0.4 are the check, and they are never used for tuning.
- The disk holding the scratch worktrees is 99% full (3.5 GB free). Test runs may fail with "no space left" until space is freed.
- Not in this plan: an external benchmark such as Terminal-Bench (needs Docker, downloads and credits), auto-merge of the agent's own PRs, and any change to model weights.
