"""Skill snippets, cron scripts and Janus's own programs run inside the fence."""
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from agent.skill_preprocessing import run_inline_shell
from gateway.session_context import _VAR_MAP
from tests.tools.test_fence_macos import Box, needs_macos_fence
from tools.environments import fence, fence_macos
from tools.environments.fence import FenceError


@pytest.fixture
def carried():
    """Set the policy of the current run."""
    var, tokens = _VAR_MAP["JANUS_TERMINAL_SANDBOX"], []
    yield lambda policy: tokens.append(var.set(policy.to_json()))
    for token in reversed(tokens):
        var.reset(token)


@pytest.fixture
def policy_on(monkeypatch, carried):
    base = os.path.realpath(tempfile.mkdtemp(prefix="fx-", dir="/tmp"))
    monkeypatch.setattr(fence_macos, "temp_dirs", lambda: [])  # base lies in the temp folder
    box = Box(base)
    carried(box.policy)
    try:
        yield box
    finally:
        shutil.rmtree(base, ignore_errors=True)


# ── one process ──────────────────────────────────────────────────────────


@pytest.mark.parametrize("fails", [False, True])
def test_wrapped_removes_its_folder(monkeypatch, fails):
    monkeypatch.setattr(fence, "fenced_argv", lambda argv, *_a: ["fenced", *argv])
    try:
        with fence.wrapped(["x"], {"A": "1"}, fence.FencePolicy()) as (argv, env, private):
            assert argv == ["fenced", "x"]
            assert env == {"A": "1", "TMPDIR": f"{private}/tmp"} and os.path.isdir(env["TMPDIR"])
            if fails:
                raise ValueError
    except ValueError:
        pass
    assert not os.path.exists(private)


@pytest.mark.parametrize("backend", ["local", "docker"])
def test_own_programs_are_fenced_with_any_backend(monkeypatch, carried, backend):
    """They run on this machine, wherever the agent's commands run."""
    monkeypatch.setenv("TERMINAL_ENV", backend)
    monkeypatch.setattr(fence, "fenced_argv", lambda argv, *_a: ["/bin/echo", *argv])
    carried(fence.FencePolicy())
    done = fence.run_as_current(["git", "status"], capture_output=True, text=True)
    assert done.stdout == "git status\n"


def test_own_programs_are_unchanged_without_a_policy(monkeypatch):
    calls = []
    monkeypatch.setattr(fence, "host_policy", lambda: None)
    monkeypatch.setattr(fence.subprocess, "run", lambda argv, **kw: calls.append((argv, kw)))
    fence.run_as_current(["a"], timeout=1)
    fence.run_as_current(["b"], env={"X": "1"})
    assert calls == [(["a"], {"timeout": 1}), (["b"], {"env": {"X": "1"}})]


# ── snippets in skills ───────────────────────────────────────────────────


@needs_macos_fence
def test_skill_shell_runs_inside(policy_on):
    assert run_inline_shell("echo hi", Path(policy_on.root), 10) == "hi"
    out = run_inline_shell(f"touch {policy_on.outside}/new", Path(policy_on.root), 10)
    assert "not permitted" in out
    assert not Path(policy_on.outside, "new").exists()


@needs_macos_fence
def test_skill_shell_sees_no_keys(policy_on, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "k-123")
    out = run_inline_shell("env", Path(policy_on.root), 10)
    assert "PATH=" in out and "k-123" not in out


@pytest.mark.parametrize("backend", ["local", "docker"])
def test_skill_shell_is_refused_when_the_fence_cannot_start(monkeypatch, carried, backend):
    def refuse(*_a):
        raise FenceError("no such tool")

    monkeypatch.setenv("TERMINAL_ENV", backend)
    monkeypatch.setattr(fence, "fenced_argv", refuse)
    carried(fence.FencePolicy())
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("started"))
    assert run_inline_shell("echo hi", None, 5) == "[inline-shell error: no such tool]"
