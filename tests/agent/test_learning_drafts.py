"""Nothing learned in sleep goes live untested (agent/learning_drafts.py)."""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from agent import learning_drafts, lessons, outcome_tracker, skill_miner, sleep
from tools.memory_tool import MemoryStore

PROPOSAL = {"name": "make-a-build", "description": "Build it", "steps": ["run make"], "category": "dev"}
LESSON = "Regenerate the lockfile before the build."


@pytest.fixture(autouse=True)
def learning_on(monkeypatch):
    monkeypatch.setattr(sleep, "_learn_from_results", lambda: True)


def _sleep_lesson(text=LESSON):
    with learning_drafts.cycle("sleep-1", ["s1"]):
        return lessons.record_lesson(text, task_type="build", source="sleep")


def _skill_draft():
    with learning_drafts.cycle("sleep-1", ["s1"]):
        return skill_miner.write_skill_draft(PROPOSAL)


def _use(session, success, **kw):
    lessons.recall_context_for_turn("fix the build lockfile", session_id=session)
    outcome_tracker.record_outcome(session, success, **kw)


def test_sleep_output_starts_as_draft():
    lesson, draft = _sleep_lesson(), _skill_draft()
    assert (lesson["draft"], lesson["cycle"], lesson["sessions"]) == (True, "sleep-1", ["s1"])
    made = json.loads((draft / ".sleep.json").read_text(encoding="utf-8"))
    assert (made["cycle"], made["sessions"]) == ("sleep-1", ["s1"])


def test_the_cycle_marks_what_it_writes(monkeypatch):
    monkeypatch.setattr("agent.memory_miner.mine_session_memory", lambda *a, **k: {"added": {}})
    monkeypatch.setattr("agent.skill_miner.mine_session_skills",
                        lambda *a, **k: lessons.record_lesson("x", source="sleep") and {"written": []})
    monkeypatch.setattr(sleep, "_session_result", lambda sid: "pass")
    report = sleep.run_sleep_cycle(
        MemoryStore(), sessions=[[{"role": "user", "content": "hi"}]], session_ids=["s1"],
        llm_caller=lambda **k: SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="[]"))]))
    (rec,) = lessons.load()
    assert (rec["draft"], rec["cycle"], rec["sessions"]) == (True, report["cycle"], ["s1"])


def test_outside_a_cycle_nothing_is_a_draft():
    assert "draft" not in lessons.record_lesson(LESSON)
    assert not (skill_miner.write_skill_draft(PROPOSAL) / ".sleep.json").exists()


def test_a_draft_lesson_is_tried_out_one_at_a_time_and_marked():
    _sleep_lesson()
    _sleep_lesson("Run the build twice when the lockfile changes.")
    lessons.record_lesson("The build reads a lockfile.", task_type="build")
    text = lessons.recall_context_for_turn("fix the build lockfile")
    assert text.count("untested") == 1 and "reads a lockfile" in text


def test_only_the_turn_tries_drafts():
    _sleep_lesson()
    assert lessons.recall_lessons("fix the build lockfile") == []


def test_turning_it_off_hides_drafts(monkeypatch):
    _sleep_lesson()
    monkeypatch.setattr(sleep, "_learn_from_results", lambda: False)
    assert lessons.recall_context_for_turn("fix the build lockfile") == ""


def test_draft_promotes_after_verified_reuse():
    _sleep_lesson()
    _use("s2", True, source="verified", verification="pass")
    assert lessons.load()[0]["draft"] is False
    assert "untested" not in lessons.recall_context_for_turn("fix the build lockfile", session_id="s3")


@pytest.mark.parametrize("success, kw", [
    (True, {}), (True, {"source": "user"}), (False, {"source": "verified", "verification": "fail"})])
def test_anything_less_leaves_it_a_draft(success, kw):
    _sleep_lesson()
    _use("s2", success, **kw)
    assert lessons.load()[0]["draft"] is True


def test_stale_draft_expires():
    _sleep_lesson()
    draft = _skill_draft()
    later = datetime.now(timezone.utc) + timedelta(days=31)
    assert learning_drafts.expire(now=later) == 2
    (rec,) = lessons.load()  # kept, but no longer recalled
    assert rec["expired"] and lessons.recall_context_for_turn("fix the build lockfile") == ""
    assert not draft.exists()
    assert list((draft.parent.parent / ".archive").glob("make-a-build*/SKILL.md"))


def test_fresh_proven_and_hand_made_things_do_not_expire():
    _sleep_lesson()
    _use("s2", True, source="verified", verification="pass")
    lessons.record_lesson("Another build lesson.")
    mine = skill_miner.write_skill_draft(PROPOSAL)
    assert learning_drafts.expire() == 0
    later = datetime.now(timezone.utc) + timedelta(days=400)
    assert learning_drafts.expire(now=later) == 0 and mine.exists()


def test_drafts_are_not_synthesized():
    for i in range(6):
        _sleep_lesson(f"Build lesson {i}.")
    assert sleep.synthesize_cross_session_lessons(llm_caller=lambda **k: pytest.fail("asked")) == []


# --- background review ---

SKILL = "---\nname: new-skill\ndescription: A skill\n---\n\n# New\n\nDo it.\n"


@pytest.fixture
def review_creates(monkeypatch, tmp_path):
    import tools.skill_manager_tool as sm
    from tools.skill_provenance import reset_current_write_origin, set_current_write_origin
    monkeypatch.setattr(sm, "SKILLS_DIR", tmp_path / "skills")

    def go(verified, origin="background_review"):
        token = set_current_write_origin(origin)
        try:
            with learning_drafts.review(verified):
                result = sm._create_skill("new-skill", SKILL)
        finally:
            reset_current_write_origin(token)
        assert result["success"]
        return ".drafts" in result["path"]

    return go


@pytest.mark.parametrize("verified", [True, False])
def test_a_reviews_skill_is_a_draft_unless_its_turn_verified(review_creates, verified):
    assert review_creates(verified) is not verified


def test_a_skill_the_user_asked_for_is_live(review_creates):
    assert review_creates(False, origin="assistant_tool") is False


def test_off_leaves_reviews_alone(review_creates, monkeypatch):
    monkeypatch.setattr(sleep, "_learn_from_results", lambda: False)
    assert review_creates(False) is False


def test_a_review_can_finish_its_own_draft_and_no_other(monkeypatch, tmp_path):
    import tools.skill_manager_tool as sm
    from tools.skill_provenance import reset_current_write_origin, set_current_write_origin
    monkeypatch.setattr(sm, "SKILLS_DIR", tmp_path / "skills")
    monkeypatch.setattr("agent.skill_utils.get_all_skills_dirs", lambda: [tmp_path / "skills"])
    token = set_current_write_origin("background_review")
    try:
        with learning_drafts.review(False):
            assert sm._create_skill("new-skill", SKILL)["success"]
            assert sm._write_file("new-skill", "references/a.md", "notes")["success"]
            assert sm._edit_skill("new-skill", SKILL + "More.\n")["success"]
            assert sm._patch_skill("new-skill", "More.", "Less.")["success"]
        draft = tmp_path / "skills" / ".drafts" / "new-skill"
        assert (draft / "references" / "a.md").read_text(encoding="utf-8") == "notes"
        assert "Less." in (draft / "SKILL.md").read_text(encoding="utf-8")
        with learning_drafts.review(False):
            assert sm._find_skill("new-skill") is None
    finally:
        reset_current_write_origin(token)
    assert sm._find_skill("new-skill") is None


@pytest.mark.parametrize("status, source, drafts", [
    ("pass", "user", False), ("pass", "agent", True), ("fail", "user", True), (None, "", True)])
def test_the_review_thread_knows_what_the_turn_showed(monkeypatch, status, source, drafts):
    from agent import background_review
    seen = []
    monkeypatch.setattr(background_review, "_run_review_in_thread",
                        lambda *a: seen.append(learning_drafts.review_drafts()))
    gate = SimpleNamespace(result=lambda: {"status": status, "criteria_source": source} if status else None)
    target, _ = background_review.spawn_background_review_thread(
        SimpleNamespace(_completion_gate=gate), [], review_skills=True)
    target()
    assert seen == [drafts]
