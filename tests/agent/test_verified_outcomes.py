"""Checked work decides a session's outcome; the LLM classifier only fills in."""
import json

import pytest

from agent import auto_mine, outcome_tracker, turn_result

MESSAGES = [{"role": "user", "content": f"m{i}"} for i in range(8)]


@pytest.fixture
def session(monkeypatch):
    """End session "s" after the given turns; returns its stored outcome, or None."""
    monkeypatch.setenv("JANUS_FLAG_LEARNING__TRACK_OUTCOMES", "1")
    monkeypatch.setenv("JANUS_FLAG_LEARNING__REFLEXION", "0")

    def end(*turns, classifier=None):
        asked = []

        def classify(messages, **kw):
            asked.append(1)
            return classifier

        monkeypatch.setattr(outcome_tracker, "classify_session", classify)
        for status, *more in turns:
            result = {"session_id": "s", "turn_exit_reason": "text_response(stop)"}
            if status is not None:
                result["verification"] = {"status": status, "criteria_source": "user", **(more[0] if more else {})}
            turn_result.finalize_turn(object(), result)
        auto_mine.maybe_automine(MESSAGES, run_in_thread=False, session_id="s")
        rows = outcome_tracker.load()
        assert len(rows) <= 1
        return (rows[0] if rows else None), bool(asked)

    return end


@pytest.mark.parametrize("status, success", [("pass", True), ("fail", False)])
def test_verified_overrides_classifier(session, status, success):
    row, asked = session((status,), classifier=not success)
    assert row["success"] is success and not asked
    assert row["source"] == "verified" and row["verification"] == status


@pytest.mark.parametrize("status", ["unverified", "blocked"])
def test_unverified_never_counts_as_success(session, status):
    row, asked = session((status,), classifier=True)
    assert row is None and not asked


def test_recording_unverified_work_earns_nothing():
    assert outcome_tracker.record_outcome("s", True, verification="unverified") == {}
    assert outcome_tracker.load() == []


def test_unchecked_sessions_still_use_the_classifier(session):
    row, asked = session((None,), (None,), classifier=True)
    assert asked and row["success"] is True and row["source"] == "classifier"


@pytest.mark.parametrize("statuses, success", [
    (["fail", "pass"], True),
    (["pass", "fail"], False),
    (["fail", "unverified"], False),
    (["pass", None], True),
])
def test_when_turns_disagree_the_last_verdict_stands(session, statuses, success):
    row, _ = session(*[(s,) for s in statuses])
    assert row["success"] is success


def test_an_agents_own_criteria_earn_it_no_credit(session):
    row, asked = session(("pass", {"criteria_source": "agent"}), classifier=True)
    assert row is None and not asked


def test_a_pass_nobody_set_criteria_for_earns_no_credit(session):
    assert session(("pass", {"criteria_source": ""}))[0] is None


def test_failing_evidence_counts_whoever_set_the_criteria(session):
    row, _ = session(("fail", {"criteria_source": "", "source": "evidence"}))
    assert row["success"] is False


def test_a_judges_fail_on_the_agents_own_criteria_does_not_count(session):
    assert session(("fail", {"criteria_source": "agent", "source": "judge"}))[0] is None


def test_legacy_rows_load():
    path = outcome_tracker.get_outcomes_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps([{"session_id": "old", "success": True, "skills": ["x"]}]), encoding="utf-8")
    outcome_tracker.record_outcome("new", False, skills=["x"])
    assert outcome_tracker.skill_success_trajectory("x") == [True, False]
    assert outcome_tracker.skill_reward_trajectory("x") == [1.0, 0.0]
