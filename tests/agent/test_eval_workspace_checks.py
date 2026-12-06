"""Eval checks that look at the task's workspace: files and commands (plan step 0.2).

They run in the harness, never through the agent's tools. With no workspace
they fail, and a command check runs only when the caller allows commands.
"""
import sys
import time

import psutil
import pytest

from agent.evals import EvalSpec, _spec_from_dict, evaluate_checks, run_evals

PY = sys.executable


def _py(code: str) -> str:
    """A shell command running ``code`` (no double quotes inside) with this Python."""
    return f'"{PY}" -c "{code}"'


def _check(check, workspace, **kwargs):
    return evaluate_checks([check], "", [], workspace=workspace, **kwargs)[0]


def _gone(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


# ---------------------------------------------------------------------------
# command
# ---------------------------------------------------------------------------

def test_command_passes_on_the_expected_exit_code(tmp_path):
    assert _check({"type": "command", "value": _py("pass")}, tmp_path, allow_commands=True)["passed"]
    exits_3 = {"type": "command", "value": _py("import sys; sys.exit(3)"), "expect_exit": 3}
    assert _check(exits_3, tmp_path, allow_commands=True)["passed"]


def test_command_nonzero_fails_with_tail(tmp_path):
    code = "import sys; print('collecting'); print('boom: 3 tests failed'); sys.exit(3)"
    result = _check({"type": "command", "value": _py(code)}, tmp_path, allow_commands=True)
    assert result["passed"] is False
    assert "exit 3" in result["detail"]
    assert "boom: 3 tests failed" in result["detail"]


def test_command_runs_in_the_workspace(tmp_path):
    (tmp_path / "marker.txt").write_text("x", encoding="utf-8")
    code = "import os, sys; sys.exit(0 if os.path.exists('marker.txt') else 1)"
    assert _check({"type": "command", "value": _py(code)}, tmp_path, allow_commands=True)["passed"]


def test_command_timeout_is_failure_not_exception(tmp_path):
    started = time.monotonic()
    check = {"type": "command", "value": _py("import time; time.sleep(60)"), "timeout": 1}
    result = _check(check, tmp_path, allow_commands=True)
    assert result["passed"] is False
    assert "timed out after 1s" in result["detail"]
    assert time.monotonic() - started < 20


@pytest.mark.skipif(sys.platform == "win32", reason="process groups are POSIX")
def test_command_timeout_kills_what_the_command_started(tmp_path):
    code = (
        "import subprocess, sys, time; "
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
        "open('child.pid', 'w').write(str(p.pid)); time.sleep(60)"
    )
    started = time.monotonic()
    result = _check({"type": "command", "value": _py(code), "timeout": 5}, tmp_path, allow_commands=True)
    assert result["passed"] is False
    # The grandchild keeps the output pipe open; only a group kill lets the check return.
    assert time.monotonic() - started < 25
    pid = int((tmp_path / "child.pid").read_text(encoding="utf-8"))
    deadline = time.monotonic() + 5
    while not _gone(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert _gone(pid)


def test_command_checks_are_off_unless_allowed(tmp_path):
    check = {"type": "command", "value": _py("open('ran.txt', 'w').write('x')")}
    result = _check(check, tmp_path)
    assert result["passed"] is False
    assert "off" in result["detail"]
    assert not (tmp_path / "ran.txt").exists()


# ---------------------------------------------------------------------------
# file_exists / file_contains
# ---------------------------------------------------------------------------

def test_file_checks_read_inside_the_workspace(tmp_path):
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "report.md").write_text("Total: 42\n", encoding="utf-8")

    assert _check({"type": "file_exists", "value": "out/report.md"}, tmp_path)["passed"]
    missing = _check({"type": "file_exists", "value": "out/missing.md"}, tmp_path)
    assert missing["passed"] is False and "out/missing.md" in missing["detail"]

    assert _check({"type": "file_contains", "path": "out/report.md", "value": "total: 42"}, tmp_path)["passed"]
    exact = {"type": "file_contains", "path": "out/report.md", "value": "total: 42", "case_sensitive": True}
    assert _check(exact, tmp_path)["passed"] is False


def test_file_checks_reject_escaping_paths(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    secret = tmp_path / "secret.txt"
    secret.write_text("token", encoding="utf-8")
    escapes = ["../secret.txt", str(secret)]
    try:
        (workspace / "link.txt").symlink_to(secret)
        escapes.append("link.txt")
    except OSError:  # symlinks can need privileges on Windows
        pass

    for rel in escapes:
        for check in (
            {"type": "file_exists", "value": rel},
            {"type": "file_contains", "path": rel, "value": "token"},
        ):
            result = _check(check, workspace)
            assert result["passed"] is False, (rel, check["type"])
            assert "outside the workspace" in result["detail"], (rel, check["type"])


@pytest.mark.parametrize("check", [
    {"type": "command", "value": "true"},
    {"type": "file_exists", "value": "out.txt"},
    {"type": "file_contains", "path": "out.txt", "value": "x"},
])
def test_workspace_checks_fail_closed_without_workspace(check):
    result = evaluate_checks([check], "out.txt", [], workspace=None, allow_commands=True)[0]
    assert result["passed"] is False
    assert "workspace" in result["detail"]


# ---------------------------------------------------------------------------
# Spec validation and the runner
# ---------------------------------------------------------------------------

def _spec(*checks):
    return _spec_from_dict({"name": "n", "prompt": "p", "checks": list(checks)})


def test_valid_workspace_checks_load():
    spec = _spec(
        {"type": "command", "value": "pytest -q", "expect_exit": 0, "timeout": 120},
        {"type": "file_exists", "value": "out.txt"},
        {"type": "file_contains", "path": "out.txt", "value": "done"},
    )
    assert [c["type"] for c in spec.checks] == ["command", "file_exists", "file_contains"]


@pytest.mark.parametrize("bad", [
    {"type": "command", "value": ""},
    {"type": "command", "value": "pytest", "timeout": 0},
    {"type": "command", "value": "pytest", "timeout": 10_000},
    {"type": "command", "value": "pytest", "timeout": "soon"},
    {"type": "command", "value": "pytest", "expect_exit": "zero"},
    {"type": "file_exists", "value": ""},
    {"type": "file_contains", "value": "done"},
])
def test_malformed_workspace_checks_are_rejected(bad):
    with pytest.raises(ValueError):
        _spec(bad)


def test_run_evals_checks_the_workspace_the_runner_returns(tmp_path):
    (tmp_path / "done.txt").write_text("ok", encoding="utf-8")
    spec = EvalSpec(name="ws", prompt="p", checks=[{"type": "file_exists", "value": "done.txt"}])
    summary = run_evals(
        [spec],
        agent_runner=lambda s: {"final_response": "", "messages": [], "workspace": str(tmp_path)},
        save_results=False,
    )
    assert summary["results"][0]["passed"] is True


def test_run_evals_runs_commands_only_when_allowed(tmp_path):
    spec = EvalSpec(name="cmd", prompt="p", checks=[{"type": "command", "value": _py("pass")}])

    def runner(spec):
        return {"final_response": "", "messages": [], "workspace": str(tmp_path)}

    assert run_evals([spec], agent_runner=runner, save_results=False)["passed"] == 0
    assert run_evals([spec], agent_runner=runner, save_results=False, allow_commands=True)["passed"] == 1
