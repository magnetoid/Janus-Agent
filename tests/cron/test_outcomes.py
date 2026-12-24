"""Tests for cron/outcomes.py — outcome names, the reliability flag, and
per-job run history."""

import pytest

from cron.outcomes import (
    OUTCOME_EMOJI,
    OUTCOMES,
    outcome_label,
    read_runs,
    record_run,
    reliability_enabled,
    remove_job_state,
    runs_file,
    unverified_outcome,
)


@pytest.fixture()
def tmp_cron_dir(tmp_path, monkeypatch):
    """Redirect cron storage to a temp directory."""
    monkeypatch.setattr("cron.jobs.CRON_DIR", tmp_path / "cron")
    monkeypatch.setattr("cron.jobs.JOBS_FILE", tmp_path / "cron" / "jobs.json")
    monkeypatch.setattr("cron.jobs.OUTPUT_DIR", tmp_path / "cron" / "output")
    return tmp_path


def test_flag_default_is_off():
    from janus_cli.config import DEFAULT_CONFIG

    assert DEFAULT_CONFIG["cron"]["reliability"]["enabled"] is False


@pytest.mark.parametrize(
    "body, expected",
    [
        ("", False),
        ("cron:\n  max_parallel_jobs: 2\n", False),
        ("cron:\n  reliability:\n    enabled: false\n", False),
        ("cron:\n  reliability:\n    enabled: true\n", True),
    ],
)
def test_flag_through_real_load_config(tmp_path, monkeypatch, body, expected):
    """The flag read against the real loader (YAML + DEFAULT_CONFIG merge)."""
    (tmp_path / "config.yaml").write_text(body, encoding="utf-8")
    monkeypatch.setenv("JANUS_HOME", str(tmp_path))
    from janus_cli.config import load_config

    assert reliability_enabled(load_config()) is expected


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


def test_split_multibyte_line_does_not_break_history(tmp_cron_dir):
    record_run("job1", {"run_id": "a", "error": "greška"})
    with runs_file("job1").open("ab") as f:
        f.write('{"error": "ž'.encode("utf-8")[:-1] + b"\n")  # cut mid-character
    for i in range(12):
        record_run("job1", {"run_id": str(i), "error": "greška ⚠️"}, keep=5)
    runs = read_runs("job1", limit=100)
    assert runs[0]["run_id"] == "11" and runs[0]["error"] == "greška ⚠️"
    assert len(runs_file("job1").read_bytes().splitlines()) <= 10


@pytest.mark.parametrize("text,outcome,reason", [
    ("[BLOCKED] The index is empty.\nMore.", "blocked", "The index is empty."),
    ("  **[blocked]**\n\nNo access to the site.", "blocked", "No access to the site."),
    ("[FAILED]: upload returned 500", "failed", "upload returned 500"),
    ("[FAILED]", "failed", "failed"),
    ("Published. Yesterday it was [BLOCKED].", None, ""),
    ("[SILENT]", None, ""),
    ("", None, ""),
])
def test_declared_outcome(text, outcome, reason):
    from cron.outcomes import declared_outcome

    assert declared_outcome(text) == (outcome, reason)


def test_declared_reason_is_one_short_line():
    from cron.outcomes import declared_outcome

    _, reason = declared_outcome("[BLOCKED] " + "x" * 2000)
    assert len(reason) <= 300 and "\n" not in reason
