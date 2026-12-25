"""execute_code runs inside the fence, with a private socket to its tools."""
# ruff: noqa: F811 - the imported fixtures
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

import tools.code_execution_tool as cet
from tests.tools.test_fence_macos import SECRET, needs_macos_fence
from tests.tools.test_fence_scripts import carried, policy_on  # noqa: F401
from tools.environments import fence
from tools.environments.fence import FenceError, FencePolicy


@pytest.fixture(autouse=True)
def local(monkeypatch):
    monkeypatch.setenv("TERMINAL_ENV", "local")
    monkeypatch.delenv("TERMINAL_CWD", raising=False)
    monkeypatch.setattr("tools.approval.check_execute_code_guard", lambda *a: {"approved": True})
    monkeypatch.setattr(cet, "_get_execution_mode", lambda: "strict")
    monkeypatch.setattr(cet, "_load_config", lambda: {"timeout": 30, "max_tool_calls": 5})
    cet._is_usable_python.cache_clear()


def run(code):
    with patch("model_tools.handle_function_call", side_effect=lambda *a, **kw: json.dumps({"content": "pong"})):
        return json.loads(cet.execute_code(code, task_id="t", enabled_tools=["read_file"]))


@pytest.fixture
def private_dirs(monkeypatch):
    made, real = [], fence.make_private_dir
    monkeypatch.setattr(fence, "make_private_dir", lambda: made.append(real()) or made[-1])
    return made


@needs_macos_fence
def test_tools_answer_through_the_private_socket(policy_on, private_dirs):
    result = run("from janus_tools import read_file\nprint(read_file('x'))")
    assert result["status"] == "success" and "pong" in result["output"], result
    assert result["tool_calls_made"] == 1
    assert private_dirs and not any(os.path.exists(d) for d in private_dirs)


@needs_macos_fence
def test_code_cannot_write_outside(policy_on):
    result = run(f"open({policy_on.outside + '/new'!r}, 'w')")
    assert result["status"] == "error"
    assert "terminal sandbox" in result["error"] and "terminal sandbox" in result["output"]
    assert not Path(policy_on.outside, "new").exists()


@needs_macos_fence
def test_code_reads_scripts_but_no_secrets(policy_on):
    result = run(f"print(open({policy_on.home + '/scripts/s.py'!r}).read())\n"
                 f"open({policy_on.home + '/.env'!r}).read()")
    assert "script-ok" in result["output"] and SECRET not in json.dumps(result)
    assert result["status"] == "error"


@needs_macos_fence
def test_child_processes_are_inside(policy_on):
    run(f"import subprocess; subprocess.run(['/usr/bin/touch', {policy_on.outside + '/new'!r}])")
    assert not Path(policy_on.outside, "new").exists()


@needs_macos_fence
def test_temp_files_work(policy_on):
    result = run("import tempfile\nwith tempfile.NamedTemporaryFile() as f: print('made')")
    assert result["output"].strip() == "made", result


@needs_macos_fence
def test_timeout_ends_the_code_and_removes_the_folder(policy_on, private_dirs, monkeypatch):
    monkeypatch.setattr(cet, "_load_config", lambda: {"timeout": 1, "max_tool_calls": 5})
    assert run("import time; time.sleep(60)")["status"] == "timeout"
    assert not any(os.path.exists(d) for d in private_dirs)


# ── everywhere ───────────────────────────────────────────────────────────


def test_project_python_is_tried_inside(monkeypatch, tmp_path, carried):
    """A folder the agent may write can hold that Python."""
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "python").symlink_to(sys.executable)
    tried = []
    monkeypatch.setattr(cet, "_get_execution_mode", lambda: "project")
    monkeypatch.setenv("VIRTUAL_ENV", str(tmp_path))
    monkeypatch.setattr(fence, "fenced_argv", lambda argv, *_a: tried.append(argv) or argv)
    carried(FencePolicy())
    assert run("print(1)")["output"].strip() == "1"
    python = str(tmp_path / "bin" / "python")
    assert [argv[0] for argv in tried] == [python, python]
    assert tried[0][1] == "-c" and tried[1][1].endswith("/script.py")


def test_refused_when_the_fence_cannot_start(monkeypatch, carried):
    def refuse(*_a):
        raise FenceError("no such tool")

    monkeypatch.setattr(fence, "fenced_argv", refuse)
    monkeypatch.setattr(cet.subprocess, "Popen", lambda *a, **kw: pytest.fail("started"))
    carried(FencePolicy())
    result = run("print(1)")
    assert result["status"] == "error" and "no such tool" in result["error"]


def test_refused_with_an_unreadable_policy(monkeypatch):
    monkeypatch.setenv("JANUS_TERMINAL_SANDBOX", "{")
    monkeypatch.setattr(cet.subprocess, "Popen", lambda *a, **kw: pytest.fail("started"))
    assert "sandbox" in run("print(1)")["error"]


def test_guard_still_decides(monkeypatch, carried):
    monkeypatch.setattr("tools.approval.check_execute_code_guard",
                        lambda *a: {"approved": False, "message": "guard says no"})
    monkeypatch.setattr(cet.subprocess, "Popen", lambda *a, **kw: pytest.fail("started"))
    carried(FencePolicy())
    assert run("print(1)")["error"] == "guard says no"


def test_unchanged_when_off(monkeypatch):
    seen, real = {}, subprocess.Popen

    def popen(argv, **kw):
        seen.update(argv=argv, env=kw["env"])
        return real(argv, **kw)

    monkeypatch.setattr(cet.subprocess, "Popen", popen)
    assert run("print(1)")["output"].strip() == "1"
    assert seen["argv"][0] == sys.executable and "janus_sandbox_" in seen["argv"][1]
    assert "janus_rpc_" in seen["env"]["JANUS_RPC_SOCKET"]
    assert seen["env"].get("TMPDIR") == os.environ.get("TMPDIR")
