"""Every way out of a turn reports the same fields and records one outcome."""
import contextlib
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from agent import conversation_loop, turn_result
from run_agent import AIAgent


@pytest.fixture
def agent():
    with (
        patch("run_agent.get_tool_definitions", return_value=[]),
        patch("run_agent.check_toolset_requirements", return_value={}),
        patch("run_agent.OpenAI"),
    ):
        a = AIAgent(api_key="test-key-1234567890", base_url="https://openrouter.ai/api/v1",
                    quiet_mode=True, skip_context_files=True, skip_memory=True, max_iterations=3)
    a.client = MagicMock()
    a._cached_system_prompt = "You are helpful."
    a._use_prompt_caching = False
    a.compression_enabled = False
    a.save_trajectories = False
    a._fallback_chain = []
    return a


@pytest.fixture
def tracking(monkeypatch):
    monkeypatch.setenv("JANUS_FLAG_LEARNING__TRACK_OUTCOMES", "1")


def _say(content):
    msg = SimpleNamespace(content=content, tool_calls=None, reasoning_content=None, reasoning=None)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason="stop")], model="m", usage=None)


class BadRequest(Exception):
    status_code = 400


@contextlib.contextmanager
def _quiet(agent):
    with (
        patch.object(agent, "_persist_session") as persist,
        patch.object(agent, "_save_trajectory"),
        patch.object(agent, "_cleanup_task_resources"),
        patch.object(agent, "_sync_external_memory_for_turn") as sync,
        patch("janus_cli.plugins.invoke_hook", return_value=[]) as hook,
    ):
        yield SimpleNamespace(persist=persist, sync=sync, hook=hook)


def _answer(agent):
    agent.client.chat.completions.create.side_effect = [_say("Hi.")]


def _refused(agent):
    agent.client.chat.completions.create.side_effect = BadRequest("invalid request: no such field")


def _codex(agent):
    agent.api_mode = "codex_app_server"
    agent._run_codex_app_server_turn = lambda **kw: {
        "final_response": "Hi.", "messages": kw["messages"], "api_calls": 1, "completed": True, "partial": False}


@pytest.mark.parametrize("prepare", [_answer, _refused, _codex])
def test_each_exit_path_emits_exactly_one_outcome(agent, tracking, prepare):
    prepare(agent)
    with _quiet(agent):
        result = agent.run_conversation("hello")
    rows = turn_result.session_turns(agent.session_id)
    assert len(rows) == 1
    assert rows[0]["reason"] == result["turn_exit_reason"]
    assert rows[0]["status"] == result["verification"]["status"] == "unverified"
    assert rows[0]["checked"] is False


def test_nothing_is_stored_unless_outcomes_are_tracked(agent):
    _answer(agent)
    with _quiet(agent):
        agent.run_conversation("hello")
    assert not turn_result.store_path().exists()


def test_early_return_gains_reason_and_session_id(agent):
    _refused(agent)
    with _quiet(agent):
        result = agent.run_conversation("hello")
    assert result["failed"] is True
    assert result["turn_exit_reason"] == "error"
    assert result["session_id"] == agent.session_id
    for key in ("estimated_cost_usd", "cost_status", "cost_unpriced_calls", "input_tokens"):
        assert key in result


@pytest.mark.parametrize("result, reason", [
    ({"interrupted": True, "completed": False}, "interrupted_by_user"),
    ({"completed": False, "partial": True}, "error"),
    ({"completed": False, "failed": True}, "error"),
    ({"completed": True}, "text_response(early_return)"),
])
def test_a_missing_reason_follows_from_the_flags(result, reason):
    turn_result.finalize_turn(SimpleNamespace(session_id="s"), result)
    assert result["turn_exit_reason"] == reason


def test_what_the_turn_reported_is_kept():
    verification = {"status": "fail", "gaps": ["x"], "source": "evidence", "criteria_source": "", "rounds": 1}
    result = {"turn_exit_reason": "guardrail_halt", "session_id": "mine", "estimated_cost_usd": 3.0,
              "verification": verification}
    turn_result.finalize_turn(SimpleNamespace(session_id="other", session_estimated_cost_usd=9.0), result)
    assert result["turn_exit_reason"] == "guardrail_halt" and result["session_id"] == "mine"
    assert result["estimated_cost_usd"] == 3.0 and result["verification"] is verification


def test_a_failing_store_does_not_break_the_turn(agent, tracking, monkeypatch):
    _answer(agent)
    monkeypatch.setattr(turn_result, "store_path", MagicMock(side_effect=OSError("disk full")))
    with _quiet(agent):
        assert agent.run_conversation("hello")["final_response"] == "Hi."


def test_side_effect_call_counts_unchanged(agent):
    _answer(agent)
    with _quiet(agent) as inner:
        conversation_loop._run_conversation_inner(agent, "hello")
    _answer(agent)
    with _quiet(agent) as outer:
        conversation_loop.run_conversation(agent, "hello")
    assert inner.persist.call_count and inner.hook.call_count
    for name in ("persist", "sync"):
        assert getattr(inner, name).call_count == getattr(outer, name).call_count
    # on_session_start fires only on a session's first turn
    ends = lambda calls: [c.args[0] for c in calls.hook.call_args_list].count("on_session_end")
    assert ends(inner) == ends(outer) == 1


def test_an_error_after_the_check_keeps_the_reply_it_was_about(agent, monkeypatch):
    from agent import completion_gate

    gate = completion_gate.CompletionGate({"mode": "enforce"})
    monkeypatch.setattr(gate, "review", MagicMock(side_effect=[f"{completion_gate.PREFIX} gaps", None]))
    monkeypatch.setattr(gate, "result", lambda: {"status": "fail", "gaps": ["g"], "rounds": 1})
    monkeypatch.setattr(completion_gate.CompletionGate, "from_config", lambda: gate)
    agent.client.chat.completions.create.side_effect = [_say("Done."), BadRequest("invalid request: no such field")]
    with _quiet(agent):
        result = agent.run_conversation("hello")
    assert result["final_response"] == "Done."
    assert result["completed"] is True and not result.get("failed") and not result.get("error")
    assert result["turn_exit_reason"].startswith("text_response")
    assert result["verification"]["status"] == "fail"
    assert result["messages"][-1]["role"] == "assistant"
