"""The learning-gain eval (agent/learning_gain.py); no model is called."""
import argparse
import json
import sys

import pytest

from agent import learning_gain as lg
from agent import sleep, turn_result
from agent.evals import EvalSpec, bundled_evals_dir, load_eval_specs


_measure = lg.measure


def _spec(name, family="f", held_out=False):
    return EvalSpec(name=name, prompt="p", checks=[], family=family, held_out=held_out)


SPECS = [_spec("t1"), _spec("t2"), _spec("h1", held_out=True), _spec("alone", family="g"), _spec("none", family=None)]


class World:
    """Agents that pass a held-out task only in a home that slept on their family."""

    def __init__(self):
        self.ran, self.slept, self.homes = [], [], set()

    def attempt(self, spec, home):
        self.homes.add(home)
        learned = (home / "learned").exists()
        self.ran.append((spec.name, learned))
        (home / f"ran-{spec.name}").touch()
        return {"passed": learned or not spec.held_out, "cost_usd": 0.5, "session_id": spec.name, "messages": []}

    def sleep_in(self, home, runs):
        self.slept.append([r["session_id"] for r in runs])
        (home / "learned").touch()
        return {"cost_usd": 0.1, "graduated_facts": 2, "contrast_lessons": ["x"]}

    def measure(self, specs=SPECS, **kw):
        return _measure(specs, attempt=self.attempt, sleep_in=self.sleep_in, **kw)


def test_the_gain_is_with_learning_less_without():
    world = World()
    out = world.measure()
    assert world.ran == [("t1", False), ("t2", False), ("h1", False), ("h1", True)]
    assert world.slept == [["t1", "t2"]]
    found = out["families"]["f"]
    assert (found["without"], found["with"], found["gain"]) == (0.0, 1.0, 1.0)
    assert found["learned"] == {"facts": 2, "lessons": 1, "skill_drafts": 0}
    assert out["cost_usd"] == pytest.approx(2.1) and out["errors"] == []


def test_held_out_runs_do_not_reach_each_other_or_the_real_home():
    from janus_constants import get_janus_home
    world, seen = World(), []

    def attempt(spec, home):
        if spec.held_out:
            seen.append(sorted(p.name for p in home.glob("ran-*")))
        return World.attempt(world, spec, home)

    lg.measure([*SPECS, _spec("h2", held_out=True)], attempt=attempt, sleep_in=world.sleep_in)
    trained = ["ran-t1", "ran-t2"]
    assert seen == [[], trained, [], trained]
    assert get_janus_home() not in world.homes and not any(h.exists() for h in world.homes)


def test_trials_and_the_run_count_agree():
    world = World()
    world.measure(trials=3)
    assert len(world.ran) == lg.run_count(lg.families(SPECS), 3) == 12


def test_an_errored_run_counts_as_failed_and_the_cost_is_unknown():
    world = World()

    def attempt(spec, home):
        return {"error": "down", "cost_usd": None} if spec.held_out else world.attempt(spec, home)

    out = lg.measure(SPECS, attempt=attempt, sleep_in=world.sleep_in)
    assert out["families"]["f"]["with"] == 0.0 and out["cost_usd"] is None and len(out["errors"]) == 2


def test_a_failed_cycle_is_reported():
    def broken(home, runs):
        raise RuntimeError("no")
    out = lg.measure(SPECS, attempt=World().attempt, sleep_in=broken)
    assert out["errors"] == ["sleep: no"] and out["families"]["f"]["gain"] == 0.0


def test_nothing_to_measure():
    with pytest.raises(ValueError):
        World().measure([_spec("t1"), _spec("h", family="g", held_out=True)])


def test_every_bundled_family_can_be_measured():
    specs = load_eval_specs(bundled_evals_dir())
    assert set(lg.families(specs)) == {s.family for s in specs if s.family}


def test_the_child_sleeps_on_the_grades(monkeypatch, tmp_path):
    monkeypatch.setenv("JANUS_FLAG_LEARNING__TRACK_OUTCOMES", "1")
    seen = {}

    def cycle(store, *, sessions, session_ids):
        seen.update(sessions=sessions, found={i: turn_result.session_result(i) for i in session_ids})
        return {"cost_usd": 0.1}

    payload = json.dumps({"codex_token": "", "sessions": [{"session_id": "a", "passed": True, "messages": [{"role": "user", "content": "x"}]},
                          {"session_id": "b", "passed": False, "messages": []}]}).encode()
    monkeypatch.setattr(sleep, "run_sleep_cycle", cycle)
    monkeypatch.setattr(sys, "stdin", argparse.Namespace(buffer=argparse.Namespace(read=lambda: payload)))
    monkeypatch.setattr(sys, "argv", ["-c", str(tmp_path / "r.json")])
    lg.sleep_main()
    assert seen["found"] == {"a": "pass", "b": "fail"} and len(seen["sessions"]) == 2
    assert json.loads((tmp_path / "r.json").read_text(encoding="utf-8")) == {"cost_usd": 0.1}


@pytest.mark.parametrize("config, token", [("sleep: {provider: openai-codex}", "lent"), ("sleep: {provider: x}", "")])
def test_the_sleeping_child_is_lent_the_codex_sign_in(monkeypatch, tmp_path, config, token):
    from janus_cli import auth, runtime_provider
    (tmp_path / "config.yaml").write_text(config, encoding="utf-8")
    monkeypatch.setattr(runtime_provider, "resolve_runtime_provider", lambda **k: {"api_key": "lent"})
    monkeypatch.setattr(auth, "_codex_access_token_is_expiring", lambda *a: False)
    monkeypatch.setattr(auth, "_lent_codex_token", "")
    seen = []

    def child(argv, *, input, env, **k):
        assert "lent" not in str(argv) and "lent" not in env.values()
        with monkeypatch.context() as m:
            m.setattr(sys, "stdin", argparse.Namespace(buffer=argparse.Namespace(read=lambda: input)))
            m.setattr(sys, "argv", argv)
            lg.sleep_main()

    def cycle(store, *, sessions, session_ids):
        seen.append((auth.lent_codex_token(), session_ids))
        return {}

    monkeypatch.setattr(lg.subprocess, "run", child)
    monkeypatch.setattr(sleep, "run_sleep_cycle", cycle)
    lg._sleep_in(tmp_path, [{"session_id": "a", "messages": [], "passed": True}])
    assert seen == [(token, ["a"])]


@pytest.mark.parametrize("argv, code", [([], 0), (["--family", "f"], 0), (["--family", "zzz"], 1)])
def test_cli(monkeypatch, capsys, argv, code):
    from janus_cli import evals as cli
    monkeypatch.setattr("agent.evals.load_eval_specs", lambda *a: SPECS)
    monkeypatch.setattr(lg, "measure", lambda specs, **k: World().measure(specs))
    assert cli.cli_main(["learning", *argv]) == code
    if not code:
        text = capsys.readouterr().out
        assert "4 agent runs" in text and "+1.00" in text
