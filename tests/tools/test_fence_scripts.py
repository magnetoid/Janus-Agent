"""Skill snippets, cron scripts and Janus's own programs run inside the fence."""
import os
import shutil
import subprocess
import sys
import tempfile
import time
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


# ── cron scripts ─────────────────────────────────────────────────────────


@pytest.fixture
def script(policy_on):
    """Write a script into the scripts folder and run it as cron does."""
    from cron.scheduler import _run_script_file

    def run(text, name="a.py"):
        path = Path(policy_on.home, "scripts", name)
        path.write_text(text, encoding="utf-8")
        return _run_script_file(path)
    return run


@needs_macos_fence
@pytest.mark.parametrize("name, text", [("a.py", "print('hi')"), ("a.sh", "echo hi")])
def test_script_runs_inside(script, name, text):
    assert script(text, name) == (True, "hi")


@needs_macos_fence
def test_script_cannot_write_outside_or_change_itself(policy_on, script):
    for target in (f"{policy_on.outside}/new", f"{policy_on.home}/scripts/b.py"):
        ok, output = script(f"touch '{target}'", "a.sh")
        assert not ok and "terminal sandbox" in output
        assert not os.path.exists(target)


@needs_macos_fence
def test_script_writes_in_a_write_root_and_cron_state(policy_on, script):
    targets = [f"{policy_on.root}/new", f"{policy_on.home}/cron/state/new"]
    assert script("".join(f"open({t!r}, 'w').close()\n" for t in targets)) == (True, "")
    assert all(os.path.exists(t) for t in targets)


@needs_macos_fence
def test_helper_left_behind_stays_inside(policy_on, script):
    ok, _ = script(f"(sleep 1; echo x > '{policy_on.outside}/late'; echo x > '{policy_on.root}/late')"
                   " > /dev/null 2>&1 &\necho started", "a.sh")
    assert ok
    for _ in range(100):
        if os.path.exists(f"{policy_on.root}/late"):
            break
        time.sleep(0.1)
    assert os.path.exists(f"{policy_on.root}/late")
    assert not os.path.exists(f"{policy_on.outside}/late")


@pytest.mark.parametrize("message", ["Operation not permitted", "unable to open database file"])
@pytest.mark.parametrize("fenced", [True, False])
def test_every_failure_inside_names_the_sandbox(monkeypatch, carried, tmp_path, message, fenced):
    """Many programs do not say that the system refused them something."""
    from cron.scheduler import _run_script_file

    monkeypatch.setattr(fence, "fenced_argv", lambda argv, *_a: argv)
    if fenced:
        carried(fence.FencePolicy())
    path = tmp_path / "a.sh"
    path.write_text(f"echo '{message}' >&2; exit 1", encoding="utf-8")
    ok, output = _run_script_file(path)
    assert not ok and message in output and ("terminal sandbox" in output) is fenced


@pytest.mark.parametrize("backend", ["local", "docker"])
def test_script_is_not_started_when_the_fence_cannot_start(monkeypatch, carried, tmp_path, backend):
    from cron.scheduler import _run_script_file

    def refuse(*_a):
        raise FenceError("no such tool")

    monkeypatch.setenv("TERMINAL_ENV", backend)
    monkeypatch.setattr(fence, "fenced_argv", refuse)
    carried(fence.FencePolicy())
    (tmp_path / "a.sh").write_text(f"touch '{tmp_path}/ran'", encoding="utf-8")
    ok, output = _run_script_file(tmp_path / "a.sh")
    assert not ok and "terminal sandbox could not be applied: no such tool" in output
    assert not (tmp_path / "ran").exists()


def test_script_start_is_unchanged_when_off(monkeypatch, tmp_path):
    from cron.scheduler import _run_script_file

    calls, real = [], subprocess.run
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: calls.append((argv, kw)) or real(argv, **kw))
    (tmp_path / "a.py").write_text("print('hi')", encoding="utf-8")
    assert _run_script_file(tmp_path / "a.py") == (True, "hi")
    argv, kw = calls[-1]
    assert argv == [sys.executable, str(tmp_path / "a.py")]
    assert set(kw) == {"capture_output", "text", "timeout", "cwd", "env"}
    assert kw["env"].get("TMPDIR") == os.environ.get("TMPDIR")
