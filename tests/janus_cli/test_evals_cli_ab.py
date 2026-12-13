"""`janus evals ab --set key=value` compares the suite with and without a setting."""
import argparse

import pytest

from agent import eval_trend as et
from agent.evals import evals_dir
from janus_cli import evals as ev


def _parser():
    parent = argparse.ArgumentParser()
    ev.register_cli(parent)
    return parent


def _setup_specs():
    d = evals_dir()
    d.mkdir(parents=True, exist_ok=True)
    for name in ("memory-a", "other"):
        (d / f"{name}.yaml").write_text(
            f"name: {name}\nprompt: p\nchecks:\n  - type: contains\n    value: x\n",
            encoding="utf-8",
        )


def _fake_result(overrides, **_):
    arm = {"pass_rate": 0.5, "passed": 1, "total": 2, "runs": 2, "false_done_rate": 0.5,
           "cost_usd": 1.0, "cost_per_pass": 1.0, "cost_unknown_runs": 0,
           "horizon_minutes": 5.0, "errors": 0}
    return {"overrides": overrides, "unknown_keys": [], "trials": 1, "base": arm,
            "variant": dict(arm, pass_rate=1.0), "delta": 0.5,
            "per_eval": {"memory-a": {"base": 0.0, "variant": 1.0}}, "suite_hash": "h"}


def test_set_values_are_read_as_yaml():
    ns = _parser().parse_args(
        ["ab", "--set", "agent.max_turns=7", "--set", "learning.reflexion=true",
         "--set", "display.skin=classic", "--set", "model.default=a=b"]
    )
    assert ev._parse_overrides(ns.set) == {
        "agent.max_turns": 7,
        "learning.reflexion": True,
        "display.skin": "classic",
        "model.default": "a=b",
    }


@pytest.mark.parametrize("bad", ["agent.max_turns", "=7", "agent.max_turns="])
def test_malformed_set_is_an_error(bad):
    with pytest.raises(ValueError):
        ev._parse_overrides([bad])


def test_set_runs_compare_config_on_the_filtered_suite(monkeypatch, capsys):
    _setup_specs()
    seen = {}

    def fake(overrides, specs=None, **kwargs):
        seen["overrides"] = overrides
        seen["names"] = [s.name for s in specs]
        seen["trials"] = kwargs.get("trials")
        return _fake_result(overrides)

    monkeypatch.setattr(et, "compare_config", fake)
    ns = _parser().parse_args(
        ["ab", "--set", "agent.max_turns=7", "--filter", "memory", "--trials", "2"]
    )
    assert ns.func(ns) == 0
    assert seen == {"overrides": {"agent.max_turns": 7}, "names": ["memory-a"], "trials": 2}
    out = capsys.readouterr().out
    assert "base" in out and "variant" in out
    assert "+0.5" in out
    # It says how many agent runs it is about to make before it starts.
    assert "4 agent runs" in out


def test_flag_and_set_together_is_an_error(capsys):
    ns = _parser().parse_args(["ab", "learning.reflexion", "--set", "agent.max_turns=7"])
    assert ns.func(ns) == 2


def test_neither_flag_nor_set_is_an_error(capsys):
    ns = _parser().parse_args(["ab"])
    assert ns.func(ns) == 2


def test_compare_config_errors_are_reported(monkeypatch, capsys):
    _setup_specs()

    def refuse(overrides, specs=None, **kwargs):
        raise ValueError("terminal settings can't be compared yet")

    monkeypatch.setattr(et, "compare_config", refuse)
    ns = _parser().parse_args(["ab", "--set", "terminal.backend=docker"])
    assert ns.func(ns) == 1
    assert "terminal" in capsys.readouterr().err


def test_unknown_keys_are_warned_about(monkeypatch, capsys):
    _setup_specs()
    monkeypatch.setattr(
        et, "compare_config",
        lambda overrides, specs=None, **k: dict(_fake_result(overrides), unknown_keys=["agnet.max_turns"]),
    )
    ns = _parser().parse_args(["ab", "--set", "agnet.max_turns=7"])
    assert ns.func(ns) == 0
    assert "agnet.max_turns" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [
    ["ab", "--set", "display.skin=[x"],
    ["ab", "--set", "learning.reflexion=true", "--path", "/nonexistent/specs"],
])
def test_bad_input_is_an_error_not_a_traceback(argv, capsys):
    _setup_specs()
    ns = _parser().parse_args(argv)
    assert ns.func(ns) == 1
    assert "evals: ab failed" in capsys.readouterr().err


@pytest.mark.parametrize("extra", [["--filter", "x"], ["--trials", "3"]])
def test_flag_mode_refuses_options_it_does_not_use(extra):
    ns = _parser().parse_args(["ab", "learning.reflexion", *extra])
    assert ns.func(ns) == 2


def test_errors_and_unknown_costs_are_shown(monkeypatch, capsys):
    _setup_specs()

    def fake(overrides, specs=None, **kwargs):
        out = _fake_result(overrides)
        out["variant"] = dict(out["variant"], errors=2, cost_unknown_runs=1, cost_per_pass=None)
        return out

    monkeypatch.setattr(et, "compare_config", fake)
    ns = _parser().parse_args(["ab", "--set", "learning.reflexion=true"])
    assert ns.func(ns) == 0
    out = capsys.readouterr().out
    assert "variant: 2 run(s) errored" in out
    assert "variant: cost unknown for 1 run(s)" in out


def test_bundled_is_accepted():
    ns = _parser().parse_args(["ab", "--bundled", "--set", "agent.max_turns=7"])
    assert ns.bundled is True


def test_ab_saves_the_comparison_and_says_where(monkeypatch, capsys):
    _setup_specs()
    seen = {}

    def fake(overrides, **kwargs):
        seen.update(kwargs)
        out = _fake_result(overrides)
        out["base"]["passing_runs"] = 1
        return dict(out, results_path="/somewhere/ab.json")

    monkeypatch.setattr(et, "compare_config", fake)
    ns = _parser().parse_args(["ab", "--set", "learning.reflexion=true"])
    assert ns.func(ns) == 0
    assert seen["save"] is True
    shown = capsys.readouterr().out
    assert "/somewhere/ab.json" in shown
    assert "1/2" in shown  # runs passed, beside pass^k
