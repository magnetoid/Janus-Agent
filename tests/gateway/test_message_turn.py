"""``GatewayRunner._handle_message_with_agent``: from a message to its saved turn.

The session store and its database are real, the agent run is faked, and an
adapter records what reaches the chat.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import gateway.runner as gateway_runner
from gateway.config import GatewayConfig, Platform, PlatformConfig
from gateway.platforms.base import MessageEvent, SendResult
from gateway.session import SessionSource, SessionStore


class _Adapter:
    def __init__(self):
        self.sent = []
        self.stop_typing = AsyncMock()

    async def send(self, chat_id, content, reply_to=None, metadata=None):
        self.sent.append(content)
        return SendResult(success=True, message_id=str(len(self.sent)))


@pytest.fixture
def chat(monkeypatch, tmp_path):
    """``await chat("text", result)`` handles one message; ``result`` is the agent's."""
    monkeypatch.setattr(gateway_runner, "_janus_home", tmp_path)
    settings = {}
    monkeypatch.setattr(gateway_runner, "_load_gateway_config", lambda: settings)
    monkeypatch.setenv("TELEGRAM_HOME_CHANNEL", "c1")

    config = GatewayConfig(platforms={Platform.TELEGRAM: PlatformConfig(enabled=True, token="***")})
    runner = object.__new__(gateway_runner.GatewayRunner)
    runner.config = config
    runner.session_store = SessionStore(tmp_path / "sessions", config)
    runner._session_db = None
    runner.hooks = SimpleNamespace(emit=AsyncMock(), loaded_hooks=False)
    runner._voice_mode = {}
    runner._session_model_overrides = {}
    runner._session_reasoning_overrides = {}
    runner._pending_model_notes = {}
    runner._session_run_generation = {}
    runner._evict_cached_agent = Mock()

    async def run(text, result=None, *, platform=Platform.TELEGRAM, **event):
        source = SessionSource(platform=platform, chat_id="c1", chat_type="dm", user_id="u1")
        run.source = source
        run.key = runner.session_store._generate_session_key(source)
        runner.adapters = {platform: run.adapter}

        async def agent(**kwargs):
            run.given = kwargs
            if isinstance(result, Exception):
                raise result
            done = result(kwargs) if callable(result) else result
            return {"final_response": "answer", "messages": [], "api_calls": 1, **(done or {})}

        runner._run_agent = agent
        message = MessageEvent(text=text, source=source, message_id="m1", **event)
        generation = runner._session_run_generation.get(run.key, 0)
        return await runner._handle_message_with_agent(message, source, run.key, generation)

    def saved():
        entry = runner.session_store._entries[run.key]
        rows = runner.session_store.load_transcript(entry.session_id)
        return [(row["role"], row["content"]) for row in rows if row["role"] != "session_meta"]

    run.adapter, run.runner, run.settings, run.saved = _Adapter(), runner, settings, saved
    run.entry = lambda: runner.session_store._entries[run.key]
    run.hooks = lambda: [call.args[0] for call in runner.hooks.emit.await_args_list]
    return run


def _turn_messages(kwargs, *new):
    """What the agent returns: the history it got plus the messages of this turn."""
    return {"messages": [*kwargs["history"], *new], "history_offset": len(kwargs["history"])}


@pytest.mark.asyncio
async def test_turn_is_saved_and_the_next_one_gets_it_as_history(chat):
    assert await chat("hello") == "answer"
    assert chat.saved() == [("user", "hello"), ("assistant", "answer")]
    assert chat.hooks() == ["session:start", "agent:start", "agent:end"]
    chat.adapter.stop_typing.assert_awaited_once_with("c1")

    await chat("again")
    history = [(m["role"], m["content"]) for m in chat.given["history"] if m["role"] != "session_meta"]
    assert history == [("user", "hello"), ("assistant", "answer")]
    assert chat.hooks().count("session:start") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("agent_saves", [False, True])
async def test_tool_messages_are_saved_unless_the_agent_already_did(chat, agent_saves):
    if agent_saves:
        chat.runner._session_db = Mock()
    new = [
        {"role": "system", "content": "prompt"},
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "t1"}]},
        {"role": "tool", "tool_call_id": "t1", "content": "ok"},
        {"role": "assistant", "content": "answer"},
    ]
    chat.runner.session_store.append_to_transcript = append = Mock()
    await chat("hello", lambda kwargs: _turn_messages(kwargs, *new))
    turn = [call for call in append.call_args_list if call.args[1]["role"] != "session_meta"]
    assert [call.args[1]["role"] for call in turn] == ["user", "assistant", "tool", "assistant"]
    assert {call.kwargs["skip_db"] for call in turn} == {agent_saves}
    assert [call.args[1].get("message_id") for call in turn] == ["m1", None, None, None]


@pytest.mark.asyncio
async def test_question_survives_a_passing_failure(chat):
    reply = await chat("hello", {"final_response": "", "failed": True, "error": "429 rate limit"})
    assert "429 rate limit" in reply
    assert chat.saved() == [("user", "hello")]


@pytest.mark.asyncio
async def test_too_large_session_is_not_made_larger(chat):
    reply = await chat("hello", {"final_response": "", "failed": True, "error": "prompt is too long"})
    assert "too large" in reply
    assert chat.saved() == []


@pytest.mark.asyncio
async def test_session_that_cannot_be_compressed_starts_over(chat):
    await chat("hello")
    old = chat.entry().session_id
    chat.runner._session_model_overrides[chat.key] = {"model": "x"}
    reply = await chat(
        "again",
        {"final_response": "", "failed": True, "error": "context length", "compression_exhausted": True},
    )
    assert "Session auto-reset" in reply
    assert chat.entry().session_id != old
    assert chat.key not in chat.runner._session_model_overrides
    chat.runner._evict_cached_agent.assert_called_with(chat.key)


@pytest.mark.asyncio
async def test_compressed_session_is_followed(chat):
    def compressed(_kwargs):
        chat.runner.session_store._db.create_session("s2", "telegram")
        return {"session_id": "s2"}

    await chat("hello", compressed)
    assert chat.entry().session_id == "s2"
    assert chat.saved() == [("user", "hello"), ("assistant", "answer")]


@pytest.mark.asyncio
async def test_prompt_size_is_kept_for_the_next_turn(chat):
    await chat("hello", {"last_prompt_tokens": 1234})
    assert chat.entry().last_prompt_tokens == 1234


@pytest.mark.asyncio
async def test_result_of_a_replaced_run_is_dropped(chat):
    def replaced(_kwargs):
        chat.runner._session_run_generation[chat.key] = 5

    assert await chat("hello", replaced) is None
    assert chat.saved() == []
    assert "agent:end" not in chat.hooks()


@pytest.mark.asyncio
async def test_empty_marker_is_explained(chat):
    assert "returned no response" in await chat("hello", {"final_response": "(empty)"})


@pytest.mark.asyncio
async def test_long_reasoning_is_shown_cut(chat):
    chat.settings["display"] = {"show_reasoning": True}
    thoughts = "\n".join(f"step {n}" for n in range(20))
    reply = await chat("hello", {"last_reasoning": thoughts})
    assert "step 14" in reply and "step 15" not in reply and "5 more lines" in reply
    assert reply.endswith("answer")


@pytest.mark.asyncio
@pytest.mark.parametrize("streamed", [False, True])
async def test_footer_ends_the_answer_or_follows_a_streamed_one(chat, streamed):
    chat.settings["display"] = {"runtime_footer": {"enabled": True, "fields": ["model"]}}
    chat.runner._deliver_media_from_response = AsyncMock()
    reply = await chat("hello", {"model": "some/model-x", "already_sent": streamed})
    if streamed:
        assert reply is None
        assert len(chat.adapter.sent) == 1 and "model-x" in chat.adapter.sent[0]
        assert chat.runner._deliver_media_from_response.await_args.args[0] == "answer"
    else:
        assert reply.startswith("answer\n\n") and "model-x" in reply
        assert chat.adapter.sent == []


@pytest.mark.asyncio
async def test_error_after_a_partly_streamed_answer_is_still_sent(chat):
    reply = await chat(
        "hello", {"final_response": "", "already_sent": True, "failed": True, "error": "timeout"}
    )
    assert "timeout" in reply


@pytest.mark.asyncio
@pytest.mark.parametrize("wanted", [False, True])
async def test_voice_reply_is_sent_when_wanted(chat, wanted):
    chat.runner._should_send_voice_reply = Mock(return_value=wanted)
    chat.runner._send_voice_reply = AsyncMock()
    assert await chat("hello") == "answer"
    assert chat.runner._send_voice_reply.await_count == int(wanted)


@pytest.mark.asyncio
async def test_process_events_are_taken_up_after_the_turn(chat, monkeypatch):
    from tools.process_registry import process_registry

    monkeypatch.setattr(process_registry, "pending_watchers", [{"id": "w1"}])
    chat.runner._run_process_watcher = AsyncMock()
    chat.runner._inject_watch_notification = AsyncMock()
    monkeypatch.setattr(
        gateway_runner, "_format_gateway_process_notification", lambda evt: f"saw {evt['type']}"
    )
    while not process_registry.completion_queue.empty():
        process_registry.completion_queue.get_nowait()
    process_registry.completion_queue.put({"type": "watch_match"})
    process_registry.completion_queue.put({"type": "completion"})

    await chat("hello")
    await asyncio.sleep(0)
    chat.runner._run_process_watcher.assert_called_once_with({"id": "w1"})
    assert process_registry.pending_watchers == []
    assert [c.args[0] for c in chat.runner._inject_watch_notification.await_args_list] == [
        "saw watch_match"
    ]


# ── when the agent raises ────────────────────────────────────────────────


class _ApiError(Exception):
    def __init__(self, status_code, body=None):
        super().__init__("api said no")
        self.status_code = status_code
        self.response = SimpleNamespace(json=lambda: {"error": body}) if body is not None else None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "hint"),
    [
        (RuntimeError("boom"), "boom"),
        (_ApiError(401), "Check your API key"),
        (_ApiError(402), "quota is exhausted"),
        (_ApiError(429), "rate-limited"),
        (_ApiError(429, {"type": "usage_limit_reached", "resets_in_seconds": 5400}), "resets in ~2h"),
        (_ApiError(429, {"type": "usage_limit_reached"}), "wait until it resets"),
        (_ApiError(529), "overloaded"),
        (_ApiError(400), "rejected by the API"),
        (_ApiError(500), "encountered an error"),
    ],
)
async def test_error_is_explained_and_the_question_is_kept(chat, error, hint):
    reply = await chat("hello", error)
    assert hint in reply and type(error).__name__ in reply
    assert chat.saved() == [("user", "hello")]
    chat.adapter.stop_typing.assert_awaited_once_with("c1")


@pytest.mark.asyncio
async def test_question_the_agent_saved_before_it_failed_is_not_saved_twice(chat):
    def fail(kwargs):
        chat.runner.session_store.append_to_transcript(
            kwargs["session_id"], {"role": "user", "content": kwargs["message"]}
        )
        raise RuntimeError("boom")

    await chat("hello", fail)
    assert chat.saved() == [("user", "hello")]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 500])
async def test_error_with_a_long_history_means_the_session_is_too_large(chat, status):
    await chat("hello")
    for n in range(60):
        chat.runner.session_store.append_to_transcript(
            chat.entry().session_id, {"role": ("user", "assistant")[n % 2], "content": str(n)}
        )
    chat.settings["compression"] = {"enabled": False}
    assert "Session too large" in await chat("again", _ApiError(status))


@pytest.mark.asyncio
@pytest.mark.parametrize("result", [None, RuntimeError("boom")])
async def test_session_context_is_set_for_the_turn_only(chat, result):
    tokens = object()
    chat.runner._set_session_env = Mock(return_value=tokens)
    chat.runner._clear_session_env = Mock()
    await chat("hello", result)
    chat.runner._clear_session_env.assert_called_once_with(tokens)


# ── before the agent runs ────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reason", "active", "told", "note"),
    [
        ("suspended", False, "stopped or interrupted", "stopped and suspended"),
        ("daily", True, "daily schedule at 4:00", "daily schedule"),
        ("idle", True, "inactive for 24h", "due to inactivity"),
        ("idle", False, None, "due to inactivity"),
    ],
)
async def test_automatic_reset_is_a_clean_start(chat, reason, active, told, note):
    """The model always hears about it; the user only if there was something to lose."""
    await chat("hello")
    key, runner = chat.key, chat.runner
    entry = chat.entry()
    entry.was_auto_reset, entry.auto_reset_reason, entry.reset_had_activity = True, reason, active
    runner._session_model_overrides[key] = {"model": "x"}
    runner._pending_model_notes[key] = "switched"
    await chat("again")
    assert note in chat.given["context_prompt"]
    assert key not in runner._session_model_overrides and key not in runner._pending_model_notes
    assert [told in text for text in chat.adapter.sent] == ([True] if told else [])

    chat.adapter.sent.clear()
    await chat("third")
    assert "[System note" not in chat.given["context_prompt"]
    assert chat.adapter.sent == []


@pytest.mark.asyncio
async def test_bound_skills_are_loaded_in_the_first_message_only(chat, monkeypatch):
    from agent import skill_commands

    monkeypatch.setattr(
        skill_commands, "_load_skill_payload",
        lambda name, task_id=None: None if name == "gone" else ({"name": name}, None, name),
    )
    monkeypatch.setattr(
        skill_commands, "_build_skill_message", lambda skill, _dir, _note: f"<{skill['name']}>"
    )
    await chat("hello", auto_skill=["one", "gone", "two"])
    assert chat.given["message"] == "<one>\n\n<two>\n\nhello"
    await chat("again", auto_skill="one")
    assert chat.given["message"] == "again"


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["ask", "off"])
async def test_very_first_message_gets_one_introduction(chat, mode):
    from agent.onboarding import profile_build_directive

    chat.settings["onboarding"] = {"profile_build": mode}
    chat.runner.session_store.has_any_sessions = lambda: False
    await chat("hello")
    prompt = chat.given["context_prompt"]
    assert (profile_build_directive() in prompt) is (mode == "ask")
    assert ("Keep the introduction concise" in prompt) is (mode == "off")


@pytest.mark.asyncio
async def test_missing_home_channel_is_mentioned_once(chat, monkeypatch):
    monkeypatch.delenv("TELEGRAM_HOME_CHANNEL")
    await chat("hello")
    assert len(chat.adapter.sent) == 1 and "/sethome" in chat.adapter.sent[0]
    await chat("again")
    assert len(chat.adapter.sent) == 1


@pytest.mark.asyncio
async def test_voice_channel_state_reaches_the_prompt(chat, monkeypatch):
    monkeypatch.setenv("DISCORD_HOME_CHANNEL", "c1")
    chat.runner._get_guild_id = lambda _event: 7
    chat.adapter.get_voice_channel_context = lambda guild: f"voice in {guild}"
    await chat("hello", platform=Platform.DISCORD)
    assert chat.given["context_prompt"].endswith("voice in 7")


@pytest.mark.asyncio
async def test_message_that_needs_no_answer_does_not_start_the_agent(chat):
    chat.runner._prepare_inbound_message_text = AsyncMock(return_value=None)
    assert await chat("hello") is None
    assert not hasattr(chat, "given")
    assert chat.saved() == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("last_size", "compressed"), [(800, False), (900, True)])
async def test_full_history_is_compressed_first(chat, monkeypatch, last_size, compressed):
    """Full means 85% of the size the custom provider gives for this model."""
    import sys
    import types

    from agent import model_metadata

    class Agent:
        def __init__(self, session_id, **_kwargs):
            self.session_id = session_id

        def _compress_context(self, *_args, **_kwargs):
            return [{"role": "user", "content": "summary"}], None

    fake = types.ModuleType("run_agent")
    fake.AIAgent = Agent
    monkeypatch.setitem(sys.modules, "run_agent", fake)
    monkeypatch.setattr(
        model_metadata, "get_model_context_length",
        lambda _model, *, config_context_length, **_kwargs: config_context_length,
    )
    url = "http://localhost:1/v1"
    chat.settings["custom_providers"] = [
        {"name": "mine", "base_url": url, "models": {"m": {"context_length": 1000}}}
    ]
    chat.runner._resolve_session_agent_runtime = lambda **_kwargs: (
        "m", {"base_url": url, "api_key": "k", "provider": "custom"}
    )
    for text in ("one", "two"):
        await chat(text, {"last_prompt_tokens": last_size})
    await chat("three")
    given = [m["content"] for m in chat.given["history"] if m["role"] != "session_meta"]
    assert given == (["summary"] if compressed else ["one", "answer", "two", "answer"])


@pytest.mark.asyncio
async def test_message_without_its_topic_goes_to_the_recovered_one(chat):
    chat.runner._recover_telegram_topic_thread_id = lambda _source: "55"
    await chat("hello")
    assert chat.given["source"].thread_id == "55"


@pytest.mark.asyncio
@pytest.mark.parametrize("talked", [True, False])
async def test_idle_reset_is_announced_only_if_there_was_a_conversation(chat, talked):
    from datetime import timedelta

    if talked:
        await chat("hello", {"last_prompt_tokens": 1234})
    else:
        chat.runner._prepare_inbound_message_text = AsyncMock(return_value=None)
        await chat("hello")
        del chat.runner._prepare_inbound_message_text
    chat.entry().updated_at -= timedelta(days=3)
    await chat("again")
    assert ["automatically reset" in text for text in chat.adapter.sent] == [True] * talked


@pytest.mark.asyncio
@pytest.mark.parametrize("raised", [True, False])
async def test_too_large_session_names_a_command_that_exists(chat, raised):
    import re

    from janus_cli.commands import resolve_command

    await chat("hello")
    for n in range(60):
        chat.runner.session_store.append_to_transcript(
            chat.entry().session_id, {"role": ("user", "assistant")[n % 2], "content": str(n)}
        )
    chat.settings["compression"] = {"enabled": False}
    failed = {"final_response": "", "failed": True, "error": "400 bad request"}
    reply = await chat("again", _ApiError(400) if raised else failed)
    named = re.findall(r"/(\w+)", reply)
    assert named and all(resolve_command(name) for name in named)
