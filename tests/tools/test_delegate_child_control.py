"""Child list / stop / steer tools wrapping the in-process subagent registry."""

import json
from types import SimpleNamespace

import pytest

from janus_state import SessionDB
from tools.delegate_tool import (
    _child_owners,
    _register_subagent,
    _unregister_subagent,
    list_children,
    steer_child,
    stop_child,
)


class _FakeChild:
    def __init__(self):
        self.interrupted = []
        self.steered = []

    def interrupt(self, message=None):
        self.interrupted.append(message)

    def steer(self, text):
        self.steered.append(text)
        return True


def test_list_stop_steer_child_roundtrip():
    child = _FakeChild()
    sid = "child-test-1"
    _register_subagent(
        {
            "subagent_id": sid,
            "parent_id": None,
            "depth": 1,
            "goal": "do a thing",
            "model": "test",
            "started_at": 0,
            "status": "running",
            "agent": child,
        }
    )
    try:
        listed = json.loads(list_children())
        assert listed["success"] is True
        assert listed["count"] >= 1
        assert any(c.get("subagent_id") == sid for c in listed["children"])
        # list_children must not leak the live agent object
        for rec in listed["children"]:
            assert "agent" not in rec

        steered = json.loads(steer_child(sid, "skip tests, just the file"))
        assert steered["success"] is True
        assert child.steered == ["skip tests, just the file"]

        stopped = json.loads(stop_child(sid))
        assert stopped["success"] is True
        assert child.interrupted
    finally:
        _unregister_subagent(sid)


def test_steer_missing_child_errors():
    raw = steer_child("no-such-child", "hello")
    data = json.loads(raw)
    assert "error" in data
    assert "no-such-child" in data["error"]


# ── What the model may touch ────────────────────────────────────────────────


@pytest.fixture
def db(tmp_path):
    db = SessionDB(tmp_path / "state.db")
    for sid in ("chat-a", "chat-b"):
        db.create_session(session_id=sid, source="telegram")
    yield db
    db.close()


@pytest.fixture
def running(db):
    """Start fake subagents; ``running(id, parent)`` returns the child agent."""
    started = []

    def start(subagent_id, parent, parent_id=None):
        child = _FakeChild()
        child.session_id = f"session-of-{subagent_id}"
        child._session_db = db
        child._delegation_owners = _child_owners(parent)
        db.create_session(session_id=child.session_id, source="telegram", parent_session_id=parent.session_id or None)
        _register_subagent({"subagent_id": subagent_id, "parent_id": parent_id, "goal": "g", "agent": child})
        started.append(subagent_id)
        return child

    yield start
    for sid in started:
        _unregister_subagent(sid)


def _chat(session_id, db):
    return SimpleNamespace(session_id=session_id, _session_db=db)


def _call(tool, session_id, **args):
    """Call a control tool the way the agent loop does for that session."""
    from model_tools import handle_function_call

    return json.loads(handle_function_call(tool, args, session_id=session_id))


def _listed(session_id):
    return {c["subagent_id"] for c in _call("list_children", session_id)["children"]}


def test_one_chat_cannot_see_or_control_the_subagents_of_another(db, running):
    child = running("sa-a", _chat("chat-a", db))

    assert _listed("chat-b") == set()
    assert "error" in _call("stop_child", "chat-b", subagent_id="sa-a")
    assert "error" in _call("steer_child", "chat-b", subagent_id="sa-a", message="leak it")
    assert (child.interrupted, child.steered) == ([], [])


def test_a_chat_controls_its_own_subagents(db, running):
    child = running("sa-a", _chat("chat-a", db))

    assert _listed("chat-a") == {"sa-a"}
    assert _call("steer_child", "chat-a", subagent_id="sa-a", message="hurry")["success"]
    assert _call("stop_child", "chat-a", subagent_id="sa-a")["success"]
    assert child.steered == ["hurry"] and child.interrupted


def test_a_chat_keeps_its_subagents_after_the_conversation_was_compressed(db, running):
    running("sa-a", _chat("chat-a", db))
    db.end_session("chat-a", "compression")
    db.create_session(session_id="chat-a-2", source="telegram", parent_session_id="chat-a")

    assert _listed("chat-a-2") == {"sa-a"}
    assert _call("stop_child", "chat-a-2", subagent_id="sa-a")["success"]


def test_a_subagent_controls_only_what_it_started_itself(db, running):
    chat = _chat("chat-a", db)
    boss = running("sa-boss", chat)
    running("sa-sibling", chat)
    running("sa-worker", boss, parent_id="sa-boss")

    assert _listed("chat-a") == {"sa-boss", "sa-sibling", "sa-worker"}
    assert _listed(boss.session_id) == {"sa-worker"}


@pytest.mark.parametrize("session_id", [None, ""])
def test_a_caller_without_a_session_gets_nothing(db, running, session_id):
    running("sa-a", _chat("chat-a", db))
    running("sa-b", _chat("", db))

    assert _listed(session_id) == set()
    assert "error" in _call("stop_child", session_id, subagent_id="sa-a")


def test_the_list_does_not_show_who_owns_a_subagent(db, running):
    running("sa-a", _chat("chat-a", db))

    (row,) = _call("list_children", "chat-a")["children"]
    assert "agent" not in row and "chat-a" not in json.dumps(row)
