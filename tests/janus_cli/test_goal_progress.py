"""A goal that knows how far it got: state in the prompt, run budgets, and noticing it is stuck."""
import types

import pytest

from janus_cli import goals


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    home = tmp_path / ".janus"
    home.mkdir()
    monkeypatch.setenv("JANUS_HOME", str(home))
    goals._DB_CACHE.clear()
    settings = {"track_progress": True}
    monkeypatch.setattr("janus_cli.config.load_config", lambda *a, **k: {"goals": settings})
    monkeypatch.setattr(goals, "judge_goal", lambda *a, **k: ("continue", "tests are missing", False))
    yield settings
    goals._DB_CACHE.clear()


def _manager(**kw):
    mgr = goals.GoalManager("s1", **kw)
    mgr.set("ship the parser")
    return mgr


def _checked(fingerprint="", cost=0.0, gaps=(), status="unverified"):
    return {"status": status, "gaps": list(gaps), "fingerprint": fingerprint, "cost_usd": cost}


def test_off_keeps_the_plain_prompt(cfg):
    cfg.clear()
    mgr = _manager()
    for _ in range(5):
        decision = mgr.evaluate_after_turn("did it", verification=_checked("same", 9.0))
    assert decision["should_continue"]
    assert decision["continuation_prompt"] == goals.CONTINUATION_PROMPT_TEMPLATE.format(goal="ship the parser")


def test_the_prompt_says_where_the_goal_stands(cfg, monkeypatch):
    cfg["max_cost_usd"] = 5
    mgr = _manager()
    mgr.add_subgoal("handles CRLF")
    mgr.add_subgoal("has docs")
    monkeypatch.setattr(goals, "judge_goal", lambda *a, report, **k: (
        report.update(met=["has docs"]), ("continue", "tests are missing", False))[1])
    prompt = mgr.evaluate_after_turn("x", verification=_checked("a", 1.25))["continuation_prompt"]
    assert "[ ] 1. handles CRLF" in prompt and "[x] 2. has docs" in prompt
    assert "tests are missing" in prompt
    assert "turn 1 of 20" in prompt and "$1.25 of $5.00" in prompt


def test_state_survives_a_round_trip_and_old_rows_load(cfg):
    mgr = _manager()
    mgr.evaluate_after_turn("x", verification=_checked("a", 0.5, ["test_crlf fails"]))
    again = goals.GoalManager("s1").state
    assert again.fingerprints == ["a"] and again.cost_usd == 0.5 and again.last_gaps == ["test_crlf fails"]
    old = goals.GoalState.from_json('{"goal": "g", "fingerprints": null, "cost_usd": "bad"}')
    assert old.fingerprints == [] and old.cost_usd == 0.0


def test_three_identical_turns_pause_with_a_question(cfg):
    mgr = _manager()
    for _ in range(2):
        assert mgr.evaluate_after_turn("x", verification=_checked("same"))["should_continue"]
    decision = mgr.evaluate_after_turn("x", verification=_checked("same"))
    assert decision["status"] == "paused" and not decision["should_continue"]
    assert "tests are missing" in decision["message"] and "?" in decision["message"]
    mgr.resume()
    assert mgr.evaluate_after_turn("x", verification=_checked("same"))["should_continue"]


@pytest.mark.parametrize("prints", [["a", "a", "b", "a", "a"], ["", "", "", ""], ["a", "a", "", "a"]])
def test_different_or_absent_work_is_not_stuck(cfg, prints):
    mgr = _manager()
    assert all(mgr.evaluate_after_turn("x", verification=_checked(p))["should_continue"] for p in prints)


def test_cost_budget_pauses_and_resume_renews_it(cfg):
    cfg["max_cost_usd"] = 1.0
    mgr = _manager()
    assert mgr.evaluate_after_turn("x", verification=_checked("a", 0.6))["should_continue"]
    decision = mgr.evaluate_after_turn("x", verification=_checked("b", 0.6))
    assert decision["status"] == "paused" and "$1.20" in decision["message"]
    mgr.resume()
    assert mgr.evaluate_after_turn("x", verification=_checked("c", 0.6))["should_continue"]


def test_time_budget_pauses(cfg, monkeypatch):
    cfg["max_hours"] = 2
    clock = [1_000_000.0]
    monkeypatch.setattr(goals, "time", types.SimpleNamespace(time=lambda: clock[0]))
    mgr = _manager()
    clock[0] += 3600
    assert mgr.evaluate_after_turn("x")["should_continue"]
    clock[0] += 3700
    assert mgr.evaluate_after_turn("x")["status"] == "paused"
    mgr.resume()
    assert mgr.evaluate_after_turn("x")["should_continue"]


def test_done_wins_over_budgets_and_stuck(cfg, monkeypatch):
    cfg["max_cost_usd"] = 0.1
    monkeypatch.setattr(goals, "judge_goal", lambda *a, **k: ("done", "ok", False))
    assert _manager().evaluate_after_turn("x", verification=_checked("a", 9))["status"] == "done"


def test_the_judge_says_which_criteria_are_met():
    raw = '{"done": false, "met": [2, 9, "x"], "reason": "r"}'
    assert goals._criteria_met(raw, ["a", "b"]) == ["b"]
    assert goals._criteria_met("nonsense", ["a"]) == []


def test_a_turns_result_carries_fingerprint_and_cost(cfg):
    from agent.evidence import TurnEvidence
    from agent.turn_result import finalize_turn, take_verification

    evidence = TurnEvidence()
    evidence.record("write_file", {"path": "a.py", "content": "x"}, '{"bytes_written": 1}', is_error=False)
    agent = types.SimpleNamespace(session_id="s9", session_estimated_cost_usd=3.0, _turn_start_cost=2.5,
                                  _turn_evidence=evidence)
    result = finalize_turn(agent, {"completed": True, "final_response": "x", "messages": []})
    taken = take_verification("s9")
    assert taken["fingerprint"] == evidence.fingerprint() != ""
    assert taken["cost_usd"] == pytest.approx(0.5)
    assert "fingerprint" not in result["verification"]
