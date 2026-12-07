"""Sleep learns by what checking each session's work showed (sleep.learn_from_results)."""
import json
from types import SimpleNamespace

import pytest

from agent import lessons, outcome_tracker, sleep, turn_result
from tools.memory_tool import MemoryStore

MESSAGES = [{"role": "user", "content": "fix the build"}, {"role": "assistant", "content": "Done."}]
LESSON = {"task_type": "build", "lesson": "Regenerate the lockfile first."}


@pytest.fixture
def slept(monkeypatch):
    """Run a cycle over one session whose turns had these verdicts."""

    def go(*statuses, on=True, admit=True):
        monkeypatch.setenv("JANUS_FLAG_LEARNING__TRACK_OUTCOMES", "1")
        for status in statuses:
            turn_result.finalize_turn(object(), {
                "session_id": "s", "turn_exit_reason": "x",
                "verification": {"status": status, "criteria_source": "user", "gaps": ["`make` failed"]}})
        mined = SimpleNamespace(facts=0, skills=0, asked=[])

        def facts(msgs, store, **kw):
            mined.facts += 1
            return {"added": {"user": 0, "memory": 1}}

        def skills(msgs, **kw):
            mined.skills += 1
            return {"written": ["draft"]}

        def llm(**kw):
            mined.asked.append(kw)
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(LESSON)))])

        monkeypatch.setattr("agent.memory_miner.mine_session_memory", facts)
        monkeypatch.setattr("agent.skill_miner.mine_session_skills", skills)
        monkeypatch.setattr(lessons, "screen_lesson", lambda text, **kw: (text if admit else None, True))
        monkeypatch.setattr(sleep, "_learn_from_results", lambda: on)
        mined.report = sleep.run_sleep_cycle(
            MemoryStore(), llm_caller=llm, sessions=[MESSAGES], session_ids=["s"])
        mined.lessons = lessons.load()
        return mined

    return go


def test_it_is_off_by_default():
    assert sleep._learn_from_results() is False


def test_off_mines_everything_as_before(slept):
    out = slept("fail", on=False)
    assert (out.facts, out.skills, out.lessons) == (1, 1, [])


def test_verified_pass_session_yields_procedure_draft(slept):
    out = slept("pass")
    assert (out.facts, out.skills, out.lessons) == (1, 1, [])


def test_fail_then_pass_yields_one_contrastive_lesson(slept):
    out = slept("fail", "fail", "pass")
    (lesson,) = out.lessons
    assert lesson["lesson"] == LESSON["lesson"] and lesson["session_id"] == "s"
    assert lesson["source"] == "sleep" and lesson["screened"] is True
    assert "`make` failed" in json.dumps(out.asked)


def test_a_lesson_the_screen_rejects_is_not_kept(slept):
    assert slept("fail", "pass", admit=False).lessons == []


def test_an_unfixed_failure_is_a_gap_not_a_lesson(slept):
    out = slept("pass", "fail")
    assert (out.skills, out.lessons) == (0, [])
    (row,) = outcome_tracker.load()
    assert (row["session_id"], row["success"], row["source"]) == ("s", False, "verified")
    assert "fix the build" in row["note"]


def test_a_gap_is_recorded_once(slept):
    outcome_tracker.record_outcome("s", False, source="verified", verification="fail")
    slept("fail")
    assert len(outcome_tracker.load()) == 1


@pytest.mark.parametrize("statuses", [(), ("unverified",), ("blocked",)])
def test_unverified_session_writes_no_lesson(slept, statuses):
    out = slept(*statuses)
    assert (out.facts, out.skills, out.lessons) == (1, 0, [])
    assert out.report["unverified_sessions"] == 1
    assert "not checked" in sleep.render_dream_digest(out.report)


def test_untrusted_source_sessions_still_excluded(monkeypatch):
    import janus_state

    class FakeDB:
        def search_sessions(self, source=None, limit=20):
            return [{"id": f"s-{source}", "source": source}]

        def get_messages_as_conversation(self, sid):
            return [{"role": "user", "content": sid}]

        def close(self):
            pass

    monkeypatch.setattr(janus_state, "SessionDB", FakeDB)
    sessions, _, ids = sleep._fetch_recent_sessions(sources=("cli",))
    assert ids == ["s-cli"] and len(sessions) == 1
