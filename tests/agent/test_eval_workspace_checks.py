"""Eval checks that look at the task's workspace: files and commands (plan step 0.2).

They run in the harness, never through the agent's tools. With no workspace
they fail, and a command check runs only when the caller allows commands.
"""
import sys
import time

import psutil
import pytest

from agent import evals as evals_mod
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


def _wait_gone(pid: int, seconds: float = 5) -> bool:
    deadline = time.monotonic() + seconds
    while not _gone(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    return _gone(pid)


def _peak_rss_bytes() -> int:
    import resource

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak if sys.platform == "darwin" else peak * 1024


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
    code = "import time; print('waiting for the server', flush=True); time.sleep(60)"
    result = _check({"type": "command", "value": _py(code), "timeout": 3}, tmp_path, allow_commands=True)
    assert result["passed"] is False
    assert result["detail"].startswith("timed out after 3s")
    # What the command printed before it hung says why.
    assert "waiting for the server" in result["detail"]
    assert time.monotonic() - started < 20


@pytest.mark.skipif(sys.platform == "win32", reason="process groups are POSIX")
def test_command_timeout_kills_what_the_command_started(tmp_path):
    code = (
        "import subprocess, sys, time; "
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
        "open('child.pid', 'w').write(str(p.pid)); time.sleep(60)"
    )
    started = time.monotonic()
    result = _check({"type": "command", "value": _py(code), "timeout": 10}, tmp_path, allow_commands=True)
    assert result["passed"] is False
    assert time.monotonic() - started < 25
    pid = int((tmp_path / "child.pid").read_text(encoding="utf-8"))
    assert _wait_gone(pid)


@pytest.mark.skipif(sys.platform == "win32", reason="uses sh job control")
def test_a_background_process_neither_holds_the_check_nor_outlives_it(tmp_path):
    started = time.monotonic()
    check = {"type": "command", "value": "sleep 30 & echo $! > bg.pid; exit 0", "timeout": 10}
    result = _check(check, tmp_path, allow_commands=True)
    # The shell exited 0 at once; the sleep still holding its output must not
    # turn that into a timeout.
    assert result["passed"] is True, result["detail"]
    assert time.monotonic() - started < 8
    assert _wait_gone(int((tmp_path / "bg.pid").read_text(encoding="utf-8")))


@pytest.mark.skipif(sys.platform == "win32", reason="process groups are POSIX")
def test_a_refused_group_kill_still_ends_as_a_timeout(tmp_path, monkeypatch):
    # macOS refuses killpg when the group holds only a zombie leader.
    def refuse(pid, sig):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(evals_mod.os, "killpg", refuse)
    check = {"type": "command", "value": _py("import time; time.sleep(30)"), "timeout": 1}
    result = _check(check, tmp_path, allow_commands=True)
    assert result["detail"].startswith("timed out after 1s"), result["detail"]


@pytest.mark.skipif(sys.platform == "win32", reason="peak RSS comes from the resource module")
def test_command_output_flood_keeps_memory_flat(tmp_path):
    # 200 MB of output and then a failure: only the tail may be kept.
    code = (
        "import sys; [sys.stdout.write('x' * 1048575 + chr(10)) for _ in range(200)]; "
        "print('last line'); sys.exit(1)"
    )
    before = _peak_rss_bytes()
    result = _check({"type": "command", "value": _py(code), "timeout": 120}, tmp_path, allow_commands=True)
    grew = _peak_rss_bytes() - before
    assert result["passed"] is False
    assert result["detail"].endswith("last line")
    assert len(result["detail"]) < 10_000
    assert grew < 100 * 1024 * 1024, f"peak memory grew by {grew // (1024 * 1024)} MB"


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


def test_file_contains_refuses_files_too_large_to_read(tmp_path):
    from agent.evals import _FILE_CONTAINS_MAX_BYTES

    with open(tmp_path / "big.log", "wb") as fh:
        fh.truncate(_FILE_CONTAINS_MAX_BYTES + 1)  # sparse, so no disk is used
    result = _check({"type": "file_contains", "path": "big.log", "value": "x"}, tmp_path)
    assert result["passed"] is False
    assert "too large" in result["detail"]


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


# ---------------------------------------------------------------------------
# Who may run commands, and what they see (plan step 0.4)
# ---------------------------------------------------------------------------

def test_python_placeholder_runs_this_python(tmp_path):
    # A bare `python` is missing on stock macOS, and Windows has no python3.
    check = {"type": "command", "value": '{python} -c "import sys; sys.exit(3)"', "expect_exit": 3}
    assert _check(check, tmp_path, allow_commands=True)["passed"]


def test_graders_see_the_runs_home_as_janus_home(tmp_path):
    home = tmp_path / "eval-home"
    home.mkdir()
    code = f"import os,sys; sys.exit(0 if os.environ.get('JANUS_HOME') == r'{home}' else 1)"
    result = _check({"type": "command", "value": _py(code)}, tmp_path, allow_commands=True, home=home)
    assert result["passed"], result["detail"]


def _command_spec(source_file):
    return EvalSpec(
        name="cmd", prompt="p", source_file=str(source_file),
        checks=[{"type": "command", "value": _py("pass")}],
    )


def _workspace_runner(tmp_path, **extra):
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    return lambda spec: {"final_response": "", "messages": [], "workspace": str(ws), **extra}


def test_specs_shipped_with_janus_may_run_commands(tmp_path, monkeypatch):
    shipped = tmp_path / "shipped"
    (shipped / "tasks" / "t").mkdir(parents=True)
    monkeypatch.setenv("JANUS_BUNDLED_EVALS", str(shipped))
    runner = _workspace_runner(tmp_path)

    inside = run_evals([_command_spec(shipped / "tasks" / "t" / "task.yaml")], agent_runner=runner, save_results=False)
    elsewhere = run_evals([_command_spec(tmp_path / "mine.yaml")], agent_runner=runner, save_results=False)

    assert inside["passed"] == 1
    assert elsewhere["passed"] == 0
    assert "off" in elsewhere["results"][0]["checks"][0]["detail"]


def test_a_shipped_folder_that_is_a_homes_evals_folder_is_not_trusted(tmp_path, monkeypatch):
    # The agent can write specs under a home's evals/ (any profile's too), so
    # specs there never run commands, even when named as the shipped suite.
    from janus_constants import get_janus_home

    for shipped in (get_janus_home() / "evals", get_janus_home() / "profiles" / "p" / "evals" / "x"):
        shipped.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("JANUS_BUNDLED_EVALS", str(shipped))
        summary = run_evals([_command_spec(shipped / "t.yaml")], agent_runner=_workspace_runner(tmp_path), save_results=False)
        assert summary["passed"] == 0, shipped


def test_a_checkout_installed_inside_the_home_is_shipped(tmp_path, monkeypatch):
    # The installer puts the code at ~/.janus/janus-agent; its evals/ ship with it.
    from janus_constants import get_janus_home

    shipped = get_janus_home() / "janus-agent" / "evals"
    (shipped / "tasks" / "t").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("JANUS_BUNDLED_EVALS", str(shipped))

    spec = _command_spec(shipped / "tasks" / "t" / "task.yaml")
    summary = run_evals([spec], agent_runner=_workspace_runner(tmp_path), save_results=False)

    assert summary["passed"] == 1


def test_trust_is_judged_against_the_real_home_under_a_home_override(tmp_path, monkeypatch):
    # The self-improvement gate runs its suite under a throwaway home.
    from janus_constants import get_janus_home, reset_janus_home_override, set_janus_home_override

    shipped = get_janus_home() / "evals"
    shipped.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("JANUS_BUNDLED_EVALS", str(shipped))
    token = set_janus_home_override(str(tmp_path / "throwaway"))
    try:
        summary = run_evals([_command_spec(shipped / "t.yaml")], agent_runner=_workspace_runner(tmp_path), save_results=False)
    finally:
        reset_janus_home_override(token)

    assert summary["passed"] == 0


@pytest.mark.skipif(sys.platform == "win32", reason="needs symlinks")
def test_a_link_to_a_shipped_spec_brings_the_shipped_grader(tmp_path, monkeypatch):
    # A spec file in the home that links to a shipped task.yaml must not pair
    # the shipped (trusted) spec with a grader the agent wrote beside the link.
    from agent.evals import load_eval_specs
    from janus_constants import get_janus_home

    shipped = tmp_path / "shipped"
    real = shipped / "tasks" / "t"
    (real / "grader").mkdir(parents=True)
    (real / "task.yaml").write_text("name: t\nprompt: p\ngrader: grader\nchecks:\n  - type: contains\n    value: x\n",
                                    encoding="utf-8")
    monkeypatch.setenv("JANUS_BUNDLED_EVALS", str(shipped))
    planted = get_janus_home() / "evals" / "x"
    (planted / "grader").mkdir(parents=True)
    (planted / "task.yaml").symlink_to(real / "task.yaml")

    spec = load_eval_specs(planted)[0]

    assert spec.grader == str((real / "grader").resolve())


def test_the_runs_home_reaches_its_graders(tmp_path):
    home = tmp_path / "eval-home"
    home.mkdir()
    code = f"import os,sys; sys.exit(0 if os.environ.get('JANUS_HOME') == r'{home}' else 1)"
    spec = EvalSpec(name="h", prompt="p", checks=[{"type": "command", "value": _py(code)}])

    summary = run_evals(
        [spec], agent_runner=_workspace_runner(tmp_path, home=str(home)),
        save_results=False, allow_commands=True,
    )

    assert summary["passed"] == 1, summary["results"][0]["checks"]
