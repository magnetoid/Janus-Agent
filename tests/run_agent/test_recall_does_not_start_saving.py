"""Looking things up in the session database must not make an agent save to it.

The background review borrows its parent's session id and is built without a
database, so that nothing it says lands in the parent's conversation.
"""

import pytest

from janus_state import SessionDB
from run_agent import AIAgent

HISTORY = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}]


@pytest.fixture
def chat(tmp_path, monkeypatch):
    monkeypatch.setattr("janus_state.DEFAULT_DB_PATH", tmp_path / "state.db")
    db = SessionDB()
    db.create_session(session_id="chat", source="telegram", model="m")
    for message in HISTORY:
        db.append_message(session_id="chat", **message)
    yield db
    db.close()


def _agent(**more):
    return AIAgent(
        api_key="test-key", base_url="https://openrouter.ai/api/v1", model="test/model",
        quiet_mode=True, session_id="chat", skip_context_files=True, skip_memory=True, **more)


def _contents(db):
    return [row["content"] for row in db.get_messages("chat")]


def test_an_agent_without_a_database_can_look_things_up_but_saves_nothing(chat):
    agent = _agent()
    recall = agent._get_session_db_for_recall()
    assert len(recall.get_messages("chat")) == 2

    agent._persist_session([*HISTORY, {"role": "user", "content": "Review the conversation above"}], HISTORY)
    assert _contents(chat) == ["hi", "hello"]
    assert agent._get_session_db_for_recall() is recall
    agent.close()


def test_an_agent_with_a_database_looks_things_up_in_it_and_saves(chat):
    agent = _agent(session_db=chat)
    assert agent._get_session_db_for_recall() is chat

    agent._persist_session([*HISTORY, {"role": "user", "content": "more"}], HISTORY)
    agent.close()
    assert _contents(chat) == ["hi", "hello", "more"]  # and it is still open
