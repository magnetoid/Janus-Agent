"""Tests for the propose_plan tool."""
import json

import pytest

from agent import plan_mode as pm
import tools.plan_tool as t


def test_propose_plan_records_and_formats():
    out = t.propose_plan(["clone repo", "run tests"], task_id="p1")
    assert "1. clone repo" in out and "2. run tests" in out and "go" in out.lower()
    assert pm.load_plan("p1") == ["clone repo", "run tests"]


def test_propose_plan_string_coerced_to_list():
    assert "1. single step" in t.propose_plan("single step", task_id="p2")


def test_propose_plan_empty_returns_error():
    assert json.loads(t.propose_plan([], task_id="p3"))["success"] is False


def test_tool_registered_and_exposed():
    from toolsets import TOOLSETS, _JANUS_CORE_TOOLS
    assert "propose_plan" in TOOLSETS["memory"]["tools"]
    assert "propose_plan" in _JANUS_CORE_TOOLS


@pytest.mark.parametrize("plan_mode", [True, False])
def test_offered_only_while_plan_mode_is_on(monkeypatch, plan_mode):
    """Its description tells the model to stop and wait for "go", so an agent
    that can see it keeps asking even with Plan mode off."""
    import tools.agreements_tool  # noqa: F401  — registers the neighbour checked below
    from model_tools import _clear_tool_defs_cache, get_tool_definitions
    from tools.registry import invalidate_check_fn_cache

    monkeypatch.setattr(pm, "enabled", lambda config=None: plan_mode)
    _clear_tool_defs_cache()
    invalidate_check_fn_cache()
    try:
        names = {d["function"]["name"] for d in get_tool_definitions(enabled_toolsets=["memory"], quiet_mode=True)}
    finally:
        _clear_tool_defs_cache()
        invalidate_check_fn_cache()

    assert ("propose_plan" in names) is plan_mode
    assert "recall_agreements" in names  # the rest of the toolset stays


def test_changing_plan_mode_takes_effect_at_once():
    """Availability checks are cached for 30 seconds; an answer from before the
    config changed must not be kept for the new config."""
    import os

    from janus_cli.config import get_config_path
    from model_tools import get_tool_definitions

    def offered(value, mtime):
        path = get_config_path()
        path.write_text(f"plan_mode:\n  enabled: {value}\n", encoding="utf-8")
        os.utime(path, (mtime, mtime))
        return "propose_plan" in {
            d["function"]["name"] for d in get_tool_definitions(enabled_toolsets=["memory"], quiet_mode=True)}

    assert [offered("true", 1000), offered("false", 2000), offered("true", 3000)] == [True, False, True]
