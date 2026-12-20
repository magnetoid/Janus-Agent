# Cron reliability PR 1: outcomes and run history — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every cron run, when `cron.reliability.enabled` is on, gets an outcome (`last_outcome` on the job) and a line in a per-job run history, visible in `janus cron list`, a new `janus cron runs <job>`, the `cronjob` tool's list, and the dashboard Cron page.

**Architecture:** A new small module `cron/outcomes.py` owns the outcome names, emojis, the flag check and the history file (`<cron home>/cron/state/<job_id>/runs.jsonl`). `mark_job_run` gains an optional `outcome` keyword. `tick()._process_job` computes the outcome and records history only when the flag is on; with the flag off every call is byte-for-byte what it is today. No retries, checks or receipts yet (PRs 2–6). Without `verify` (PR 3) the only outcomes this PR produces are `unverified` (run succeeded) and `failed` (run errored).

**Tech Stack:** Python 3.11, pytest via `scripts/run_tests.sh`; React/TS dashboard (`web/`), node `--test` for web unit tests.

**Spec:** `docs/superpowers/specs/2026-12-20-cron-reliability-design.md` (approved 2026-12-20). This plan covers "Delivery as PRs" item 1 only.

## Global Constraints

- Flag `cron.reliability.enabled`, default `false`. Jobs without `verify` behave exactly as today.
- `last_status` keeps its two values (`ok` / `error`); the outcome is a new field.
- Outcome names and emojis, verbatim: 🟢 COMPLETED, 🟡 PARTIAL, 🔵 RETRYING, 🟠 BLOCKED, 🔴 FAILED, ⚪️ SKIPPED, plus "unverified". Stored lowercase: `completed`, `partial`, `retrying`, `blocked`, `failed`, `skipped`, `unverified`.
- Stored on the job as `last_outcome`, `last_outcome_at` (this PR); `retry_at`, `attempt` come in PR 4.
- Paths via the cron storage home (`cron.jobs._cron_dir()`), never `~/.janus`.
- Tests through `scripts/run_tests.sh`; no snapshot tests; tests never write to the real home.
- Adding `cron.reliability` to `DEFAULT_CONFIG` needs no `_config_version` bump (AGENTS.md "Adding Configuration").
- History is bookkeeping: a failure to write it is logged and never changes the run's status, delivery or `next_run_at`.

## Review Focus

1. A legacy or crafted job id (`../x`, `a/b`) reaching history code → rejected like `_job_output_dir` does, the tick still marks the run. (Task 1 test `test_unsafe_job_id_is_rejected`, Task 2 test `test_history_failure_does_not_break_the_tick`.)
2. A half-written or corrupt line in `runs.jsonl` (crash mid-append) → `read_runs` skips it and returns the rest. (Task 1 `test_corrupt_line_is_skipped`.)
3. A job running every minute for months → history stays bounded at `keep` lines. (Task 1 `test_history_is_trimmed_to_keep`.)
4. `config.yaml` without a `cron` section, with `cron: null`, or with `reliability: "yes"` → treated as off unless `enabled` is exactly `True`. (Task 1 `test_flag_reads_only_true`.)
5. A one-shot job whose repeat limit removes it inside `mark_job_run` → recording history afterwards does not crash and `janus cron runs` on a missing job says so. (Task 2 `test_oneshot_removed_job_still_records`, Task 3 `test_runs_unknown_job`.)

---

### Task 1: `cron/outcomes.py` — names, flag, history file

**Files:**
- Create: `cron/outcomes.py`
- Modify: `janus_cli/config.py` (`DEFAULT_CONFIG["cron"]`, after `"skip_memory": False,`)
- Test: `tests/cron/test_outcomes.py`

**Interfaces:**
- Produces:
  - `OUTCOMES: tuple[str, ...]` = `("completed", "partial", "retrying", "blocked", "failed", "skipped", "unverified")`
  - `OUTCOME_EMOJI: dict[str, str]` — the six emojis above keyed by the six names; `"unverified"` has no emoji in the spec and is not a key.
  - `outcome_label(outcome: str | None) -> str` — `"🟢 COMPLETED"`, `"unverified"` for unverified, `""` for None/unknown.
  - `reliability_enabled(cfg: dict | None) -> bool` — `True` only when `cfg["cron"]["reliability"]["enabled"] is True`; any missing/odd shape → `False`.
  - `unverified_outcome(success: bool) -> str` — `"unverified"` if success else `"failed"`.
  - `runs_file(job_id: str) -> Path` — `_cron_dir() / "state" / <id> / "runs.jsonl"`; same id validation as `cron.jobs._job_output_dir` (raise `ValueError`).
  - `record_run(job_id: str, entry: dict, keep: int = 200) -> None` — appends one JSON line (UTF-8, `ensure_ascii=False`); when the file exceeds `keep` lines, rewrites it atomically (`utils.atomic_replace`, as `save_job_output` does) with the last `keep`. Module-level `threading.Lock` around append+trim. Directory and file secured with `cron.jobs._secure_dir` / `_secure_file`.
  - `read_runs(job_id: str, limit: int = 20) -> list[dict]` — newest first, at most `limit`, skips lines that don't parse as a JSON object; `[]` when the file is missing.
  - `remove_job_state(job_id: str) -> None` — deletes `state/<id>` if present; invalid id → no-op.
- History entry keys (written by Task 2): `run_id` (12 hex chars), `started_at`, `finished_at` (ISO, `_janus_now()`), `attempt` (1), `outcome`, `status` (`"ok"`/`"error"`), `error` (≤500 chars or None), `delivery_error` (≤500 chars or None), `output_file` (basename or None).

- [ ] **Step 1: Write the failing tests** in `tests/cron/test_outcomes.py`, using a `tmp_cron_dir` fixture copied from `tests/cron/test_jobs.py:183`:

```python
def test_flag_reads_only_true():
    assert reliability_enabled({"cron": {"reliability": {"enabled": True}}}) is True
    for cfg in (None, {}, {"cron": None}, {"cron": {}}, {"cron": {"reliability": "yes"}},
                {"cron": {"reliability": {"enabled": "true"}}}):
        assert reliability_enabled(cfg) is False

def test_unverified_outcome():
    assert unverified_outcome(True) == "unverified"
    assert unverified_outcome(False) == "failed"

def test_outcome_label():
    assert outcome_label("completed") == "🟢 COMPLETED"
    assert outcome_label("skipped") == "⚪️ SKIPPED"
    assert outcome_label("unverified") == "unverified"
    assert outcome_label(None) == "" and outcome_label("bogus") == ""
    assert set(OUTCOME_EMOJI) | {"unverified"} == set(OUTCOMES)

def test_record_and_read_newest_first(tmp_cron_dir):
    for i in range(3):
        record_run("job1", {"run_id": str(i), "outcome": "unverified"})
    assert [r["run_id"] for r in read_runs("job1")] == ["2", "1", "0"]
    assert runs_file("job1").is_relative_to(tmp_cron_dir / "cron" / "state")

def test_history_is_trimmed_to_keep(tmp_cron_dir):
    for i in range(12):
        record_run("job1", {"run_id": str(i)}, keep=5)
    lines = runs_file("job1").read_text(encoding="utf-8").splitlines()
    assert len(lines) <= 10  # trimmed at least once; never unbounded
    assert read_runs("job1", limit=100)[0]["run_id"] == "11"

def test_corrupt_line_is_skipped(tmp_cron_dir):
    record_run("job1", {"run_id": "a"})
    with runs_file("job1").open("a", encoding="utf-8") as f:
        f.write('{"run_id": "half\n[1,2]\n')
    record_run("job1", {"run_id": "b"})
    assert [r["run_id"] for r in read_runs("job1")] == ["b", "a"]

def test_unsafe_job_id_is_rejected(tmp_cron_dir):
    for bad in ("../x", "a/b", "", ".."):
        with pytest.raises(ValueError):
            runs_file(bad)

def test_read_missing_history_is_empty(tmp_cron_dir):
    assert read_runs("nope") == []

def test_remove_job_state(tmp_cron_dir):
    record_run("job1", {"run_id": "a"})
    remove_job_state("job1")
    assert not runs_file("job1").parent.exists()
    remove_job_state("../x")  # no exception
```

Also assert the default: `from janus_cli.config import DEFAULT_CONFIG; assert DEFAULT_CONFIG["cron"]["reliability"]["enabled"] is False` in `test_flag_default_is_off`.

- [ ] **Step 2: Run to verify they fail**

Run: `scripts/run_tests.sh tests/cron/test_outcomes.py`
Expected: FAIL — `ModuleNotFoundError: cron.outcomes`.

- [ ] **Step 3: Implement `cron/outcomes.py`** with the interfaces above, and add to `DEFAULT_CONFIG["cron"]`:

```python
        # Cron reliability engine (outcomes, run history; later checks and
        # retries). Off by default; see docs/user-guide/features/cron.md.
        "reliability": {
            "enabled": False,
        },
```

The trim rule: rewrite only when the line count passes `2 * keep`, keeping the last `keep` (so a busy job rewrites rarely). That is why the test asserts `<= 10`, not `== 5`.

- [ ] **Step 4: Run to verify they pass**

Run: `scripts/run_tests.sh tests/cron/test_outcomes.py`
Expected: PASS (10 tests). Then `git checkout -q -- test_durations.json`.

- [ ] **Step 5: Commit**

```bash
git add cron/outcomes.py janus_cli/config.py tests/cron/test_outcomes.py
git commit -m "feat(cron): outcome names and per-job run history (flag off)"
```

---

### Task 2: record the outcome after each run

**Files:**
- Modify: `cron/jobs.py` — `mark_job_run` (≈line 1151), `remove_job` (≈line 1128)
- Modify: `cron/scheduler.py` — `tick()._process_job` (≈lines 2493–2555)
- Test: `tests/cron/test_jobs.py` (new class `TestMarkJobRunOutcome`), `tests/cron/test_scheduler.py` (new class `TestTickOutcomes`)

**Interfaces:**
- Consumes: `reliability_enabled`, `unverified_outcome`, `record_run`, `remove_job_state` from Task 1.
- Produces:
  - `mark_job_run(job_id, success, error=None, delivery_error=None, *, outcome: str | None = None)` — when `outcome` is given, also sets `job["last_outcome"] = outcome` and `job["last_outcome_at"] = now` (same `now` as `last_run_at`); when `None`, touches neither field.
  - `remove_job` also calls `remove_job_state(canonical_id)` next to the output-dir cleanup.
  - In `_process_job`: `started_at = _janus_now().isoformat()` before `run_job`; read the flag once per run with `reliability_enabled(load_config() or {})` inside a `try` (exception → off). Flag off: `mark_job_run(job["id"], success, error, delivery_error=delivery_error)` exactly as now. Flag on: compute `outcome = unverified_outcome(success)` **after** the empty-response guard (so an empty answer is `failed`), pass `outcome=outcome`, then `record_run(...)` with the entry keys from Task 1, wrapped in `try/except Exception: logger.warning(...)`. The outer `except` path does the same with `outcome="failed"` and the exception text as `error`.

- [ ] **Step 1: Write the failing tests**

In `tests/cron/test_jobs.py`:

```python
class TestMarkJobRunOutcome:
    def test_outcome_is_stored_with_time(self, tmp_cron_dir):
        job = create_job(prompt="x", schedule="every 1h")
        mark_job_run(job["id"], True, outcome="unverified")
        got = get_job(job["id"])
        assert got["last_outcome"] == "unverified"
        assert got["last_outcome_at"] == got["last_run_at"]
        assert got["last_status"] == "ok"

    def test_no_outcome_leaves_fields_absent(self, tmp_cron_dir):
        job = create_job(prompt="x", schedule="every 1h")
        mark_job_run(job["id"], True)
        assert "last_outcome" not in get_job(job["id"])

    def test_remove_job_removes_history(self, tmp_cron_dir):
        from cron.outcomes import record_run, runs_file
        job = create_job(prompt="x", schedule="every 1h")
        record_run(job["id"], {"run_id": "a"})
        remove_job(job["id"])
        assert not runs_file(job["id"]).parent.exists()
```

In `tests/cron/test_scheduler.py`, following `test_tick_marks_empty_response_as_error` (≈line 1310) — same patches, plus `patch("cron.scheduler.load_config", return_value=cfg)` and `patch("cron.scheduler.record_run") as rec`:

```python
class TestTickOutcomes:
    ON = {"cron": {"wrap_response": False, "reliability": {"enabled": True}}}
    OFF = {"cron": {"wrap_response": False}}

    def test_flag_off_changes_nothing(self, tmp_path):
        # run_job → (True, "output", "done", None)
        # assert mock_mark.call_args == call("job-x", True, None, delivery_error=None)
        # assert rec.call_count == 0
    def test_success_is_unverified(self, tmp_path):
        # flag ON → mock_mark.call_args.kwargs["outcome"] == "unverified"
        # rec called once; entry["status"] == "ok", entry["attempt"] == 1,
        # entry["started_at"] <= entry["finished_at"], len(entry["run_id"]) == 12
    def test_error_is_failed(self, tmp_path):
        # run_job → (False, "out", "", "boom") → outcome "failed", entry["error"] == "boom"
    def test_empty_answer_is_failed(self, tmp_path):
        # run_job → (True, "out", "", None) → outcome "failed"
    def test_run_job_raising_is_failed(self, tmp_path):
        # run_job side_effect=RuntimeError("Connection error.") → outcome "failed",
        # entry["error"] contains "Connection error."
    def test_history_failure_does_not_break_the_tick(self, tmp_path):
        # rec side_effect=ValueError("bad id") → mark_job_run still called once with
        # outcome="unverified"; tick returns without raising
    def test_long_error_is_cut(self, tmp_path):
        # error "e" * 5000 → len(entry["error"]) <= 500
```

Write each body in full in the style of the neighbouring test; the comments above are the required assertions.

Also in `tests/cron/test_jobs.py`, `test_oneshot_removed_job_still_records`: create a job with `repeat=1`, call `mark_job_run(id, True, outcome="unverified")` (job is removed), then `record_run(id, {...})` does not raise and `read_runs(id)` has one entry.

- [ ] **Step 2: Run to verify they fail**

Run: `scripts/run_tests.sh tests/cron/test_jobs.py tests/cron/test_scheduler.py`
Expected: FAIL — `TypeError: mark_job_run() got an unexpected keyword argument 'outcome'` and `AttributeError: ... cron.scheduler has no attribute 'record_run'`.

- [ ] **Step 3: Implement** the three changes in the Interfaces block. Import in `cron/scheduler.py` next to the existing `from cron.jobs import ...` line: `from cron.outcomes import record_run, reliability_enabled, unverified_outcome`. Cut `error`/`delivery_error` with `str(x)[:500]`. `run_id = uuid.uuid4().hex[:12]`. `output_file = Path(output_file).name` when set.

- [ ] **Step 4: Run to verify they pass, plus the whole cron directory**

Run: `scripts/run_tests.sh tests/cron/`
Expected: all PASS. Then `git checkout -q -- test_durations.json`.

- [ ] **Step 5: Commit**

```bash
git add cron/jobs.py cron/scheduler.py tests/cron/test_jobs.py tests/cron/test_scheduler.py
git commit -m "feat(cron): store each run's outcome and history when reliability is on"
```

---

### Task 3: show it — CLI list, `janus cron runs`, `cronjob` tool

**Files:**
- Modify: `janus_cli/cron.py` — `cron_list` (after the "Last run:" block ≈line 140), new `cron_runs(args) -> int`, `cron_command` dispatch and its usage string
- Modify: `janus_cli/main.py` — cron subparsers (≈line 14293, before `suggest`): `runs` with `job_id` and `--limit` (int, default 10)
- Modify: `tools/cronjob_tools.py` — job summary dict (≈line 439): add `"last_outcome": job.get("last_outcome")`
- Test: `tests/janus_cli/test_cron_runs.py`; `tests/tools/test_cronjob_tools.py` gains `test_list_includes_last_outcome` (a job marked with `outcome="unverified"` shows `last_outcome == "unverified"` in the tool's list result)

**Interfaces:**
- Consumes: `outcome_label`, `read_runs` (Task 1); `cron.jobs.resolve_job_ref`.
- Produces: `cron_runs(args) -> int` — 0 on success, 1 when the job is not found.

- [ ] **Step 1: Write the failing tests** (`capsys`, `tmp_cron_dir`-style fixture; patch `janus_cli.gateway.find_gateway_pids` to return `[1]` for `cron_list`):

```python
def test_list_shows_outcome_label(tmp_cron_dir, capsys):
    job = create_job(prompt="x", schedule="every 1h")
    mark_job_run(job["id"], True, outcome="unverified")
    update_job(job["id"], {"last_outcome": "completed"})
    cron_list()
    out = capsys.readouterr().out
    assert "Outcome:" in out and "🟢 COMPLETED" in out

def test_list_without_outcome_has_no_outcome_line(tmp_cron_dir, capsys):
    create_job(prompt="x", schedule="every 1h"); cron_list()
    assert "Outcome:" not in capsys.readouterr().out

def test_runs_prints_newest_first(tmp_cron_dir, capsys):
    # two record_run entries (outcome "unverified", then "failed" with error "boom")
    # cron_runs(Namespace(job_id=job["id"], limit=10)) == 0
    # output: "🔴 FAILED" appears before "unverified"; "boom" appears

def test_runs_by_name(tmp_cron_dir, capsys):
    # create_job(name="daily-report", ...) → cron_runs(Namespace(job_id="daily-report", limit=10)) == 0

def test_runs_empty_history_mentions_flag(tmp_cron_dir, capsys):
    # no history → returns 0, output contains "cron.reliability.enabled"

def test_runs_unknown_job(tmp_cron_dir, capsys):
    # cron_runs(Namespace(job_id="missing", limit=10)) == 1
```

(`update_job` blocks only `_IMMUTABLE_JOB_FIELDS`, so setting `last_outcome` through it is fine in the test.)

- [ ] **Step 2: Run to verify they fail**

Run: `scripts/run_tests.sh tests/janus_cli/test_cron_runs.py`
Expected: FAIL — `ImportError: cannot import name 'cron_runs'`, and no "Outcome:" line.

- [ ] **Step 3: Implement.** `cron_list` line: `print(f"    Outcome:   {outcome_label(job['last_outcome'])}")` when `last_outcome` is set (no extra colour; the emoji carries it). `cron_runs` prints a header with the job name and id, then one line per run: `finished_at`, `outcome_label(outcome)` (or the raw outcome if the label is empty), `attempt`, and `error` cut to 120 chars on the next indented line. Empty history: `No run history yet. History is recorded while cron.reliability.enabled is true.` Usage string gains `runs`.

- [ ] **Step 4: Run to verify they pass**

Run: `scripts/run_tests.sh tests/janus_cli/test_cron_runs.py tests/tools/ tests/cron/`
Expected: all PASS. Then `git checkout -q -- test_durations.json`.

- [ ] **Step 5: Commit**

```bash
git add janus_cli/cron.py janus_cli/main.py tools/cronjob_tools.py tests/janus_cli/test_cron_runs.py tests/tools/test_cronjob_tools.py
git commit -m "feat(cron): show outcomes in cron list, add 'janus cron runs'"
```

---

### Task 4: dashboard outcome badge, docs

**Files:**
- Create: `web/src/lib/cronOutcome.ts`, `web/tests/cronOutcome.test.ts`
- Modify: `web/src/lib/api.ts` (`interface CronJob` ≈line 1625: `last_outcome?: string | null; last_outcome_at?: string | null;`)
- Modify: `web/src/pages/CronPage.tsx` — in the meta row (≈line 253, before the `last_run_at` span) a `Badge` with the label
- Modify: `website/docs/user-guide/features/cron.md` — section "Run outcomes and history"

**Interfaces:**
- Produces: `cronOutcomeLabel(outcome?: string | null): string` and `cronOutcomeTone(outcome?: string | null): "success" | "warning" | "destructive" | "secondary"` in `web/src/lib/cronOutcome.ts` — same labels as Python `outcome_label`; tone: completed → success, partial/retrying/blocked → warning, failed → destructive, skipped/unverified → secondary. `Badge` accepts `"default" | "destructive" | "outline" | "secondary" | "success" | "warning"`, so these four map directly.

- [ ] **Step 1: Write the failing test** `web/tests/cronOutcome.test.ts` in the style of the existing files in `web/tests/` (node:test + assert):

```ts
test("labels match the CLI", () => {
  assert.equal(cronOutcomeLabel("completed"), "🟢 COMPLETED");
  assert.equal(cronOutcomeLabel("failed"), "🔴 FAILED");
  assert.equal(cronOutcomeLabel("unverified"), "unverified");
  assert.equal(cronOutcomeLabel(null), "");
  assert.equal(cronOutcomeLabel("bogus"), "");
});
test("failed is destructive, completed is success", () => {
  assert.equal(cronOutcomeTone("failed"), "destructive");
  assert.equal(cronOutcomeTone("completed"), "success");
});
```

- [ ] **Step 2: Run to verify it fails**

Run: `cd web && npm test`
Expected: FAIL — cannot find module `../src/lib/cronOutcome`. If `web/node_modules` is missing locally, run the single file with `node --test web/tests/cronOutcome.test.ts` (Node 26 strips types), and note that type-check and lint run only in CI.

- [ ] **Step 3: Implement** the module, the two `CronJob` fields, and the badge (render nothing when the label is empty, so jobs without an outcome look exactly as today). Docs section: what the outcomes mean, that only `unverified`/`failed` appear until checks exist, the flag, `janus cron runs <job>`, where history lives (`<janus home>/cron/state/<job_id>/runs.jsonl`, last 200 runs).

- [ ] **Step 4: Run to verify it passes**

Run: `cd web && npm test` (or the single-file node command), then `scripts/run_tests.sh tests/docs/`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add web/src/lib/cronOutcome.ts web/tests/cronOutcome.test.ts web/src/lib/api.ts web/src/pages/CronPage.tsx website/docs/user-guide/features/cron.md
git commit -m "feat(dashboard): show cron run outcome; document outcomes and history"
```

---

## Finish

- `.venv/bin/ruff check cron/ janus_cli/cron.py tools/cronjob_tools.py tests/cron/ tests/janus_cli/test_cron_runs.py` and `.venv/bin/ty check cron/outcomes.py` clean.
- `scripts/run_tests.sh tests/cron/ tests/janus_cli/ tests/tools/test_cronjob_tools.py` green.
- PR title: `feat(cron): run outcomes and history (reliability PR 1, flag off)`. Body says what is on with the flag, that nothing changes with it off, and what PRs 2–6 add. Merge only on the user's word.
