# Cron reliability engine — design

Status: draft for approval, 2026-12-20.

## Why

Janus runs 23 enabled cron jobs that publish articles, build ebooks, send
outreach mail and write to Notion. Today a job's `last_status` is `ok` when the
agent returned any text, and `error` when it raised. `ok` says nothing about
whether the article is live or the mail was accepted, so false successes go
unnoticed. A transient failure (a connection error, an idle timeout) waits a
full day for the next scheduled run, and that run starts from nothing: it pays
again for images and text that already exist, and can publish or send twice.

The user does not want to fix this by making prompts longer, and does not want
more AI agents watching AI agents. Run control must be deterministic Python;
the model only does the work that needs a model.

## Goals

- A job says COMPLETED only when its declared checks pass, run by the
  scheduler without a model.
- Transient failures retry automatically after 5, 20 and 60 minutes.
- Before any retry the checks run first: work already done is not done again,
  and nothing is published or sent twice.
- A retry continues from the first step that is not done (checkpoints).
- Six outcomes: COMPLETED, PARTIAL, RETRYING, BLOCKED, FAILED, SKIPPED.
- A supervisor inside the existing cron tick, every 15 minutes, finds stuck
  runs and due retries, with no model call.

## Non-goals

- Fixing the 23 live jobs. That is the next phase, one job at a time, each
  with its own OK, once this core exists.
- New agents or model calls for supervision or verification.
- A separate supervisor process (decided: it lives in the tick).
- Changing how jobs are scheduled, delivered, approved, or sandboxed.

## Anti-goals (a failure even if it "works")

- A duplicate article, post or email caused by a retry.
- A job marked COMPLETED whose checks did not run or did not pass.
- Retries that spend money without limit, or that run past the job's next
  regular run.
- Any change in behaviour for a job that has not opted in.

## Constraints

- Flag `cron.reliability.enabled`, default `false`. A job opts in by having a
  `verify` list; jobs without one behave exactly as today.
- `last_status` keeps its two values (`ok` / `error`); other code and the
  dashboard read it. The outcome is a new field.
- Retries never count against `repeat.times` and never delete a one-shot job.
- The autonomy freeze and spend cap (`agent.autonomy_guard`) stop retries the
  same way they stop regular runs.
- Paths via `get_janus_home()` / the cron storage home; no `~/.janus`.
- Prompt cache: a retry is a new session; resume context goes into its first
  user message, nothing earlier changes.
- Tests through `scripts/run_tests.sh`; no snapshot tests.

## Approaches considered

- **A. Receipt plus declared checks (chosen).** The agent records what it made
  (URL, ids, recipients) as it goes; the job declares checks the scheduler runs
  itself. One mechanism gives verification, checkpoints and duplicate
  protection. Cost: each job is set up once, in the migration phase.
- **B. Infer from the evidence ledger.** No agent cooperation, but every site
  and tool looks different, and it proves a call succeeded, not that the
  public result exists. Rejected as fragile.
- **C. One verify script per job.** Most flexible, but 23 scripts to maintain.
  Kept as one check type inside A (`script`) for cases the built-ins can't do.

Supervisor: inside the existing gateway cron tick (chosen) rather than a
separate process, which would be one more thing to keep alive.

## Design

### 1. The receipt (what a run made)

A new tool, `cron_progress`, exposed only to agent runs of jobs that opted in.
Calls:

- `cron_progress(step="images", status="done", data={"files": [...]})`
- `cron_progress(step="publish", status="done", data={"url": "https://..."})`
- `cron_progress(step="send", status="done", data={"to": "a@b.c"})` — one call
  per recipient for outreach, so a retry knows exactly who already got mail.
- `cron_progress(status="blocked", reason="...")` — missing access, approval,
  or another precondition the agent cannot fix.
- `cron_progress(status="skipped", reason="...")` — nothing to do this time
  (for example no new data), a justified skip.

Each call appends to the run's receipt file under the cron storage home
(`cron/state/<job_id>/<run_id>.json`), written atomically. The receipt belongs
to a *run window*: the regular run and its retries share one, so the retry sees
everything earlier attempts recorded. Steps are free-form names chosen per job
in its `verify` setup; the tool validates types and sizes, not meaning.

### 2. Checks (`verify` on the job)

A job's `verify` is a list. Built-in check types:

| type | passes when |
|---|---|
| `http_ok` | GET of `url` (literal, or `from: <step>.<field>` of the receipt) returns 2xx, optionally containing `contains` text; follows the existing SSRF-guarded fetch |
| `receipt_step` | the receipt has `step` with status `done` (and optional `min_count`) |
| `file_exists` | a path (literal or from the receipt) exists and is non-empty |
| `command` | a shell command in the job's workdir exits 0, within a timeout |
| `script` | a script from the scripts library exits 0 (1 = not done, 2 = blocked) |

A check can carry `delay_min`: it runs only that long after the run ended (a
CDN or a slow publish); until then the outcome stays pending and the
supervisor runs it later.

Every check result is logged with the run: which check, pass/fail, a short
reason. Checks never call a model.

### 3. Outcome of a run window

After each attempt the scheduler runs the checks, then decides:

- all checks pass → **COMPLETED**;
- the agent declared `blocked`, or the error is permanent (auth, approval
  denied, prompt-injection block) → **BLOCKED**, no retry, the user is told why;
- the agent declared `skipped` → **SKIPPED**;
- otherwise, with attempts left and the next retry before the job's next
  regular run → **RETRYING**, `retry_at` set;
- otherwise, some checks or steps passed → **PARTIAL**; none → **FAILED**.

Stored on the job as `last_outcome`, `last_outcome_at`, `retry_at`,
`attempt`, and in a run history file for the dashboard. `last_status` stays
`ok` for COMPLETED and SKIPPED, `error` otherwise.

Jobs that did not opt in get `last_outcome: "unverified"` on success and
`"failed"` on error, so the list shows plainly which jobs are checked.

### 4. Retries

- Delays from `cron.reliability.retry_delays_min`, default `[5, 20, 60]`.
- Which errors count as transient reuses the existing classifiers (connection,
  timeout, rate limit, 5xx, idle timeout) plus "checks failed but nothing was
  blocked".
- Before a retry starts, the checks run first. If they now pass, the window is
  COMPLETED with no model call (the earlier attempt did the work but crashed
  before saying so).
- No retry after the job's next regular run would start; the window ends as
  PARTIAL or FAILED and the regular run starts a new window.
- **Jobs that send (decided by the user, option 1a).** A window whose job has
  a `send` step, or whose run called a sending script, is never retried
  automatically unless the job declares a dedup check (`verify` entry with
  `dedup: true`, typically a `script` that lists what was already sent and
  exits 0 only when nothing is left to send). Without one, a failed attempt
  ends the window as PARTIAL or FAILED with a notice, and nobody gets mail
  twice. The real sent-mail ledger is added to the outreach scripts during the
  migration phase, not in the core. Which jobs "send" is declared on the job
  (`sends: true`), not guessed.

### 5. Checkpoints (resume)

The retry's first user message gets a short, fenced block built from the
receipt and the latest check results: which steps are done and verified, their
data (URLs, files, recipients already mailed), and which failed. The job's
prompt is unchanged. The agent is told to continue from the first step not
done and not to redo done steps. The block helps the model; it is not the
duplicate guard. That guard is the no-retry rule for sending jobs in §4.

### 6. Supervisor (in the tick)

Every 15 minutes (`cron.reliability.supervise_every_min`) the tick also:

- starts due retries (`retry_at` passed), under the same lock and parallelism
  as regular runs;
- runs delayed checks whose `delay_min` has passed and settles their outcome;
- finds stuck runs: a run marked running whose process or thread is gone, or
  with no heartbeat for longer than the idle timeout, and settles it as a
  failed attempt (which may lead to a retry);
- never calls a model.

### 7. Seeing it

- `janus cron list` and the dashboard Cron page show the outcome with its
  emoji (🟢 COMPLETED, 🟡 PARTIAL, 🔵 RETRYING, 🟠 BLOCKED, 🔴 FAILED,
  ⚪️ SKIPPED, plus "unverified").
- `janus cron runs <job>` shows recent windows: attempts, checks, receipt.
- **Delivery waits for the outcome (decided by the user, option 2a).** For an
  opted-in job the agent's report is stored, not sent, after each attempt.
  When the window settles it is delivered once, headed by the outcome (for
  example `🟢 COMPLETED` with the checked URL, or `🔴 FAILED after 3
  attempts` with the last error and the report). A first attempt that passes
  its checks is delivered right after the checks; a window with retries can
  arrive up to about 85 minutes late; a `delay_min` check delays it by that
  much. RETRYING sends nothing. The supervisor delivers windows it settles,
  through the same delivery path the scheduler uses, so it needs the gateway's
  adapters like a regular run. Jobs that did not opt in deliver as today.

### 8. Who may set checks (builder's call, recorded)

`http_ok`, `receipt_step`, `file_exists` and `dedup` flags can be set through
the `cronjob` tool, so a user can say "add a check to job X" in chat.
`command` and `script` checks, which the scheduler runs outside the agent's
approval and sandbox, can only be set from the CLI (`janus cron verify ...`) or
by editing `jobs.json` directly; the tool rejects them.

## Delivery as PRs

Each a separate PR, merged before the next starts, behind the flag:

1. Outcomes and run history (fields, history file, list and dashboard view),
   no retries yet.
2. `cron_progress` tool and receipts.
3. `verify` checks and outcome decision.
4. Retries with check-before-retry.
5. Resume block (checkpoints).
6. Supervisor in the tick (due retries, delayed checks, stuck runs).

Then the migration phase, one job per change, each with the user's OK.

## Tests the plan must include

Interruption mid-run, then retry resumes from the right step; a retry where
the checks already pass makes no model call; a duplicate send is not repeated;
a false success (agent says done, URL 404) is not COMPLETED; a sending job
without a dedup check is never retried; the report is held until the window
settles and delivered once; the `cronjob` tool rejects `command`/`script`
checks; retries stop
before the next regular run; retries don't count against `repeat`; frozen
autonomy stops retries; a job without `verify` behaves as before.

## Left to the builder

- Exact file layout of run history and receipts, and its retention.
- Field names inside `verify` entries beyond those above.
- How the stuck-run heartbeat is stored (reuse what the scheduler has).
- Dashboard layout of the outcome column.
- Checking `retry_at` on every 60 s tick rather than only the 15-minute pass.
- How jobs that run in their own process (those with a `workdir`) write
  receipts and heartbeats.
- What the autonomy freeze does to pending delayed checks (they may run; they
  cost nothing).
- The environment checks run in (for example credentials a Notion check needs).
