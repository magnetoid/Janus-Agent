"""The harness Janus owns: runs a compiled tool's cases and checks they pin its answers."""
import copy
import functools
import os
import shutil
import subprocess

import pytest

from agent.compile_checks import SandboxUnavailable, docker_probe, docker_runner, run_cases
from tests.agent.compile_helpers import SPIKE_CASES, local_runner, make_bundle

CONST = "VERDICTS = ('healthy', 'down')\ndef gather(home): return {}\ndef assess(e): return {'verdict': 'healthy'}\n"
LOOP = "VERDICTS = ('healthy', 'down')\ndef gather(home): return {}\ndef assess(e):\n    while True: pass\n"


def test_spike_cases_pass_all_checks(tmp_path):
    out = run_cases(make_bundle(tmp_path / "b"), runner=local_runner)
    assert out["ok"] is True, out
    assert len(out["cases"]) == 4 and all(c["ok"] for c in out["cases"])


def test_wrong_expected_fails(tmp_path):
    cases = copy.deepcopy(SPIKE_CASES)
    cases[0]["expected"] = "down"
    out = run_cases(make_bundle(tmp_path / "b", cases=cases), runner=local_runner)
    assert out["ok"] is False
    assert out["cases"][0]["ok"] is False and out["cases"][0]["got"] == "healthy"


def test_tool_that_ignores_evidence_fails_sensitivity(tmp_path):
    cases = [{"evidence": {"a": [1], "b": 2}, "expected": "healthy"}]
    out = run_cases(make_bundle(tmp_path / "b", CONST, cases), runner=local_runner)
    assert out["sensitive"][0]["ok"] is False and out["ok"] is False


def test_single_verdict_suite_is_rejected(tmp_path):
    cases = [c for c in SPIKE_CASES if c["expected"] == "healthy"]
    out = run_cases(make_bundle(tmp_path / "b", cases=cases), runner=local_runner)
    assert all(c["ok"] for c in out["cases"]) and out["ok"] is False


def test_unknown_expected_verdict_is_not_pinned(tmp_path):
    cases = copy.deepcopy(SPIKE_CASES) + [{"evidence": SPIKE_CASES[0]["evidence"], "expected": "fine"}]
    out = run_cases(make_bundle(tmp_path / "b", cases=cases), runner=local_runner)
    assert out["ok"] is False


def test_tool_prints_do_not_break_the_report(tmp_path):
    src = "print('noise')\n" + CONST.replace("return {'verdict'", "print('more'); return {'verdict'")
    out = run_cases(make_bundle(tmp_path / "b", src, [{"evidence": {}, "expected": "healthy"}]),
                    runner=local_runner)
    assert "error" not in out and out["cases"][0]["ok"] is True


def test_timeout_is_a_rejection(tmp_path):
    out = run_cases(make_bundle(tmp_path / "b", LOOP, [{"evidence": {}, "expected": "healthy"}]),
                    runner=functools.partial(local_runner, timeout=2))
    assert out["ok"] is False and "timed out" in out["error"]


def test_crashing_harness_is_a_rejection(tmp_path):
    out = run_cases(make_bundle(tmp_path / "b", "raise SystemExit(3)\n"), runner=local_runner)
    assert out["ok"] is False and out["error"]


def test_live_mode_runs_gather_then_assess(tmp_path):
    src = ("VERDICTS = ('a', 'b')\n"
           "def gather(home): return {'home': str(home)}\n"
           "def assess(e): return {'verdict': 'a', 'why': [e['home']]}\n")
    rc, out = local_runner(make_bundle(tmp_path / "b", src), "live", str(tmp_path))
    assert rc == 0 and str(tmp_path) in out and '"verdict": "a"' in out


def test_docker_missing_raises_sandbox_unavailable(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(SandboxUnavailable):
        docker_probe()


def test_docker_daemon_down_raises_sandbox_unavailable(tmp_path, monkeypatch):
    fake = tmp_path / "docker"
    fake.write_text("#!/bin/sh\necho 'Cannot connect to the Docker daemon' >&2\nexit 1\n", encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}/usr/bin:/bin")
    with pytest.raises(SandboxUnavailable, match="not running"):
        docker_probe()
    with pytest.raises(SandboxUnavailable):
        docker_runner(tmp_path)


def _docker_up() -> bool:
    if not shutil.which("docker"):
        return False
    try:
        return subprocess.run(["docker", "info"], capture_output=True, timeout=5).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


@pytest.mark.skipif(not _docker_up(), reason="Docker is not running")
def test_real_docker_round_trip(tmp_path):
    assert run_cases(make_bundle(tmp_path / "b"))["ok"] is True
