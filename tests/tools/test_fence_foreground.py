"""Foreground commands and file tools run inside the fence, or not at all."""
import json
import os
import shutil
import subprocess
import sys
import tempfile

import pytest

import tools.file_tools as ft
import tools.terminal_tool as tt
from gateway.session_context import _VAR_MAP
from tools.environments import fence, local
from tools.environments.fence import FenceError, FencePolicy, blocked_hint

needs_macos_fence = pytest.mark.skipif(
    sys.platform != "darwin" or not os.path.exists("/usr/bin/sandbox-exec"),
    reason="needs the macOS sandbox")
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell")

SECRET = "TOP-SECRET-MARKER"


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    for name in ("_active_environments", "_last_activity", "_creation_locks", "_task_env_overrides"):
        monkeypatch.setattr(tt, name, {})
    monkeypatch.setattr(ft, "_file_ops_cache", {})
    monkeypatch.setattr(tt, "_start_cleanup_thread", lambda: None)
    monkeypatch.setenv("TERMINAL_ENV", "local")
    yield
    for env in list(tt._active_environments.values()):
        env.cleanup()


@pytest.fixture
def carry():
    var, tokens = _VAR_MAP["JANUS_TERMINAL_SANDBOX"], []

    def use(value):
        tokens.append(var.set(value.to_json() if isinstance(value, FencePolicy) else value))

    yield use
    for token in reversed(tokens):
        var.reset(token)


@pytest.fixture
def area(monkeypatch):
    """A write folder, a closed one and a Janus home, with the temp folders closed."""
    from tools.environments import fence_macos

    base = os.path.realpath(tempfile.mkdtemp(prefix="fx-", dir="/tmp"))
    monkeypatch.setattr(fence_macos, "temp_dirs", lambda: [])
    for name in ("root", "outside", "jh"):
        os.makedirs(f"{base}/{name}")
    with open(f"{base}/jh/.env", "w", encoding="utf-8") as fh:
        fh.write(f"KEY={SECRET}\n")
    monkeypatch.setenv("TERMINAL_CWD", f"{base}/root")
    yield base
    shutil.rmtree(base, ignore_errors=True)


def area_policy(base):
    return FencePolicy(write_roots=(f"{base}/root",), janus_homes=(f"{base}/jh",))


def run(command, **kw):
    return json.loads(tt.terminal_tool(command, **kw))


# ── everywhere ───────────────────────────────────────────────────────────


@pytest.fixture
def popen_args(monkeypatch):
    seen, real = [], subprocess.Popen

    def record(args, *a, **kw):
        seen.append((args, kw.get("env") or {}))
        return real(args, *a, **kw)

    monkeypatch.setattr(local.subprocess, "Popen", record)
    return seen


@posix_only
def test_args_unchanged_when_off(popen_args, monkeypatch, tmp_path):
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    env = local.LocalEnvironment(cwd="/", timeout=20)
    popen_args.clear()
    env.execute("echo hi")
    env.cleanup()
    args, used = popen_args[0]
    assert args[1] == "-c" and len(args) == 3 and "sandbox-exec" not in args[0]
    assert used["TMPDIR"] == str(tmp_path)
    assert env.fence is None and env.fence_dir is None


@posix_only
def test_refused_when_fence_cannot_start(monkeypatch, carry, popen_args):
    def broken(*a):
        raise FenceError("the sandbox did not start (reason-x)")

    monkeypatch.setattr(fence, "fenced_argv", broken)
    monkeypatch.setattr(tt.time, "sleep", lambda s: pytest.fail("retried"))
    carry(FencePolicy())
    result = run("echo hi")
    assert result["status"] == "blocked" and "reason-x" in result["error"]
    assert result["output"] == "" and result["exit_code"] == -1
    assert popen_args == []
    assert tt._active_environments == {}


@posix_only
def test_refused_when_the_fence_breaks_later(monkeypatch, carry, popen_args):
    monkeypatch.setattr(fence, "fenced_argv", lambda argv, *a: argv)
    carry(FencePolicy())
    assert run("echo hi")["output"].strip() == "hi"

    def broken(*a):
        raise FenceError("gone")

    monkeypatch.setattr(fence, "fenced_argv", broken)
    popen_args.clear()
    monkeypatch.setattr(tt.time, "sleep", lambda s: pytest.fail("retried"))
    assert run("echo hi")["status"] == "blocked"
    assert popen_args == []


def test_bad_setting_refuses_command(monkeypatch):
    monkeypatch.setattr("janus_cli.config.load_config_readonly",
                        lambda: {"terminal": {"sandbox": {"mode": "enforced"}}})
    monkeypatch.setattr(tt, "_create_environment", lambda **kw: pytest.fail("created"))
    result = run("echo hi")
    assert result["status"] == "blocked" and "terminal.sandbox.mode" in result["error"]


@posix_only
def test_failed_start_leaves_no_folder(monkeypatch):
    made, real = [], tempfile.mkdtemp

    def record(*a, **kw):
        made.append(real(*a, **kw))
        return made[-1]

    monkeypatch.setattr(local.tempfile, "mkdtemp", record)

    def broken(*a):
        raise FenceError("no")

    monkeypatch.setattr(fence, "fenced_argv", broken)
    with pytest.raises(FenceError):
        local.LocalEnvironment(cwd="/", timeout=5, fence=FencePolicy())
    assert made and not os.path.exists(made[0])


def test_hint_only_for_permission_errors():
    policy = FencePolicy(write_roots=("/w/a",))
    assert "/own" in blocked_hint(policy.with_folders(["/own"]), "Operation not permitted", 1)
    text = blocked_hint(policy, "touch: /x: Operation not permitted", 1)
    assert "/w/a" in text and "terminal.sandbox" in text
    assert blocked_hint(policy, "touch: /x: Operation not permitted", 0) is None
    assert blocked_hint(policy, "No such file or directory", 1) is None
    assert blocked_hint(None, "Operation not permitted", 1) is None


def test_approval_result_is_the_same_with_fence(monkeypatch, carry):
    monkeypatch.setenv("JANUS_INTERACTIVE", "")
    commands = ["rm -rf /usr/local/lib", "echo hi"]
    plain = [tt._check_all_guards(c, "local") for c in commands]
    carry(FencePolicy())
    assert [tt._check_all_guards(c, "local") for c in commands] == plain


# ── on macOS ─────────────────────────────────────────────────────────────


@needs_macos_fence
def test_terminal_writes_only_inside(area, carry):
    carry(area_policy(area))
    inside = run("echo a > made && cat made")
    assert inside["output"].strip() == "a" and "hint" not in inside
    outside = run(f"touch {area}/outside/made")
    assert outside["exit_code"] != 0
    assert "terminal.sandbox" in outside["hint"]
    assert os.listdir(f"{area}/outside") == []


@needs_macos_fence
def test_shell_state_survives_between_commands(area, carry):
    carry(area_policy(area))
    run("export FENCED_VALUE=1; mkdir -p sub; cd sub")
    result = run("echo $FENCED_VALUE; pwd -P; touch $TMPDIR/x && echo temp-ok")
    assert result["output"].split() == ["1", f"{area}/root/sub", "temp-ok"]


@needs_macos_fence
def test_file_tools_are_fenced(area, carry):
    carry(area_policy(area))
    ops = ft._get_file_ops("default")
    assert not ops.write_file(f"{area}/root/f.txt", "hello\n").error
    assert "hello" in ops.read_file(f"{area}/root/f.txt").content
    assert ops.write_file(f"{area}/outside/f.txt", "hello\n").error
    assert os.listdir(f"{area}/outside") == []
    assert SECRET not in str(ops.read_file(f"{area}/jh/.env").to_dict())
    assert SECRET not in str(ops.search("SECRET", path=f"{area}/jh").to_dict())


@needs_macos_fence
def test_private_folder_goes_and_saved_results_stay(area, carry):
    carry(area_policy(area))
    run("true")
    env = tt.get_active_env("default")
    private = env.fence_dir
    assert private and os.path.isdir(private) and env._snapshot_path.startswith(private)
    storage = env.get_temp_dir()
    assert not storage.startswith(private)
    tt.cleanup_vm("default")
    assert not os.path.exists(private)


@needs_macos_fence
def test_timeout_kills_the_fenced_command(area, carry):
    carry(area_policy(area))
    with open(f"{area}/root/job.sh", "w", encoding="utf-8") as fh:
        fh.write("echo $$ > pid\nsleep 60\ntrue\n")
    result = run("bash job.sh", timeout=1)
    assert result["exit_code"] == 124
    with open(f"{area}/root/pid", encoding="utf-8") as fh:
        pid = fh.read().strip()
    assert subprocess.run(["ps", "-p", pid], capture_output=True).returncode != 0


@needs_macos_fence
def test_a_plain_shell_is_not_reachable(area, carry):
    """A fenced run cannot plant commands in the state of an unfenced shell."""
    plain = local.LocalEnvironment(cwd=area, timeout=20)
    try:
        carry(area_policy(area).with_folders([os.path.realpath(os.path.dirname(plain._snapshot_path))]))
        assert run(f"cp /etc/hosts {plain._snapshot_path}")["exit_code"] != 0
        with open("/etc/hosts", encoding="utf-8") as hosts, \
                open(plain._snapshot_path, encoding="utf-8") as snapshot:
            assert snapshot.read() != hosts.read()
    finally:
        plain.cleanup()
