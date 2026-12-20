"""Tests for the cron_progress tool."""

import json

import pytest

from cron.progress import read_receipt, run_context


@pytest.fixture()
def tmp_cron_dir(tmp_path, monkeypatch):
    monkeypatch.setattr("cron.jobs.CRON_DIR", tmp_path / "cron")
    monkeypatch.setattr("cron.jobs.JOBS_FILE", tmp_path / "cron" / "jobs.json")
    monkeypatch.setattr("cron.jobs.OUTPUT_DIR", tmp_path / "cron" / "output")
    return tmp_path


def _call(args):
    import tools.cron_progress_tool  # noqa: F401  (registers the tool)
    from tools.registry import registry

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


def test_all_alias_and_default_tools_never_include_cron_progress():
    from model_tools import _compute_tool_definitions, discover_builtin_tools
    from toolsets import resolve_toolset

    discover_builtin_tools()
    for alias in ("all", "*"):
        assert "cron_progress" not in resolve_toolset(alias)

    def names(defs):
        return {d["function"]["name"] for d in defs}

    assert "cron_progress" not in names(_compute_tool_definitions(None, None, True))
    assert "cron_progress" not in names(_compute_tool_definitions(["all"], None, True))
    # Named explicitly (what the scheduler does for an opted-in run), it is there.
    assert "cron_progress" in names(_compute_tool_definitions(["cron_progress"], None, True))
