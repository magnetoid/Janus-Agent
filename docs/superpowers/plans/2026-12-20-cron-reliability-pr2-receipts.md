# Cron reliability PR 2 — `cron_progress` tool and receipts — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A cron agent run of an opted-in job can record what it made (steps with data, or a declared blocked/skipped) in a per-run receipt, and `janus cron runs` shows it.

**Architecture:** `cron/progress.py` owns the receipt file (`cron/state/<job_id>/<run_id>.json`) and a ContextVar naming the current run. `tools/cron_progress_tool.py` registers the `cron_progress` tool in its own toolset, which a cron run gets only when the job opted in; everywhere else the toolset is off and the handler refuses without a run context. The scheduler picks the run id before the run (PR 1 picked it after), passes it to `_run_job_impl` inside the job dict (so it also reaches jobs that run in their own process), and adds the receipt summary to the run-history entry.

**Tech Stack:** Python 3.11, stdlib only (`json`, `contextvars`, `tempfile`, `threading`).

**Spec:** `docs/superpowers/specs/2026-12-20-cron-reliability-design.md` (§1 receipt; §7 `janus cron runs`). PR 1 (outcomes, history) is merged: `cron/outcomes.py`.

## Global Constraints

- Everything behind `cron.reliability.enabled` (default `false`). A job opts in by having a non-empty `verify` list. With the flag off, or without `verify`, a run behaves exactly as today: no tool, no receipt, same toolsets.
- No outcome decision here: outcomes stay `unverified` / `failed` (PR 3 decides from checks and declared blocked/skipped). The `cronjob` tool's `verify`/`sends`/`dedup` fields (spec §8) also belong to PR 3, where checks exist; until then `verify` is set only by editing `jobs.json`.
- Receipt path `cron/state/<job_id>/<run_id>.json` under the cron storage home (`cron.jobs._cron_dir()`), written atomically; no `~/.janus` in code.
- Prompt cache untouched: the tool set is fixed when the run's agent is built; nothing earlier in a conversation changes.
- The tool validates types and sizes, not meaning. Step names are free-form per job.
- Tests via `scripts/run_tests.sh`; no snapshot tests.

## Review Focus

1. A regular chat, the CLI or another platform must never see `cron_progress` → it is in `_DEFAULT_OFF_TOOLSETS`, and the handler returns an error without a run context. (Task 2 `test_platform_tools_never_include_cron_progress`, `test_handler_refuses_outside_a_cron_run`.)
2. A job that runs in its own process (profile or workdir) → the receipt lands in the scheduler's cron storage, not the child's home. (Task 3 `test_run_id_reaches_run_job_impl_via_job_dict` plus Task 1 `test_receipt_follows_use_cron_home`.)
3. An agent that sends huge or odd data (non-JSON values, a 1 MB blob, 10 000 calls) → rejected with a clear error, the file stays bounded. (Task 1 `test_data_too_large_is_rejected`, `test_step_count_is_capped`.)
4. A corrupt or half-written receipt (crash) → reading returns an empty receipt instead of raising, and the next call starts it fresh. (Task 1 `test_corrupt_receipt_reads_as_empty`.)
5. Receipts piling up for a job that runs every hour → only the newest 50 are kept. (Task 1 `test_prune_keeps_newest`.)

---

### Task 1: `cron/progress.py` — run context and receipt store

**Files:**
- Create: `cron/progress.py`
- Test: `tests/cron/test_progress.py` (reuse the `tmp_cron_dir` fixture shape from `tests/cron/test_outcomes.py`)

**Interfaces:**
- Consumes: `cron.jobs._cron_dir`, `_job_output_dir` (id validation, raises `ValueError`), `_secure_dir`, `_secure_file`, `use_cron_home`; `utils.atomic_replace`; `cron.outcomes.reliability_enabled`.
- Produces:
  - `STATUSES = ("done", "blocked", "skipped")`
  - `progress_enabled(job: dict, cfg: dict | None) -> bool` — `reliability_enabled(cfg)` and `job.get("verify")` is a non-empty list.
  - `run_context(job_id: str, run_id: str)` — context manager setting a module ContextVar; `current_run() -> tuple[str, str] | None`.
  - `receipt_file(job_id: str, run_id: str) -> Path` — `_cron_dir()/"state"/<job_id>/<run_id>.json`; both ids validated as single safe path components (job id via `_job_output_dir`; run id must match `^[0-9a-f]{12}$`), else `ValueError`.
  - `record_progress(job_id, run_id, *, step: str | None, status: str, data: dict | None = None, reason: str | None = None) -> dict` — validates, appends, writes atomically under a module `threading.Lock`; returns the updated receipt. Raises `ValueError` with a short message on bad input.
  - `read_receipt(job_id, run_id) -> dict` — `{"steps": [...], "declared": None | {"status", "reason", "at"}}`; missing or unreadable file → that empty shape.
  - `receipt_summary(receipt: dict) -> dict` — `{"steps_done": [unique step names in order, at most 20], "declared": receipt["declared"]}`.
  - `prune_receipts(job_id: str, keep: int = 50) -> None` — deletes the oldest `*.json` receipts (by mtime) beyond `keep`; `runs.jsonl` untouched; bad id → no-op.
- Receipt file shape: `{"job_id", "run_id", "steps": [{"step", "status": "done", "data": {...}, "at": iso}], "declared": null | {"status": "blocked"|"skipped", "reason", "at"}}`.
- Limits (module constants): step name `^[A-Za-z0-9_.-]{1,40}$`; `data` must `json.dumps` and be ≤ 4096 chars serialized; `reason` ≤ 500 chars, required for blocked/skipped; at most 500 step entries per receipt (`ValueError` after). `status="done"` requires `step`. A later `blocked`/`skipped` replaces an earlier declaration.

- [ ] **Step 1: Write the failing tests** in `tests/cron/test_progress.py`:

```python
def test_progress_enabled_needs_flag_and_verify():
    on = {"cron": {"reliability": {"enabled": True}}}
    assert progress_enabled({"verify": [{"type": "http_ok"}]}, on) is True
    assert progress_enabled({"verify": []}, on) is False
    assert progress_enabled({}, on) is False
    assert progress_enabled({"verify": "x"}, on) is False
    assert progress_enabled({"verify": [{"type": "http_ok"}]}, {}) is False

def test_run_context_is_scoped():
    assert current_run() is None
    with run_context("job1", "a" * 12):
        assert current_run() == ("job1", "a" * 12)
    assert current_run() is None

def test_record_and_read_steps(tmp_cron_dir):
    rid = "0123456789ab"
    record_progress("job1", rid, step="publish", status="done", data={"url": "https://x.test/a"})
    record_progress("job1", rid, step="send", status="done", data={"to": "a@b.c"})
    r = read_receipt("job1", rid)
    assert [s["step"] for s in r["steps"]] == ["publish", "send"]
    assert r["steps"][0]["data"]["url"] == "https://x.test/a"
    assert r["declared"] is None
    assert receipt_file("job1", rid).is_relative_to(tmp_cron_dir / "cron" / "state" / "job1")

def test_declared_blocked_replaces_skipped(tmp_cron_dir):
    rid = "0123456789ab"
    record_progress("job1", rid, step=None, status="skipped", reason="no new data")
    record_progress("job1", rid, step=None, status="blocked", reason="login expired")
    assert read_receipt("job1", rid)["declared"]["status"] == "blocked"

def test_bad_input_is_rejected(tmp_cron_dir):
    rid = "0123456789ab"
    for kwargs in (dict(step=None, status="done"),
                   dict(step="x", status="weird"),
                   dict(step="bad name!", status="done"),
                   dict(step=None, status="blocked"),            # no reason
                   dict(step="x", status="done", data=["not", "a dict"]),
                   dict(step="x", status="done", data={"o": object()})):
        with pytest.raises(ValueError):
            record_progress("job1", rid, **kwargs)

def test_data_too_large_is_rejected(tmp_cron_dir):
    with pytest.raises(ValueError):
        record_progress("job1", "0123456789ab", step="x", status="done", data={"b": "x" * 5000})

def test_step_count_is_capped(tmp_cron_dir, monkeypatch):
    monkeypatch.setattr("cron.progress.MAX_STEPS", 3)
    for i in range(3):
        record_progress("job1", "0123456789ab", step=f"s{i}", status="done")
    with pytest.raises(ValueError):
        record_progress("job1", "0123456789ab", step="s3", status="done")

def test_unsafe_ids_are_rejected(tmp_cron_dir):
    for job_id, run_id in (("../x", "0123456789ab"), ("job1", "../../x"), ("job1", "ABC")):
        with pytest.raises(ValueError):
            receipt_file(job_id, run_id)

def test_corrupt_receipt_reads_as_empty(tmp_cron_dir):
    rid = "0123456789ab"
    record_progress("job1", rid, step="a", status="done")
    receipt_file("job1", rid).write_text('{"steps": [', encoding="utf-8")
    assert read_receipt("job1", rid) == {"steps": [], "declared": None}
    record_progress("job1", rid, step="b", status="done")
    assert [s["step"] for s in read_receipt("job1", rid)["steps"]] == ["b"]

def test_summary_dedups_and_caps():
    receipt = {"steps": [{"step": "send"}] * 3 + [{"step": f"s{i}"} for i in range(30)],
               "declared": None}
    s = receipt_summary(receipt)
    assert s["steps_done"][0] == "send" and s["steps_done"].count("send") == 1
    assert len(s["steps_done"]) == 20

def test_prune_keeps_newest(tmp_cron_dir):
    import os, time
    ids = [f"{i:012x}" for i in range(5)]
    for n, rid in enumerate(ids):
        record_progress("job1", rid, step="a", status="done")
        os.utime(receipt_file("job1", rid), (time.time() + n, time.time() + n))
    prune_receipts("job1", keep=2)
    left = sorted(p.stem for p in receipt_file("job1", ids[0]).parent.glob("*.json"))
    assert left == ids[-2:]

def test_receipt_follows_use_cron_home(tmp_cron_dir, tmp_path):
    other = tmp_path / "scheduler_home"
    with use_cron_home(other):
        record_progress("job1", "0123456789ab", step="a", status="done")
        assert receipt_file("job1", "0123456789ab").is_relative_to(other / "cron")
```

- [ ] **Step 2: Run to verify they fail**

Run: `scripts/run_tests.sh tests/cron/test_progress.py`
Expected: FAIL — `ModuleNotFoundError: cron.progress`.

- [ ] **Step 3: Implement `cron/progress.py`** with the interfaces above. Write like `cron.outcomes.record_run`: `tempfile.mkstemp` in the job's state dir, `json.dumps(..., ensure_ascii=True)`, `atomic_replace`, `_secure_dir`/`_secure_file`; read with `errors="replace"` and treat any parse failure or non-dict as the empty receipt.

- [ ] **Step 4: Run to verify they pass**

Run: `scripts/run_tests.sh tests/cron/test_progress.py tests/cron/test_outcomes.py`
Expected: PASS. Then `git checkout -q -- test_durations.json`.

- [ ] **Step 5: Commit**

```bash
git add cron/progress.py tests/cron/test_progress.py
git commit -m "feat(cron): per-run receipt store and run context (flag off)"
```

---

### Task 2: the `cron_progress` tool

**Files:**
- Create: `tools/cron_progress_tool.py`
- Modify: `toolsets.py` (`TOOLSETS`: new `"cron_progress"` entry next to `"cronjob"`, not in `_JANUS_CORE_TOOLS`), `janus_cli/tools_config.py` (`_DEFAULT_OFF_TOOLSETS` gains `"cron_progress"`)
- Test: `tests/tools/test_cron_progress_tool.py`

**Interfaces:**
- Consumes: Task 1 `current_run`, `record_progress`, `run_context`.
- Produces: tool name `cron_progress`, toolset `cron_progress`. Schema parameters: `status` (enum `done`/`blocked`/`skipped`, required), `step` (string), `data` (object), `reason` (string). Handler returns a JSON string: `{"success": true, "steps_recorded": <len(steps)>, "declared": <status or null>}`, or `{"success": false, "error": "..."}` — never raises.
- Description (exact copy, used by the model): `"Record progress of this scheduled job's run so the scheduler can check it and, after a failure, resume instead of redoing work. Call it right after each step is really done (status=done, step=<the step name the job uses>, data=what you made: url, ids, file paths, one recipient per call for mail). Call status=blocked with a reason when you cannot go on without the user (missing login, approval, access), or status=skipped with a reason when there is nothing to do this time."`

- [ ] **Step 1: Write the failing tests:**

```python
def _call(args):
    from tools.registry import registry
    import tools.cron_progress_tool  # noqa: F401  (registers the tool)
    return json.loads(registry.dispatch("cron_progress", args))

def test_handler_refuses_outside_a_cron_run(tmp_cron_dir):
    out = _call({"status": "done", "step": "publish"})
    assert out["success"] is False and "cron" in out["error"].lower()

def test_handler_records_inside_a_run(tmp_cron_dir):
    with run_context("job1", "0123456789ab"):
        out = _call({"status": "done", "step": "publish", "data": {"url": "https://x.test"}})
    assert out == {"success": True, "steps_recorded": 1, "declared": None}
    assert read_receipt("job1", "0123456789ab")["steps"][0]["step"] == "publish"

def test_handler_reports_bad_input_without_raising(tmp_cron_dir):
    with run_context("job1", "0123456789ab"):
        out = _call({"status": "blocked"})
    assert out["success"] is False and "reason" in out["error"]

def test_toolset_exists_and_is_not_core():
    from toolsets import TOOLSETS, _JANUS_CORE_TOOLS
    assert TOOLSETS["cron_progress"]["tools"] == ["cron_progress"]
    assert "cron_progress" not in _JANUS_CORE_TOOLS

def test_platform_tools_never_include_cron_progress():
    from janus_cli.tools_config import _get_platform_tools
    for platform in ("cli", "cron", "telegram"):
        assert "cron_progress" not in _get_platform_tools({}, platform)
```

- [ ] **Step 2: Run to verify they fail**

Run: `scripts/run_tests.sh tests/tools/test_cron_progress_tool.py`
Expected: FAIL — unknown tool / missing toolset key.

- [ ] **Step 3: Implement** the tool file with a top-level `registry.register(name="cron_progress", toolset="cron_progress", schema=..., handler=..., emoji="🧾")`; no `check_fn` (its results are cached process-wide, so it cannot depend on a per-run ContextVar). Add the toolset entry and the `_DEFAULT_OFF_TOOLSETS` member.

- [ ] **Step 4: Run to verify they pass, plus the toolset tests**

Run: `scripts/run_tests.sh tests/tools/test_cron_progress_tool.py tests/test_toolsets.py tests/janus_cli/ -- -q`
Expected: PASS. Then `git checkout -q -- test_durations.json`.

- [ ] **Step 5: Commit**

```bash
git add tools/cron_progress_tool.py toolsets.py janus_cli/tools_config.py tests/tools/test_cron_progress_tool.py
git commit -m "feat(cron): cron_progress tool, off everywhere by default"
```

---

### Task 3: scheduler wiring — run id first, tool for opted-in jobs, receipt in history

**Files:**
- Modify: `cron/scheduler.py` — `tick()._process_job` and `_record_history` (PR 1 code), `_run_job_impl` around the `AIAgent(...)` call (≈line 2146)
- Test: `tests/cron/test_scheduler.py` (extend `TestTickOutcomes`; new class `TestProgressWiring`)

**Interfaces:**
- Consumes: Task 1 `progress_enabled`, `run_context`, `read_receipt`, `receipt_summary`, `prune_receipts`.
- Produces:
  - In `_process_job`, when the flag is on: `run_id = uuid.uuid4().hex[:12]` **before** `run_job`; history entry uses this `run_id`. When `progress_enabled(job, cfg)` also holds, `run_job` gets `{**job, "_cron_run_id": run_id}` (the stored job is never modified; the dict reaches `profile_job.py` through the existing JSON payload unchanged).
  - `_record_history(..., run_id, ...)` adds `"steps_done"` and `"declared"` from `receipt_summary(read_receipt(job_id, run_id))` when the job opted in, then calls `prune_receipts(job_id)`; all inside the existing try/except warning.
  - In `_run_job_impl`: if `job.get("_cron_run_id")`, wrap the agent run in `run_context(job["id"], job["_cron_run_id"])` and pass toolsets so the tool is present: `enabled = _resolve_cron_enabled_toolsets(job, _cfg)`; if it is a list, append `"cron_progress"`. Disabled toolsets: `_resolve_cron_disabled_toolsets(_cfg)` plus `"cron_progress"` whenever `_cron_run_id` is absent (so `enabled_toolsets=None` never exposes it).

- [ ] **Step 1: Write the failing tests:**

```python
class TestProgressWiring:
    def test_run_id_reaches_run_job_impl_via_job_dict(self, tmp_path):
        # flag ON, job has verify=[{"type": "http_ok"}]; patch run_job and capture its arg:
        # assert len(passed["_cron_run_id"]) == 12
        # assert rec.call_args.args[1]["run_id"] == passed["_cron_run_id"]
        # the job dict given to get_due_jobs is not mutated ("_cron_run_id" not in job)
    def test_no_verify_no_run_id_key(self, tmp_path):
        # flag ON, no verify → "_cron_run_id" not in the dict run_job got
    def test_flag_off_no_run_id_key(self, tmp_path):
        # flag OFF, verify set → "_cron_run_id" not in the dict; record_run not called
    def test_history_carries_receipt_summary(self, tmp_path, tmp_cron_dir):
        # flag ON + verify; run_job side_effect writes record_progress(job_id, run_id, step="publish", status="done")
        # using the "_cron_run_id" it received; record_run NOT patched (real file)
        # read_runs(job_id)[0]["steps_done"] == ["publish"] and ["declared"] is None

def test_toolsets_for_opted_in_run(monkeypatch):
    # call the helper that _run_job_impl uses (factor it out as
    # _cron_toolsets(job, cfg) -> tuple[list[str] | None, list[str]]):
    # with "_cron_run_id": "cron_progress" in enabled (when a list) and not in disabled
    # without it: "cron_progress" in disabled, and not in enabled
```

Write the bodies in the style of `TestTickOutcomes._tick` (PR 1); the comments are the required assertions.

- [ ] **Step 2: Run to verify they fail**

Run: `scripts/run_tests.sh tests/cron/test_scheduler.py`
Expected: FAIL — `KeyError: '_cron_run_id'` / `_cron_toolsets` missing.

- [ ] **Step 3: Implement** the Interfaces block. Factor `_cron_toolsets(job, cfg)` out of the `AIAgent(...)` call and use it there. Read the flag once per run as PR 1 does; `progress_enabled` takes that same cfg.

- [ ] **Step 4: Run to verify they pass**

Run: `scripts/run_tests.sh tests/cron/`
Expected: all PASS. Then `git checkout -q -- test_durations.json`.

- [ ] **Step 5: Commit**

```bash
git add cron/scheduler.py tests/cron/test_scheduler.py
git commit -m "feat(cron): give opted-in runs the cron_progress tool and keep their receipt"
```

---

### Task 4: show the receipt, docs

**Files:**
- Modify: `janus_cli/cron.py` — `cron_runs` (PR 1)
- Modify: `website/docs/user-guide/features/cron.md` — section "Run outcomes and history"
- Test: `tests/janus_cli/test_cron_runs.py`

**Interfaces:**
- Consumes: history entry keys `steps_done` (list) and `declared` (dict or None) from Task 3.

- [ ] **Step 1: Write the failing tests:**

```python
def test_runs_shows_steps_and_declared(tmp_cron_dir, capsys):
    job = create_job(prompt="x", schedule="every 1h")
    record_run(job["id"], {"run_id": "a", "outcome": "unverified",
                           "steps_done": ["images", "publish"],
                           "declared": {"status": "blocked", "reason": "login expired"}})
    assert cron_runs(Namespace(job_id=job["id"], limit=10)) == 0
    out = capsys.readouterr().out
    assert "images, publish" in out
    assert "blocked" in out and "login expired" in out

def test_runs_without_receipt_has_no_steps_line(tmp_cron_dir, capsys):
    job = create_job(prompt="x", schedule="every 1h")
    record_run(job["id"], {"run_id": "a", "outcome": "unverified"})
    cron_runs(Namespace(job_id=job["id"], limit=10))
    assert "Steps:" not in capsys.readouterr().out
```

- [ ] **Step 2: Run to verify they fail**

Run: `scripts/run_tests.sh tests/janus_cli/test_cron_runs.py`
Expected: FAIL on the new assertions.

- [ ] **Step 3: Implement.** Under each run line, when present: `      Steps: images, publish` and `      Declared: blocked — login expired` (reason cut to 120 chars). Docs: a short "Recording progress" paragraph: a job with a `verify` list (set in `jobs.json` for now; the `cronjob` tool and CLI get it with checks) gets the `cron_progress` tool while the setting is on; what the agent records; where receipts live (`~/.janus/cron/state/{job_id}/{run_id}.json`, newest 50 kept); `janus cron runs` shows the steps.

- [ ] **Step 4: Run to verify they pass**

Run: `scripts/run_tests.sh tests/janus_cli/test_cron_runs.py tests/docs/`
Expected: PASS. Then `git checkout -q -- test_durations.json`.

- [ ] **Step 5: Commit**

```bash
git add janus_cli/cron.py tests/janus_cli/test_cron_runs.py website/docs/user-guide/features/cron.md
git commit -m "feat(cron): show recorded steps in 'janus cron runs'; document receipts"
```

---

## Finish

`ruff check` and `ty check` on the touched files (no new diagnostics on changed lines); `scripts/run_tests.sh tests/cron/ tests/tools/test_cron_progress_tool.py tests/test_toolsets.py tests/janus_cli/`. PR title: `feat(cron): cron_progress tool and run receipts (reliability PR 2, flag off)`.
