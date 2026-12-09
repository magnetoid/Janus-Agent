"""`delegate_task(resume=...)`: a background child cut off by a restart carries on."""
import json
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import tools.delegate_tool as delegate_tool
from agent import background_delegation as bg
from agent.background_delegation import BackgroundDelegationManager, format_delegation_notification
from janus_state import SessionDB

DEAD_PID = 4242


@pytest.fixture()
def db(tmp_path):
    session_db = SessionDB(db_path=tmp_path / "state.db")
    yield session_db
    for thread in threading.enumerate():
        if thread.name.startswith("bg-delegation"):
            thread.join(timeout=5)
    session_db.close()


@pytest.fixture()
def events():
    return []


@pytest.fixture()
def manager(db, events, monkeypatch):
    mgr = BackgroundDelegationManager(db=db, sink=events.append, poll_interval=0.02, max_running=1)
    monkeypatch.setattr(bg, "get_manager", lambda *a, **k: mgr)
    return mgr


@pytest.fixture(autouse=True)
def built(monkeypatch):
    """Fake child construction and run; records what each was given."""
    calls = []

    def _build(task_index, **kwargs):
        child = MagicMock()
        child.session_id = kwargs.get("resume_session_id") or f"child-{len(calls)}"
        calls.append(SimpleNamespace(child=child, **kwargs))
        return child

    monkeypatch.setattr(delegate_tool, "_build_child_agent", _build)
    monkeypatch.setattr(delegate_tool, "_run_single_child",
                        lambda *a, **k: {"status": "completed", "summary": "done"})
    monkeypatch.setattr(delegate_tool, "_load_config", lambda: {"background": {"enabled": True}})
    monkeypatch.setattr("agent.autonomy_guard.blocked_reason", lambda *a, **k: None)
    return calls


def _parent(session_id="parent-1"):
    parent = MagicMock()
    parent.session_id = session_id
    parent._delegate_depth = 0
    parent._active_children = []
    parent._active_children_lock = threading.Lock()
    parent.session_estimated_cost_usd = 0.0
    return parent


def _lose(db, *, spec=None, transcript=True, **overrides):
    """A delegation whose process is gone."""
    kwargs = dict(goal="scan the repo", parent_session_id="parent-1", child_session_id="old-child",
                  pid=DEAD_PID, spec={"toolsets": ["file"], "context": "ctx", **(spec or {})})
    kwargs.update(overrides)
    did = db.create_delegation(**kwargs)
    if transcript:
        db.create_session("old-child", source="cli")
        db.append_message("old-child", "user", "scan the repo")
        db.append_message("old-child", "assistant", "half done")
    db.orphan_delegations(pids=[DEAD_PID])
    return did


def _resume(did, parent=None, **kw):
    return json.loads(delegate_tool.delegate_task(resume=did, parent_agent=parent or _parent(), **kw))


def _wait(pred):
    deadline = time.time() + 5
    while time.time() < deadline:
        if pred():
            return True
        time.sleep(0.01)
    return False


def test_it_continues_its_own_conversation_under_the_same_id(manager, db, built, events):
    did = _lose(db)
    out = _resume(did)
    assert [h["id"] for h in out["delegations"]] == [did]
    call = built[0]
    assert call.resume_session_id == "old-child"
    assert [m["content"] for m in call.child._resume_history] == ["scan the repo", "half done"]
    assert _wait(lambda: events)
    assert events[0]["type"] == "delegation_complete" and events[0]["delegation_id"] == did
    assert db.get_delegation(did)["status"] == "completed"


def test_it_keeps_the_tools_and_context_it_was_started_with(manager, db, built):
    _resume(_lose(db, spec={"done_when": ["make test"]}))
    call = built[0]
    assert (call.goal, call.toolsets, call.context) == ("scan the repo", ["file"], "ctx")
    assert [c.text for c in call.child._completion_criteria] == ["make test"]


def test_a_started_child_records_what_a_resume_needs(manager, db, built):
    out = json.loads(delegate_tool.delegate_task(
        goal="g", context="c", toolsets=["web"], done_when=["true"], background=True,
        parent_agent=_parent()))
    spec = db.get_delegation(out["delegations"][0]["id"])["spec"]
    assert (spec["context"], spec["toolsets"], spec["done_when"]) == ("c", ["web"], ["true"])
    assert spec["worktree"] is False and spec["acp"] is False


def test_the_conversation_is_followed_across_a_compression(manager, db, built):
    did = _lose(db)
    db.end_session("old-child", "compression")
    db.create_session("newer-child", source="cli", parent_session_id="old-child")
    db.append_message("newer-child", "user", "summary so far")
    _resume(did)
    assert built[0].resume_session_id == "newer-child"


@pytest.mark.parametrize("change,why", [
    (dict(spec={"worktree": True}), "worktree"),
    (dict(spec={"acp": True}), "ACP"),
])
def test_children_that_cannot_continue_are_refused(manager, db, built, change, why):
    out = _resume(_lose(db, **change))
    assert why in out["error"] and not built


def test_a_row_from_before_this_feature_is_refused(manager, db, built):
    did = db.create_delegation(goal="g", parent_session_id="parent-1", pid=DEAD_PID)
    db.orphan_delegations(pids=[DEAD_PID])
    assert "before resuming" in _resume(did)["error"] and not built


def test_a_stopped_child_stays_stopped(manager, db, built):
    did = db.create_delegation(goal="g", parent_session_id="parent-1", pid=DEAD_PID, spec={})
    db.request_delegation_stop(did)
    db.orphan_delegations(pids=[DEAD_PID])
    assert "asked to stop" in _resume(did)["error"] and not built


def test_a_running_or_finished_child_is_refused(manager, db, built):
    did = db.create_delegation(goal="g", parent_session_id="parent-1", pid=1, spec={})
    assert "running" in _resume(did)["error"]
    db.finish_delegation(did, status="completed")
    assert "completed" in _resume(did)["error"] and not built


def test_another_conversation_cannot_take_it(manager, db, built):
    assert "No background delegation" in _resume(_lose(db), _parent("stranger"))["error"]
    assert not built


def test_the_parents_continuation_after_compression_can(manager, db, built):
    db.create_session("parent-1", source="cli")
    db.end_session("parent-1", "compression")
    db.create_session("parent-2", source="cli", parent_session_id="parent-1")
    assert _resume(_lose(db), _parent("parent-2"))["background"] is True


def test_it_cannot_be_resumed_for_ever(manager, db, built):
    did = _lose(db)
    for _ in range(bg.MAX_RESUMES):
        assert db.restart_delegation(did, pid=DEAD_PID, max_resumes=bg.MAX_RESUMES)
        db.orphan_delegations(pids=[DEAD_PID])
    assert "already resumed" in _resume(did)["error"] and not built


def test_only_one_caller_wins(db):
    did = _lose(db)
    assert db.restart_delegation(did, pid=1, max_resumes=3) is True
    assert db.restart_delegation(did, pid=2, max_resumes=3) is False
    assert db.get_delegation(did)["pid"] == 1


def test_the_running_cap_leaves_it_resumable(manager, db, built):
    manager._running["busy"] = {"id": "busy", "stop_sent": True}
    did = _lose(db)
    assert "max_running" in _resume(did)["error"]
    assert db.get_delegation(did)["status"] == "orphaned"
    manager._running.clear()


def test_resume_takes_no_new_goal_and_needs_background_on(manager, db, built, monkeypatch):
    did = _lose(db)
    assert "on its own" in _resume(did, goal="something else")["error"]
    monkeypatch.setattr(delegate_tool, "_load_config", lambda: {"background": {"enabled": False}})
    assert "disabled" in _resume(did)["error"] and not built


def test_the_lost_notice_says_how_to_resume(manager, db, events):
    did = _lose(db)
    manager.reconcile_orphans(pid_alive=lambda pid: False)
    assert f'delegate_task(resume="{did}")' in format_delegation_notification(events[0])


def test_the_lost_notice_does_not_offer_what_would_be_refused(manager, db, events):
    _lose(db, spec={"worktree": True})
    manager.reconcile_orphans(pid_alive=lambda pid: False)
    text = format_delegation_notification(events[0])
    assert "resume=" not in text and "Re-delegate" in text


@pytest.mark.parametrize("history", [None, [{"role": "user", "content": "earlier"}]])
def test_the_child_is_told_it_was_interrupted(history):
    child = MagicMock()
    child._resume_history = history
    child._completion_criteria = []
    child._credential_pool = None
    child.run_conversation.return_value = {"final_response": "ok", "completed": True, "messages": []}
    delegate_tool._run_child(0, "scan the repo", child, _parent())
    kwargs = child.run_conversation.call_args.kwargs
    assert "scan the repo" in kwargs["user_message"]
    assert ("do not redo" in kwargs["user_message"]) is bool(history)
    assert kwargs.get("conversation_history") == history


def test_both_dispatch_paths_and_the_schema_carry_resume(monkeypatch):
    from run_agent import AIAgent

    seen = []
    monkeypatch.setattr(delegate_tool, "delegate_task", lambda **kw: seen.append(kw["resume"]) or "{}")
    entry = delegate_tool.registry.get_entry("delegate_task")
    entry.handler({"resume": "d1"}, parent_agent=None)
    AIAgent.__new__(AIAgent)._dispatch_delegate_task({"resume": "d2"})
    assert seen == ["d1", "d2"]
    props = lambda: delegate_tool._build_dynamic_schema_overrides()["parameters"]["properties"]
    assert "resume" in props()
    monkeypatch.setattr(delegate_tool, "_load_config", lambda: {"background": {"enabled": False}})
    assert "resume" not in props()
