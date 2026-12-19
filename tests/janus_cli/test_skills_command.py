"""``janus skills …``: which part of Janus each action runs."""
import argparse

import pytest

import janus_cli.main as cli_main


@pytest.fixture
def skills(tmp_path, monkeypatch):
    """Parses and runs ``janus skills <words>``."""
    monkeypatch.setenv("JANUS_HOME", str(tmp_path))

    def run(*words):
        parser = argparse.ArgumentParser()
        cli_main._register_skills_command(parser.add_subparsers())
        args = parser.parse_args(["skills", *words])
        return args.func(args)

    return run


def _record(monkeypatch, target):
    seen = []
    monkeypatch.setattr(target, lambda args: seen.append(args))
    return seen


@pytest.mark.parametrize("words, expected", [
    (["browse"], {"page": 1, "size": 20, "source": "all"}),
    (["search", "pdf", "--source", "github", "--limit", "3", "--json"],
     {"query": "pdf", "source": "github", "limit": 3, "json": True}),
    (["install", "owner/repo/skill", "--category", "c", "--name", "n", "--force", "-y"],
     {"identifier": "owner/repo/skill", "category": "c", "name": "n", "force": True, "yes": True}),
    (["inspect", "x"], {"identifier": "x"}),
    (["list", "--source", "hub", "--enabled-only"], {"source": "hub", "enabled_only": True}),
    (["check"], {"name": None}),
    (["update", "x"], {"name": "x"}),
    (["audit", "--deep"], {"name": None, "deep": True}),
    (["uninstall", "x"], {"name": "x"}),
    (["reset", "x", "--restore", "--yes"], {"name": "x", "restore": True, "yes": True}),
    (["opt-out", "--remove", "-y"], {"remove": True, "yes": True}),
    (["opt-in", "--sync"], {"sync": True}),
    (["repair-official", "all", "--restore", "-y"], {"name": "all", "restore": True, "yes": True}),
    (["publish", "some/dir", "--to", "clawhub", "--repo", "o/r"],
     {"skill_path": "some/dir", "to": "clawhub", "repo": "o/r"}),
    (["snapshot", "export", "-"], {"snapshot_action": "export", "output": "-"}),
    (["snapshot", "import", "f.json", "--force"],
     {"snapshot_action": "import", "input": "f.json", "force": True}),
    (["tap", "list"], {"tap_action": "list"}),
    (["tap", "add", "o/r"], {"tap_action": "add", "repo": "o/r"}),
    (["tap", "remove", "t"], {"tap_action": "remove", "name": "t"}),
])
def test_hub_actions_get_their_options(skills, monkeypatch, words, expected):
    seen = _record(monkeypatch, "janus_cli.skills_hub.skills_command")
    skills(*words)
    [args] = seen
    assert args.skills_action == words[0]
    assert {key: getattr(args, key) for key in expected} == expected


def test_no_action_goes_to_the_hub(skills, monkeypatch):
    seen = _record(monkeypatch, "janus_cli.skills_hub.skills_command")
    skills()
    assert seen[0].skills_action is None


def test_config_needs_a_terminal(skills, monkeypatch):
    seen = _record(monkeypatch, "janus_cli.skills_config.skills_command")
    asked = []
    monkeypatch.setattr(cli_main, "_require_tty", asked.append)
    skills("config")
    assert asked and len(seen) == 1


@pytest.mark.parametrize("words, expected", [
    (["history", "x", "--json"], {"json": True}),
    (["diff", "x"], {"version": None}),
    (["undo", "x", "abc", "--force"], {"version": "abc", "force": True}),
])
def test_version_actions(skills, monkeypatch, words, expected):
    seen = []
    monkeypatch.setattr("janus_cli.skills_versions_cli.run", lambda args: seen.append(args) or 7)
    assert skills(*words) == 7
    assert seen[0].name == "x"
    assert {key: getattr(seen[0], key) for key in expected} == expected


def test_graph_without_skills(skills, monkeypatch, capsys):
    monkeypatch.setattr("agent.skill_graph.build_graph_from_skills", lambda: None)
    monkeypatch.setattr("agent.skill_graph.graph_node_keys", list)
    skills("graph")
    assert "No agent-created skills" in capsys.readouterr().out


def test_graph_shows_the_state_and_needs_of_each_skill(skills, monkeypatch, capsys):
    states = {
        "ready": {"promotable": True, "refinement_needed": False, "reason": "works"},
        "weak": {"promotable": False, "refinement_needed": True, "reason": "fails"},
        "fine": {"promotable": False, "refinement_needed": False, "reason": "few runs"},
    }
    monkeypatch.setattr("agent.skill_graph.build_graph_from_skills", lambda: None)
    monkeypatch.setattr("agent.skill_graph.graph_node_keys", lambda: list(states))
    monkeypatch.setattr("agent.skill_graph.assess_all", lambda names: states)
    monkeypatch.setattr("agent.skill_graph.get_node", lambda name: {"promotion_level": 2} if name == "ready" else None)
    monkeypatch.setattr("agent.skill_graph.dependencies_of", lambda name: ["fine"] if name == "weak" else [])
    skills("graph")
    rows = {name: next(r for r in capsys_lines if f" {name} " in r)
            for capsys_lines in [capsys.readouterr().out.splitlines()] for name in states}
    assert "L2" in rows["ready"] and "promotable" in rows["ready"]
    assert "refine" in rows["weak"] and "needs fine" in rows["weak"]
    assert "stable" in rows["fine"] and "needs" not in rows["fine"]


@pytest.fixture
def session_with_messages(tmp_path, monkeypatch):
    from janus_state import SessionDB

    monkeypatch.setenv("JANUS_HOME", str(tmp_path))
    monkeypatch.setattr("janus_state.DEFAULT_DB_PATH", tmp_path / "state.db")
    db = SessionDB()
    for name in ("full", "empty"):
        db.create_session(name, "cli")
    db.append_message("full", "user", "build the report")
    db.close()


def _mined(monkeypatch, result):
    seen = []

    def mine(messages, existing_skill_names=None):
        seen.append(messages)
        return result

    monkeypatch.setattr("agent.skill_miner.mine_session_skills", mine)
    return seen


def test_mine_without_any_session(skills, monkeypatch, capsys):
    monkeypatch.setattr(cli_main, "_resolve_last_session", lambda source: None)
    skills("mine")
    assert "No session found" in capsys.readouterr().out


def test_mine_an_empty_session(skills, session_with_messages, monkeypatch, capsys):
    seen = _mined(monkeypatch, {})
    skills("mine", "--session", "empty")
    assert "has no messages" in capsys.readouterr().out
    assert not seen


@pytest.mark.parametrize("result, shown", [
    ({"error": "no model"}, ["Mining failed: no model"]),
    ({"written": []}, ["No new drafts or enrichment proposals"]),
    ({"written": ["report"], "flagged": [{"path": "bad", "issues": ["no steps", "no name"]}]},
     ["Drafted 1 skill(s)", "• report", "bad — failed verification: no steps; no name"]),
])
def test_mine_reports_the_result(skills, session_with_messages, monkeypatch, capsys, result, shown):
    seen = _mined(monkeypatch, result)
    monkeypatch.setattr(cli_main, "_resolve_last_session", lambda source: "full")
    skills("mine")
    out = capsys.readouterr().out
    for text in shown:
        assert text in out
    assert [m["content"] for m in seen[0]] == ["build the report"]
