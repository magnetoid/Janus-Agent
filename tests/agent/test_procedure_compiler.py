"""The sleep step that compiles the gateway check into a proposal (phase 1)."""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from agent import procedure_compiler as pc
from agent import self_improve as si
from agent.compile_checks import SandboxUnavailable
from agent.compile_writer import split_holdout
from janus_constants import get_janus_home
from tests.agent.compile_helpers import SPIKE, SPIKE_CASES, local_runner

EVIDENCE = [c["evidence"] for c in SPIKE_CASES]
VERDICT_OF = {json.dumps(c["evidence"], sort_keys=True): c["expected"] for c in SPIKE_CASES}
SHOWN, HELD = split_holdout(EVIDENCE)


def _labels(snaps):
    return [{"snapshot": i, "expected": VERDICT_OF[json.dumps(s, sort_keys=True)]} for i, s in enumerate(snaps)]


def _caller(tool=SPIKE, calls=None, held_labels=None):
    writer = json.dumps({"tool.py": tool, "labels": _labels(SHOWN),
                         "skill_note.md": "Run gateway_health; restart only on hung/down/duplicate, with OK."})
    labeller = json.dumps({"labels": held_labels if held_labels is not None else _labels(HELD)})

    def call(**kwargs):
        if calls is not None:
            calls.append(kwargs)
        text = writer if kwargs["task"] == "procedure_compile" else labeller
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))])
    return call


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(pc, "enabled", lambda: True)
    monkeypatch.setattr(si, "enabled", lambda config=None: True)
    monkeypatch.setattr(pc, "gateway_snapshots", lambda home, **k: list(EVIDENCE))


def _run(calls=None, tool=SPIKE, probe=lambda: None):
    return pc.compile_gateway_check(llm_caller=_caller(tool, calls), runner=local_runner, probe=probe)


def _bundles():
    root = get_janus_home() / "learning" / "compile"
    return sorted(root.iterdir()) if root.exists() else []


def test_flag_off_does_nothing():
    calls = []
    out = _run(calls)
    assert out["proposed"] is None and out["rejected"] == "disabled"
    assert calls == [] and _bundles() == []


def test_good_run_leaves_bundle_and_proposal(on):
    out = _run()
    assert out["rejected"] is None and out["proposed"]
    bundle = _bundles()[0]
    for name in ("tool.py", "cases.json", "skill_note.md", "REVIEW.md", "checks.json"):
        assert (bundle / name).is_file(), name
    review = (bundle / "REVIEW.md").read_text(encoding="utf-8")
    assert "janus self-improve show " + out["proposed"] in review and "4 cases" in review
    assert "1 of them were held out" in review
    rec = si.get(out["proposed"])
    assert rec["kind"] == "tool" and rec["target"] == "plugins/compiled-gateway-health"
    assert rec["content"] == str(bundle) == out["bundle"]


def test_sandbox_down_spends_nothing(on):
    calls = []

    def probe():
        raise SandboxUnavailable("docker is not running")
    out = _run(calls, probe=probe)
    assert out["proposed"] is None and "docker" in out["rejected"]
    assert calls == [] and _bundles() == []


def test_sandbox_none_spends_nothing(on, monkeypatch):
    monkeypatch.setattr(pc, "_sandbox", lambda: "none")
    calls = []
    out = _run(calls)
    assert out["proposed"] is None and "sandbox" in out["rejected"] and calls == []


def test_self_improve_off_spends_nothing(on, monkeypatch):
    monkeypatch.setattr(si, "enabled", lambda config=None: False)
    calls = []
    out = _run(calls)
    assert out["proposed"] is None and "self_improve" in out["rejected"] and calls == []


def test_too_little_evidence_spends_nothing(on, monkeypatch):
    monkeypatch.setattr(pc, "gateway_snapshots", lambda home, **k: EVIDENCE[:2])
    calls = []
    out = _run(calls)
    assert "not enough evidence" in out["rejected"] and calls == []


def test_capability_violation_rejects_and_keeps_bundle(on):
    out = _run(tool="import socket\n" + SPIKE)
    assert out["proposed"] is None and "socket" in out["rejected"]
    bundle = _bundles()[0]
    assert (bundle / "REJECTED.md").is_file() and not (bundle / "REVIEW.md").exists()
    assert si.load_archive() == []


def test_failing_cases_reject(on):
    broken = SPIKE.replace('return done("down"', 'return done("healthy"')
    out = _run(tool=broken)
    assert out["proposed"] is None and "case" in out["rejected"]


def test_writer_failure_rejects_without_bundle(on):
    def bad(**kwargs):
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="no"))])
    out = pc.compile_gateway_check(llm_caller=bad, runner=local_runner, probe=lambda: None)
    assert out["proposed"] is None and "JSON" in out["rejected"]


def test_pending_proposal_blocks_a_second_one(on):
    calls = []
    first = _run(calls)
    second = _run(calls)
    assert first["proposed"] and second["proposed"] is None
    assert "pending" in second["rejected"] and len(calls) == 2   # writer + labeller, once


def test_recent_rejection_blocks_a_new_one(on):
    first = _run()
    si.reject(first["proposed"])
    assert "rejected" in _run()["rejected"]


def test_memorising_tool_fails_the_held_out_case(on):
    # A lookup table of exactly the shown evidence, built from the writer's own prompt.
    table = {json.dumps(e, sort_keys=True): VERDICT_OF[json.dumps(e, sort_keys=True)] for e in SHOWN}
    tool = ("import json\nVERDICTS = ('healthy', 'hung', 'down', 'duplicate')\nT = " + repr(table) + "\n"
            "def gather(home): return {}\n"
            "def assess(e): return {'verdict': T.get(json.dumps(e, sort_keys=True), 'healthy'), 'why': []}\n")
    out = _run(tool=tool)
    assert out["proposed"] is None and "case" in out["rejected"]


def test_sleep_cycle_reports_compile_result(monkeypatch):
    from agent import sleep
    from tools.memory_tool import MemoryStore
    monkeypatch.setattr(pc, "enabled", lambda: True)
    monkeypatch.setattr(pc, "compile_gateway_check", lambda **k: {"proposed": "p9", "rejected": None})
    store = MemoryStore(); store.load_from_disk()
    rep = sleep.run_sleep_cycle(store, llm_caller=_caller())
    assert rep["compiled"] == {"proposed": "p9", "rejected": None}


def test_sleep_cycle_skips_compile_when_off():
    from agent import sleep
    from tools.memory_tool import MemoryStore
    store = MemoryStore(); store.load_from_disk()
    assert sleep.run_sleep_cycle(store, llm_caller=_caller())["compiled"] is None


def test_rejection_cooldown_counts_from_the_rejection(on):
    first = _run()
    old = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat()
    si._update(first["proposed"], ts=old)       # proposed long ago ...
    si.reject(first["proposed"])                # ... rejected just now
    assert "rejected" in _run()["rejected"]
