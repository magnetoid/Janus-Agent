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
           "horizon_minutes": 5.0}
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


def test_bundled_is_accepted():
    ns = _parser().parse_args(["ab", "--bundled", "--set", "agent.max_turns=7"])
    assert ns.bundled is True
