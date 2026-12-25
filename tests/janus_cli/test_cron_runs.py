"""Tests for run outcomes in `janus cron list` and `janus cron runs`."""

from argparse import Namespace
from unittest.mock import patch

import pytest

from cron.jobs import create_job, mark_job_run, update_job
from cron.outcomes import record_run
from janus_cli.cron import cron_list, cron_runs


@pytest.fixture()
def tmp_cron_dir(tmp_path, monkeypatch):
    monkeypatch.setattr("cron.jobs.CRON_DIR", tmp_path / "cron")
    monkeypatch.setattr("cron.jobs.JOBS_FILE", tmp_path / "cron" / "jobs.json")
    monkeypatch.setattr("cron.jobs.OUTPUT_DIR", tmp_path / "cron" / "output")
    with patch("janus_cli.gateway.find_gateway_pids", return_value=[1]):
        yield tmp_path


def test_list_shows_outcome_label(tmp_cron_dir, capsys):
    job = create_job(prompt="x", schedule="every 1h")
    mark_job_run(job["id"], True, outcome="unverified")
    update_job(job["id"], {"last_outcome": "completed"})
    cron_list()
    out = capsys.readouterr().out
    assert "Outcome:" in out and "🟢 COMPLETED" in out


def test_list_without_outcome_has_no_outcome_line(tmp_cron_dir, capsys):
    create_job(prompt="x", schedule="every 1h")
    cron_list()
    assert "Outcome:" not in capsys.readouterr().out


def test_runs_prints_newest_first(tmp_cron_dir, capsys):
    job = create_job(prompt="x", schedule="every 1h")
    record_run(job["id"], {"run_id": "a", "finished_at": "2026-12-20T10:00:00",
                           "attempt": 1, "outcome": "unverified"})
    record_run(job["id"], {"run_id": "b", "finished_at": "2026-12-20T11:00:00",
                           "attempt": 1, "outcome": "failed", "error": "boom"})
    assert cron_runs(Namespace(job_id=job["id"], limit=10)) == 0
    out = capsys.readouterr().out
    assert out.index("🔴 FAILED") < out.index("unverified")
    assert "boom" in out


def test_runs_by_name(tmp_cron_dir, capsys):
    job = create_job(prompt="x", schedule="every 1h", name="daily-report")
    record_run(job["id"], {"run_id": "a", "outcome": "unverified"})
    assert cron_runs(Namespace(job_id="daily-report", limit=10)) == 0
    assert "unverified" in capsys.readouterr().out


def test_runs_empty_history_mentions_flag(tmp_cron_dir, capsys):
    job = create_job(prompt="x", schedule="every 1h")
    assert cron_runs(Namespace(job_id=job["id"], limit=10)) == 0
    assert "cron.reliability.enabled" in capsys.readouterr().out


def test_runs_unknown_job(tmp_cron_dir, capsys):
    assert cron_runs(Namespace(job_id="missing", limit=10)) == 1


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
