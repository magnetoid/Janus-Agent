"""What ``GatewayRunner._run_agent`` does around a turn of the agent.

A fake agent runs in the real worker thread and uses the callbacks the gateway
gave it; the adapter records what reaches the chat.
"""

import asyncio
import sys
import threading
import time
import types
from collections import OrderedDict
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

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
    """``await turn(work)`` runs one turn whose agent does ``work(agent)``.

    A dict returned by ``work`` is added to the agent's result.
    """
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
        runner.session_store = SimpleNamespace(
            _entries={},
            _save=Mock(),
            mark_turn_in_flight=Mock(return_value="token"),
            touch_turn_in_flight=Mock(return_value=True),
            end_turn_in_flight=Mock(),
        )
        runner.hooks = SimpleNamespace(loaded_hooks=True, emit=AsyncMock())
        runner.config = SimpleNamespace(
            thread_sessions_per_user=False, group_sessions_per_user=False, stt_enabled=False
        )
        return runner

    async def run(work, *, adapter=None, runner=None, display=None, **kwargs):
        class Agent:
            def __init__(self, **settings):
                self.settings = settings
                self.session_id = settings["session_id"]
                self.tools = []
                self.interrupted_with = []
                self.idle = 0

            def interrupt(self, text=None):
                self.interrupted_with.append(text)

            def get_activity_summary(self):
                return {
                    "api_call_count": 3,
                    "max_iterations": 90,
                    "current_tool": "terminal",
                    "seconds_since_activity": self.idle,
                }

            def run_conversation(self, message, conversation_history=None, task_id=None, **_kwargs):
                self.message = message
                extra = work(self) or {}
                return {"final_response": "done", "messages": [], "api_calls": 1, **extra}

        fake = types.ModuleType("run_agent")
        fake.AIAgent = Agent
        monkeypatch.setitem(sys.modules, "run_agent", fake)
        config["display"].update(display or {})
        run.adapter = adapter or _Adapter()
        run.runner = runner or make_runner(run.adapter)
        source = SessionSource(
            platform=run.adapter.platform, chat_id="c1", chat_type="dm", user_id="u1"
        )
        turn_args = {"message": "hello", "context_prompt": "", "history": [], **kwargs}
        return await run.runner._run_agent(
            source=source, session_id="s1", session_key=KEY, **turn_args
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


@pytest.mark.asyncio
async def test_second_turn_reuses_the_agent_until_its_settings_change(turn):
    """A new agent means a new system prompt, so the prompt cache is lost."""
    runner = turn.make_runner(_Adapter())
    runner._agent_cache, runner._agent_cache_lock = OrderedDict(), threading.Lock()
    agents = []
    for prompt in ("a", "a", "b"):
        await turn(agents.append, runner=runner, adapter=runner.adapters[Platform.TELEGRAM],
                   context_prompt=prompt)
    assert agents[0] is agents[1]
    assert agents[2] is not agents[0]
    assert agents[2].settings["ephemeral_system_prompt"] == "b"


@pytest.mark.asyncio
async def test_answer_to_a_question_returns_to_the_agent(turn):
    from tools import clarify_gateway

    answers = []

    def work(agent):
        asking = threading.Thread(
            target=lambda: answers.append(agent.clarify_callback("Which one?", ["red", "blue"]))
        )
        asking.start()
        assert _wait_for(lambda: turn.adapter.sent)
        pending = clarify_gateway.get_pending_for_session(KEY)
        clarify_gateway.resolve_gateway_clarify(pending.clarify_id, "blue")
        asking.join(5)

    await turn(work)
    assert "Which one?" in turn.adapter.sent[0] and "red" in turn.adapter.sent[0]
    assert answers == ["blue"]


@pytest.mark.asyncio
async def test_question_that_cannot_be_sent_does_not_block(turn):
    from tools import clarify_gateway

    adapter = _Adapter()
    adapter.send_clarify = AsyncMock(return_value=SendResult(success=False, error="down"))
    answers = []
    await turn(lambda agent: answers.append(agent.clarify_callback("Which?", None)), adapter=adapter)
    assert "could not be delivered" in answers[0]
    assert not clarify_gateway.has_pending(KEY)


def _ask_approval(_agent):
    from tools import approval

    approval._gateway_notify_cbs[KEY](
        {"command": "rm -rf build", "description": "deletes files", "request_id": "r1"}
    )


@pytest.mark.asyncio
async def test_approval_is_asked_in_text_and_unregistered_after_the_turn(turn):
    from tools import approval

    await turn(_ask_approval)
    assert "rm -rf build" in turn.adapter.sent[0]
    assert "deletes files" in turn.adapter.sent[0] and "/approve" in turn.adapter.sent[0]
    assert "c1" in turn.adapter._typing_paused
    assert KEY not in approval._gateway_notify_cbs


@pytest.mark.asyncio
@pytest.mark.parametrize("buttons_work", [True, False])
async def test_approval_buttons_are_used_and_text_is_the_fallback(turn, buttons_work):
    asked = []

    class WithButtons(_Adapter):
        async def send_exec_approval(self, **kwargs):
            asked.append(kwargs)
            return SendResult(success=buttons_work, error=None if buttons_work else "no")

    await turn(_ask_approval, adapter=WithButtons())
    assert asked[0]["command"] == "rm -rf build"
    assert asked[0]["session_key"] == KEY
    assert asked[0]["metadata"]["approval_request_id"] == "r1"
    assert len(turn.adapter.sent) == (0 if buttons_work else 1)


@pytest.mark.asyncio
async def test_notices_go_to_the_chat(turn):
    from agent.notices import AgentNotice

    def work(agent):
        agent.notice_callback(AgentNotice(text="credits are low", level="warn"))
        assert _wait_for(lambda: turn.adapter.sent)

    await turn(work)
    assert "credits are low" in turn.adapter.sent[0]


@pytest.mark.asyncio
async def test_background_review_waits_for_the_answer(turn):
    """Its message must not arrive before the answer it reviews."""

    def work(agent):
        agent.background_review_callback("memory updated")
        time.sleep(0.1)
        turn.agent = agent

    await turn(work)
    assert turn.adapter.sent == []
    turn.adapter.pop_post_delivery_callback(KEY)()
    turn.agent.background_review_callback("skill updated")
    for _ in range(50):
        await asyncio.sleep(0.01)
        if len(turn.adapter.sent) == 2:
            break
    assert turn.adapter.sent == ["memory updated", "skill updated"]


@pytest.mark.asyncio
async def test_waiting_notes_are_put_before_the_message_once(turn):
    runner = turn.make_runner(_Adapter())
    runner._pending_model_notes = {KEY: "[model changed]"}
    runner._pending_skills_reload_notes = {KEY: "[skills reloaded]"}
    messages = []
    for _ in range(2):
        await turn(lambda agent: messages.append(agent.message), runner=runner,
                   adapter=runner.adapters[Platform.TELEGRAM])
    assert messages == ["[skills reloaded]\n\n[model changed]\n\nhello", "hello"]


@pytest.mark.asyncio
@pytest.mark.parametrize("resume_pending", [True, False])
async def test_interrupted_turn_is_announced_to_the_model(turn, resume_pending):
    runner = turn.make_runner(_Adapter())
    if resume_pending:
        runner.session_store._entries[KEY] = SimpleNamespace(
            resume_pending=True, resume_reason="restart_timeout", session_id="s1"
        )
    history = [
        {"role": "user", "content": "go"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "t1", "type": "function", "function": {"name": "terminal", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "t1", "content": "ok"},
    ]
    messages = []
    await turn(lambda agent: messages.append(agent.message), runner=runner, history=history,
               adapter=runner.adapters[Platform.TELEGRAM])
    assert messages[0].startswith("[System note: Your previous turn")
    assert ("in this session was interrupted" in messages[0]) is resume_pending
    assert messages[0].endswith("\n\nhello")


@pytest.mark.asyncio
@pytest.mark.parametrize("readable", [True, False])
async def test_images_are_attached_once_and_text_is_the_fallback(turn, tmp_path, readable):
    image = tmp_path / "a.png"
    if readable:
        image.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
    runner = turn.make_runner(_Adapter())
    runner._pending_native_image_paths_by_session = {KEY: [str(image)]}
    messages = []
    for _ in range(2):
        await turn(lambda agent: messages.append(agent.message), runner=runner,
                   adapter=runner.adapters[Platform.TELEGRAM])
    if readable:
        assert {part["type"] for part in messages[0]} == {"text", "image_url"}
    else:
        assert messages[0] == "hello"
    assert messages[1] == "hello"


@pytest.mark.asyncio
async def test_turn_is_marked_as_running_and_the_mark_is_kept_fresh(turn, monkeypatch):
    """After a crash the mark makes the next start continue this turn."""
    monkeypatch.setattr(gateway_runner, "TURN_IN_FLIGHT_HEARTBEAT_S", 0.02)
    runner = turn.make_runner(_Adapter())
    store = runner.session_store

    def work(_agent):
        assert _wait_for(lambda: store.touch_turn_in_flight.call_count >= 2)
        store.end_turn_in_flight.assert_not_called()

    await turn(work, runner=runner, adapter=runner.adapters[Platform.TELEGRAM])
    store.mark_turn_in_flight.assert_called_once_with(KEY)
    store.touch_turn_in_flight.assert_called_with(KEY, "token")
    store.end_turn_in_flight.assert_called_once_with(KEY, "token")


@pytest.mark.asyncio
async def test_mark_is_removed_when_the_agent_fails(turn):
    runner = turn.make_runner(_Adapter())

    def work(_agent):
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        await turn(work, runner=runner, adapter=runner.adapters[Platform.TELEGRAM])
    runner.session_store.end_turn_in_flight.assert_called_once_with(KEY, "token")


def _spoken(path):
    return [
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": path, "type": "function",
             "function": {"name": "text_to_speech", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": path, "content": f"MEDIA:{path}"},
    ]


@pytest.mark.asyncio
async def test_new_audio_is_added_to_the_answer_and_old_audio_is_not(turn):
    """After a compression the old messages cannot be told apart by position."""
    old, new = _spoken("/tmp/old.ogg"), _spoken("/tmp/new.ogg")
    history = [{"role": "user", "content": "x"}, *old, {"role": "assistant", "content": "y"}]
    history.append({"role": "user", "content": "z"})
    result = await turn(lambda _agent: {"messages": [*old, *new]}, history=history)
    assert result["final_response"].count("/tmp/new.ogg") == 1
    assert "/tmp/old.ogg" not in result["final_response"]


@pytest.mark.asyncio
async def test_session_split_by_compression_is_followed(turn):
    runner = turn.make_runner(_Adapter())
    entry = SimpleNamespace(session_id="s1", resume_pending=False)
    runner.session_store._entries[KEY] = entry

    def work(agent):
        agent.session_id = "s2"

    history = [{"role": "user", "content": "x"}, {"role": "assistant", "content": "y"}]
    result = await turn(work, runner=runner, history=history,
                        adapter=runner.adapters[Platform.TELEGRAM])
    assert entry.session_id == "s2"
    runner.session_store._save.assert_called_once()
    assert result["session_id"] == "s2"
    assert result["history_offset"] == 0  # write every message of the compressed session


@pytest.mark.asyncio
async def test_first_answer_gives_the_session_a_title(turn, monkeypatch):
    from agent import title_generator

    calls = []
    monkeypatch.setattr(title_generator, "maybe_auto_title", lambda *a, **k: calls.append((a, k)))
    runner = turn.make_runner(_Adapter())
    runner._session_db = Mock()
    runner._is_telegram_topic_lane = lambda _source: False
    await turn(lambda _agent: None, runner=runner, adapter=runner.adapters[Platform.TELEGRAM])
    (db, session_id, message, answer, _messages), options = calls[0]
    assert (db, session_id, message, answer) == (runner._session_db, "s1", "hello", "done")
    assert "title_callback" not in options


@pytest.mark.asyncio
async def test_missing_credentials_are_reported_without_starting_an_agent(turn):
    runner = turn.make_runner(_Adapter())
    runner._resolve_session_agent_runtime = Mock(side_effect=RuntimeError("no key"))
    ran = []
    result = await turn(ran.append, runner=runner, adapter=runner.adapters[Platform.TELEGRAM])
    assert "no key" in result["final_response"]
    assert ran == []


@pytest.fixture
def quick_polls(monkeypatch):
    """The wait for the agent looks at it every 5 seconds; make that 20 ms."""
    wait = asyncio.wait

    def quick(tasks, *, timeout=None, **kwargs):
        return wait(tasks, timeout=0.02 if timeout == 5.0 else timeout, **kwargs)

    monkeypatch.setattr(asyncio, "wait", quick)


@pytest.mark.asyncio
async def test_idle_agent_is_warned_about_once_then_stopped(turn, quick_polls, monkeypatch):
    monkeypatch.setenv("JANUS_AGENT_TIMEOUT", "120")
    monkeypatch.setenv("JANUS_AGENT_TIMEOUT_WARNING", "60")

    def work(agent):
        agent.idle = 61
        assert _wait_for(lambda: turn.adapter.sent)
        time.sleep(0.1)
        agent.idle = 121
        assert _wait_for(lambda: agent.interrupted_with)

    result = await turn(work)
    assert len(turn.adapter.sent) == 1
    assert "No activity for 1 min" in turn.adapter.sent[0]
    assert result["failed"] is True
    assert "inactive for 2 min" in result["final_response"]
    assert "`terminal`" in result["final_response"] and "3/90" in result["final_response"]


@pytest.mark.asyncio
async def test_without_a_limit_an_idle_agent_is_left_alone(turn, quick_polls, monkeypatch):
    monkeypatch.setenv("JANUS_AGENT_TIMEOUT", "0")

    def work(agent):
        agent.idle = 10**6
        time.sleep(0.2)
        assert agent.interrupted_with == []

    assert (await turn(work))["final_response"] == "done"
    assert turn.adapter.sent == []


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", ["0", "120"])
async def test_interrupt_arrives_even_if_its_watcher_died(turn, quick_polls, monkeypatch, limit):
    monkeypatch.setenv("JANUS_AGENT_TIMEOUT", limit)
    runner = turn.make_runner(_Adapter())
    runner._monitor_for_interrupt = AsyncMock()
    texts = []

    def work(agent):
        turn.adapter._pending_messages[KEY] = MessageEvent(text="change of plan", source=None)
        event = asyncio.Event()
        event.set()
        turn.adapter._active_sessions[KEY] = event
        assert _wait_for(lambda: agent.interrupted_with)
        time.sleep(0.1)
        texts.extend(agent.interrupted_with)
        turn.adapter._pending_messages.clear()

    await turn(work, runner=runner, adapter=runner.adapters[Platform.TELEGRAM])
    assert texts == ["change of plan"]


async def _turns(turn, first_result, *, runner=None, **kwargs):
    """Run a turn whose agent returns ``first_result``; give every message an agent got."""
    runner = runner or turn.make_runner(_Adapter())
    messages = []

    def work(agent):
        messages.append(agent.message)
        if len(messages) > 1:
            return {"final_response": "second"}
        return first_result() if callable(first_result) else first_result

    result = await turn(work, runner=runner, adapter=runner.adapters[Platform.TELEGRAM], **kwargs)
    return messages, result


@pytest.mark.asyncio
async def test_late_steer_becomes_the_next_message(turn):
    messages, result = await _turns(turn, {"pending_steer": "also check the logs"})
    assert messages == ["hello", "also check the logs"]
    assert result["final_response"] == "second"
    assert turn.adapter.sent == ["done"]  # the first answer is not lost


@pytest.mark.asyncio
async def test_interrupting_message_is_next_and_the_cut_off_answer_is_dropped(turn):
    messages, result = await _turns(
        turn, {"interrupted": True, "interrupt_message": "do this instead"}
    )
    assert messages == ["hello", "do this instead"]
    assert result["final_response"] == "second"
    assert turn.adapter.sent == []


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["/new", gateway_runner._INTERRUPT_REASON_TIMEOUT])
async def test_commands_and_stop_reasons_never_reach_the_model(turn, text):
    messages, result = await _turns(turn, {"interrupted": True, "interrupt_message": text})
    assert messages == ["hello"]
    assert result["final_response"] == "done"


def _queue(turn, text="next question"):
    source = SessionSource(platform=Platform.TELEGRAM, chat_id="c1", chat_type="dm", user_id="u1")
    event = MessageEvent(text=text, source=source)
    turn.adapter._pending_messages[KEY] = event
    return event


@pytest.mark.asyncio
async def test_queued_message_runs_after_the_first_answer_is_sent(turn):
    messages, result = await _turns(turn, lambda: _queue(turn) and {})
    assert messages == ["hello", "next question"]
    assert turn.adapter.sent == ["done"]
    assert result["final_response"] == "second"


@pytest.mark.asyncio
async def test_previewed_answer_is_not_sent_again_before_the_next_turn(turn):
    messages, _ = await _turns(turn, lambda: _queue(turn) and {"response_previewed": True})
    assert messages == ["hello", "next question"]
    assert turn.adapter.sent == []


@pytest.mark.asyncio
async def test_queued_message_is_dropped_while_the_gateway_stops(turn):
    runner = turn.make_runner(_Adapter())
    runner._draining = True
    runner._restart_requested = False
    runner._update_runtime_status = Mock()
    messages, _ = await _turns(turn, lambda: _queue(turn) and {}, runner=runner)
    assert messages == ["hello"]


@pytest.mark.asyncio
async def test_too_many_turns_in_a_row_put_the_message_back(turn):
    runner = turn.make_runner(_Adapter())
    messages, result = await _turns(
        turn, lambda: _queue(turn) and {}, runner=runner,
        _interrupt_depth=runner._MAX_INTERRUPT_DEPTH,
    )
    assert messages == ["hello"]
    assert result["final_response"] == "done"
    assert turn.adapter._pending_messages[KEY].text == "next question"


@pytest.mark.asyncio
async def test_next_step_of_a_finished_goal_is_dropped(turn):
    runner = turn.make_runner(_Adapter())
    runner._is_goal_continuation_event = lambda _event: True
    runner._goal_still_active_for_session = lambda _session: False
    messages, result = await _turns(turn, lambda: _queue(turn) and {}, runner=runner)
    assert messages == ["hello"]
    assert result["final_response"] == "done"


@pytest.mark.asyncio
@pytest.mark.parametrize("failed", [False, True])
async def test_agent_on_a_fallback_model_is_not_kept_unless_the_run_failed(turn, failed):
    runner = turn.make_runner(_Adapter())
    runner._evict_cached_agent = Mock()

    def work(agent):
        agent.model = "some/fallback"
        return {"failed": failed}

    await turn(work, runner=runner, adapter=runner.adapters[Platform.TELEGRAM])
    assert runner._evict_cached_agent.called is not failed


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True])
async def test_no_watcher_outlives_the_turn(turn, fails):
    def work(_agent):
        if fails:
            raise RuntimeError("boom")

    try:
        await turn(work)
    except RuntimeError:
        assert fails
    assert asyncio.all_tasks() == {asyncio.current_task()}
    assert KEY not in turn.runner._running_agents
