"""Shared helpers for the procedure-compiler tests: bundles, cases, a local runner."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HARNESS = ROOT / "agent" / "compile_harness.py"
SPIKE = (Path(__file__).parent / "fixtures" / "compile" / "gateway_health.py").read_text(encoding="utf-8")

REAL = "python -m janus_cli.main gateway run --replace"
RUN = [
    "2026-12-19 20:35:38,951 INFO gateway.runner: Starting Janus Gateway...",
    "2026-12-19 20:35:42,419 INFO gateway.runner: ✓ telegram connected",
    "2026-12-19 20:35:42,461 INFO gateway.runner: ✓ api_server connected",
]


def _ev(processes, diag=(), lines=RUN, api=200):
    return {"at": "2026-12-19T20:40:00", "pidfile_pid": 94480,
            "processes": [{"pid": p, "age_s": 270, "command": REAL} for p in processes],
            "log_lines": list(lines), "exit_diag": list(diag) or [{"tag": "gateway.start", "pid": 94480}],
            "api_status": api}


SPIKE_CASES = [
    {"evidence": _ev([94480]), "expected": "healthy"},
    {"evidence": _ev([94480], diag=[{"tag": "gateway.start", "pid": 94480},
                                    {"tag": "asyncio.run.returned", "pid": 94480, "ts": "x"}]),
     "expected": "hung"},
    {"evidence": _ev([]), "expected": "down"},
    {"evidence": _ev([94480, 95000]), "expected": "duplicate"},
]


def make_bundle(dirpath: Path, tool_src: str = SPIKE, cases=None) -> Path:
    dirpath.mkdir(parents=True, exist_ok=True)
    (dirpath / "tool.py").write_text(tool_src, encoding="utf-8")
    (dirpath / "cases.json").write_text(json.dumps(SPIKE_CASES if cases is None else cases), encoding="utf-8")
    shutil.copy(HARNESS, dirpath / "compile_harness.py")
    return dirpath


def local_runner(bundle_dir: Path, mode: str = "cases", *args: str, timeout: int = 60):
    """Same contract as compile_checks.docker_runner, but runs on this machine (tests only)."""
    try:
        p = subprocess.run([sys.executable, "-I", "compile_harness.py", mode, *args],
                           cwd=bundle_dir, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, "timed out"
    return p.returncode, p.stdout if p.returncode == 0 else (p.stdout + p.stderr)[-2000:]
