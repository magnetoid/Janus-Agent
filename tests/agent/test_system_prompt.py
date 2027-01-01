"""Tests for agent/system_prompt.py — context-file cwd wiring."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from agent.system_prompt import build_system_prompt_parts


def _make_agent(**overrides):
    base = dict(
        load_soul_identity=False,
        skip_context_files=False,
        valid_tool_names=[],
        _task_completion_guidance=False,
        _tool_use_enforcement=False,
        _environment_probe=False,
        _kanban_worker_guidance="",
        _memory_store=None,
        _memory_manager=None,
        model="",
        provider="",
        platform="",
        pass_session_id=False,
        session_id="",
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def _captured_context_cwd(agent):
    """The cwd build_system_prompt_parts hands to build_context_files_prompt."""
    captured = {}

    def fake_context_files(cwd=None, skip_soul=False):
        captured["cwd"] = cwd
        return ""

    with (
        patch("run_agent.load_soul_md", return_value=""),
        patch("run_agent.build_environment_hints", return_value=""),
        patch("run_agent.build_context_files_prompt", side_effect=fake_context_files),
    ):
        build_system_prompt_parts(agent)
    return captured["cwd"]


class TestContextFileCwd:
    def test_none_when_terminal_cwd_unset(self, monkeypatch):
        # Unset → None, so discovery falls back to the launch dir inside
        # build_context_files_prompt (the local-CLI #19242 contract).
        monkeypatch.delenv("TERMINAL_CWD", raising=False)
        assert _captured_context_cwd(_make_agent()) is None

    def test_configured_dir_when_terminal_cwd_set(self, monkeypatch, tmp_path):
        monkeypatch.setenv("TERMINAL_CWD", str(tmp_path))
        assert _captured_context_cwd(_make_agent()) == tmp_path


class TestPlanModeDirective:
    """Asking for a plan to be approved only works where there is a tool and a user."""

    def _stable(self, monkeypatch, **overrides):
        monkeypatch.setattr("agent.plan_mode.enabled", lambda config=None: True)
        with (
            patch("run_agent.load_soul_md", return_value=""),
            patch("run_agent.build_environment_hints", return_value=""),
            patch("run_agent.build_context_files_prompt", return_value=""),
        ):
            return build_system_prompt_parts(_make_agent(**overrides))["stable"]

    @pytest.mark.parametrize("platform, tools, wanted", [
        ("cli", ["propose_plan"], True),
        ("telegram", ["propose_plan"], True),
        ("cli", ["terminal"], False),
        ("cron", ["terminal"], False),
        ("cron", ["propose_plan"], False),
    ])
    def test_only_where_a_plan_can_be_approved(self, monkeypatch, platform, tools, wanted):
        assert ("propose_plan" in self._stable(monkeypatch, platform=platform, valid_tool_names=tools)) is wanted


class TestEmbedded:
    """agent.embedded: Janus answering inside another product."""

    TOOLS = ["memory", "skill_manage", "skill_view", "tool_search"]
    JANUS_ONLY = (
        "Janus-Agent",
        "Mid-turn user steering",
        "User home directory",
        "Active Janus profile",
        "CLI AI Agent",
        "commit SHAs",
    )

    def _stable(self, **overrides):
        return build_system_prompt_parts(
            _make_agent(valid_tool_names=self.TOOLS, platform="cli", **overrides)
        )["stable"]

    def test_what_only_a_janus_user_needs_is_left_out(self):
        usual, embedded = self._stable(), self._stable(_embedded=True)
        for text in self.JANUS_ONLY:
            assert text in usual, text
            assert text not in embedded, text
        assert "persistent memory" in embedded

    def test_what_the_host_says_about_its_environment_stays(self, monkeypatch):
        monkeypatch.setenv("JANUS_ENVIRONMENT_HINT", "You answer inside a shop.")
        assert "You answer inside a shop." in self._stable(_embedded=True)
