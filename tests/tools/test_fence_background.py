"""Background processes run inside the fence, or do not start."""
import json
import os
import subprocess
import sys
import time

import pytest

import tools.process_registry as pr
import tools.terminal_tool as tt
from tests.tools.test_fence_foreground import (  # noqa: F401 — fixtures
    area,
    area_policy,
    carry,
    fresh,
    needs_macos_fence,
    posix_only,
)
from tools.environments import fence
from tools.environments.fence import FenceError, FencePolicy


@pytest.fixture
def registry(monkeypatch):
    made = pr.ProcessRegistry()
    monkeypatch.setattr(made, "_write_checkpoint", lambda *a, **kw: None)
    monkeypatch.setattr(pr, "process_registry", made)
    yield made
    made.kill_all()


def finish(session, timeout=15):
    deadline = time.monotonic() + timeout
    while not session.exited and time.monotonic() < deadline:
        time.sleep(0.05)
    assert session.exited


@posix_only
def test_args_unchanged_when_off(registry, monkeypatch):
    seen, real = [], subprocess.Popen

    def record(args, *a, **kw):
        seen.append((args, kw.get("env") or {}))
        return real(args, *a, **kw)

    monkeypatch.setattr(pr.subprocess, "Popen", record)
    monkeypatch.setenv("TMPDIR", "/tmp")
    finish(registry.spawn_local("true", cwd="/"))
    args, env = seen[0]
    assert args[1:] == ["-lic", "set +m; true"] and env["TMPDIR"] == "/tmp"


@posix_only
@pytest.mark.parametrize("use_pty", [True, False])
def test_not_started_when_fence_cannot_start(registry, monkeypatch, use_pty):
    pty = pytest.importorskip("ptyprocess")

    def broken(*a):
        raise FenceError("no fence")

    monkeypatch.setattr(fence, "fenced_argv", broken)
    monkeypatch.setattr(pr.subprocess, "Popen", lambda *a, **kw: pytest.fail("started"))
    monkeypatch.setattr(pty.PtyProcess, "spawn", lambda *a, **kw: pytest.fail("started"))
    made, real = [], fence.make_private_dir
    monkeypatch.setattr(fence, "make_private_dir", lambda: made.append(real()) or made[-1])
    with pytest.raises(FenceError):
        registry.spawn_local("true", cwd="/", use_pty=use_pty, fence=FencePolicy())
    assert registry.list_sessions() == []
    assert made and not os.path.exists(made[0])


@posix_only
@pytest.mark.parametrize("use_pty", [True, False])
def test_pty_failure_falls_back_inside_the_fence(registry, monkeypatch, use_pty):
    pty = pytest.importorskip("ptyprocess")
    monkeypatch.setattr(fence, "fenced_argv", lambda argv, *a: ["/usr/bin/env", "MARK=fenced", *argv])

    def no_pty(*a, **kw):
        raise OSError("no terminal")

    monkeypatch.setattr(pty.PtyProcess, "spawn", no_pty)
    session = registry.spawn_local("echo $MARK", cwd="/", use_pty=use_pty, fence=FencePolicy())
    finish(session)
    assert "fenced" in session.output_buffer


@posix_only
def test_private_folder_goes_when_the_process_ends(registry, monkeypatch):
    monkeypatch.setattr(fence, "fenced_argv", lambda argv, *a: argv)
    session = registry.spawn_local("echo $TMPDIR; test -d $TMPDIR && echo there; sleep 0.3",
                                   cwd="/", fence=FencePolicy())
    folder = session.fence_dir
    assert os.path.isdir(folder)
    finish(session)
    assert f"{folder}/tmp" in session.output_buffer and "there" in session.output_buffer
    deadline = time.monotonic() + 5
    while os.path.exists(folder) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not os.path.exists(folder)


@posix_only
def test_terminal_tool_answers_blocked(registry, monkeypatch, carry):  # noqa: F811
    monkeypatch.setattr(fence, "fenced_argv", lambda argv, *a: argv)
    carry(FencePolicy())
    assert json.loads(tt.terminal_tool("true"))["exit_code"] == 0

    def broken(*a):
        raise FenceError("gone")

    monkeypatch.setattr(fence, "fenced_argv", broken)
    result = json.loads(tt.terminal_tool("true", background=True))
    assert result["status"] == "blocked" and "gone" in result["error"]


@needs_macos_fence
@pytest.mark.parametrize("use_pty", [True, False])
def test_background_writes_only_inside(registry, area, carry, use_pty):  # noqa: F811
    carry(area_policy(area))
    result = json.loads(tt.terminal_tool(
        f"touch {area}/outside/x; touch inside", background=True, pty=use_pty))
    finish(registry.get(result["session_id"]))
    assert os.listdir(f"{area}/outside") == []
    assert os.path.exists(f"{area}/root/inside")


@needs_macos_fence
def test_kill_ends_the_command_and_its_child(registry, area, carry):  # noqa: F811
    carry(area_policy(area))
    with open(f"{area}/root/job.sh", "w", encoding="utf-8") as fh:
        fh.write("echo $$ > pid\nsleep 60\ntrue\n")
    result = json.loads(tt.terminal_tool("bash job.sh", background=True))
    path, deadline = f"{area}/root/pid", time.monotonic() + 10
    while not (os.path.exists(path) and os.path.getsize(path)) and time.monotonic() < deadline:
        time.sleep(0.05)
    with open(path, encoding="utf-8") as fh:
        pid = fh.read().strip()
    registry.kill_process(result["session_id"])
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if subprocess.run(["ps", "-p", pid], capture_output=True).returncode != 0:
            return
        time.sleep(0.1)
    pytest.fail("the child is still running")
