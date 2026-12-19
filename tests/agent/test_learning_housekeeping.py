"""Learning at exit, a forget step that forgets, and playbook uses."""
import json
import sys
import threading
import time

import pytest

from agent import auto_mine, playbook, self_improve, sleep
from tools.memory_tool import MemoryStore

MESSAGES = [{"role": "user", "content": f"m{i}"} for i in range(8)]


# --- at exit ---

@pytest.fixture
def exits(monkeypatch, tmp_path):
    """Run mine_at_exit with a child that writes what it was given."""
    monkeypatch.setenv("JANUS_FLAG_LEARNING__AT_EXIT", "1")
    monkeypatch.setenv("JANUS_FLAG_LEARNING__TRACK_OUTCOMES", "1")
    got = tmp_path / "got.jsonl"
    script = tmp_path / "child.py"

    def go(*sessions, body="", seconds=30):
        script.write_text(
            "import sys, time\ndata = sys.stdin.read()\n" + body +
            f"\nopen({str(got)!r}, 'a', encoding='utf-8').write(data + '\\n')\n", encoding="utf-8")
        monkeypatch.setattr(auto_mine, "_exit_argv", lambda: [sys.executable, str(script)])
        auto_mine.mine_at_exit(list(sessions), seconds=seconds)
        return [json.loads(line) for line in got.read_text(encoding="utf-8").splitlines()] if got.exists() else []

    return go


def _session(sid="s", messages=MESSAGES):
    return {"messages": messages, "session_id": sid, "model": "m"}


def test_exit_learns_in_a_process_that_has_ended(exits):
    threads = threading.active_count()
    (given,) = exits(_session())
    assert given[0]["session_id"] == "s" and len(given[0]["messages"]) == 8
    assert threading.active_count() == threads


def test_exit_waits_only_so_long(exits):
    start = time.monotonic()
    assert exits(_session(), body="time.sleep(60)", seconds=1) == []
    assert time.monotonic() - start < 20


def test_a_session_is_learned_from_once_unless_it_went_on(exits):
    exits(_session())
    assert len(exits(_session())) == 1
    assert len(exits(_session(messages=MESSAGES + MESSAGES))) == 2


def test_nothing_worth_learning_starts_no_process(exits, monkeypatch):
    assert exits(_session(messages=MESSAGES[:2]), _session(sid="")) == []
    monkeypatch.setenv("JANUS_FLAG_LEARNING__TRACK_OUTCOMES", "0")
    assert exits(_session()) == []


def test_off_by_default(exits, monkeypatch):
    monkeypatch.delenv("JANUS_FLAG_LEARNING__AT_EXIT")
    assert exits(_session()) == []


def test_the_exit_process_mines_each_session(monkeypatch):
    import argparse
    seen = []
    monkeypatch.setattr(auto_mine, "maybe_automine", lambda messages, **kw: seen.append((len(messages), kw)))
    payload = json.dumps([_session("a"), _session("b")]).encode()
    monkeypatch.setattr(sys, "stdin", argparse.Namespace(buffer=argparse.Namespace(read=lambda: payload)))
    auto_mine.exit_main()
    assert [kw["session_id"] for _, kw in seen] == ["a", "b"]
    assert all(kw["run_in_thread"] is False for _, kw in seen)
    assert auto_mine._load_mined() == {"a": 8, "b": 8}  # marked by the child, so also when it is cut short


def test_a_new_session_does_not_learn_from_the_one_before(monkeypatch):
    from run_agent import AIAgent
    agent = AIAgent.__new__(AIAgent)
    monkeypatch.setattr(agent, "_transition_context_engine_session", lambda **k: None, raising=False)
    before = list(MESSAGES)
    agent._session_messages, agent.session_id = before, "new"
    agent.reset_session_state()
    assert auto_mine.exit_session(agent)["messages"] == []
    assert before == MESSAGES  # others may still hold it


def test_the_gateway_learns_from_running_and_idle_sessions_once(monkeypatch):
    from types import SimpleNamespace

    from gateway.runner import _sessions_to_learn_from
    monkeypatch.setenv("JANUS_FLAG_LEARNING__AT_EXIT", "1")
    monkeypatch.setenv("JANUS_FLAG_LEARNING__TRACK_OUTCOMES", "1")
    a, b = (SimpleNamespace(session_id=i, _session_messages=list(MESSAGES)) for i in "ab")
    cache = {"a": (a, 1), "b": b, "c": None}
    assert [s["session_id"] for s in _sessions_to_learn_from({"x": a}, cache)] == ["a", "b"]
    monkeypatch.delenv("JANUS_FLAG_LEARNING__AT_EXIT")
    assert _sessions_to_learn_from({"x": a}, cache) == []


# --- forgetting ---

@pytest.fixture
def forgetful():
    from janus_constants import get_janus_home
    (get_janus_home() / "config.yaml").write_text("sleep: {forget: true}\nmemory: {provenance: true}\n",
                                                  encoding="utf-8")


def _store(*entries):
    store = MemoryStore()
    store.load_from_disk()
    for entry in entries:
        store.add("memory", entry)
    return store


def _age(days):
    from agent import memory_provenance as mp
    conn = mp._connect()
    conn.execute("UPDATE provenance SET created_at = ?", (time.time() - days * 86400,))
    conn.commit()
    conn.close()


def test_an_old_unused_entry_scores_below_a_recent_or_used_one(forgetful):
    store = _store("Deploys use blue-green.", "The parser is recursive.")
    _age(400)
    store.add("memory", "Fresh fact.")
    sessions = [[{"role": "user", "content": "check how deploys use blue-green here"}]]
    scores = sleep.memory_scores(store.memory_entries, sessions)
    assert scores["The parser is recursive."] < 0.3 < scores["Deploys use blue-green."]
    assert scores["Fresh fact."] > 0.3


def test_an_entry_of_unknown_age_is_not_forgotten(forgetful):
    assert sleep.memory_scores(["No record of this."], [])["No record of this."] > 0.3


def test_a_cycle_forgets_only_when_told_to(forgetful):
    from janus_constants import get_janus_home
    store = _store("The parser is recursive.", "Deploys use blue-green.")
    _age(400)
    quiet = lambda **k: (_ for _ in ()).throw(RuntimeError("no model"))  # noqa: E731
    (get_janus_home() / "config.yaml").write_text("memory: {provenance: true}\n", encoding="utf-8")
    assert sleep.run_sleep_cycle(store, llm_caller=quiet, keep_min=0)["pruned"] == []
    (get_janus_home() / "config.yaml").write_text("sleep: {forget: true}\nmemory: {provenance: true}\n",
                                                  encoding="utf-8")
    assert len(sleep.run_sleep_cycle(store, llm_caller=quiet, keep_min=1)["pruned"]) == 1


# --- true names ---

def test_playbook_counts_the_guidance_it_gave(monkeypatch):
    monkeypatch.setattr(playbook, "enabled", lambda *a: True)
    playbook.add_entry("memory", "Prefer facts.")
    playbook.add_entry("skills", "Prefer steps.")
    playbook.augment_system("base", "memory")
    playbook.augment_system("base", "memory")
    assert {e["guidance"]: e["uses"] for e in playbook.load()} == {"Prefer facts.": 2, "Prefer steps.": 0}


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


def test_every_kind_self_improvement_accepts_is_one_something_reads():
    # skill: promote() writes it as a draft the skill loader reads.
    # tool: `janus self-improve show` reads its bundle and runs it once.
    from janus_cli.main import _show_tool_proposal
    readers = {"skill": self_improve.promote, "tool": _show_tool_proposal}
    assert set(self_improve.ALLOWED_KINDS) == set(readers)
