"""Undoing a sleep cycle, and the notice of what it learned (agent/sleep_undo.py)."""
from types import SimpleNamespace

import pytest

from agent import lessons, skill_miner, sleep, sleep_undo
from tools.memory_tool import MemoryStore

PROPOSAL = {"name": "make-a-build", "description": "Build it", "steps": ["run make"], "category": "dev"}


def _llm(**kw):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="[]"))])


def _store():
    store = MemoryStore()
    store.load_from_disk()
    return store


def _entries():
    return _store().memory_entries


@pytest.fixture
def cycle(monkeypatch):
    """A cycle that adds a fact, a lesson and a skill draft, and retires a fact."""
    def go():
        def facts(msgs, store, **kw):
            store.add("memory", "Learned in sleep.")
            store.remove("memory", "Old fact.")
            lessons.record_lesson("A lesson from sleep.", source="sleep")
            return {"added": {"memory": 1}}

        def skills(msgs, **kw):
            skill_miner.write_skill_draft(PROPOSAL)
            return {"written": ["x"]}

        monkeypatch.setattr("agent.memory_miner.mine_session_memory", facts)
        monkeypatch.setattr("agent.skill_miner.mine_session_skills", skills)
        return sleep.run_sleep_cycle(_store(), llm_caller=_llm, sessions=[[{"role": "user", "content": "hi"}]])

    store = _store()
    for fact in ("Old fact.", "Kept fact."):
        store.add("memory", fact)
    lessons.record_lesson("An older lesson.")
    return go


def test_undo_restores_previous_state(cycle):
    before = sorted(_entries()), [r["lesson"] for r in lessons.load()]
    report = cycle()
    assert "Learned in sleep." in _entries()
    done = sleep_undo.undo(report["cycle"])
    assert (sorted(_entries()), [r["lesson"] for r in lessons.load()]) == before
    assert not list(sleep_undo._drafts_dir().glob("*/SKILL.md"))
    assert (done["memory"], done["lessons"], done["drafts"]) == (2, 1, 1)


def test_undo_leaves_later_changes_alone(cycle):
    report = cycle()
    _store().add("memory", "Added since.")
    lessons.record_lesson("Learned since.")
    records = lessons.load()
    records[0]["helpful"] = 3
    lessons._save(records)
    sleep_undo.undo(report["cycle"])
    assert sorted(_entries()) == ["Added since.", "Kept fact.", "Old fact."]
    assert [(r["lesson"], r["helpful"]) for r in lessons.load()] == [("An older lesson.", 3), ("Learned since.", 0)]


def test_a_cycle_is_undone_once(cycle):
    report = cycle()
    sleep_undo.undo(report["cycle"])
    with pytest.raises(ValueError):
        sleep_undo.undo(report["cycle"])


@pytest.mark.parametrize("name", ["sleep-x", "", "../lessons", "sleep-../../x"])
def test_only_a_known_cycle(cycle, name):
    cycle()
    with pytest.raises(ValueError):
        sleep_undo.undo(name)


def test_a_dry_run_or_an_idle_cycle_leaves_nothing_to_undo():
    sleep.run_sleep_cycle(_store(), llm_caller=_llm, dry_run=True)
    sleep.run_sleep_cycle(_store(), llm_caller=_llm)
    assert sleep_undo.undoable() == []


def test_only_the_last_cycles_are_kept(monkeypatch):
    monkeypatch.setattr(sleep_undo, "_KEEP", 2)
    for i in range(4):
        with sleep_undo.recording(f"sleep-2026010{i}-000000-aaaa"):
            _store().add("memory", f"Fact {i}.")
    assert [c[6:14] for c in sleep_undo.undoable()] == ["20260103", "20260102"]


# --- the notice ---

@pytest.fixture
def notice_on():
    from janus_constants import get_janus_home
    (get_janus_home() / "config.yaml").write_text("sleep: {notice: true}\n", encoding="utf-8")


def test_notice_shown_once_per_cycle(cycle, notice_on):
    report = cycle()
    text = sleep_undo.take_notice()
    assert "1 fact, 1 skill draft" in text and f"janus sleep undo {report['cycle']}" in text
    assert sleep_undo.take_notice() == ""
    _store().add("memory", "Old fact.")
    _store().remove("memory", "Learned in sleep.")
    cycle()
    assert sleep_undo.take_notice()


def test_no_notice_by_default_or_for_an_idle_cycle(cycle):
    cycle()
    assert sleep_undo.take_notice() == ""


def test_an_idle_cycle_is_not_worth_a_notice(notice_on):
    sleep.run_sleep_cycle(_store(), llm_caller=_llm)
    assert sleep_undo.take_notice() == ""


def test_notice_never_enters_prompt(cycle, notice_on):
    before = _store()._system_prompt_snapshot
    cycle()
    text = sleep_undo.take_notice()
    assert text and text not in str(_store()._system_prompt_snapshot) and text not in str(before)


def test_the_tui_shows_it_as_a_notification(cycle, notice_on, monkeypatch):
    from tui_gateway import server
    sent = []
    monkeypatch.setattr(server, "_emit", lambda *a: sent.append(a))
    cycle()
    server._show_sleep_notice("sid")
    server._show_sleep_notice("sid")
    (event, sid, payload), = sent
    assert (event, sid) == ("notification.show", "sid") and "janus sleep undo" in payload["text"]
