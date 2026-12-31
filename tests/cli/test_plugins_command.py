# ruff: noqa: F811 - `mgr` is a fixture imported from the reload tests
"""``/plugins`` in the CLI: the open conversation, ``--now`` and ``/new``."""

import contextlib
from types import SimpleNamespace

import pytest

from tools.registry import registry

from tests.gateway.test_plugins_command import FakeAgent, configure
from tests.janus_cli.test_plugin_reload import TOOL, _guard, _tool, mgr, write  # noqa: F401


@pytest.fixture
def cli(mgr):
    from cli import JanusCLI
    from janus_cli.config import load_config
    from janus_cli.tools_config import _get_platform_tools

    def start(answer=None):
        toolsets = sorted(_get_platform_tools(load_config(), "cli"))
        self_ = SimpleNamespace(
            agent=FakeAgent(enabled_toolsets=toolsets, platform="cli"), enabled_toolsets=toolsets,
            conversation_history=[{"role": "user", "content": "hi"}], asked=[],
            _busy_command=lambda status: contextlib.nullcontext(), _slow_command_status=lambda text: "",
        )
        self_._prompt_text_input_modal = lambda **kw: self_.asked.append(kw) or answer
        for name in ("_normalize_slash_confirm_choice", "_handle_plugins_command", "_take_current_plugin_tools"):
            setattr(self_, name, getattr(JanusCLI, name).__get__(self_))
        return self_

    return start


def test_flag_off_changes_nothing(cli, mgr, capsys):
    write("alpha", _tool())
    configure("alpha", hot=False)
    cli()._handle_plugins_command("/plugins disable alpha")
    assert "plugins.hot_reload" in capsys.readouterr().out
    assert registry.get_entry(TOOL) is not None


def test_an_open_conversation_waits_for_new(cli, mgr):
    write("alpha", _tool())
    configure("alpha")
    shell = cli()
    before = [dict(t) for t in shell.agent.tools]

    shell._handle_plugins_command("/plugins disable alpha")

    assert shell.agent.tools == before and not shell.asked
    assert shell._plugin_tools_wait
    shell._take_current_plugin_tools()  # what /new does
    assert TOOL not in shell.agent.valid_tool_names


def test_before_the_first_message_there_is_nothing_to_wait_for(cli, mgr):
    write("alpha", _tool())
    configure()
    shell = cli()
    shell.agent, shell.conversation_history = None, []

    shell._handle_plugins_command("/plugins enable alpha")

    assert TOOL in FakeAgent(enabled_toolsets=shell.enabled_toolsets).valid_tool_names


@pytest.mark.parametrize("answer, changed", [("cancel", False), (None, False), ("once", True)])
def test_now_asks_first(cli, mgr, answer, changed):
    write("alpha", _tool())
    configure("alpha")
    shell = cli(answer)

    shell._handle_plugins_command("/plugins disable alpha --now")

    assert shell.asked
    assert (TOOL not in shell.agent.valid_tool_names) is changed
    assert (registry.get_entry(TOOL) is None) is changed
    assert (len(shell.conversation_history) == 2) is changed


def test_a_guard_is_asked_about_even_with_the_cache_question_off(cli, mgr):
    write("guard", _guard(), manifest={"on_failure": "block"})
    configure("guard", approvals={"mcp_reload_confirm": False})
    shell = cli("cancel")

    shell._handle_plugins_command("/plugins disable guard")

    assert shell.asked and mgr.invoke_hook("pre_tool_call")


def test_now_does_not_claim_tools_that_picked_toolsets_leave_out(cli, mgr, capsys):
    write("alpha", _tool())
    configure()
    shell = cli("once")
    shell.enabled_toolsets = ["file"]
    shell.agent = FakeAgent(enabled_toolsets=["file"], platform="cli")

    shell._handle_plugins_command("/plugins enable alpha --now")

    assert "did not change" in capsys.readouterr().out
    assert len(shell.conversation_history) == 1


def test_a_conversation_between_agents_is_told_it_gets_the_tools_now(cli, mgr, capsys):
    """/reasoning and others drop the agent; the next one starts with current tools."""
    write("alpha", _tool())
    configure("alpha")
    shell = cli()
    shell.agent = None

    shell._handle_plugins_command("/plugins disable alpha")

    assert "next message" in capsys.readouterr().out
    assert TOOL not in FakeAgent(enabled_toolsets=shell.enabled_toolsets).valid_tool_names
