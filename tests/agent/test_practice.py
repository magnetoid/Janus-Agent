"""Proactive practice on verified failures (agent/practice.py)."""
import json
from types import SimpleNamespace

import pytest

from agent import cost_ledger, gap_seeker, lessons, outcome_tracker, practice, sleep
from agent.evals import EvalSpec, _run_spec_turns
from agent.evidence import TurnEvidence

TASK = {"instruction": "Write rev.py with a rev(s) that reverses s.",
        "check": "python3 -c \"from rev import rev; assert rev('ab') == 'ba'\""}
CONFIG = {"self_challenge": {"enabled": True, "max_per_cycle": 2, "sandbox": "docker"}}


def _llm(reply=TASK, calls=None):
    def call(**kw):
        if calls is not None:
            calls.append(kw)
        content = reply if isinstance(reply, str) else json.dumps(reply)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])
    return call


def _run(status="pass", **extra):
    return {"final_response": "Used slicing: s[::-1].", "done_when_status": status, "estimated_cost_usd": 0.25,
            "cost_status": "actual", **extra}


@pytest.fixture
def gap():
    outcome_tracker.record_outcome("s1", False, note="reverse a string", source="verified", verification="fail")


@pytest.fixture(autouse=True)
def learning_on(monkeypatch):
    monkeypatch.setattr(sleep, "_learn_from_results", lambda: True)
    monkeypatch.setattr(gap_seeker, "_is_trusted", lambda sid: True)


def _drafts():
    from janus_constants import get_janus_home
    return sorted((get_janus_home() / "skills" / ".drafts").glob("*/SKILL.md"))


# --- gaps ---

def test_gaps_come_from_verified_failures(gap):
    outcome_tracker.record_outcome("s2", False, note="a classifier's guess")
    outcome_tracker.record_outcome("s3", True, note="worked", source="verified", verification="pass")
    asked = []
    found = gap_seeker.identify_gaps(llm_caller=_llm(calls=asked))
    assert [g["topic"] for g in found["gaps"]] == ["reverse a string"] and asked == []


def test_the_same_failure_is_one_gap_newest_first(gap):
    for sid, note in (("s2", "parse a date"), ("s3", "reverse a string")):
        outcome_tracker.record_outcome(sid, False, note=note, source="verified", verification="fail")
    assert [g["topic"] for g in gap_seeker.verified_gaps()] == ["reverse a string", "parse a date"]


# --- a round ---

def test_passed_practice_drafts_a_skill_and_closes_the_gap(gap):
    specs = []
    out = practice.run_practice(llm_caller=_llm(), config=CONFIG, attempt=lambda s, **k: specs.append(s) or _run())
    assert (out["attempted"], out["passed"], len(out["drafted"])) == (1, 1, 1)
    assert specs[0].done_when == [TASK["check"]] and TASK["check"] in specs[0].prompt
    assert "s[::-1]" in _drafts()[0].read_text(encoding="utf-8")
    assert gap_seeker.verified_gaps() == []


def test_a_new_failure_reopens_a_practised_gap(gap):
    practice.run_practice(llm_caller=_llm(), config=CONFIG, attempt=lambda s, **k: _run())
    outcome_tracker.record_outcome("s9", False, note="reverse a string", source="verified", verification="fail")
    assert len(gap_seeker.verified_gaps()) == 1


@pytest.mark.parametrize("status", ["fail", "unverified", "blocked", None])
def test_failed_practice_writes_nothing(gap, status):
    out = practice.run_practice(llm_caller=_llm(), config=CONFIG, attempt=lambda s, **k: _run(status))
    assert (out["attempted"], out["passed"]) == (1, 0)
    assert _drafts() == [] and lessons.load() == []
    assert len(gap_seeker.verified_gaps()) == 1


def test_a_failed_attempt_run_is_not_an_error(gap):
    def broken(spec, **kw):
        raise RuntimeError("timed out")
    out = practice.run_practice(llm_caller=_llm(), config=CONFIG, attempt=broken)
    assert (out["attempted"], out["passed"], out["error"]) == (1, 0, None)


@pytest.mark.parametrize("reply", ["no json", {"instruction": "x"}, {"instruction": "x", "check": " "},
                                   {"instruction": "x", "check": "true"}, {"instruction": "x", "check": "a\nb"}])
def test_a_task_without_a_real_check_is_not_run(gap, reply):
    out = practice.run_practice(llm_caller=_llm(reply), config=CONFIG, attempt=lambda s, **k: pytest.fail("ran"))
    assert out["attempted"] == 0


@pytest.mark.parametrize("sandbox", ["none", "local", "ssh"])
def test_nothing_runs_or_is_spent_without_a_sandbox(gap, sandbox):
    calls = []
    config = {"self_challenge": {**CONFIG["self_challenge"], "sandbox": sandbox}}
    out = practice.run_practice(llm_caller=_llm(calls=calls), config=config,
                                attempt=lambda s, **k: pytest.fail("ran"))
    assert calls == [] and "sandbox" in out["skipped"]


def test_off_by_default(gap):
    out = practice.run_practice(llm_caller=lambda **k: pytest.fail("asked"), config={})
    assert out["attempted"] == 0


# --- isolation and budget ---

def test_practice_runs_in_isolated_home(gap, monkeypatch):
    from janus_constants import get_janus_home
    import yaml
    seen = {}

    def isolated(spec, *, home, workspace, timeout_s, env):
        seen.update(spec=spec, home=home, workspace=workspace, env=env,
                    config=yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8")))
        return _run()

    monkeypatch.setattr("agent.eval_worker.run_spec_isolated", isolated)
    out = practice.run_practice(llm_caller=_llm(), config=CONFIG)
    assert out["passed"] == 1
    assert seen["home"] != get_janus_home() and not seen["home"].exists() and not seen["workspace"].exists()
    assert seen["env"]["TERMINAL_ENV"] == "docker" == seen["config"]["terminal"]["backend"]
    assert seen["spec"].toolsets == ["terminal", "file"] and not seen["spec"].use_memory


def _attempted(monkeypatch, config_yaml, **kw):
    """The child's config and environment for one attempt."""
    import yaml
    from janus_constants import get_janus_home
    (get_janus_home() / "config.yaml").write_text(config_yaml, encoding="utf-8")
    seen = {}

    def isolated(spec, *, home, workspace, timeout_s, env):
        seen.update(env=env, config=yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8")))
        return _run()

    monkeypatch.setattr("agent.eval_worker.run_spec_isolated", isolated)
    practice._attempt_isolated(EvalSpec(name="x", prompt="x", checks=[]), backend="docker", **kw)
    return seen


def test_each_attempt_has_a_sandbox_of_its_own(monkeypatch):
    seen = _attempted(monkeypatch, "terminal: {docker_volumes: ['/home/me:/me'], docker_forward_env: [A_TOKEN]}\n")
    for key, value in seen["env"].items():
        if value is not None:
            monkeypatch.setenv(key, value)
    from tools.terminal_tool import _get_env_config
    used = _get_env_config()
    for key in ("docker_persist_across_processes", "container_persistent", "docker_volumes", "docker_forward_env",
                "docker_env", "docker_mount_cwd_to_workspace"):
        assert not used[key] and not seen["config"]["terminal"][key], key


@pytest.mark.parametrize("limit, left, cap", [(0.1, 5, 0.1), (5, 0.1, 0.1), (0, 5, 5), (0.1, None, 0.1)])
def test_an_attempt_keeps_to_the_tighter_limit(monkeypatch, limit, left, cap):
    seen = _attempted(monkeypatch, f"budget: {{session_cost_usd: {limit}}}\n", max_cost_usd=left)
    assert seen["config"]["budget"]["session_cost_usd"] == cap


def test_practice_respects_budget(gap, monkeypatch):
    monkeypatch.setattr(sleep, "_config", lambda s, k, d: 0.3 if k == "max_cost_usd" else d)
    for i in range(3):
        outcome_tracker.record_outcome(f"t{i}", False, note=f"task {i}", source="verified", verification="fail")
    model = sleep._SleepModel(_llm(), "sleep-x", unattended=False)
    caps = []
    config = {"self_challenge": {**CONFIG["self_challenge"], "max_per_cycle": 9}}
    with pytest.raises(sleep.CycleStopped):
        practice.run_practice(llm_caller=model, config=config,
                              attempt=lambda s, **k: caps.append(k["max_cost_usd"]) or _run("fail"))
    assert caps == [pytest.approx(0.3), pytest.approx(0.05)]
    assert [r["cost_usd"] for r in cost_ledger.load_ledger()] == [0.25, 0.25]


def test_a_run_whose_cost_is_unknown_ends_a_capped_cycle(gap, monkeypatch):
    monkeypatch.setattr(sleep, "_config", lambda s, k, d: 5 if k == "max_cost_usd" else d)

    def broken(spec, **kw):
        raise RuntimeError("timed out")

    with pytest.raises(sleep.CycleStopped, match="cost"):
        practice.run_practice(llm_caller=sleep._SleepModel(_llm(), "c", unattended=False),
                              config=CONFIG, attempt=broken)


def test_sleep_practises_on_results_only_when_learning_from_them(monkeypatch):
    from tools.memory_tool import MemoryStore
    monkeypatch.setattr("agent.self_challenge.enabled", lambda *a: True)
    ran = []
    monkeypatch.setattr(practice, "run_practice", lambda **k: ran.append("new") or {})
    monkeypatch.setattr("agent.self_challenge.run_self_challenge", lambda **k: ran.append("old") or {})
    for on in (True, False):
        monkeypatch.setattr(sleep, "_learn_from_results", lambda on=on: on)
        sleep.run_sleep_cycle(MemoryStore(), llm_caller=_llm("[]"))
    assert ran == ["new", "old"]


# --- the check ---

@pytest.mark.parametrize("exit_code, status", [(0, "pass"), (1, "fail")])
def test_the_check_is_read_from_what_the_run_did(exit_code, status):
    class Agent:
        def run_conversation(self, prompt, system_message=None):
            self._turn_evidence = TurnEvidence()
            self._turn_evidence.record("terminal", {"command": "make check"},
                                       json.dumps({"output": "", "exit_code": exit_code}), is_error=bool(exit_code))
            return {"final_response": "Done."}

    spec = EvalSpec(name="t", prompt="p", checks=[], done_when=["make check"])
    assert _run_spec_turns(spec, lambda s: Agent())["done_when_status"] == status
