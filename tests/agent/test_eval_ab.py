"""A/B on any config key: each arm runs every spec in a fresh home of its own."""
from pathlib import Path

import pytest
import yaml

from agent import eval_trend as et
from agent import eval_worker
from agent.evals import EvalSpec
from janus_constants import get_janus_home


def _specs():
    return [
        EvalSpec(name="a", prompt="p", checks=[{"type": "contains", "value": "x"}]),
        EvalSpec(name="b", prompt="p", checks=[{"type": "contains", "value": "y"}]),
    ]


def _home_config(home: Path) -> dict:
    path = Path(home) / "config.yaml"
    if not path.is_file():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


@pytest.fixture
def base_config():
    home = get_janus_home()
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.yaml").write_text(
        "agent:\n  max_turns: 30\n", encoding="utf-8"
    )
    return home


@pytest.fixture
def worker(monkeypatch):
    """A stand-in eval worker: records each run's home and passes ``b`` only
    when the home's config has ``agent.max_turns: 7``."""
    calls = []

    def fake_run(spec, *, home, workspace, timeout_s, child_argv=None):
        config = _home_config(home)
        mode = (config.get("agent") or {}).get("max_turns")
        calls.append({"spec": spec.name, "home": Path(home), "mode": mode,
                      "home_existed": Path(home).is_dir()})
        passing = {"a", "b"} if mode == 7 else {"a"}
        text = spec.checks[0]["value"] if spec.name in passing else ""
        return {
            "final_response": text,
            "messages": [],
            "turn_exit_reason": "text_response(stop)",
            "estimated_cost_usd": 0.5,
            "cost_status": "estimated",
        }

    monkeypatch.setattr(eval_worker, "run_spec_isolated", fake_run)
    return calls


def test_each_arm_has_own_home_and_sees_only_its_override(base_config, worker):
    out = et.compare_config({"agent.max_turns": 7}, specs=_specs())

    assert out["overrides"] == {"agent.max_turns": 7}
    assert out["base"]["pass_rate"] == 0.5
    assert out["variant"]["pass_rate"] == 1.0
    assert out["delta"] == 0.5
    assert out["per_eval"]["b"] == {"base": 0.0, "variant": 1.0}

    base_modes = {c["mode"] for c in worker[:2]}
    variant_modes = {c["mode"] for c in worker[2:]}
    assert base_modes == {30}
    assert variant_modes == {7}
    # Every run had a home of its own, and none of them was the real home.
    homes = [c["home"] for c in worker]
    assert len(set(homes)) == len(homes) == 4
    assert all(c["home_existed"] for c in worker)
    assert base_config not in homes
    # The override never reached the real home.
    assert _home_config(base_config)["agent"]["max_turns"] == 30
    # The throwaway homes are gone afterwards.
    assert not any(h.exists() for h in homes)


def test_trials_count_pass_k_per_arm(base_config, monkeypatch):
    # ``a`` passes on the variant's first trial only: not reliable, so pass^k
    # counts it as failed and the pass fraction shows 0.5.
    seen = {"variant_a": 0}

    def flaky(spec, *, home, workspace, timeout_s, child_argv=None):
        mode = (_home_config(home).get("agent") or {}).get("max_turns")
        ok = False
        if spec.name == "a" and mode == 7:
            seen["variant_a"] += 1
            ok = seen["variant_a"] == 1
        return {"final_response": "x" if ok else "", "messages": []}

    monkeypatch.setattr(eval_worker, "run_spec_isolated", flaky)
    out = et.compare_config({"agent.max_turns": 7}, specs=_specs()[:1], trials=2)
    assert out["trials"] == 2
    assert out["per_eval"]["a"] == {"base": 0.0, "variant": 0.5}
    assert out["variant"]["passed"] == 0
    assert out["variant"]["runs"] == 2


def test_arm_reports_false_done_and_cost(base_config, worker):
    out = et.compare_config({"agent.max_turns": 7}, specs=_specs())
    # Base: both runs claimed done, one failed.
    assert out["base"]["false_done_rate"] == 0.5
    assert out["variant"]["false_done_rate"] == 0.0
    assert out["base"]["cost_usd"] == 1.0
    assert out["base"]["cost_per_pass"] == 1.0
    assert out["variant"]["cost_per_pass"] == 0.5


def test_terminal_settings_are_refused(base_config, worker):
    # The worker takes its terminal backend from the environment it inherits,
    # not from the home's config, so a terminal override would compare nothing.
    with pytest.raises(ValueError, match="terminal"):
        et.compare_config({"terminal.backend": "docker"}, specs=_specs())
    assert worker == []


def test_no_overrides_is_refused(base_config, worker):
    with pytest.raises(ValueError):
        et.compare_config({}, specs=_specs())


def test_unknown_keys_are_reported(base_config, worker):
    out = et.compare_config(
        {"agent.max_turns": 7, "agnet.max_turns": 7}, specs=_specs()
    )
    assert out["unknown_keys"] == ["agnet.max_turns"]


def test_the_real_home_is_unchanged(base_config, worker):
    before = sorted(p.relative_to(base_config) for p in base_config.rglob("*"))
    text = (base_config / "config.yaml").read_text(encoding="utf-8")
    et.compare_config({"agent.max_turns": 7}, specs=_specs())
    assert sorted(p.relative_to(base_config) for p in base_config.rglob("*")) == before
    assert (base_config / "config.yaml").read_text(encoding="utf-8") == text


def test_run_evals_takes_overrides_only_with_a_fresh_isolated_home(tmp_path):
    from agent.evals import run_evals

    with pytest.raises(ValueError):
        run_evals(_specs(), save_results=False, overrides={"agent.max_turns": 7})
    with pytest.raises(ValueError):
        run_evals(_specs(), save_results=False, isolated=True, home=tmp_path,
                  overrides={"agent.max_turns": 7})


def test_an_env_flag_that_would_mask_the_override_is_refused(base_config, worker, monkeypatch):
    # JANUS_FLAG_* beats config.yaml and reaches both arms, so the override
    # would change nothing.
    monkeypatch.setenv("JANUS_FLAG_LEARNING__REFLEXION", "1")
    with pytest.raises(ValueError, match="JANUS_FLAG_LEARNING__REFLEXION"):
        et.compare_config({"learning.reflexion": False}, specs=_specs())
    assert worker == []
