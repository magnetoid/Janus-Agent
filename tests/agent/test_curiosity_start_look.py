"""Curiosity mode's start look: once per non-trivial turn, while the switch is on."""
import json
import time
from types import SimpleNamespace

import pytest

from agent import curiosity, curiosity_log
from agent.curiosity_state import set_on
from janus_state import SessionDB

TASK = ("Fix the staging deploy: the nginx reload fails after the release script runs, "
        "and the health check then times out")
ITEM = {"ring": 1, "source": "lesson", "title": "VPN", "text": "staging needs the VPN", "ref": "lesson:L2"}


@pytest.fixture
def agent(tmp_path, monkeypatch):
    db = SessionDB(db_path=tmp_path / "state.db")
    db.create_session("s1", "cli")
    a = SimpleNamespace(session_id="s1", _interrupt_requested=False, session_estimated_cost_usd=0.0)
    a._get_session_db_for_recall = lambda: db
    a.db = db
    monkeypatch.setattr(curiosity, "_config", lambda: {"enabled": False, "start_look": True,
                                                       "start_timeout_s": 5, "max_note_chars": 1500})
    monkeypatch.setattr(curiosity, "known_items", lambda q, **kw: [ITEM])
    monkeypatch.setattr(curiosity, "around_items", lambda q, **kw: [])
    monkeypatch.setattr(curiosity, "condense", lambda q, items, **kw: [
        {"ref": i["ref"], "source": i["source"], "title": i["title"], "why": "use the VPN"} for i in items])
    return a


def _lines():
    path = curiosity_log.log_path()
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def test_off_does_nothing_and_logs_nothing(agent):
    assert curiosity.start_look(agent, TASK) == ""
    assert _lines() == []


def test_simple_message_is_skipped(agent):
    set_on(agent.db, "s1", True)
    assert curiosity.start_look(agent, "thanks!") == ""
    assert _lines() == []


def test_on_returns_note_and_logs_one_line(agent):
    set_on(agent.db, "s1", True)
    note = curiosity.start_look(agent, TASK)
    assert "[lesson] VPN: use the VPN" in note
    (line,) = _lines()
    assert line["session_id"] == "s1" and line["trigger"] == "start"
    assert line["found"] == {"1": 1, "2": 0} and line["kept"] == 1 and line["outcome"] == "note"
    assert line["look_id"] == agent._curiosity_look_id


def test_same_ref_is_not_injected_twice_in_a_session(agent):
    set_on(agent.db, "s1", True)
    assert curiosity.start_look(agent, TASK)
    assert curiosity.start_look(agent, TASK) == ""
    assert _lines()[-1]["outcome"] == "nothing"


def test_timeout_returns_empty_and_logs_timeout(agent, monkeypatch):
    set_on(agent.db, "s1", True)
    monkeypatch.setattr(curiosity, "_config", lambda: {"start_look": True, "start_timeout_s": 0.2,
                                                       "max_note_chars": 1500})
    monkeypatch.setattr(curiosity, "known_items", lambda q, **kw: time.sleep(1) or [ITEM])
    started = time.monotonic()
    assert curiosity.start_look(agent, TASK) == ""
    assert time.monotonic() - started < 0.9
    assert _lines()[-1]["outcome"] == "timeout"


def test_interrupt_stops_the_look(agent, monkeypatch):
    set_on(agent.db, "s1", True)

    def ring1(q, **kw):
        agent._interrupt_requested = True
        return [ITEM]

    monkeypatch.setattr(curiosity, "known_items", ring1)
    called = []
    monkeypatch.setattr(curiosity, "condense", lambda *a, **kw: called.append(1) or [])
    assert curiosity.start_look(agent, TASK) == ""
    assert called == []
    assert _lines()[-1]["outcome"] == "interrupted"


def test_finish_turn_appends_outcome_line(agent):
    set_on(agent.db, "s1", True)
    curiosity.start_look(agent, TASK)
    look_id = agent._curiosity_look_id
    curiosity.finish_turn(agent, "pass")
    assert _lines()[-1] == {"look_id": look_id, "check": "pass"}
    curiosity.finish_turn(agent, "fail")  # only once per look
    assert len(_lines()) == 2


def test_finalize_turn_records_curiosity_outcome(agent):
    from agent.turn_result import finalize_turn

    set_on(agent.db, "s1", True)
    curiosity.start_look(agent, TASK)
    finalize_turn(agent, {"session_id": "s1", "completed": True,
                          "verification": {"status": "fail", "gaps": ["x"]}})
    assert _lines()[-1]["check"] == "fail"


def test_note_is_appended_to_current_user_message_only():
    messages = [{"role": "user", "content": "first"}, {"role": "assistant", "content": "ok"},
                {"role": "user", "content": "second"}]
    curiosity.append_note(messages, 2, "NOTE")
    assert messages[0]["content"] == "first" and messages[1]["content"] == "ok"
    assert messages[2]["content"] == "second\n\nNOTE"
    curiosity.append_note(messages, 2, "NOTE")  # never twice
    assert messages[2]["content"] == "second\n\nNOTE"
