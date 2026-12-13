"""What ``GatewayRunner._run_agent`` does around a turn while the agent works.

A fake agent runs in the real worker thread and uses the callbacks the gateway
gave it; the adapter records what reaches the chat.
"""

import asyncio
import sys
import time
import types
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import gateway.runner as gateway_runner
from gateway.config import Platform, PlatformConfig
from gateway.platforms.base import BasePlatformAdapter, MessageEvent, SendResult
from gateway.session import SessionSource

KEY = "agent:main:telegram:dm:c1"


class _Adapter(BasePlatformAdapter):
    def __init__(self, platform=Platform.TELEGRAM, *, edits_work=True):
        super().__init__(PlatformConfig(enabled=True, token="***"), platform)
        self.sent, self.edits, self.deleted = [], [], []
        self.edits_work = edits_work

    async def connect(self):
        return True

    async def disconnect(self):
        return None

    async def send(self, chat_id, content, reply_to=None, metadata=None):
        self.sent.append(content)
        return SendResult(success=True, message_id=str(len(self.sent)))

    async def edit_message(self, chat_id, message_id, content, **_kwargs):
        if not self.edits_work:
            return SendResult(success=False, error="no edits here")
        self.edits.append((message_id, content))
        return SendResult(success=True, message_id=message_id)

    async def delete_message(self, chat_id, message_id):
        self.deleted.append(str(message_id))
        return True

    async def send_typing(self, chat_id, metadata=None):
        return None

    async def stop_typing(self, chat_id):
        return None

    async def get_chat_info(self, chat_id):
        return {"id": chat_id}


def _wait_for(condition, timeout=5.0):
    """Called in the agent's thread: give the event loop time to act."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def turn(monkeypatch, tmp_path):
    """``await turn(work)`` runs one turn whose agent does ``work(agent)``."""
    monkeypatch.setattr(gateway_runner, "_janus_home", tmp_path)
    monkeypatch.setattr(gateway_runner, "_resolve_runtime_agent_kwargs", lambda: {"api_key": "fake"})
    config = {"display": {"tool_progress": "all"}}
    monkeypatch.setattr(gateway_runner, "_load_gateway_config", lambda: config)

    def make_runner(adapter):
        runner = object.__new__(gateway_runner.GatewayRunner)
        runner.adapters = {adapter.platform: adapter}
        runner._voice_mode = {}
        runner._prefill_messages = []
        runner._ephemeral_system_prompt = ""
        runner._reasoning_config = None
        runner._provider_routing = {}
        runner._fallback_model = None
        runner._session_db = None
        runner._running_agents = {}
        runner._running_agents_ts = {}
        runner._session_run_generation = {}
        runner._draining = False
        runner.hooks = SimpleNamespace(loaded_hooks=True, emit=AsyncMock())
        runner.config = SimpleNamespace(
            thread_sessions_per_user=False, group_sessions_per_user=False, stt_enabled=False
        )
        return runner

    async def run(work, *, adapter=None, runner=None, display=None, **kwargs):
        class Agent:
            def __init__(self, **_kwargs):
                self.tools = []
                self.interrupted_with = []

            def interrupt(self, text=None):
                self.interrupted_with.append(text)

            def get_activity_summary(self):
                return {
                    "api_call_count": 3,
                    "max_iterations": 90,
                    "current_tool": "terminal",
                    "seconds_since_activity": 0,
                }

            def run_conversation(self, message, conversation_history=None, task_id=None, **_kwargs):
                work(self)
                return {"final_response": "done", "messages": [], "api_calls": 1}

        fake = types.ModuleType("run_agent")
        fake.AIAgent = Agent
        monkeypatch.setitem(sys.modules, "run_agent", fake)
        config["display"].update(display or {})
        run.adapter = adapter or _Adapter()
        run.runner = runner or make_runner(run.adapter)
        source = SessionSource(
            platform=run.adapter.platform, chat_id="c1", chat_type="dm", user_id="u1"
        )
        return await run.runner._run_agent(
            message="hello", context_prompt="", history=[], source=source,
            session_id="s1", session_key=KEY, **kwargs,
        )

    run.make_runner = make_runner
    return run


@pytest.mark.asyncio
async def test_agent_is_registered_while_it_runs_and_released_after(turn):
    seen = []

    def work(agent):
        seen.append(_wait_for(lambda: turn.runner._running_agents.get(KEY) is agent))

    result = await turn(work)
    assert result["final_response"] == "done"
    assert seen == [True]
    assert KEY not in turn.runner._running_agents


@pytest.mark.asyncio
async def test_new_message_interrupts_the_agent_and_stays_queued(turn):
    """The watcher only reads the waiting message: taking it there would lose it
    when the agent finishes at the same moment."""
    texts = []

    def work(agent):
        turn.adapter._pending_messages[KEY] = MessageEvent(text="change of plan", source=None)
        event = asyncio.Event()
        event.set()
        turn.adapter._active_sessions[KEY] = event
        assert _wait_for(lambda: agent.interrupted_with)
        texts.extend(agent.interrupted_with)
        assert KEY in turn.adapter._pending_messages
        turn.adapter._pending_messages.clear()  # no second turn in this test

    await turn(work)
    assert texts == ["change of plan"]


@pytest.mark.asyncio
async def test_long_run_reports_in_one_message_that_it_updates(turn, monkeypatch):
    monkeypatch.setenv("JANUS_AGENT_NOTIFY_INTERVAL", "0.05")

    def work(_agent):
        assert _wait_for(lambda: len(turn.adapter.edits) >= 2)

    await turn(work, display={"platforms": {"telegram": {"busy_ack_detail": True}}})
    assert len(turn.adapter.sent) == 1
    assert "Working" in turn.adapter.sent[0]
    assert "terminal" in turn.adapter.sent[0] and "3/90" in turn.adapter.sent[0]
    assert {message_id for message_id, _ in turn.adapter.edits} == {"1"}


@pytest.mark.asyncio
async def test_long_run_sends_again_where_editing_fails(turn, monkeypatch):
    monkeypatch.setenv("JANUS_AGENT_NOTIFY_INTERVAL", "0.05")

    def work(_agent):
        assert _wait_for(lambda: len(turn.adapter.sent) >= 2)

    await turn(work, adapter=_Adapter(edits_work=False))


@pytest.mark.asyncio
async def test_long_run_notices_can_be_switched_off(turn, monkeypatch):
    monkeypatch.setenv("JANUS_AGENT_NOTIFY_INTERVAL", "0.02")
    await turn(lambda _agent: time.sleep(0.3), display={"long_running_notifications": False})
    assert turn.adapter.sent == []


@pytest.mark.asyncio
async def test_status_and_heartbeat_messages_are_removed_after_the_answer(turn, monkeypatch):
    monkeypatch.setenv("JANUS_AGENT_NOTIFY_INTERVAL", "0.05")

    def work(agent):
        agent.status_callback("warn", "context is almost full")
        assert _wait_for(lambda: len(turn.adapter.sent) >= 2)
        time.sleep(0.1)  # let both ids be noted

    await turn(work, display={"platforms": {"telegram": {"cleanup_progress": True}}})
    assert any("context is almost full" in text for text in turn.adapter.sent)

    turn.adapter.pop_post_delivery_callback(KEY)()
    for _ in range(50):
        await asyncio.sleep(0.01)
        if len(turn.adapter.deleted) >= 2:
            break
    assert sorted(turn.adapter.deleted) == ["1", "2"]


@pytest.mark.asyncio
async def test_step_reaches_the_hooks_with_tool_names(turn):
    def work(agent):
        agent.step_callback(4, [{"name": "terminal", "result": "ok"}, "read_file"])
        assert _wait_for(lambda: turn.runner.hooks.emit.await_count)

    await turn(work)
    name, data = turn.runner.hooks.emit.await_args.args
    assert name == "agent:step"
    assert data["iteration"] == 4
    assert data["tool_names"] == ["terminal", "read_file"]
    assert data["session_id"] == "s1"


@pytest.mark.asyncio
async def test_a_run_that_was_replaced_stays_silent(turn):
    """/stop or /new raised the generation: the old agent may still be working,
    but nothing it reports may reach the chat, and it may not take the slot."""
    runner = turn.make_runner(_Adapter())
    runner._session_run_generation[KEY] = 2
    registered = []

    def work(agent):
        agent.status_callback("warn", "from the old run")
        agent.step_callback(1, ["terminal"])
        agent.tool_progress_callback("tool.started", "terminal", "pwd", {})
        time.sleep(0.3)
        registered.append(runner._running_agents.get(KEY))

    adapter = runner.adapters[Platform.TELEGRAM]
    await turn(work, adapter=adapter, runner=runner, run_generation=1)
    assert adapter.sent == []
    runner.hooks.emit.assert_not_called()
    assert registered == [None]


@pytest.mark.asyncio
async def test_voice_channel_gets_one_spoken_acknowledgement(turn):
    adapter = _Adapter(Platform.DISCORD)
    adapter._voice_text_channels = {77: "c1", 88: "elsewhere"}
    adapter.voice_mixer_active = lambda guild: True
    adapter.play_ack_in_voice = AsyncMock()

    def work(agent):
        agent.tool_start_callback("1", "terminal", {})
        agent.tool_start_callback("2", "terminal", {})
        assert _wait_for(lambda: adapter.play_ack_in_voice.await_count)

    await turn(work, adapter=adapter)
    adapter.play_ack_in_voice.assert_awaited_once_with(77)


@pytest.mark.asyncio
async def test_repeated_tool_call_is_counted_not_repeated(turn):
    def work(agent):
        for _ in range(3):
            agent.tool_progress_callback("tool.started", "terminal", "pwd", {})
        assert _wait_for(lambda: turn.adapter.sent)
        time.sleep(0.4)

    await turn(work)
    shown = turn.adapter.edits[-1][1] if turn.adapter.edits else turn.adapter.sent[-1]
    assert shown.count("pwd") == 1
    assert "×3" in shown
