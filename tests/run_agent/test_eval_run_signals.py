"""The eval runner reads claims and cost correctly from real run_conversation results."""
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from agent.evals import EvalSpec, run_evals
from agent.usage_pricing import CostResult
from run_agent import AIAgent

_SEARCH_TOOL = {
    "type": "function",
    "function": {"name": "web_search", "description": "search", "parameters": {"type": "object", "properties": {}}},
}


def _response(content, *, tool_calls=None, finish_reason="stop"):
    msg = SimpleNamespace(content=content, tool_calls=tool_calls, reasoning_content=None, reasoning=None)
    resp = SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason=finish_reason)], model="test/model")
    resp.usage = SimpleNamespace(prompt_tokens=100, completion_tokens=10, total_tokens=110)
    return resp


def _make_agent(**kwargs):
    with (
        patch("run_agent.get_tool_definitions", return_value=[_SEARCH_TOOL]),
        patch("run_agent.check_toolset_requirements", return_value={}),
        patch("run_agent.OpenAI"),
    ):
        agent = AIAgent(
            api_key="test-key-1234567890",
            base_url="https://openrouter.ai/api/v1",
            quiet_mode=True,
            skip_context_files=True,
            skip_memory=True,
            **kwargs,
        )
    agent.client = MagicMock()
    agent._cached_system_prompt = "You are helpful."
    agent._use_prompt_caching = False
    agent.tool_delay = 0
    agent.compression_enabled = False
    agent.save_trajectories = False
    return agent


def _run_one(agent, checks):
    spec = EvalSpec(name="real-loop", prompt="do the task", checks=checks)
    with (
        patch.object(agent, "_persist_session"),
        patch.object(agent, "_save_trajectory"),
        patch.object(agent, "_cleanup_task_resources"),
    ):
        return run_evals([spec], agent_runner=lambda s: agent.run_conversation(s.prompt), save_results=False)


def test_answer_on_the_last_allowed_call_is_a_claim():
    # The loop reports completed=False when the answer comes on the last
    # allowed API call, but the model still ended its own turn.
    agent = _make_agent(max_iterations=1)
    agent.client.chat.completions.create.return_value = _response("All done.")

    summary = _run_one(agent, [{"type": "contains", "value": "absent"}])

    assert summary["results"][0]["claimed_done"] is True
    assert summary["false_done_rate"] == 1.0


def test_one_unpriced_call_makes_the_run_cost_unknown():
    agent = _make_agent()
    search = SimpleNamespace(id="c1", type="function", function=SimpleNamespace(name="web_search", arguments="{}"))
    agent.client.chat.completions.create.side_effect = [
        _response("", tool_calls=[search], finish_reason="tool_calls"),
        _response("Done."),
    ]
    # The first call has no price; the last one does.
    prices = iter([
        CostResult(amount_usd=None, status="unknown", source="none", label="n/a"),
        CostResult(amount_usd=Decimal("0.01"), status="estimated", source="provider_models_api", label="~$0.01"),
    ])
    with (
        patch("agent.conversation_loop.estimate_usage_cost", side_effect=lambda *a, **k: next(prices)),
        patch("run_agent.handle_function_call", return_value="search result"),
    ):
        summary = _run_one(agent, [{"type": "contains", "value": "Done"}])

    assert summary["results"][0]["passed"] is True
    assert summary["results"][0]["cost_usd"] is None
    assert summary["cost_unknown_runs"] == 1
