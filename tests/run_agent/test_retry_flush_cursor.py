"""Why a transcript cut (gateway /retry) must reset the agent's flush cursor.

``_flush_messages_to_session_db`` skips everything below
``_last_flushed_db_idx``. After a turn that wrote four messages the cursor is
4. If the transcript is then cut to two messages and the turn is retried on
the same agent, the retried user message and the first reply sit at indexes
2 and 3, below the cursor, and are never written.
"""

import os
from unittest.mock import patch

import pytest


@pytest.fixture
def agent_and_db(tmp_path):
    from janus_state import SessionDB
    from run_agent import AIAgent

    db = SessionDB(db_path=tmp_path / "state.db")
    db.create_session(session_id="s1", source="telegram")
    with patch.dict(os.environ, {"OPENROUTER_API_KEY": "test-key"}):
        agent = AIAgent(
            api_key="test-key",
            base_url="https://openrouter.ai/api/v1",
            model="test/model",
            quiet_mode=True,
            session_db=db,
            session_id="s1",
            skip_context_files=True,
            skip_memory=True,
        )
    first = [
        {"role": "user", "content": "first question"},
        {"role": "assistant", "content": "first answer"},
    ]
    turn = first + [
        {"role": "user", "content": "retry me"},
        {"role": "assistant", "content": "old answer"},
    ]
    agent._flush_messages_to_session_db(first, [])
    agent._flush_messages_to_session_db(turn, first)
    # The gateway's /retry: cut the transcript back to before the last user turn.
    db.replace_messages("s1", first)
    retried = first + [
        {"role": "user", "content": "retry me"},
        {"role": "assistant", "content": "new answer"},
    ]
    return agent, db, first, retried


def _contents(db):
    return [m["content"] for m in db.get_messages_as_conversation("s1")]


def test_stale_cursor_drops_the_retried_exchange(agent_and_db):
    agent, db, first, retried = agent_and_db

    agent._flush_messages_to_session_db(retried, first)

    assert _contents(db) == ["first question", "first answer"]


def test_reset_cursor_writes_the_retried_exchange(agent_and_db):
    agent, db, first, retried = agent_and_db

    agent._last_flushed_db_idx = 0
    agent._flush_messages_to_session_db(retried, first)

    assert _contents(db) == ["first question", "first answer", "retry me", "new answer"]
