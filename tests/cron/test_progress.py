"""Tests for cron/progress.py — per-run receipts and the run context."""

import os
import time

import pytest

from cron.jobs import use_cron_home
from cron.progress import (
    current_run,
    progress_enabled,
    prune_receipts,
    read_receipt,
    receipt_file,
    receipt_summary,
    record_progress,
    run_context,
)


@pytest.fixture()
def tmp_cron_dir(tmp_path, monkeypatch):
    monkeypatch.setattr("cron.jobs.CRON_DIR", tmp_path / "cron")
    monkeypatch.setattr("cron.jobs.JOBS_FILE", tmp_path / "cron" / "jobs.json")
    monkeypatch.setattr("cron.jobs.OUTPUT_DIR", tmp_path / "cron" / "output")
    return tmp_path


RID = "0123456789ab"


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
    record_progress("job1", RID, step="publish", status="done", data={"url": "https://x.test/a"})
    record_progress("job1", RID, step="send", status="done", data={"to": "a@b.c"})
    r = read_receipt("job1", RID)
    assert [s["step"] for s in r["steps"]] == ["publish", "send"]
    assert r["steps"][0]["data"]["url"] == "https://x.test/a"
    assert r["declared"] is None
    assert receipt_file("job1", RID).is_relative_to(tmp_cron_dir / "cron" / "state" / "job1")


def test_declared_blocked_replaces_skipped(tmp_cron_dir):
    record_progress("job1", RID, step=None, status="skipped", reason="no new data")
    record_progress("job1", RID, step=None, status="blocked", reason="login expired")
    assert read_receipt("job1", RID)["declared"]["status"] == "blocked"


def test_bad_input_is_rejected(tmp_cron_dir):
    for kwargs in (dict(step=None, status="done"),
                   dict(step="x", status="weird"),
                   dict(step="bad name!", status="done"),
                   dict(step=None, status="blocked"),            # no reason
                   dict(step="x", status="done", data=["not", "a dict"]),
                   dict(step="x", status="done", data={"o": object()})):
        with pytest.raises(ValueError):
            record_progress("job1", RID, **kwargs)


def test_data_too_large_is_rejected(tmp_cron_dir):
    with pytest.raises(ValueError):
        record_progress("job1", RID, step="x", status="done", data={"b": "x" * 5000})


def test_step_count_is_capped(tmp_cron_dir, monkeypatch):
    monkeypatch.setattr("cron.progress.MAX_STEPS", 3)
    for i in range(3):
        record_progress("job1", RID, step=f"s{i}", status="done")
    with pytest.raises(ValueError):
        record_progress("job1", RID, step="s3", status="done")


def test_unsafe_ids_are_rejected(tmp_cron_dir):
    for job_id, run_id in (("../x", RID), ("job1", "../../x"), ("job1", "ABC")):
        with pytest.raises(ValueError):
            receipt_file(job_id, run_id)


def test_corrupt_receipt_reads_as_empty(tmp_cron_dir):
    record_progress("job1", RID, step="a", status="done")
    receipt_file("job1", RID).write_text('{"steps": [', encoding="utf-8")
    assert read_receipt("job1", RID) == {"steps": [], "declared": None}
    record_progress("job1", RID, step="b", status="done")
    assert [s["step"] for s in read_receipt("job1", RID)["steps"]] == ["b"]


def test_summary_dedups_and_caps():
    receipt = {"steps": [{"step": "send"}] * 3 + [{"step": f"s{i}"} for i in range(30)],
               "declared": None}
    s = receipt_summary(receipt)
    assert s["steps_done"][0] == "send" and s["steps_done"].count("send") == 1
    assert len(s["steps_done"]) == 20


def test_prune_keeps_newest(tmp_cron_dir):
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
        record_progress("job1", RID, step="a", status="done")
        assert receipt_file("job1", RID).is_relative_to(other / "cron")
