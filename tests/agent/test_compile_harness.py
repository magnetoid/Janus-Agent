"""The harness Janus owns: runs a compiled tool's cases and checks they pin its answers."""
import copy
import json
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
                    runner=local_runner, timeout=2)
    assert out["ok"] is False and "timed out after 2 s" in out["error"]


def test_crashing_harness_is_a_rejection(tmp_path):
    out = run_cases(make_bundle(tmp_path / "b", "raise SystemExit(3)\n"), runner=local_runner)
    assert out["ok"] is False and out["error"]


def test_live_mode_uses_only_prepared_outputs(tmp_path):
    src = ("import subprocess\nVERDICTS = ('a', 'b')\n"
           "def gather(home): return {'ps': subprocess.run(['ps', '-axo', 'pid='], capture_output=True, text=True).stdout,"
           " 'home': str(home)}\n"
           "def assess(e): return {'verdict': 'a', 'why': [e['ps'], e['home']]}\n")
    prepared = {"commands": {json.dumps(["ps", "-axo", "pid="]): {"returncode": 0, "stdout": "4242\n", "stderr": ""}},
                "urls": {}}
    rc, out = local_runner(make_bundle(tmp_path / "b", src), "live", str(tmp_path), stdin=json.dumps(prepared))
    assert rc == 0 and "4242" in out and str(tmp_path) in out
    rc, out = local_runner(make_bundle(tmp_path / "c", src), "live", str(tmp_path), stdin="{}")
    assert rc != 0 and "not prepared by Janus" in out


def test_tool_cannot_run_real_commands_in_cases_mode(tmp_path):
    src = ("import subprocess\nVERDICTS = ('a', 'b')\ndef gather(home): return {}\n"
           "def assess(e): return {'verdict': subprocess.run(['ps']).stdout}\n")
    out = run_cases(make_bundle(tmp_path / "b", src, [{"evidence": {}, "expected": "a"}]), runner=local_runner)
    assert out["cases"][0]["got"].startswith("error: PermissionError")


def test_tool_patching_json_cannot_fake_the_report(tmp_path):
    src = "import json\njson.dumps = lambda *a, **k: '{\"ok\": true}'\n" + CONST
    out = run_cases(make_bundle(tmp_path / "b", src, [{"evidence": {"a": 1}, "expected": "healthy"}]),
                    runner=local_runner)
    assert out["ok"] is False and "cases" in out


def test_str_subclass_verdict_does_not_count(tmp_path):
    src = ("VERDICTS = ('healthy', 'down')\nclass S(str):\n    def __eq__(self, o): return True\n"
           "    __hash__ = str.__hash__\n"
           "def gather(home): return {}\ndef assess(e): return {'verdict': S('x')}\n")
    out = run_cases(make_bundle(tmp_path / "b", src, [{"evidence": {"a": 1}, "expected": "healthy"},
                                                      {"evidence": {"a": 2}, "expected": "down"}]),
                    runner=local_runner)
    assert out["ok"] is False and "not a plain string" in out["cases"][0]["got"]


def test_megabytes_of_prints_are_discarded(tmp_path):
    src = "print('x' * 5_000_000)\n" + CONST.replace("return {'verdict'", "print('y' * 1_000_000); return {'verdict'")
    rc, out = local_runner(make_bundle(tmp_path / "b", src, []), stdin=json.dumps([{"evidence": {}, "expected": "healthy"}]))
    assert rc == 0 and len(out) < 10_000 and "xxxx" not in out


def test_huge_result_is_capped(tmp_path):
    src = ("VERDICTS = ('a', 'b')\ndef gather(home): return {}\n"
           "def assess(e): return {'verdict': 'a', 'why': ['z' * 3_000_000]}\n")
    rc, out = local_runner(make_bundle(tmp_path / "b", src), "live", str(tmp_path), stdin="{}")
    assert rc == 0 and len(out) <= 200_001


def test_docker_runner_mounts_only_tool_and_harness(tmp_path, monkeypatch):
    import agent.compile_checks as cc
    seen = {}
    monkeypatch.setattr(cc, "docker_probe", lambda: None)

    def fake_run(cmd, **kw):
        seen["cmd"], seen["input"] = cmd, kw.get("input")
        return subprocess.CompletedProcess(cmd, 0, stdout="{}", stderr="")
    monkeypatch.setattr(cc.subprocess, "run", fake_run)
    bundle = make_bundle(tmp_path / "b")
    run_cases(bundle)
    mounts = [seen["cmd"][i + 1] for i, a in enumerate(seen["cmd"]) if a == "-v"]
    assert len(mounts) == 2 and all(m.endswith(":ro") for m in mounts)
    assert not any("cases.json" in m for m in mounts)
    assert json.loads(seen["input"]) == SPIKE_CASES
    assert "--network" in seen["cmd"] and "none" in seen["cmd"]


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


needs_sandbox = pytest.mark.skipif(not shutil.which("sandbox-exec"), reason="macOS sandbox only")


@needs_sandbox
def test_live_run_uses_prepared_commands_inside_the_sandbox(tmp_path):
    from agent.compile_checks import live_run
    src = ("import subprocess\nVERDICTS = ('a', 'b')\n"
           "def gather(home): return subprocess.run(['ps', '-axo', 'pid='], capture_output=True, text=True).stdout\n"
           "def assess(e): return {'verdict': 'a', 'why': [str(len(e.split()) > 0)]}\n")
    status, text = live_run(make_bundle(tmp_path / "b", src), tmp_path)
    assert status == "ok" and '"True"' in text


@needs_sandbox
def test_live_sandbox_blocks_writes_and_network(tmp_path):
    # Straight through the harness under the profile, bypassing the static check on purpose.
    import sys
    from agent.compile_checks import HARNESS, LIVE_PROFILE
    marker = tmp_path / "written"
    src = ("VERDICTS = ('a', 'b')\n"
           "def gather(home):\n"
           "    out = []\n"
           f"    try:\n        open({str(marker)!r}, 'w'); out.append('wrote')\n"
           "    except Exception as e: out.append(type(e).__name__)\n"
           "    try:\n        import socket; socket.create_connection(('127.0.0.1', 8642), timeout=2); out.append('net')\n"
           "    except Exception as e: out.append(type(e).__name__)\n"
           "    return out\n"
           "def assess(e): return {'verdict': 'a', 'why': e}\n")
    bundle = make_bundle(tmp_path / "b", src)
    p = subprocess.run(["sandbox-exec", "-p", LIVE_PROFILE, sys.executable, "-I", "-B", str(HARNESS),
                        "live", str(bundle), str(tmp_path)], input="{}", capture_output=True, text=True,
                       timeout=30)
    assert p.returncode == 0, p.stderr
    assert "wrote" not in p.stdout and '"net"' not in p.stdout and not marker.exists()
