"""Where ``GatewayRunner._handle_message`` sends each slash command.

The handlers themselves are replaced by recorders: these tests are about the
routing, for an idle session and for one whose agent is running.
"""

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from gateway.config import GatewayConfig, Platform, PlatformConfig
from gateway.platforms.base import MessageEvent
from gateway.run import GatewayRunner
from gateway.session import SessionSource, build_session_key
from janus_cli.commands import COMMAND_REGISTRY, is_gateway_known_command

# Commands whose handler is not called ``_handle_<command>_command``.
_OTHER_NAMES = {"new": "reset", "sethome": "set_home"}
# The only commands that may end the run that is in progress.
_ENDS_THE_RUN = {"new", "stop", "restart"}


def _handler_name(command):
    stem = _OTHER_NAMES.get(command, command.replace("-", "_"))
    return f"_handle_{stem}_command"


COMMANDS = sorted(c.name for c in COMMAND_REGISTRY if is_gateway_known_command(c.name))
WITH_HANDLER = [c for c in COMMANDS if hasattr(GatewayRunner, _handler_name(c))]

SOURCE = SessionSource(
    platform=Platform.TELEGRAM,
    user_id="u1",
    chat_id="c1",
    user_name="tester",
    chat_type="dm",
)
KEY = build_session_key(SOURCE)


def _event(text):
    return MessageEvent(text=text, source=SOURCE, message_id="m1")


def _make_runner(reply="handled"):
    """A runner whose command handlers only note that they were called."""
    runner = object.__new__(GatewayRunner)
    runner.config = GatewayConfig(
        platforms={Platform.TELEGRAM: PlatformConfig(enabled=True, token="***")}
    )
    adapter = MagicMock()
    adapter.send = AsyncMock()
    adapter._pending_messages = {}
    runner.adapters = {Platform.TELEGRAM: adapter}
    runner.hooks = SimpleNamespace(
        emit=AsyncMock(), emit_collect=AsyncMock(return_value=[]), loaded_hooks=False
    )
    runner.session_store = MagicMock()
    runner._running_agents = {}
    runner._running_agents_ts = {}
    runner._pending_messages = {}
    runner._session_db = None
    runner._draining = False
    runner._busy_input_mode = "interrupt"
    runner._is_user_authorized = lambda _source: True
    runner._post_turn_goal_continuation = AsyncMock()

    runner.calls = []

    def recorder(name):
        async def handler(_event):
            runner.calls.append(name)
            return reply
        return handler

    for command in WITH_HANDLER:
        setattr(runner, _handler_name(command), recorder(command))

    async def confirm(*, command, execute, **_kwargs):
        return await execute()

    runner._maybe_confirm_destructive_slash = confirm
    runner._interrupt_and_clear_session = AsyncMock()
    runner._handle_message_with_agent = AsyncMock(return_value="from the agent")
    return runner


def _make_busy(runner):
    agent = MagicMock()
    agent.get_activity_summary.return_value = {"seconds_since_activity": 0}
    agent._active_children = []
    runner._running_agents[KEY] = agent
    runner._running_agents_ts[KEY] = time.time() - 60
    return agent


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["handled", None], ids=["reply", "no-reply"])
@pytest.mark.parametrize("command", WITH_HANDLER)
async def test_idle_command_runs_its_handler_and_nothing_else(command, reply):
    """A handler that answers ``None`` has still handled the command: the text
    must not go on to the agent."""
    runner = _make_runner(reply)

    result = await runner._handle_message(_event(f"/{command}"))

    assert runner.calls == [command]
    assert result == reply
    runner._handle_message_with_agent.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("command", COMMANDS)
async def test_command_during_a_run_never_becomes_a_message(command):
    """Mid-run a command is answered, or refused with a reason; only the ones
    meant to end the run may touch it."""
    runner = _make_runner()
    agent = _make_busy(runner)

    result = await runner._handle_message(_event(f"/{command}"))

    assert isinstance(result, str)
    assert set(runner.calls) <= {command}
    agent.interrupt.assert_not_called()
    runner._handle_message_with_agent.assert_not_called()
    assert runner.adapters[Platform.TELEGRAM]._pending_messages == {}
    if command not in _ENDS_THE_RUN:
        runner._interrupt_and_clear_session.assert_not_called()
        assert runner._running_agents[KEY] is agent


@pytest.mark.asyncio
async def test_plain_text_goes_to_the_agent_and_frees_the_session():
    runner = _make_runner()
    seen = []

    async def run(event, _source, key, _generation):
        seen.append((event.text, key in runner._running_agents))
        return "from the agent"

    runner._handle_message_with_agent = run

    assert await runner._handle_message(_event("hello")) == "from the agent"
    assert seen == [("hello", True)]  # claimed while it runs
    assert KEY not in runner._running_agents
    runner._post_turn_goal_continuation.assert_awaited_once()


@pytest.mark.asyncio
async def test_steer_without_a_run_sends_its_text_to_the_agent():
    runner = _make_runner()
    await runner._handle_message(_event("/steer look at the tests"))
    event = runner._handle_message_with_agent.await_args.args[0]
    assert event.text == "look at the tests"


@pytest.mark.asyncio
async def test_a_failing_turn_frees_the_session():
    runner = _make_runner()
    runner._handle_message_with_agent = AsyncMock(side_effect=RuntimeError("boom"))
    with pytest.raises(RuntimeError):
        await runner._handle_message(_event("hello"))
    assert KEY not in runner._running_agents


@pytest.mark.asyncio
@pytest.mark.parametrize("message", ["done by the hook", None])
async def test_hook_that_handles_a_command_stops_it(message):
    """Also when the hook has nothing to say."""
    runner = _make_runner()
    runner.hooks.emit_collect = AsyncMock(
        return_value=[{"decision": "handled", "message": message}]
    )
    assert await runner._handle_message(_event("/status")) == message
    assert runner.calls == []
    runner._handle_message_with_agent.assert_not_called()


@pytest.mark.asyncio
async def test_hook_can_rewrite_one_command_into_another():
    runner = _make_runner()
    runner.hooks.emit_collect = AsyncMock(
        return_value=[{"decision": "rewrite", "command_name": "usage", "raw_args": "now"}]
    )
    await runner._handle_message(_event("/status"))
    assert runner.calls == ["usage"]


@pytest.mark.asyncio
async def test_plain_text_during_a_run_interrupts_it():
    runner = _make_runner()
    agent = _make_busy(runner)
    assert await runner._handle_message(_event("wait, stop that")) is None
    agent.interrupt.assert_called_once_with("wait, stop that")
    runner._handle_message_with_agent.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("command", [c for c in COMMANDS if c not in ("steer", "queue")])
async def test_known_command_is_never_sent_to_the_model(command):
    """A command the gateway lists must be answered by the gateway.

    /steer and /queue carry a message for the agent, so they may reach it.
    """
    runner = _make_runner()
    await runner._handle_message(_event(f"/{command}"))
    runner._handle_message_with_agent.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text, passed_on",
    [
        ("/sessions", "/resume"),
        ("/sessions list", "/resume"),
        ("/sessions LS", "/resume"),
        ("/sessions 2", "/resume 2"),
        ("/sessions my old chat", "/resume my old chat"),
    ],
)
async def test_sessions_lists_or_resumes_like_resume(text, passed_on):
    runner = _make_runner()
    runner._handle_sessions_command = GatewayRunner._handle_sessions_command.__get__(runner)
    seen = []

    async def resume(event):
        seen.append(event.text)
        return "resumed"

    runner._handle_resume_command = resume
    event = _event(text)
    assert await runner._handle_message(event) == "resumed"
    assert seen == [passed_on]
    assert event.text == text
