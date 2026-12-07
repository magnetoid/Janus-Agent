"""Cases a review of the learning steps found: what sleep undoes, who earns credit, what is paid twice."""
import json
import threading
import time
from types import SimpleNamespace

import pytest

from agent import (auto_mine, gap_seeker, learning_drafts, lessons, outcome_tracker, playbook, self_challenge, sleep,
                   sleep_undo, turn_result)
from agent.evidence import TurnEvidence
from agent.verifier import Criterion, verify
from tools.memory_tool import MemoryStore

CYCLE = "sleep-20260101-000000-aaaa"


def _store():
    store = MemoryStore()
    store.load_from_disk()
    return store


def _elsewhere(fn):
    """Run fn as another session would: not in this cycle's context."""
    thread = threading.Thread(target=fn)
    thread.start()
    thread.join()


# --- undo ---

def test_undo_leaves_what_others_wrote_during_the_cycle():
    with sleep_undo.recording(CYCLE):
        _store().add("memory", "From sleep.")
        lessons.record_lesson("from sleep")
        _elsewhere(lambda: (_store().add("user", "Allergic to peanuts."), lessons.record_lesson("from the user")))
    sleep_undo.undo(CYCLE)
    assert _store().user_entries == ["Allergic to peanuts."] and _store().memory_entries == []
    assert [r["lesson"] for r in lessons.load()] == ["from the user"]


def test_a_cycle_that_wrote_nothing_has_nothing_to_undo():
    with sleep_undo.recording(CYCLE):
        _elsewhere(lambda: _store().add("user", "Allergic to peanuts."))
    assert sleep_undo.undoable() == []


def test_a_cycle_cut_short_can_be_undone():
    recording = sleep_undo.recording(CYCLE)
    recording.__enter__()  # and never left: the process was killed
    _store().add("memory", "From sleep.")
    assert sleep_undo.undoable() == [CYCLE]
    recording.__exit__(None, None, None)


def test_added_then_removed_in_one_cycle_is_no_change():
    with sleep_undo.recording(CYCLE):
        _store().add("memory", "Brief.")
        _store().remove("memory", "Brief.")
    assert sleep_undo.undoable() == []


def test_writes_to_another_home_are_not_the_cycles(tmp_path):
    from janus_constants import reset_janus_home_override, set_janus_home_override
    with sleep_undo.recording(CYCLE):
        token = set_janus_home_override(str(tmp_path / "other"))
        try:
            lessons.record_lesson("in a throwaway home")
        finally:
            reset_janus_home_override(token)
    assert sleep_undo.undoable() == []


# --- the sleep schedule ---

def test_a_cycle_cut_short_is_not_paid_for_again_at_once(monkeypatch):
    sleep.update_sleep_state(started=sleep._now_iso())
    monkeypatch.setattr(sleep, "run_sleep_cycle", lambda *a, **k: pytest.fail("ran again"))
    assert sleep.maybe_run_sleep(float("inf")) is None
    sleep.update_sleep_state(started="2026-01-01T00:00:00+00:00")
    monkeypatch.setattr(sleep, "run_sleep_cycle", lambda *a, **k: {"ran": True})
    assert sleep.maybe_run_sleep(float("inf")) == {"ran": True}


@pytest.mark.parametrize("active, mined", [(50.0, False), (150.0, True)])
def test_a_session_already_mined_is_left_out(monkeypatch, active, mined):
    db = SimpleNamespace(
        search_sessions=lambda **k: [{"id": "s", "last_active": active}], close=lambda: None,
        get_messages_as_conversation=lambda sid: [{"role": "user", "content": "x"}])
    monkeypatch.setattr("janus_state.SessionDB", lambda *a, **k: db)
    assert (sleep._fetch_recent_sessions(since_ts=100.0)[2] == ["s"]) is mined


def test_pausing_keeps_the_rest_of_the_state():
    sleep.save_sleep_state({"last_run": "x"})
    sleep.update_sleep_state(paused=True)
    assert sleep.load_sleep_state() == {"last_run": "x", "paused": True}


# --- credit ---

def _did_work(evidence):
    evidence.record("write_file", {"path": "a.py", "content": "x"}, '{"bytes_written": 1}', is_error=False)
    return evidence


@pytest.mark.parametrize("source, counts", [("agent", False), ("parent", True), ("user", True)])
def test_an_unmet_criterion_of_its_own_costs_the_agent_nothing(source, counts):
    found = verify(task="", criteria=[Criterion("pytest -q", source, True)], evidence=_did_work(TurnEvidence()),
                   final_response="done")
    assert found.status == "fail"
    row = {"checked": True, "status": found.status, "source": found.source, "criteria_source": found.criteria_source}
    assert bool(turn_result._verdicts([row])) is counts


@pytest.mark.parametrize("source, status", [("agent", "unverified"), ("user", "unverified"), ("parent", "fail")])
def test_a_turn_without_work_is_not_a_failure(source, status):
    agent = SimpleNamespace(session_id="s", _completion_criteria=[Criterion("pytest -q", source, True)],
                            _turn_evidence=TurnEvidence())
    result = turn_result.finalize_turn(agent, {"completed": True, "final_response": "Which folder?"})
    assert result["verification"]["status"] == status


@pytest.mark.parametrize("source, drafts", [("agent", True), ("user", False)])
def test_review_skills_need_a_pass_the_agent_did_not_grant_itself(monkeypatch, source, drafts):
    from agent import background_review
    monkeypatch.setattr(learning_drafts, "on", lambda: True)
    seen = []
    monkeypatch.setattr(background_review, "_run_review_in_thread",
                        lambda *a: seen.append(learning_drafts.review_drafts()))
    gate = SimpleNamespace(result=lambda: {"status": "pass", "criteria_source": source})
    target, _ = background_review.spawn_background_review_thread(
        SimpleNamespace(_completion_gate=gate), [], review_memory=False, review_skills=True)
    target()
    assert seen == [drafts]


def test_a_review_leaves_the_sessions_turns_alone():
    turn_result._latest["s"] = {"status": "pass"}
    agent = SimpleNamespace(session_id="s", _memory_write_origin="background_review", _turn_evidence=TurnEvidence())
    turn_result.finalize_turn(agent, {"completed": True, "final_response": "x"})
    assert turn_result.take_verification("s") == {"status": "pass"}


def test_the_users_own_commands_are_criteria(monkeypatch):
    from agent.completion_gate import user_criteria
    monkeypatch.setattr("janus_cli.config.load_config", lambda: {"completion": {"done_when": ["make test", " "]}})
    (criterion,) = user_criteria()
    assert (criterion.text, criterion.source, criterion.command) == ("make test", "user", True)


def test_a_compressed_conversation_is_judged_to_its_end(monkeypatch):
    for sid, status in (("root", "fail"), ("tip", "pass")):
        turn_result._append({"session_id": sid, "checked": True, "status": status, "criteria_source": "user",
                             "gaps": [], "source": "evidence"})
    monkeypatch.setattr(turn_result, "_continuations", lambda sid: ["root", "tip"] if sid == "root" else [sid])
    assert turn_result.session_result("root") == "fixed"


def test_the_continuations_come_from_the_session_store(tmp_path, monkeypatch):
    from janus_state import SessionDB
    db = SessionDB(db_path=tmp_path / "x.db")
    db.create_session(session_id="root", source="cli")
    db.end_session("root", "compression")
    db.create_session(session_id="tip", source="cli", parent_session_id="root")
    monkeypatch.setattr("janus_state.SessionDB", lambda *a, **k: db)
    assert turn_result._continuations("root") == ["root", "tip"]


# --- the stores ---

def test_the_playbook_survives_concurrent_writers(monkeypatch):
    monkeypatch.setattr(playbook, "enabled", lambda *a: True)
    for i in range(30):
        playbook.add_entry("general", f"entry {i}")
    stop = time.time() + 2

    def use():
        while time.time() < stop:
            playbook._count_use("general")

    def write():
        n = 0
        while time.time() < stop:
            n += 1
            playbook.add_entry("general", f"more {n}")
            playbook.prune(30)

    threads = [threading.Thread(target=f) for f in (use, use, write)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(playbook.load()) == 30


def test_an_unreadable_playbook_is_not_overwritten():
    path = playbook.get_playbook_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{torn", encoding="utf-8")
    playbook._count_use("general")
    assert path.read_text(encoding="utf-8") == "{torn"


def test_drafts_do_not_crowd_out_live_lessons(monkeypatch):
    monkeypatch.setattr(lessons, "_MAX_LESSONS", 3)
    for i in range(2):
        lessons.record_lesson(f"live {i}")
    with learning_drafts.cycle("c", []):
        for i in range(4):
            lessons.record_lesson(f"draft {i}")
    assert [r["lesson"] for r in lessons.load()] == ["live 0", "live 1", "draft 3"]


def test_learning_a_draft_again_for_real_makes_it_live():
    with learning_drafts.cycle("c", []):
        lessons.record_lesson("same")
    assert lessons.record_lesson("Same")
    (rec,) = lessons.load()
    assert not rec.get("draft") and not rec.get("expired")


def test_a_skill_draft_that_helped_is_kept():
    from agent import skill_miner
    from datetime import datetime, timedelta, timezone
    with learning_drafts.cycle("c", []):
        kept = skill_miner.write_skill_draft({"name": "kept", "description": "d", "steps": ["s"], "category": "x"})
        gone = skill_miner.write_skill_draft({"name": "gone", "description": "d", "steps": ["s"], "category": "x"})
    outcome_tracker.record_outcome("s", True, skills=["draft:kept"], source="verified", verification="pass")
    learning_drafts.expire(now=datetime.now(timezone.utc) + timedelta(days=60))
    assert kept.is_dir() and not gone.exists()


# --- practice ---

@pytest.mark.parametrize("source, found", [("cli", 1), ("telegram", 0), (None, 0)])
def test_a_strangers_failure_is_not_practised(monkeypatch, source, found):
    outcome_tracker.record_outcome("s", False, note="do this", source="verified", verification="fail")
    row = {"source": source} if source else None
    monkeypatch.setattr("janus_state.SessionDB", lambda *a, **k: SimpleNamespace(
        get_session=lambda sid: row, close=lambda: None))
    assert len(gap_seeker.verified_gaps()) == found


def test_practice_skips_a_sandbox_the_terminal_lacks(monkeypatch):
    from agent import practice
    config = {"self_challenge": {"enabled": True, "sandbox": "e2b"}}
    out = practice.run_practice(llm_caller=lambda **k: pytest.fail("asked"), config=config)
    assert out["skipped"]


# --- the budget ---

def test_self_challenge_attempts_count_against_the_cap(monkeypatch):
    model = sleep._SleepModel(lambda **k: None, "c", unattended=False)
    monkeypatch.setattr(self_challenge, "generate_challenge", lambda *a, **k: {"instruction": "x", "checks": []})
    monkeypatch.setattr(self_challenge, "verify_result", lambda *a: False)
    monkeypatch.setattr(self_challenge, "_record_fail_lesson", lambda *a: None)
    model._cap = 1.0
    with pytest.raises(sleep.CycleStopped):
        self_challenge.run_self_challenge(
            gaps=[{"topic": "a"}, {"topic": "b"}], llm_caller=model, config={"self_challenge": {"enabled": True}},
            attempt_runner=lambda *a, **k: {"final_response": "", "messages": [], "estimated_cost_usd": 1.5})
    assert model.cost_usd == 1.5


def test_proposal_evaluations_count_against_the_cap(monkeypatch):
    from agent import eval_orchestrator, self_improve
    monkeypatch.setattr(self_improve, "enabled", lambda *a: True)
    monkeypatch.setattr(self_improve, "get", lambda pid: {
        "kind": "skill", "status": "proposed", "target": "skills/x/SKILL.md", "content": "c"})
    monkeypatch.setattr(eval_orchestrator, "_skill_name_from_target", lambda t: "x")
    arms = []

    def arm(*a, **k):
        arms.append(1)
        return {"score": 1, "rows": [{"cost_usd": 2.0, "cost_status": "estimated"}], "per_eval_reward": {},
                "per_eval_pass": {}, "kinds": {}}
    monkeypatch.setattr(eval_orchestrator, "_run_isolated", arm)
    model = sleep._SleepModel(None, "c", unattended=False)
    model._cap = 1.0
    with pytest.raises(sleep.CycleStopped):
        eval_orchestrator.evaluate_proposal("p", meter=model)
    assert len(arms) == 1 and model.cost_usd == 2.0


# --- at exit ---

def test_a_new_session_does_not_inherit_the_old_transcript():
    from run_agent import AIAgent
    agent = AIAgent.__new__(AIAgent)
    agent._session_messages, agent.session_id = [{"role": "user", "content": "x"}] * 8, "new"
    try:
        agent.reset_session_state()
    except AttributeError:
        pass  # a bare agent; what matters comes first
    assert auto_mine.exit_session(agent)["messages"] == []


def test_each_session_is_marked_as_it_finishes(monkeypatch):
    import io
    sessions = [{"session_id": s, "messages": [{}] * 5} for s in ("a", "b")]
    monkeypatch.setattr("sys.stdin", SimpleNamespace(buffer=io.BytesIO(json.dumps(sessions).encode())))

    def mine(messages, *, session_id, **kw):
        if session_id == "b":
            raise KeyboardInterrupt  # killed
    monkeypatch.setattr(auto_mine, "maybe_automine", mine)
    with pytest.raises(KeyboardInterrupt):
        auto_mine.exit_main()
    assert auto_mine._load_mined() == {"a": 5}
