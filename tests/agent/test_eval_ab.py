"""A/B on any config key: each arm runs every spec in a fresh home of its own."""
import json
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
        "learning:\n  reflexion: false\n", encoding="utf-8"
    )
    return home


@pytest.fixture
def worker(monkeypatch):
    """A stand-in eval worker: records each run's home and passes ``b`` only
    when the home's config has ``learning.reflexion: true``."""
    calls = []

    def fake_run(spec, *, home, workspace, timeout_s, child_argv=None):
        config = _home_config(home)
        mode = (config.get("learning") or {}).get("reflexion")
        calls.append({"spec": spec.name, "home": Path(home), "mode": mode,
                      "arm": "variant" if mode is True else "base",
                      "home_existed": Path(home).is_dir()})
        passing = {"a", "b"} if mode is True else {"a"}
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
    out = et.compare_config({"learning.reflexion": True}, specs=_specs())

    assert out["overrides"] == {"learning.reflexion": True}
    assert out["base"]["pass_rate"] == 0.5
    assert out["variant"]["pass_rate"] == 1.0
    assert out["delta"] == 0.5
    assert out["per_eval"]["b"] == {"base": 0.0, "variant": 1.0}

    base_modes = {c["mode"] for c in worker if c["arm"] == "base"}
    variant_modes = {c["mode"] for c in worker if c["arm"] == "variant"}
    assert base_modes == {False}
    assert variant_modes == {True}
    # Every run had a home of its own, and none of them was the real home.
    homes = [c["home"] for c in worker]
    assert len(set(homes)) == len(homes) == 4
    assert all(c["home_existed"] for c in worker)
    assert base_config not in homes
    # The override never reached the real home.
    assert _home_config(base_config)["learning"]["reflexion"] is False
    # The throwaway homes are gone afterwards.
    assert not any(h.exists() for h in homes)


def test_trials_count_pass_k_per_arm(base_config, monkeypatch):
    # ``a`` passes on the variant's first trial only: not reliable, so pass^k
    # counts it as failed and the pass fraction shows 0.5.
    seen = {"variant_a": 0}

    def flaky(spec, *, home, workspace, timeout_s, child_argv=None):
        mode = (_home_config(home).get("learning") or {}).get("reflexion")
        ok = False
        if spec.name == "a" and mode is True:
            seen["variant_a"] += 1
            ok = seen["variant_a"] == 1
        return {"final_response": "x" if ok else "", "messages": []}

    monkeypatch.setattr(eval_worker, "run_spec_isolated", flaky)
    out = et.compare_config({"learning.reflexion": True}, specs=_specs()[:1], trials=2)
    assert out["trials"] == 2
    assert out["per_eval"]["a"] == {"base": 0.0, "variant": 0.5}
    assert out["variant"]["passed"] == 0
    assert out["variant"]["runs"] == 2


def test_arm_reports_false_done_and_cost(base_config, worker):
    out = et.compare_config({"learning.reflexion": True}, specs=_specs())
    # Base: both runs claimed done, one failed.
    assert out["base"]["false_done_rate"] == 0.5
    assert out["variant"]["false_done_rate"] == 0.0
    assert out["base"]["cost_usd"] == 1.0
    assert out["base"]["cost_per_pass"] == 1.0
    assert out["variant"]["cost_per_pass"] == 0.5


@pytest.mark.parametrize("key, value", [
    # The worker takes its terminal backend from the environment it inherits.
    ("terminal.backend", "docker"),
    ("terminal", {"backend": "docker"}),
    # Read only by the interactive CLI; the eval agent's budget is the spec's.
    ("agent.max_turns", 40),
    # Applied through the environment by the parent's startup.
    ("security.redact_secrets", False),
    ("network.force_ipv4", True),
    # An external provider keys memories by account, so a run would read and
    # write the user's real memories.
    ("memory.provider", "mem0"),
    ("memory", {"provider": "mem0"}),
])
def test_settings_the_eval_agent_never_sees_are_refused(base_config, worker, key, value):
    with pytest.raises(ValueError, match=key.split(".")[0]):
        et.compare_config({key: value}, specs=_specs())
    assert worker == []


def test_no_overrides_is_refused(base_config, worker):
    with pytest.raises(ValueError):
        et.compare_config({}, specs=_specs())


def test_unknown_keys_are_reported(base_config, worker):
    out = et.compare_config(
        {"learning.reflexion": True, "learnin.reflexion": True}, specs=_specs()
    )
    assert out["unknown_keys"] == ["learnin.reflexion"]


def test_the_real_home_is_unchanged(base_config, worker):
    before = sorted(p.relative_to(base_config) for p in base_config.rglob("*"))
    text = (base_config / "config.yaml").read_text(encoding="utf-8")
    et.compare_config({"learning.reflexion": True}, specs=_specs())
    assert sorted(p.relative_to(base_config) for p in base_config.rglob("*")) == before
    assert (base_config / "config.yaml").read_text(encoding="utf-8") == text


def test_run_evals_takes_overrides_only_with_a_fresh_isolated_home(tmp_path):
    from agent.evals import run_evals

    with pytest.raises(ValueError):
        run_evals(_specs(), save_results=False, overrides={"learning.reflexion": True})
    with pytest.raises(ValueError):
        run_evals(_specs(), save_results=False, isolated=True, home=tmp_path,
                  overrides={"learning.reflexion": True})


def test_an_env_flag_that_would_mask_the_override_is_refused(base_config, worker, monkeypatch):
    # JANUS_FLAG_* beats config.yaml and reaches both arms, so the override
    # would change nothing.
    monkeypatch.setenv("JANUS_FLAG_LEARNING__REFLEXION", "1")
    with pytest.raises(ValueError, match="JANUS_FLAG_LEARNING__REFLEXION"):
        et.compare_config({"learning.reflexion": False}, specs=_specs())
    assert worker == []


def test_an_override_that_clashes_with_the_config_fails_before_any_run(base_config, worker):
    # learning.reflexion is a boolean, so nothing can be set beneath it.
    with pytest.raises(ValueError):
        et.compare_config({"learning.reflexion.depth": 2}, specs=_specs())
    assert worker == []


def test_cost_per_pass_is_unknown_when_any_cost_is(base_config, monkeypatch):
    costs = iter([1.0, None] * 4)

    def run(spec, *, home, workspace, timeout_s, child_argv=None):
        cost = next(costs)
        return {"final_response": spec.checks[0]["value"], "messages": [],
                "estimated_cost_usd": cost, "cost_status": "estimated" if cost else "unknown"}

    monkeypatch.setattr(eval_worker, "run_spec_isolated", run)
    out = et.compare_config({"learning.reflexion": True}, specs=_specs())
    assert out["base"]["cost_unknown_runs"] == 1
    assert out["base"]["cost_per_pass"] is None


def test_errored_runs_are_counted(base_config, monkeypatch):
    def run(spec, *, home, workspace, timeout_s, child_argv=None):
        if spec.name == "b":
            raise RuntimeError("worker died")
        return {"final_response": "x", "messages": []}

    monkeypatch.setattr(eval_worker, "run_spec_isolated", run)
    out = et.compare_config({"learning.reflexion": True}, specs=_specs())
    assert out["base"]["errors"] == 1
    assert out["variant"]["errors"] == 1


def test_arms_alternate_which_goes_first(base_config, worker):
    et.compare_config({"learning.reflexion": True}, specs=_specs()[:1], trials=2)
    assert [c["arm"] for c in worker] == ["base", "variant", "variant", "base"]


def test_a_config_change_during_the_run_does_not_reach_it(base_config, monkeypatch):
    seen = []

    def run(spec, *, home, workspace, timeout_s, child_argv=None):
        seen.append((_home_config(home).get("display") or {}).get("skin"))
        # Someone changes the real config while the A/B runs.
        (base_config / "config.yaml").write_text(
            "learning:\n  reflexion: false\ndisplay:\n  skin: changed\n", encoding="utf-8"
        )
        return {"final_response": "x", "messages": []}

    monkeypatch.setattr(eval_worker, "run_spec_isolated", run)
    et.compare_config({"learning.reflexion": True}, specs=_specs())
    assert seen == [None] * 4


def test_duplicate_spec_names_are_refused(base_config, worker):
    with pytest.raises(ValueError, match="a"):
        et.compare_config({"learning.reflexion": True}, specs=_specs()[:1] * 2)
    assert worker == []


def test_model_keys_are_known():
    assert et._known_key("model.default")
    assert et._known_key("model.provider")
    assert not et._known_key("learnin.reflexion")


class _CapturingAgent:
    seen: dict = {}

    def __init__(self, **kwargs):
        type(self).seen = kwargs


@pytest.mark.parametrize("model_cfg, want_model, want_provider", [
    ("model:\n  default: cfg-model\n  provider: openrouter\n", "cfg-model", "openrouter"),
    ("", "", None),
])
def test_the_eval_agent_uses_the_configured_model(monkeypatch, model_cfg, want_model, want_provider):
    # Without this the eval agent got an empty model, so model.default (and
    # any A/B on it) never reached it.
    import run_agent
    from agent.evals import _make_eval_agent

    home = get_janus_home()
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.yaml").write_text(model_cfg, encoding="utf-8")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setattr(run_agent, "AIAgent", _CapturingAgent)
    _make_eval_agent(EvalSpec(name="a", prompt="p", checks=[{"type": "contains", "value": "x"}]))
    assert _CapturingAgent.seen["model"] == want_model
    assert _CapturingAgent.seen["provider"] == want_provider


def test_a_spec_model_beats_the_configured_one(monkeypatch):
    import run_agent
    from agent.evals import _make_eval_agent

    home = get_janus_home()
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.yaml").write_text(
        "model:\n  default: cfg-model\n  provider: cfg-provider\n", encoding="utf-8"
    )
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setattr(run_agent, "AIAgent", _CapturingAgent)
    _make_eval_agent(EvalSpec(name="a", prompt="p", model="spec-model", provider="openrouter",
                              checks=[{"type": "contains", "value": "x"}]))
    assert _CapturingAgent.seen["model"] == "spec-model"
    assert _CapturingAgent.seen["provider"] == "openrouter"


def test_the_configured_endpoint_reaches_the_eval_agent(monkeypatch):
    # A proxy in model.base_url must be used, and an A/B on it must move it.
    import run_agent
    from agent.evals import _make_eval_agent

    home = get_janus_home()
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.yaml").write_text(
        "model:\n  default: claude-x\n  provider: anthropic\n"
        "  base_url: https://proxy.example.test/anthropic\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(run_agent, "AIAgent", _CapturingAgent)
    _make_eval_agent(EvalSpec(name="a", prompt="p", checks=[{"type": "contains", "value": "x"}]))
    assert _CapturingAgent.seen["base_url"].startswith("https://proxy.example.test/anthropic")
    assert _CapturingAgent.seen["provider"] == "anthropic"


def test_a_run_the_agent_aborted_is_an_error_not_a_plain_fail():
    # A rejected API key ends the run with failed=True and no reply; that is
    # the harness failing, not the model failing the task.
    from agent.evals import run_evals

    summary = run_evals(
        _specs()[:1], save_results=False,
        agent_runner=lambda spec: {"final_response": None, "messages": [], "failed": True,
                                   "error": "Error code: 401 - User not found."},
    )
    row = summary["results"][0]
    assert row["passed"] is False
    assert "401" in row["error"]


def test_a_spec_model_and_provider_get_that_providers_runtime(monkeypatch):
    # `janus evals run --model M --provider P`: the run must go to P's
    # endpoint with P's key, not to the configured provider's.
    import run_agent
    from agent.evals import _make_eval_agent

    home = get_janus_home()
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.yaml").write_text(
        "model:\n  default: cfg-model\n  provider: anthropic\n", encoding="utf-8"
    )
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setattr(run_agent, "AIAgent", _CapturingAgent)
    _make_eval_agent(EvalSpec(name="a", prompt="p", model="anthropic/claude-sonnet-5.5",
                              provider="openrouter", checks=[{"type": "contains", "value": "x"}]))
    assert _CapturingAgent.seen["model"] == "anthropic/claude-sonnet-5.5"
    assert _CapturingAgent.seen["provider"] == "openrouter"
    assert "openrouter.ai" in _CapturingAgent.seen["base_url"]


def test_reasoning_effort_can_be_compared(base_config, worker, monkeypatch):
    seen = []
    fake = eval_worker.run_spec_isolated

    def run(spec, *, home, **kw):
        seen.append((_home_config(home).get("agent") or {}).get("reasoning_effort"))
        return fake(spec, home=home, **kw)

    monkeypatch.setattr(eval_worker, "run_spec_isolated", run)
    et.compare_config({"agent.reasoning_effort": "high"}, specs=_specs()[:1])
    assert seen == [None, "high"]


@pytest.mark.parametrize("value", ["hihg", False, 3])
def test_a_misspelt_reasoning_effort_is_refused(base_config, worker, value):
    # It would be ignored, and both arms would run at the default.
    with pytest.raises(ValueError, match="reasoning_effort"):
        et.compare_config({"agent.reasoning_effort": value}, specs=_specs())
    assert worker == []


def _saved():
    from agent.evals import results_dir

    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted((results_dir() / "ab").glob("*.json"))]


def test_a_saved_comparison_keeps_the_summary_and_every_run(base_config, worker):
    out = et.compare_config({"learning.reflexion": True}, specs=_specs(), trials=2, save=True)

    [record] = _saved()
    assert record["finished"] is True
    for key in ("overrides", "base", "variant", "delta", "per_eval", "suite_hash"):
        assert record[key] == out[key]
    runs = [(r["arm"], r["trial"], r["name"], r["passed"]) for r in record["runs"]]
    assert len(set(runs)) == len(runs) == 8
    assert sum(passed for *_, passed in runs) == out["base"]["passing_runs"] + out["variant"]["passing_runs"] == 6
    assert Path(out["results_path"]).is_file()


def test_an_interrupted_comparison_keeps_the_runs_it_paid_for(base_config, worker, monkeypatch):
    fake = eval_worker.run_spec_isolated

    def run(spec, **kw):
        if len(worker) == 3:
            raise KeyboardInterrupt
        return fake(spec, **kw)

    monkeypatch.setattr(eval_worker, "run_spec_isolated", run)
    with pytest.raises(KeyboardInterrupt):
        et.compare_config({"learning.reflexion": True}, specs=_specs(), save=True)

    [record] = _saved()
    assert record["finished"] is False
    assert [(r["arm"], r["name"]) for r in record["runs"]] == [("base", "a"), ("base", "b"), ("variant", "a")]


def test_a_comparison_that_cannot_be_saved_still_reports(base_config, worker):
    from agent.evals import results_dir

    results_dir().parent.mkdir(parents=True, exist_ok=True)
    results_dir().write_text("in the way", encoding="utf-8")
    out = et.compare_config({"learning.reflexion": True}, specs=_specs(), save=True)
    assert out["delta"] == 0.5
    assert "results_path" not in out
