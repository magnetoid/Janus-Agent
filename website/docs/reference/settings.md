---
sidebar_position: 4
title: "More Settings"
description: "The less common settings in config.yaml, with their defaults"
---

# More Settings

The [Configuration](../user-guide/configuration.md) guide explains the settings most people change. This page lists the rest, with the default value of each. Set one from the terminal:

```bash
janus config set display.resume_exchanges 20
```

`display.resume_exchanges` means the key `resume_exchanges` under `display:` in `config.yaml`.

## Agent

| Setting | Default | What it does |
|---|---|---|
| `agent.task_completion_guidance` | `true` | Tells the model to finish the job and not to invent output when it is stuck. Costs about 80 tokens. |
| `agent.embedded` | `false` | For a product that runs Janus inside itself. Leaves out of the prompt what only a Janus user needs: the pointer to these docs, mid-turn steering, the host and its folders, the profile, and the platform's formatting hint. |
| `agent.environment_probe` | `true` | Tells the model about unusual Python setups on this machine, such as a missing `pip`. Costs nothing when all is normal. |
| `agent.environment_hint` | empty | Your own description of the environment, added to the system prompt. `JANUS_ENVIRONMENT_HINT` overrides it. |
| `agent.environment_card` | `false` | Remembers, per folder, the test and build commands that worked, and tells the next session there. Local terminal only. |
| `scripts.library` | `false` | Lists the scripts saved in the `scripts` folder of the Janus home when a session starts, and tells the agent to save long inline Python there instead of retyping it. A script saved there is checked without running it: whether it parses, says what it does and has `--help`. A script whose last run failed is marked in the list until it works again or is changed. Local terminal only. See [Script library](../user-guide/features/script-library.md). |
| `scripts.suggest_cron` | `false` | `janus cron list` says when some jobs could run from a script, without the model. It reads the saved runs and makes no model call. The command `janus cron suggest` works either way. See [Let Janus write the script](/guides/cron-script-only#let-janus-write-the-script-for-a-job-you-have). |
| `agent.service_tier` | empty | Processing tier asked of the provider. `/fast` changes it. |

## Messaging gateway

| Setting | Default | What it does |
|---|---|---|
| `agent.gateway_timeout` | `1800` | Seconds without any activity before a run is stopped. `0` = no limit. |
| `agent.gateway_timeout_warning` | `900` | Seconds without activity before you get a warning. `0` = no warning. |
| `agent.gateway_notify_interval` | `180` | Seconds between "still working" messages. `0` = none. |
| `agent.restart_wait_for_work` | `0` | How long a restart may wait for running work while the gateway keeps serving. `/restart now` skips the wait. |
| `agent.restart_drain_timeout` | `180` | How long a stopping gateway waits for running work, taking no new work, before it interrupts it. |
| `display.ephemeral_system_ttl` | `0` | Deletes short notices ("New session started") after this many seconds. Telegram only. `0` = keep them. |
| `gateway.media_delivery_allow_dirs` | `[]` | Folders whose files may be sent as attachments when `gateway.strict` is on. |
| `gateway.trust_recent_files` | `true` | With `gateway.strict` on, also allow files made in the last few minutes. |
| `gateway.trust_recent_files_seconds` | `600` | How recent such a file must be. |
| `onboarding.profile_build` | `ask` | On the very first message, offer to build a profile of you. `off` = do not offer. |
| `discord.dm_role_auth_guild` | empty | A server ID whose members may also send direct messages if they hold a role from `DISCORD_ALLOWED_ROLES`. |
| `discord.server_actions` | empty | The only server actions the agent may use, for example `list_channels,fetch_messages`. Empty = all. |

## Terminal and tool output

| Setting | Default | What it does |
|---|---|---|
| `terminal.headless_backend` | `auto` | Where unattended commands run (cron, kanban). `auto` = Docker if it is available, otherwise your normal backend. `inherit` = always your normal backend. |
| `terminal.sandbox.mode` | `off` | `enforce` runs commands on this Mac inside a sandbox, or refuses them. See [Terminal sandbox](/user-guide/security#terminal-sandbox). |
| `terminal.sandbox.scope` | `unattended` | `unattended` = cron jobs, kanban workers and one-shot runs without a terminal. `all` = chats too. |
| `terminal.sandbox.write_roots` | `[]` | Folders in which sandboxed commands may change files. |
| `terminal.sandbox.read_deny` | `[]` | More folders or files they may not read or change. |
| `terminal.sandbox.apple_events` | `[]` | Apps they may control, for example `com.apple.reminders`. |
| `terminal.sandbox.jobs` | `{}` | Not available in this version. Leave it empty. |
| `terminal.modal_mode` | `auto` | Has no effect in this version. Older setups may still have it. |
| `tool_output.compaction.html_to_markdown` | `true` | Shortens HTML in tool results to plain Markdown. |
| `tool_output.compaction.strip_data_uris` | `true` | Replaces embedded images and fonts with a short note. |
| `tool_output.compaction.collapse_repeats` | `true` | Folds repeated identical lines. |
| `tool_output.compaction.max_chars` | `0` | Longest result after shortening. `0` = no limit. |
| `tool_output.compaction.min_leaf_chars` | `200` | In JSON results, texts shorter than this stay as they are. |
| `tool_output.compaction.exclude_tools` | file and terminal tools | Tools whose output is never changed. |

### When the agent repeats itself

Janus tells the model when it repeats a call that failed or led nowhere. It can also stop the turn; that part is off by default.

| Setting | Default | What it does |
|---|---|---|
| `tool_loop_guardrails.warnings_enabled` | `true` | Warn the model. |
| `tool_loop_guardrails.hard_stop_enabled` | `false` | Also stop the turn. |
| `tool_loop_guardrails.warn_after.exact_failure` | `2` | Warn after this many identical failed calls. |
| `tool_loop_guardrails.warn_after.same_tool_failure` | `3` | Warn after this many failures of one tool. |
| `tool_loop_guardrails.warn_after.idempotent_no_progress` | `2` | Warn after this many reads with the same result. |
| `tool_loop_guardrails.hard_stop_after.exact_failure` | `5` | Stop after this many identical failed calls. |
| `tool_loop_guardrails.hard_stop_after.same_tool_failure` | `8` | Stop after this many failures of one tool. |
| `tool_loop_guardrails.hard_stop_after.idempotent_no_progress` | `5` | Stop after this many reads with the same result. |

## Checking the work

See [Checked work](../user-guide/features/checked-work.md) for the `completion` settings and [Goals](../user-guide/features/goals.md) for the `goals` settings.

| Setting | Default | What it does |
|---|---|---|
| `completion.mode` | `off` | Checks whether work that claims to be done really is. `advise` = tell you. `enforce` = also send the agent back to fix it. |
| `completion.max_verify_rounds` | `1` | How often `enforce` may send it back. |
| `completion.done_when` | `[]` | Commands that must pass before work counts as done, for example `["make test"]`. |
| `completion.done_when_from_env` | `false` | Without `done_when`: the test command that worked most often in the folder must pass. Needs `agent.environment_card`. Confirm the command with `janus done-when confirm`, or nothing is learned from it. |
| `completion.judge` | `false` | Also ask a second model, where there are criteria to check. |
| `goals.verified_judge` | `false` | Let the check decide before the goal judge is asked. Needs `completion.mode`. |
| `goals.replan` | `false` | After two turns that fail the same way, ask another model what to try instead. Needs `completion.mode`. |
| `goals.escalate` | `false` | Then continue with a stronger model, from the next compression on. Needs `completion.mode`. |

## Context compression

| Setting | Default | What it does |
|---|---|---|
| `compression.auto_threshold` | `0.0` | A second trigger, as a share of the context window. The lower of this and `compression.threshold` wins. `0` = off. |
| `compression.abort_on_summary_failure` | `false` | Stop when the summary cannot be made, instead of continuing without one. |

## Display

| Setting | Default | What it does |
|---|---|---|
| `display.resume_exchanges` | `10` | Messages and answers shown when you resume a session. |
| `display.resume_max_user_chars` | `300` | Longest message in that recap. |
| `display.resume_max_assistant_chars` | `200` | Longest earlier answer in that recap. |
| `display.resume_max_assistant_lines` | `3` | Most lines of an earlier answer. |
| `display.resume_skip_tool_only` | `true` | Leaves out steps that were only tool calls. |
| `display.tui_auto_resume_recent` | `false` | `janus --tui` opens your last session instead of a new one. |
| `display.tui_agents_nudge` | `true` | Shows a one-time hint about `/agents` when subagents start. |
| `display.final_response_markdown` | `strip` | How the CLI shows Markdown: `render`, `strip` or `raw`. |
| `display.persistent_output` | `true` | Keeps recent output on screen after Ctrl+L or a resize. |
| `display.persistent_output_max_lines` | `200` | How many lines to keep. |
| `display.inline_diffs` | `true` | Shows what changed when the agent edits a file. |
| `display.turn_completion_explainer` | `true` | Explains in one line why a turn ended without an answer. |
| `display.user_message_preview.first_lines` | `2` | Lines shown from the start of your long messages. |
| `display.user_message_preview.last_lines` | `2` | Lines shown from their end. |
| `display.copy_shortcut` | `auto` | Copy key: `auto`, `ctrl_c`, `ctrl_shift_c` or `disabled`. |
| `paste_collapse_threshold` | `5` | Pastes with this many lines become a file reference. `0` = never. |
| `paste_collapse_threshold_fallback` | `5` | The same, for terminals that do not announce a paste. |
| `paste_collapse_char_threshold` | `2000` | The same, for one very long line. |

## Memory and sleep

| Setting | Default | What it does |
|---|---|---|
| `memory.daily_snapshots` | `true` | Writes every memory change to a dated journal in `memories/daily/`. |
| `memory.write_time_reconcile` | `false` | Replaces outdated facts instead of adding new ones beside them. |
| `memory.team_dir` | empty | Folder with a `TEAM.md` shared by several profiles or people. |
| `sleep.max_sessions` | `50` | Most sessions one cycle looks at. |
| `sleep.recent_sessions` | `10` | Sessions used to learn facts and skills from. |
| `sleep.daily_lookback_days` | `7` | Days of the journal a cycle reads. |
| `sleep.graduate_sources` | `["cli"]` | Where unattended learning may read from. Add a chat platform only if you trust everyone who writes there. |
| `sleep.forget` | `false` | Moves old, unused memory entries to the journal. |
| `sleep.importance_threshold` | `0.3` | Entries scoring below this may be moved. |
| `sleep.keep_min_entries` | `10` | Never goes below this many entries. |
| `sleep.learn_from_results` | `false` | Learns from work that passed its check, and from failures that were then fixed. |
| `sleep.draft_days` | `30` | Days a new learned item stays a draft unless a checked session used it. `0` = no limit. |

## Learning and self-improvement

Start with `janus learning enable`. These settings are for tuning.

| Setting | Default | What it does |
|---|---|---|
| `learning.at_exit` | `false` | Also learn when the CLI closes or the gateway stops. Waits up to 20 seconds. |
| `learning.lessons.recall_injection` | `true` | Adds fitting lessons to your message by itself. |
| `learning.lessons.recency_half_life_days` | `30` | How fast old lessons lose weight. |
| `learning.governor.auto_promote` | `false` | Turns proven skill drafts into real skills without asking. |
| `learning.governor.trial_drafts` | `false` | Lets the agent try skill drafts, so they can prove themselves. |
| `learning.governor.scan_drafts` | `false` | Runs the skills security scanner on each draft first. A draft it flags, or one that touches keys, secrets or deleting, is not tried or made a real skill until a person reviews it. |
| `learning.governor.caution_ratio` | `0.6` | How early the governor becomes cautious. |
| `learning.governor.caution_extra_uses` | `2` | Extra uses a draft needs while it is cautious. |
| `learning.governor.caution_success_floor` | `0.85` | Success rate a draft needs while it is cautious. |
| `learning.governor.caution_reward_floor` | `0.75` | Score a draft needs while it is cautious. |
| `learning.self_improve.require_human_approval` | `true` | You approve each change the agent wants to make to itself. |
| `learning.self_improve.auto_evaluate` | `false` | Tests new proposals during sleep. Costs model calls. |
| `learning.self_improve.eval_trials` | `2` | Test runs for the old and the new version. |
| `learning.self_improve.eval_epsilon` | `0.05` | How much worse the total score may get if one test improves and none breaks. |
| `learning.self_improve.min_eval_specs` | `10` | Tests you need before anything can be promoted. |
| `learning.self_improve.twin_review` | `false` | A second reviewer may reject a proposal. It can never approve one. |
| `learning.self_improve.twin_review_reviewer_home` | empty | A separate Janus home for that reviewer. |
| `learning.compile.enabled` | `false` | During sleep, turns the gateway check into a tested, read-only tool and leaves it for you to review with `janus self-improve show`. Costs two model calls. Gateway log lines (secrets removed) are sent to the sleep model. |
| `learning.compile.sandbox` | `docker` | Where its tests run. `none` means they never run, so nothing is proposed. |
| `graph.min_uses_for_promotion` | `3` | Uses a skill draft needs. |
| `graph.promotion_success_threshold` | `0.75` | Success rate it needs. |
| `graph.promotion_reward_threshold` | `0.6` | Score it needs. Failed tool calls lower the score. |
| `graph.refinement_failure_threshold` | `0.35` | Failure rate at which a skill is marked for repair. |
| `evals.autopin` | `false` | Drafts a test from each failed session, for you to review. |
| `self_challenge.max_per_cycle` | `2` | Practice tasks per sleep cycle, when self-challenge is on. |
| `autonomy.frozen` | `false` | Stops all unattended work. `janus autonomy freeze` does the same. |

## Curiosity mode

See [Curiosity mode](../user-guide/features/curiosity-mode). Switch it per conversation with `/curiosity on`.

| Setting | Default | What it does |
|---|---|---|
| `curiosity.enabled` | `false` | Whether new conversations start with curiosity mode on. |
| `curiosity.start_look` | `true` | While it is on, look around each task that isn't trivial before working on it. |
| `curiosity.start_timeout_s` | `12` | Seconds a look may take. A look that runs out adds nothing. |
| `curiosity.max_note_chars` | `1500` | Longest note a look may add to your message. |
| `auxiliary.curiosity` | `provider: auto` | The model that picks what helps from what a look found. |

## Subagents and models

| Setting | Default | What it does |
|---|---|---|
| `delegation.inherit_mcp_toolsets` | `true` | Subagents keep your MCP servers even when their tools are narrowed. |
| `delegation.subagent_auto_approve` | `false` | Approves risky commands of subagents by itself. Off = they are refused. |
| `delegation.worktree.max_attempts` | `1` | Lets one task be tried up to 3 times at once, each in its own worktree. Costs that many times more. |
| `model_calls.enabled` | `false` | The model in use may ask your other models and pick the image model. See [Ask other models](../user-guide/features/other-models.md). |
| `model_calls.max_per_hour` | `30` | Most calls to other models per hour in one Janus process. `0` means no limit. |
| `model_calls.check_hours` | `24` | How often the gateway checks which providers answer. One that refuses is switched off for these calls until it answers again. `0` = never. |
| `consensus.cost_weight` | `0.0` | Higher values prefer cheaper models of similar skill. |

## Browser page memory

| Setting | Default | What it does |
|---|---|---|
| `page_memory.max_domains` | `200` | Websites to remember. |
| `page_memory.max_elements` | `60` | Buttons and fields per page. |
| `page_memory.max_playbooks` | `12` | Remembered tasks per website. |
| `page_memory.decay_fails` | `3` | Failures before a remembered task is dropped. |

## Security

| Setting | Default | What it does |
|---|---|---|
| `security.fence_untrusted_content` | `true` | Marks web pages and webhook data as untrusted, so the model does not take orders from them. |
| `security.plugin_integrity` | `warn` | What to do when a plugin's code has changed on disk: `warn`, `block` until you run `janus plugins trust <name>`, or `off`. |

## Speech to text with ElevenLabs

| Setting | Default | What it does |
|---|---|---|
| `stt.elevenlabs.language_code` | empty | Language, for example `eng`. Empty = detect it. |
| `stt.elevenlabs.tag_audio_events` | `false` | Marks sounds such as laughter. |
| `stt.elevenlabs.diarize` | `false` | Marks who is speaking. |

## Spending limits

At a limit, no new scheduled jobs, board tasks or subagents start until the use of the period drops below it. Running work finishes, and chat goes on. Janus tells you in your home channel, at most once a day. `janus autonomy status` shows where you stand.

| Setting | Default | What it does |
|---|---|---|
| `budget.daily_usd` | `0` | Most dollars in the last 24 hours. `0` = no limit. |
| `budget.monthly_usd` | `0` | Most dollars in the last 30 days. `0` = no limit. |
| `budget.daily_tokens` | `0` | Most tokens in the last 24 hours: output, plus input that did not come from the cache. Use this with a subscription such as ChatGPT, where every call costs $0. `0` = no limit. |
| `budget.session_cost_usd` | `0` | Most dollars for one session, which then stops. `0` = no limit. |

## Cron, kanban, sessions and logs

| Setting | Default | What it does |
|---|---|---|
| `cron.max_parallel_jobs` | none | Jobs that may run at once. `1` = one after another. `JANUS_CRON_MAX_PARALLEL` overrides it. |
| `kanban.worker_log_rotate_bytes` | `2097152` | Size at which a worker's log starts a new file. |
| `kanban.worker_log_backup_count` | `1` | Old worker logs to keep. |
| `logging.max_size_mb` | `5` | Size at which a Janus log starts a new file. |
| `logging.backup_count` | `3` | Old log files to keep. |
| `sessions.write_json_snapshots` | `false` | Also writes each session to `sessions/session_<id>.json` after every turn. Only for other programs that read these files; they can take a lot of disk space. |
