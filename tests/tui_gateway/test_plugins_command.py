# ruff: noqa: F811 - `mgr` is a fixture imported from the reload tests
"""``/plugins`` in the TUI: it changes this process, not the slash worker."""

import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from janus_cli.config import load_config
from janus_cli.tools_config import _get_platform_tools
from model_tools import get_tool_definitions
from tools.registry import registry
from tui_gateway import server

from tests.janus_cli.test_plugin_reload import TOOL, _guard, _tool, mgr, write  # noqa: F401
from tests.janus_cli.test_plugins_follow_config import configure, saved

SMALL = {"platform_toolsets": {"cli": ["todo"]}}


def new_agent():
    toolsets = sorted(_get_platform_tools(load_config(), "cli"))
    tools = get_tool_definitions(enabled_toolsets=toolsets, quiet_mode=True)
    return SimpleNamespace(
        platform="tui", model="m", enabled_toolsets=toolsets, disabled_toolsets=None, tools=tools,
        valid_tool_names={t["function"]["name"] for t in tools},
    )


@pytest.fixture
def tui(mgr, monkeypatch):
    """Opens conversations; each has a slash worker that must not be asked."""
    monkeypatch.setattr(server, "_sessions", {})
    monkeypatch.setattr(server, "_emit", lambda *_: None)
    monkeypatch.setattr(server, "_session_info", lambda *_: {})
    monkeypatch.setattr(server, "_load_enabled_toolsets", lambda: sorted(_get_platform_tools(load_config(), "cli")))
    monkeypatch.setattr(server, "_SlashWorker", lambda *_: MagicMock(name="new worker"))

    def open_session(sid):
        worker = MagicMock(busy=False)
        worker.run.side_effect = AssertionError("worker used")
        server._sessions[sid] = {
            "session_key": sid, "agent": new_agent(), "history": [], "history_lock": threading.Lock(),
            "history_version": 0, "running": False, "slash_worker": worker,
        }
        return server._sessions[sid]

    return open_session


def say(text, sid="one"):
    return server._methods["slash.exec"](1, {"command": text, "session_id": sid})["result"]["output"]


def test_off_unless_the_flag_is_on(tui, mgr):
    write("alpha", _tool())
    configure("alpha", hot=False, **SMALL)
    mgr.discover_and_load()
    tui("one")

    assert "plugins.hot_reload" in say("/plugins disable alpha")
    assert registry.get_entry(TOOL) is not None
    assert "alpha" in say("/plugins")


def test_an_open_conversation_keeps_its_tools(tui, mgr, monkeypatch):
    write("alpha", _tool())
    configure(**SMALL)
    mgr.discover_and_load()
    session = tui("one")
    tools, worker = list(session["agent"].tools), session["slash_worker"]

    assert "✅" in say("/plugins enable alpha")
    assert saved()["plugins"]["enabled"] == ["alpha"]
    assert TOOL in new_agent().valid_tool_names
    # The client asks for this on every change of config.yaml.
    monkeypatch.setattr("tools.mcp_tool.shutdown_mcp_servers", lambda: None)
    monkeypatch.setattr("tools.mcp_tool.discover_mcp_tools", lambda: None)
    reloaded = server._methods["reload.mcp"](1, {"session_id": "one", "confirm": True})
    assert reloaded["result"]["status"] == "reloaded"
    assert session["agent"].tools == tools
    # The old worker still has the plugins from before; the next command gets a new one.
    worker.run.side_effect = None
    say("/help")
    worker.close.assert_called_once()
    worker.run.assert_not_called()
    assert session["slash_worker"] is not worker


def test_a_tool_reload_in_the_middle_of_a_change_keeps_them_too(tui, mgr, monkeypatch):
    """The client asks for one as soon as it sees the new config.yaml."""
    write("alpha", _tool() + "\ndef teardown(ctx):\n    import time\n    time.sleep(1)\n")
    configure("alpha", **SMALL)
    mgr.discover_and_load()
    session = tui("one")
    tools = list(session["agent"].tools)
    monkeypatch.setattr("tools.mcp_tool.shutdown_mcp_servers", lambda: None)
    monkeypatch.setattr("tools.mcp_tool.discover_mcp_tools", lambda: None)

    change = threading.Thread(target=say, args=("/plugins disable alpha",))
    change.start()
    while registry.get_entry(TOOL) is not None and change.is_alive():
        time.sleep(0.005)
    assert change.is_alive()
    server._methods["reload.mcp"](1, {"session_id": "one", "confirm": True})
    change.join()
    assert session["agent"].tools == tools


def test_a_tool_reload_waits_off_the_thread_that_reads_requests():
    """It waits for a plugin change; an interrupt must get through meanwhile."""
    assert "reload.mcp" in server._LONG_HANDLERS


def test_now_asks_and_then_updates_every_open_conversation(tui, mgr):
    write("alpha", _tool())
    configure("alpha", **SMALL)
    mgr.discover_and_load()
    session, other = tui("one"), tui("two")

    assert "confirm" in say("/plugins disable alpha --now")
    assert registry.get_entry(TOOL) is not None

    assert "✅" in say("/plugins disable alpha --now confirm")
    assert TOOL not in session["agent"].valid_tool_names
    assert TOOL not in other["agent"].valid_tool_names
    assert "alpha" in session["history"][-1]["content"]
    assert session["history_version"] == 1
    assert "alpha" in other["history"][-1]["content"]


def test_now_leaves_a_conversation_in_the_middle_of_a_turn_alone(tui, mgr):
    write("alpha", _tool())
    configure("alpha", **SMALL)
    mgr.discover_and_load()
    session, busy = tui("one"), tui("two")
    busy["running"] = True
    tools = list(busy["agent"].tools)

    assert "1 in the middle of a turn" in say("/plugins disable alpha --now confirm")
    assert TOOL not in session["agent"].valid_tool_names
    assert busy["agent"].tools == tools and busy["history"] == []


def test_now_waits_for_the_turn_to_end(tui, mgr):
    write("alpha", _tool())
    configure("alpha", **SMALL)
    mgr.discover_and_load()
    tui("one")["running"] = True

    assert "busy" in say("/plugins disable alpha --now confirm")
    assert registry.get_entry(TOOL) is not None


def test_turning_off_a_guard_asks_first(tui, mgr):
    write("guard", _guard(), manifest={"on_failure": "block"})
    configure("guard", **SMALL)
    mgr.discover_and_load()
    tui("one")

    assert "guard" in say("/plugins disable guard")
    assert mgr.is_loaded("guard")
    assert "✅" in say("/plugins disable guard confirm")
    assert not mgr.is_loaded("guard")
