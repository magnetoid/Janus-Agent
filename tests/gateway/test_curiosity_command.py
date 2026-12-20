"""Gateway /curiosity: switches only this chat's conversation."""
from types import SimpleNamespace

import pytest

import gateway.run as gateway_run
import gateway.runner as gateway_runner
from agent.curiosity_state import is_on
from gateway.config import Platform
from gateway.platforms.base import MessageEvent
from gateway.session import SessionSource
from janus_state import SessionDB


def _event(chat_id: str, text: str) -> MessageEvent:
    source = SessionSource(platform=Platform.TELEGRAM, user_id=f"u-{chat_id}",
                           chat_id=chat_id, user_name="tester", chat_type="dm")
    return MessageEvent(text=text, source=source)


@pytest.fixture
def runner(tmp_path, monkeypatch):
    monkeypatch.setattr(gateway_runner, "_load_gateway_config", lambda: {})
    r = object.__new__(gateway_run.GatewayRunner)
    r.config = None
    r._session_db = SessionDB(db_path=tmp_path / "state.db")
    r.session_store = SimpleNamespace(_entries={})
    return r


def _bind(runner, chat_id: str, session_id: str) -> None:
    runner._session_db.create_session(session_id, "telegram")
    key = runner._session_key_for_source(_event(chat_id, "").source)
    runner.session_store._entries[key] = SimpleNamespace(session_id=session_id)


@pytest.mark.asyncio
async def test_on_switches_only_this_chat(runner):
    _bind(runner, "a", "sa")
    _bind(runner, "b", "sb")
    reply = await runner._handle_curiosity_command(_event("a", "/curiosity on"))
    assert reply == "Curiosity mode is on for this conversation."
    assert is_on(runner._session_db, "sa") is True
    assert is_on(runner._session_db, "sb") is False


@pytest.mark.asyncio
async def test_no_conversation_yet(runner):
    reply = await runner._handle_curiosity_command(_event("c", "/curiosity on"))
    assert reply == "Send a message first, then switch curiosity mode on."


@pytest.mark.asyncio
async def test_status(runner):
    _bind(runner, "a", "sa")
    reply = await runner._handle_curiosity_command(_event("a", "/curiosity"))
    assert reply.startswith("Curiosity mode: off.")
