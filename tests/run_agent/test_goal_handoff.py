"""A goal's planned context handoff, and its state carried across compression."""
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from janus_cli import goals


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    from janus_state import SessionDB

    db = SessionDB(db_path=tmp_path / "state.db")
    monkeypatch.setattr(goals, "_get_session_db", lambda: db)
    settings = {"handoff": True, "track_progress": True}
    monkeypatch.setattr(goals, "_goals_config", lambda: settings)
    monkeypatch.setattr(goals, "judge_goal", lambda *a, **k: ("continue", "docs are missing", False))
    return settings


@pytest.fixture
def agent(cfg):
    from run_agent import AIAgent

    with patch("run_agent.OpenAI"), patch("run_agent.get_tool_definitions", return_value=[]):
        made = AIAgent(api_key="test-key-1234567890", base_url="https://openrouter.ai/api/v1", model="test/model",
                       quiet_mode=True, session_db=goals._get_session_db(), session_id="s1",
                       skip_context_files=True, skip_memory=True)
    made.client = MagicMock()
    made.client.chat.completions.create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(
            content="ok", tool_calls=None, reasoning_content=None, reasoning=None))], model="m", usage=None)
    made._cached_system_prompt = "You are helpful."
    made._use_prompt_caching = False
    made.compression_enabled = True
    made.context_compressor.threshold_tokens = 1000
    return made


def _goal():
    mgr = goals.GoalManager("s1")
    mgr.set("ship the parser")
    return mgr


def _turn(agent, tokens):
    history = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"m{i}"} for i in range(60)]
    short = ([{"role": "user", "content": "summary"}, {"role": "user", "content": "go on"}], "sys")
    with patch("agent.conversation_loop.estimate_request_tokens_rough", side_effect=[tokens] + [50] * 50), \
            patch.object(agent, "_compress_context", return_value=short) as compress, \
            patch.object(agent, "_persist_session"), patch.object(agent, "_save_trajectory"), \
            patch.object(agent, "_cleanup_task_resources"):
        agent.run_conversation("go on", conversation_history=history)
    return compress


def test_a_continuing_goal_hands_over_at_a_turn_boundary(agent):
    _goal().evaluate_after_turn("x")
    compress = _turn(agent, 700)  # under the normal threshold
    assert compress.call_count == 1
    focus = compress.call_args.kwargs["focus_topic"]
    assert "ship the parser" in focus and "docs are missing" in focus
    assert _turn(agent, 700).call_count == 0  # once per handoff


def test_a_small_context_is_not_handed_over(agent):
    _goal().evaluate_after_turn("x")
    assert _turn(agent, 400).call_count == 0


def test_no_handoff_without_the_flag(agent, cfg):
    cfg["handoff"] = False
    _goal().evaluate_after_turn("x")
    assert _turn(agent, 700).call_count == 0


def test_a_finished_goal_leaves_no_handoff(agent, monkeypatch):
    mgr = _goal()
    mgr.evaluate_after_turn("x")
    monkeypatch.setattr(goals, "judge_goal", lambda *a, **k: ("done", "ok", False))
    mgr.evaluate_after_turn("x")
    assert _turn(agent, 700).call_count == 0


def test_a_replaced_goal_does_not_hand_over_the_old_one(agent):
    mgr = _goal()
    mgr.evaluate_after_turn("x")
    mgr.clear()
    mgr.set("write the docs")
    assert _turn(agent, 700).call_count == 0


def test_compressions_that_do_not_help_stop_handoffs(agent):
    _goal().evaluate_after_turn("x")
    agent.context_compressor._ineffective_compression_count = 2
    assert _turn(agent, 700).call_count == 0


def _compress(agent):
    agent._session_db.create_session(session_id="s1", source="cli")
    tail = [{"role": "user", "content": "summary"}, {"role": "assistant", "content": "tail"}]
    with patch.object(agent.context_compressor, "compress", return_value=tail), \
            patch.object(agent, "_build_system_prompt", return_value="sys"), \
            patch("agent.conversation_compression.check_compression_model_feasibility"):
        return agent._compress_context([{"role": "user", "content": "m"}] * 9, "sys", approx_tokens=9000)[0]


def test_the_goals_state_is_put_back_after_compression(agent):
    _goal().evaluate_after_turn("x")
    agent._todo_store.write([{"id": "1", "content": "write docs", "status": "pending"}])
    out = _compress(agent)
    added = out[2:]
    assert len(added) == 1 and added[0]["role"] == "user"
    assert "ship the parser" in added[0]["content"] and "write docs" in added[0]["content"]


@pytest.mark.parametrize("off", ["flag", "paused", "none"])
def test_nothing_is_put_back_without_a_tracked_goal(agent, cfg, off):
    if off != "none":
        mgr = _goal()
        if off == "paused":
            mgr.pause()
    cfg["track_progress"] = off != "flag"
    assert len(_compress(agent)) == 2


def test_a_handoff_follows_the_session(agent):
    _goal().evaluate_after_turn("x")
    _compress(agent)
    assert "ship the parser" in goals.take_handoff(agent._session_db, agent.session_id)
