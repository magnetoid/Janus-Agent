"""A goal's judge uses what checking the work showed (goals.verified_judge)."""
from unittest.mock import MagicMock, patch

import pytest

from agent import turn_result
from janus_cli import goals

FAIL = {"status": "fail", "gaps": ["`pytest` failed with exit code 1"]}
BLOCKED = {"status": "blocked", "gaps": ["the API key"]}


@pytest.fixture
def judged(monkeypatch):
    """Evaluate a turn of an active goal; returns (decision, judge mock, manager)."""

    def go(verification=None, *, on=True, verdict=("done", "looks done", False), response="Done."):
        monkeypatch.setattr(goals, "_verified_judge_enabled", lambda: on)
        mgr = goals.GoalManager("sid")
        mgr.set("ship it")
        with patch.object(goals, "judge_goal", return_value=verdict) as judge:
            decision = mgr.evaluate_after_turn(response, verification=verification)
        return decision, judge, mgr

    return go


def test_it_is_off_by_default():
    assert goals._verified_judge_enabled() is False


def test_failed_verification_continues_without_judge(judged):
    decision, judge, _ = judged(FAIL)
    judge.assert_not_called()
    assert decision["should_continue"] and decision["verdict"] == "continue"
    assert "exit code 1" in decision["continuation_prompt"]
    assert "ship it" in decision["continuation_prompt"]


def test_a_failing_goal_still_runs_out_of_turns(judged, monkeypatch):
    monkeypatch.setattr(goals, "_verified_judge_enabled", lambda: True)
    mgr = goals.GoalManager("sid")
    mgr.set("ship it", max_turns=1)
    assert mgr.evaluate_after_turn("Done.", verification=FAIL)["status"] == "paused"


def test_blocked_pauses_not_done(judged):
    decision, judge, mgr = judged(BLOCKED)
    judge.assert_not_called()
    assert decision["status"] == "paused" and not decision["should_continue"]
    assert "the API key" in decision["message"] and "achieved" not in decision["message"]
    assert goals.load_goal("sid").paused_reason


def test_a_judge_that_says_blocked_pauses_too(judged):
    decision, _, _ = judged({"status": "unverified"}, verdict=("blocked", "needs a login", False))
    assert decision["status"] == "paused" and "needs a login" in decision["message"]


@pytest.mark.parametrize("verification", [None, {}, {"status": "unverified", "gaps": []}, {"status": "pass"}])
def test_missing_verification_uses_legacy_judge(judged, verification):
    decision, judge, _ = judged(verification)
    judge.assert_called_once()
    assert decision["status"] == "done"


@pytest.mark.parametrize("verification", [FAIL, BLOCKED])
def test_off_ignores_the_verification(judged, verification):
    decision, judge, _ = judged(verification, on=False)
    assert "blocked_is_done" not in judge.call_args.kwargs
    assert decision["status"] == "done"


@pytest.mark.parametrize("separate, verdict", [(False, "done"), (True, "blocked")])
def test_the_judge_tells_blocked_from_done(separate, verdict):
    client = MagicMock()
    client.chat.completions.create.return_value.choices[0].message.content = (
        '{"done": true, "blocked": true, "reason": "no key"}')
    with patch("agent.auxiliary_client.get_text_auxiliary_client", return_value=(client, "m")):
        kwargs = {"blocked_is_done": False} if separate else {}
        assert goals.judge_goal("g", "r", **kwargs)[0] == verdict
    system = client.chat.completions.create.call_args.kwargs["messages"][0]["content"]
    assert ("treat this as DONE" in system) is not separate


def test_the_last_verification_is_handed_over_once():
    result = {"session_id": "sid", "verification": FAIL}
    turn_result.finalize_turn(object(), result)
    assert FAIL.items() <= turn_result.take_verification("sid").items()
    assert turn_result.take_verification("sid") is None


def _kanban(monkeypatch, verifications, verdicts=(), **kw):
    monkeypatch.setattr(goals, "_verified_judge_enabled", lambda: True)
    prompts, blocked = [], []
    it = iter(verifications)
    judge = MagicMock(side_effect=list(verdicts))
    monkeypatch.setattr(goals, "judge_goal", judge)
    out = goals.run_kanban_goal_loop(
        task_id="t", goal_text="g", first_response="Done.",
        run_turn=lambda p: prompts.append(p) or "Done.", block_fn=blocked.append,
        task_status_fn=lambda: "running" if not prompts else "done",
        verification_fn=lambda: next(it), **kw)
    return out, prompts, blocked, judge


def test_kanban_failed_verification_continues_without_judge(monkeypatch):
    _, prompts, _, judge = _kanban(monkeypatch, [FAIL])
    judge.assert_not_called()
    assert "exit code 1" in prompts[0]


def test_kanban_blocked_blocks_the_card(monkeypatch):
    out, prompts, blocked, judge = _kanban(monkeypatch, [BLOCKED])
    assert out["outcome"] == "blocked_by_worker" and not prompts
    assert "the API key" in blocked[0]
