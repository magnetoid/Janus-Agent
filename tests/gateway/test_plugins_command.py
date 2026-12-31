# ruff: noqa: F811 - `mgr` is a fixture imported from the reload tests
"""``/plugins`` in the gateway: who is asked, and what open conversations keep."""

import asyncio
import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml

from gateway.config import GatewayConfig, Platform, PlatformConfig
from gateway.platforms.base import MessageEvent
from gateway.run import GatewayRunner
from gateway.session import SessionEntry, SessionSource, build_session_key
from janus_constants import get_janus_home
from model_tools import get_tool_definitions
from tools import slash_confirm
from tools.registry import registry

from tests.janus_cli.test_plugin_reload import TOOL, _guard, _tool, mgr, write  # noqa: F401

SOURCE = SessionSource(platform=Platform.TELEGRAM, user_id="u1", chat_id="c1", user_name="t", chat_type="dm")
KEY = build_session_key(SOURCE)


def configure(*enabled, hot=True, **more):
    # One small built-in toolset. With all of them, checking the browser tools
    # imports more tool modules in the middle of a test, on a machine that has
    # a browser, and that counts as a change of the tools.
    config = {
        "plugins": {"enabled": list(enabled), "disabled": [], "hot_reload": hot},
        "platform_toolsets": {"telegram": ["todo"]},
    }
    (get_janus_home() / "config.yaml").write_text(
        yaml.safe_dump({**config, **more}),
        encoding="utf-8",
    )


def user_config():
    return yaml.safe_load((get_janus_home() / "config.yaml").read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def _clean():
    yield
    slash_confirm.clear(KEY)


@pytest.fixture
def runner():
    runner = object.__new__(GatewayRunner)
    runner._running_agents = {}
    runner.config = GatewayConfig(platforms={Platform.TELEGRAM: PlatformConfig(enabled=True, token="***")})
    adapter = MagicMock()
    adapter.send_slash_confirm = AsyncMock(return_value=None)
    runner.adapters = {Platform.TELEGRAM: adapter}
    runner.session_store = MagicMock()
    runner.session_store.get_or_create_session.return_value = SessionEntry(
        session_key=KEY, session_id="s1", created_at=datetime.now(), updated_at=datetime.now(),
        platform=Platform.TELEGRAM, chat_type="dm",
    )
    runner._agent_cache = OrderedDict()
    runner._agent_cache_lock = threading.Lock()
    runner._prefill_messages = runner._service_tier = runner._session_db = runner._fallback_model = None
    return runner


class FakeAgent:
    """Takes its tools once, as ``AIAgent`` does."""

    def __init__(self, enabled_toolsets=None, disabled_toolsets=None, platform=None, **_):
        self.enabled_toolsets, self.disabled_toolsets = enabled_toolsets, disabled_toolsets
        self.platform = platform
        self.tools = get_tool_definitions(
            enabled_toolsets=enabled_toolsets, disabled_toolsets=disabled_toolsets, quiet_mode=True)
        self.valid_tool_names = {t["function"]["name"] for t in self.tools}


def turn(runner, key=KEY):
    """The agent that would answer the next message of conversation *key*."""
    from janus_cli.tools_config import _get_platform_tools

    config = user_config()
    with patch("run_agent.AIAgent", FakeAgent):
        return runner._agent_for_turn(
            {"model": "m", "runtime": {"provider": "p", "api_key": "k"}}, SOURCE, "s1", key, config, "telegram",
            sorted(_get_platform_tools(config, "telegram")), None, "", 9, None, {}, 0,
        )


async def say(runner, text):
    return await runner._handle_plugins_command(MessageEvent(text=text, source=SOURCE, message_id="m1"))


async def answer(choice):
    pending = slash_confirm.get_pending(KEY)
    return await slash_confirm.resolve(KEY, pending["confirm_id"], choice)


@pytest.mark.asyncio
async def test_off_unless_the_flag_is_on(runner, mgr):
    write("alpha", _tool())
    configure("alpha", hot=False)
    mgr.discover_and_load()

    assert "plugins.hot_reload" in await say(runner, "/plugins disable alpha")
    assert registry.get_entry(TOOL) is not None


@pytest.mark.asyncio
async def test_without_arguments_it_lists(runner, mgr):
    write("alpha", _tool())
    configure("alpha")
    assert "alpha" in await say(runner, "/plugins")


@pytest.mark.parametrize("start_on", [True, False])
@pytest.mark.asyncio
async def test_open_conversation_keeps_its_agent_and_a_new_one_does_not(runner, mgr, start_on):
    write("alpha", _tool())
    configure(*(["alpha"] if start_on else []))
    mgr.discover_and_load()
    opened = turn(runner)
    before = [dict(t) for t in opened.tools]
    assert (TOOL in opened.valid_tool_names) is start_on

    reply = await say(runner, f"/plugins {'disable' if start_on else 'enable'} alpha")

    assert "✅" in reply and slash_confirm.get_pending(KEY) is None
    assert turn(runner) is opened and opened.tools == before
    new = turn(runner, "another conversation")
    assert (TOOL in new.valid_tool_names) is not start_on
    assert turn(runner, "another conversation") is new


@pytest.mark.asyncio
async def test_other_tool_and_config_changes_still_reach_open_conversations(runner, mgr):
    write("alpha", _tool())
    configure("alpha")
    mgr.discover_and_load()
    opened = turn(runner)
    await say(runner, "/plugins disable alpha")
    assert turn(runner) is opened

    registry.register(name="from_mcp", toolset="mcp-x", schema={"name": "from_mcp"}, handler=lambda a: "")
    try:
        assert turn(runner) is not opened
    finally:
        registry.deregister("from_mcp")


@pytest.mark.asyncio
async def test_now_waits_for_the_answer_and_then_updates_open_conversations(runner, mgr):
    write("alpha", _tool())
    configure("alpha")
    mgr.discover_and_load()
    opened = turn(runner)

    assert "/approve" in await say(runner, "/plugins disable alpha --now")
    assert TOOL in opened.valid_tool_names and registry.get_entry(TOOL) is not None

    assert "✅" in await answer("once")
    assert TOOL not in opened.valid_tool_names
    assert turn(runner) is opened
    (_, note), _ = runner.session_store.append_to_transcript.call_args
    assert "alpha" in note["content"]


@pytest.mark.asyncio
async def test_now_that_enables_gives_the_open_conversation_the_tool(runner, mgr):
    write("alpha", _tool())
    configure(approvals={"mcp_reload_confirm": False})
    opened = turn(runner)

    await say(runner, "/plugins enable alpha --now")

    assert TOOL in opened.valid_tool_names
    assert turn(runner) is opened


@pytest.mark.asyncio
async def test_a_guard_is_only_turned_off_after_a_yes(runner, mgr):
    write("guard", _guard(), manifest={"on_failure": "block"})
    configure("guard", approvals={"mcp_reload_confirm": False})
    mgr.discover_and_load()

    assert "guard" in await say(runner, "/plugins disable guard")
    assert "unchanged" in await answer("cancel")
    assert mgr.invoke_hook("pre_tool_call")

    await say(runner, "/plugins disable guard")
    await answer("always")
    assert not mgr.invoke_hook("pre_tool_call")

    await say(runner, "/plugins enable guard")
    assert "/approve" in await say(runner, "/plugins disable guard")


@pytest.mark.parametrize("start_on", [True, False])
@pytest.mark.asyncio
async def test_now_works_after_the_same_command_without_it(runner, mgr, start_on):
    write("alpha", _tool())
    configure(*(["alpha"] if start_on else []), approvals={"mcp_reload_confirm": False})
    mgr.discover_and_load()
    opened = turn(runner)
    command = f"/plugins {'disable' if start_on else 'enable'} alpha"

    await say(runner, command)
    assert (TOOL in opened.valid_tool_names) is start_on
    runner.session_store.append_to_transcript.assert_not_called()

    await say(runner, f"{command} --now")
    assert (TOOL in opened.valid_tool_names) is not start_on
    runner.session_store.append_to_transcript.assert_called_once()


@pytest.mark.asyncio
async def test_no_note_for_a_conversation_whose_tools_stayed(runner, mgr):
    write("guard", _guard())
    configure("guard", approvals={"mcp_reload_confirm": False})
    mgr.discover_and_load()
    turn(runner)

    await say(runner, "/plugins disable guard --now")

    runner.session_store.append_to_transcript.assert_not_called()


@pytest.mark.asyncio
async def test_turning_a_toolset_off_in_config_works_after_a_plugin_change(runner, mgr):
    write("alpha", _tool())
    configure("alpha")
    mgr.discover_and_load()
    before_change = turn(runner)
    await say(runner, "/plugins disable alpha")
    await say(runner, "/plugins enable alpha")
    after_change = turn(runner, "new")
    assert turn(runner) is before_change

    configure("alpha", known_plugin_toolsets={"telegram": ["reload_probe"]})

    assert turn(runner) is not before_change
    rebuilt = turn(runner, "new")
    assert rebuilt is not after_change and TOOL not in rebuilt.valid_tool_names


@pytest.mark.parametrize("start_on", [True, False])
def test_a_message_right_after_the_registry_changed_keeps_the_agent(runner, mgr, monkeypatch, start_on):
    """No gap between the tools changing and open conversations being held."""
    from janus_cli import plugins_command as cmd

    write("alpha", _tool())
    configure(*(["alpha"] if start_on else []))
    mgr.discover_and_load()
    opened, seen = turn(runner), []
    step = "unload" if start_on else "load"
    change = getattr(mgr, step)

    def change_then_message(key):
        result = change(key)
        seen.append(turn(runner))
        return result

    monkeypatch.setattr(mgr, step, change_then_message)
    assert cmd.apply(cmd.prepare("disable alpha" if start_on else "enable alpha")).ok

    assert seen == [opened]


@pytest.mark.asyncio
async def test_config_still_reaches_a_conversation_updated_with_now(runner, mgr):
    write("alpha", _tool())
    configure(approvals={"mcp_reload_confirm": False})
    opened = turn(runner)
    await say(runner, "/plugins enable alpha --now")
    assert turn(runner) is opened and TOOL in opened.valid_tool_names

    configure("alpha", known_plugin_toolsets={"telegram": ["reload_probe"]})

    rebuilt = turn(runner)
    assert rebuilt is not opened and TOOL not in rebuilt.valid_tool_names


@pytest.mark.asyncio
async def test_now_leaves_the_mark_of_a_model_switch_alone(runner, mgr):
    write("alpha", _tool())
    configure(approvals={"mcp_reload_confirm": False})
    opened = turn(runner)
    mark = f"{runner._SWITCHED_CACHE_SIG_PREFIX}m"
    runner._agent_cache[KEY] = (opened, mark)

    await say(runner, "/plugins enable alpha --now")

    assert runner._agent_cache[KEY] == (opened, mark)


# ── Changes made by another process ────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_message_meets_the_plugins_config_has_now(runner, mgr):
    write("alpha", _tool())
    configure()
    mgr.discover_and_load()
    configure("alpha")

    seen = []
    runner._run_pre_dispatch_hooks = lambda *_: seen.append(registry.get_entry(TOOL))
    await runner._handle_message(MessageEvent(text="hi", source=SOURCE, message_id="m1"))
    assert seen and seen[0] is not None


@pytest.mark.asyncio
async def test_a_message_to_a_running_agent_does_not_wait_for_plugins(runner, mgr):
    """/stop and /approve must get through; the running turn has its plugins."""
    write("alpha", _tool())
    configure()
    mgr.discover_and_load()
    configure("alpha")
    runner._running_agents[runner._session_key_for_source(SOURCE)] = object()

    seen = []
    runner._run_pre_dispatch_hooks = lambda *_: seen.append(registry.get_entry(TOOL))
    await runner._handle_message(MessageEvent(text="/stop", source=SOURCE, message_id="m1"))
    assert seen == [None]


@pytest.mark.asyncio
async def test_following_config_does_not_queue_behind_running_turns(runner, mgr):
    write("alpha", _tool())
    configure()
    mgr.discover_and_load()
    configure("alpha")
    loop, release = asyncio.get_running_loop(), threading.Event()
    loop.set_default_executor(ThreadPoolExecutor(1))
    turn_ = loop.run_in_executor(None, release.wait, 20)

    seen = []
    runner._run_pre_dispatch_hooks = lambda *_: seen.append(registry.get_entry(TOOL))
    try:
        await asyncio.wait_for(
            runner._handle_message(MessageEvent(text="hi", source=SOURCE, message_id="m1")), 10)
    finally:
        release.set()
        await turn_
    assert seen and seen[0] is not None


def test_following_config_leaves_open_conversations_alone(runner, mgr):
    from janus_cli.plugins_command import follow_config

    write("alpha", _tool())
    configure()
    mgr.discover_and_load()
    agent = turn(runner)
    tools = list(agent.tools)

    configure("alpha")
    follow_config()
    assert turn(runner) is agent and agent.tools == tools
    assert TOOL in turn(runner, "another").valid_tool_names

    opened = turn(runner, "another")
    configure()
    follow_config()
    assert turn(runner, "another") is opened
    assert TOOL not in turn(runner, "third").valid_tool_names


@pytest.mark.asyncio
async def test_an_api_request_meets_the_plugins_config_has_now(mgr):
    from gateway.platforms.api_server import APIServerAdapter

    write("alpha", _tool())
    configure()
    mgr.discover_and_load()
    configure("alpha")

    class Stop(Exception):
        pass

    adapter = object.__new__(APIServerAdapter)
    seen = []

    def _create(**_):
        seen.append(registry.get_entry(TOOL))
        raise Stop

    adapter._create_agent = _create
    with pytest.raises(Stop):
        await adapter._run_agent_inner("hi", [])
    assert seen[0] is not None
