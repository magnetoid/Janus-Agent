"""`janus evals run` reports how often "done" was false and what a pass cost."""
import argparse

from agent import evals as agent_evals
from agent.evals import EvalSpec
from janus_cli import evals as ev


def test_run_prints_false_done_and_cost_per_pass(monkeypatch, capsys):
    specs = [EvalSpec(name=n, prompt="p", checks=[{"type": "contains", "value": "ok"}]) for n in ("a", "b", "c")]
    monkeypatch.setattr(agent_evals, "load_eval_specs", lambda path=None: specs)
    costs = {"a": 0.10, "b": 0.20, "c": 0.30}
    monkeypatch.setattr(
        agent_evals,
        "_default_agent_runner",
        lambda spec: {
            "final_response": "not yet" if spec.name == "c" else "ok",
            "messages": [],
            "completed": True,
            "estimated_cost_usd": costs[spec.name],
            "cost_status": "actual",
        },
    )

    rc = ev._cmd_run(argparse.Namespace(path=None, filter=None, model=None))

    out = capsys.readouterr().out
    assert rc == 1
    assert "false-done: 1 of 3 runs that said they were done failed their checks (33%)" in out
    assert "cost: $0.6000 total, $0.3000 per pass" in out


def test_run_says_cost_is_unknown_on_a_subscription_route(monkeypatch, capsys):
    specs = [EvalSpec(name="a", prompt="p", checks=[{"type": "contains", "value": "ok"}])]
    monkeypatch.setattr(agent_evals, "load_eval_specs", lambda path=None: specs)
    monkeypatch.setattr(
        agent_evals,
        "_default_agent_runner",
        lambda spec: {
            "final_response": "ok",
            "messages": [],
            "completed": True,
            "estimated_cost_usd": 0.0,
            "cost_status": "included",
        },
    )

    ev._cmd_run(argparse.Namespace(path=None, filter=None, model=None))

    out = capsys.readouterr().out
    assert "cost: unknown (no run was fully priced)" in out
    assert "$0.0000" not in out


def test_run_flags_a_total_that_misses_some_runs(monkeypatch, capsys):
    specs = [EvalSpec(name=n, prompt="p", checks=[{"type": "contains", "value": "ok"}]) for n in ("a", "b")]
    monkeypatch.setattr(agent_evals, "load_eval_specs", lambda path=None: specs)
    priced = {"a": {"estimated_cost_usd": 0.10, "cost_status": "actual"}, "b": {"cost_status": "unknown"}}
    monkeypatch.setattr(
        agent_evals,
        "_default_agent_runner",
        lambda spec: {"final_response": "ok", "messages": [], "completed": True, **priced[spec.name]},
    )

    ev._cmd_run(argparse.Namespace(path=None, filter=None, model=None))

    assert "(cost unknown for 1 run)" in capsys.readouterr().out
