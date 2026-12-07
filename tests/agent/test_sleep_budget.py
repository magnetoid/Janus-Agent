"""Sleep's model and budget: one metered caller behind every step of a cycle."""
import json
from types import SimpleNamespace

import pytest

from agent import autonomy_guard, cost_ledger, sleep
from tools.memory_tool import MemoryStore

SESSION = [{"role": "user", "content": "fix the build"}, {"role": "assistant", "content": "Done. " * 60}]


def _model(calls, *, tokens=1000):
    def call(**kw):
        calls.append(kw)
        usage = SimpleNamespace(prompt_tokens=tokens, completion_tokens=0, total_tokens=tokens)
        return SimpleNamespace(
            model="no-such-model", usage=usage,
            choices=[SimpleNamespace(message=SimpleNamespace(content="[]"))])
    return call


def _configure(text):
    from janus_constants import get_janus_home
    (get_janus_home() / "config.yaml").write_text(text, encoding="utf-8")


def _store(entries=()):
    store = MemoryStore()
    store.load_from_disk()
    for entry in entries:
        store.add("memory", entry)
    return store


def _cycle(llm, **kw):
    return sleep.run_sleep_cycle(
        _store(["The build uses make.", "The build uses ninja."]), llm_caller=llm,
        sessions=[SESSION] * 3, session_summaries=["did a thing"], **kw)


def test_sleep_model_override_reaches_every_step():
    _configure("sleep: {provider: openrouter, model: big/model}\n"
               "learning: {playbook: true}\nself_challenge: {enabled: true}\n")
    calls = []
    _cycle(_model(calls))
    assert len({c["task"] for c in calls}) >= 3
    assert {(c["provider"], c["model"]) for c in calls} == {("openrouter", "big/model")}


def test_without_one_each_step_uses_its_own_model():
    calls = []
    _cycle(_model(calls))
    assert {(c.get("provider"), c.get("model")) for c in calls} == {(None, None)}


def test_sleep_calls_reach_ledger():
    calls = []
    report = _cycle(_model(calls))
    rows = cost_ledger.load_ledger()
    assert len(rows) == len(calls) > 0
    assert {r["session_id"] for r in rows} == {report["cycle"]}
    assert report["cost_usd"] == pytest.approx(sum(r["cost_usd"] for r in rows)) and report["cost_usd"] > 0


def test_cycle_stops_at_cost_cap():
    _configure("sleep: {max_cost_usd: 0.015}\n")  # a call costs 0.01
    calls = []
    report = _cycle(_model(calls))
    assert len(calls) == 2
    assert "0.015" in report["stopped"] and report["error"] is None
    assert sleep.load_sleep_state()["last_run"]  # not tried again at once
    assert report["stopped"] in sleep.render_dream_digest(report)


def test_the_cap_is_not_an_error_a_step_can_swallow(monkeypatch):
    _configure("sleep: {max_cost_usd: 0.005}\n")
    tried = []

    def step(msgs, store, llm_caller, **kw):
        for _ in range(3):
            try:
                llm_caller(task="x", messages=[])
            except Exception:
                tried.append("carried on without its check")
        return {"added": {}}

    monkeypatch.setattr("agent.memory_miner.mine_session_memory", step)
    assert _cycle(_model([]))["stopped"] and tried == []


@pytest.mark.parametrize("cap", ["0", "-1", "nonsense", "null"])
def test_no_cap(cap):
    _configure(f"sleep: {{max_cost_usd: {cap}}}\n")
    calls = []
    assert not _cycle(_model(calls))["stopped"] and len(calls) > 2


def test_frozen_autonomy_skips_cycle(monkeypatch):
    ran = []
    monkeypatch.setattr(sleep, "run_sleep_cycle", lambda *a, **k: ran.append(1) or {})
    autonomy_guard.freeze("test")
    assert sleep.maybe_run_sleep(store=_store()) is None and ran == []
    assert not sleep.load_sleep_state().get("last_run")
    autonomy_guard.unfreeze()
    sleep.maybe_run_sleep(store=_store())
    assert ran == [1]


def test_freezing_stops_a_running_cycle_but_not_one_the_user_ran():
    calls = []

    def llm(**kw):
        autonomy_guard.freeze("test")
        return _model(calls)(**kw)

    assert "frozen" in _cycle(llm, unattended=True)["stopped"] and len(calls) == 1
    assert not _cycle(llm)["stopped"] and len(calls) > 2


def test_the_interval_can_be_nightly():
    now = 1_000_000.0
    from datetime import datetime, timezone
    state = {"last_run": datetime.fromtimestamp(now - 25 * 3600, timezone.utc).isoformat()}
    assert sleep.should_run_sleep(now, state, 24) and not sleep.should_run_sleep(now, state, 168)


def test_cost_and_stop_are_in_the_log():
    _configure("sleep: {max_cost_usd: 0.005}\n")
    report = _cycle(_model([]))
    row = json.loads(sleep.sleep_log_path().read_text(encoding="utf-8").splitlines()[-1])
    assert (row["cycle"], row["cost_usd"]) == (report["cycle"], report["cost_usd"])
