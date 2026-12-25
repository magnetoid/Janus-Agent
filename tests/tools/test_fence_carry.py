"""The policy reaches every tool, and fenced and plain runs never share a shell."""
import contextvars
import json
import subprocess

import pytest

import tools.file_tools as ft
import tools.terminal_tool as tt
from gateway.session_context import _VAR_MAP
from tools.environments import fence
from tools.environments.fence import FenceError, FencePolicy


class StubEnv:
    def __init__(self, cwd="/"):
        self.cwd = cwd
        self.cleaned = False

    def cleanup(self):
        self.cleaned = True


@pytest.fixture(autouse=True)
def clean_registries(monkeypatch):
    for name in ("_active_environments", "_last_activity", "_creation_locks", "_task_env_overrides"):
        monkeypatch.setattr(tt, name, {})
    monkeypatch.setattr(ft, "_file_ops_cache", {})
    monkeypatch.setattr(tt, "_start_cleanup_thread", lambda: None)
    monkeypatch.setattr(fence, "_start_dir", None)
    monkeypatch.setenv("TERMINAL_ENV", "local")
    monkeypatch.delenv("JANUS_TERMINAL_SANDBOX", raising=False)


def policy(*roots):
    return FencePolicy(write_roots=roots or ("/w",), janus_homes=("/jh",))


@pytest.fixture
def carry():
    """Carry a policy the way a cron job does, for the rest of the test."""
    var, tokens = _VAR_MAP["JANUS_TERMINAL_SANDBOX"], []

    def use(value):
        tokens.append(var.set(value.to_json() if isinstance(value, FencePolicy) else value))

    yield use
    for token in reversed(tokens):
        var.reset(token)


def configure(monkeypatch, **sandbox):
    monkeypatch.setattr("janus_cli.config.load_config_readonly",
                        lambda: {"terminal": {"sandbox": sandbox}})


def test_keys_unchanged_when_off():
    assert tt.env_key(None) == "default"
    assert tt.env_key("child-1") == "default"
    tt.register_task_env_overrides("bench", {"docker_image": "x"})
    assert tt.env_key("bench") == "bench"


def test_policy_changes_the_key(carry):
    carry(policy("/a"))
    first = tt.env_key(None)
    assert first == tt.env_key("child-1") != "default"
    carry(policy("/b"))
    assert tt.env_key(None) not in (first, "default")


def test_environment_variable_carries_too(monkeypatch):
    monkeypatch.setenv("JANUS_TERMINAL_SANDBOX", policy("/a").to_json())
    assert fence.active_policy() == policy("/a")


def test_empty_value_means_no_policy_under_unattended_scope(monkeypatch, carry):
    configure(monkeypatch, mode="enforce")
    assert fence.active_policy() is None
    carry("")
    assert fence.active_policy() is None


def test_scope_all_covers_a_run_nobody_marked(monkeypatch, tmp_path):
    configure(monkeypatch, mode="enforce", scope="all")
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("TERMINAL_CWD", str(work))
    first = fence.active_policy()
    assert first.write_roots == (str(work.resolve()),)
    monkeypatch.setenv("TERMINAL_CWD", "/usr")  # a later change does not widen it
    assert fence.active_policy() == first


def test_scope_all_uses_the_folder_the_client_opened(monkeypatch, tmp_path):
    configure(monkeypatch, mode="enforce", scope="all")
    monkeypatch.setenv("TERMINAL_CWD", "/usr")
    project = tmp_path / "project"
    project.mkdir()
    tt.register_task_env_overrides("editor", {"cwd": str(project)})
    assert fence.active_policy("editor").write_roots == (str(project.resolve()),)


@pytest.mark.parametrize("raw", ["{", "x", "{}"])
def test_broken_value_raises(carry, raw):
    carry(raw)
    with pytest.raises(FenceError):
        fence.active_policy()


def test_bad_setting_raises_under_unmarked_run(monkeypatch):
    configure(monkeypatch, mode="enforced")
    with pytest.raises(FenceError, match="mode"):
        fence.active_policy()


def test_non_local_backend_has_no_policy(monkeypatch, carry):
    carry(policy())
    monkeypatch.setenv("JANUS_TERMINAL_BACKEND", "docker")
    assert fence.active_policy() is None
    assert tt.env_key(None) == "default"


def test_child_thread_inherits(carry):
    carry(policy("/a"))
    assert contextvars.copy_context().run(fence.active_policy) == policy("/a")


def test_fenced_run_never_gets_the_plain_shell(carry):
    plain = StubEnv("/plain")
    tt._active_environments["default"] = plain
    assert tt.get_active_env("default") is plain
    carry(policy())
    assert tt.get_active_env("default") is None
    assert ft._get_live_tracking_cwd("default") is None
    fenced = StubEnv("/fenced")
    tt._active_environments[tt.env_key(None)] = fenced
    assert tt.get_active_env("default") is fenced
    assert ft._get_live_tracking_cwd("default") == "/fenced"


def test_unreadable_policy_finds_no_shell(carry):
    tt._active_environments["default"] = StubEnv()
    carry("{")
    assert tt.get_active_env("default") is None
    assert ft._get_live_tracking_cwd("default") is None


def test_file_tools_use_the_fenced_shell(monkeypatch, carry):
    made = []

    def create(**kw):
        made.append(kw)
        return StubEnv(kw["cwd"])

    monkeypatch.setattr(tt, "_create_environment", create)
    plain = ft._get_file_ops("default")
    carry(policy())
    fenced = ft._get_file_ops("default")
    assert fenced.env is not plain.env
    assert fenced.env is tt._active_environments[tt.env_key(None)]
    assert ft._get_file_ops("default") is fenced
    assert "fence" not in made[0]["local_config"]
    assert made[1]["local_config"]["fence"] == policy()


def test_file_tools_are_refused_with_an_unreadable_policy(monkeypatch, carry):
    monkeypatch.setattr(tt, "_create_environment", lambda **kw: pytest.fail("created"))
    carry("{")
    with pytest.raises(FenceError):
        ft._get_file_ops("default")


def test_overrides_are_found_by_the_plain_id(monkeypatch, carry, tmp_path):
    made = []
    monkeypatch.setattr(tt, "_create_environment",
                        lambda **kw: made.append(kw) or StubEnv(kw["cwd"]))
    tt.register_task_env_overrides("t1", {"cwd": str(tmp_path)})
    carry(policy())
    ft._get_file_ops("t1")
    assert made[0]["cwd"] == str(tmp_path)


def test_new_folder_reaches_a_live_fenced_shell(carry):
    carry(policy())
    tt.register_task_env_overrides("t1", {"cwd": "/a"})
    env = tt._active_environments[tt.env_key("t1")] = StubEnv("/a")
    tt.register_task_env_overrides("t1", {"cwd": "/b"})
    assert env.cwd == "/b"


def test_cleanup_vm_removes_fenced_keys(carry):
    tt.register_task_env_overrides("t1", {"cwd": "/"})
    tt.register_task_env_overrides("t10", {"cwd": "/"})
    carry(policy())
    env = tt._active_environments[tt.env_key("t1")] = StubEnv()
    other = tt._active_environments[tt.env_key("t10")] = StubEnv()
    tt._last_activity[tt.env_key("t1")] = 1.0
    ft._file_ops_cache[tt.env_key("t1")] = object()
    tt.cleanup_vm("t1")
    assert env.cleaned and not other.cleaned
    assert list(tt._active_environments) == [tt.env_key("t10")]
    assert not tt._last_activity and not ft._file_ops_cache


def test_cleaning_the_plain_shell_leaves_the_fenced_one(carry):
    plain = tt._active_environments["default"] = StubEnv()
    carry(policy())
    fenced = tt._active_environments[tt.env_key(None)] = StubEnv()
    tt.cleanup_vm(tt.env_key(None))
    assert fenced.cleaned and not plain.cleaned


def test_running_process_keeps_the_fenced_shell(monkeypatch, carry):
    from tools.process_registry import process_registry

    carry(policy())
    key = tt.env_key(None)
    env = tt._active_environments[key] = StubEnv()
    tt._last_activity[key] = 1.0
    monkeypatch.setattr(process_registry, "has_active_processes", lambda t: t == "default")
    tt._cleanup_inactive_envs(1)
    assert not env.cleaned


@pytest.mark.parametrize("backend", ["local", "docker"])
def test_worktree_is_made_under_the_policy(monkeypatch, carry, tmp_path, backend):
    """Git runs on this machine with Docker too, so the checkout must be open to it."""
    from tools import delegate_tool
    from tools.delegation_worktree import WorktreeError

    seen = {}

    def create(*_a, fence=None, **_kw):
        seen["fence"] = fence
        raise WorktreeError("stop here")

    monkeypatch.setenv("TERMINAL_ENV", backend)
    monkeypatch.setattr("tools.delegation_worktree.create", create)
    carry(policy("/w"))
    with pytest.raises(WorktreeError):
        delegate_tool._create_worktrees(tmp_path, 4, 1, None)
    assert seen["fence"] == policy("/w")


def test_worktree_child_may_write_its_checkout(monkeypatch, carry, tmp_path):
    from tools import delegate_tool
    from tools.delegation_worktree import ChildWorktree

    repo, tree = tmp_path / "repo", tmp_path / "tree"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    tree.mkdir()
    worktree = ChildWorktree(path=tree, branch="b", repo_root=repo, base="x")
    seen = {}

    class Child:
        _subagent_id = "kid"
        _delegate_worktree = worktree

    def run(*_a):
        seen["child"] = fence.active_policy("kid")
        seen["parent"] = fence.active_policy(None)
        return {}

    monkeypatch.setattr(delegate_tool, "_run_child", run)
    monkeypatch.setattr(delegate_tool, "_release_child_worktree", lambda *a: "")
    # Only what the child is given matters here; the fence itself exists on macOS only.
    monkeypatch.setattr(fence, "fenced_argv", lambda argv, *_a: argv)
    carry(policy("/w"))
    delegate_tool._run_single_child(0, "goal", Child(), None)
    assert str(tree.resolve()) in seen["child"].own_folders
    assert seen["child"].git_dirs == (str((repo / ".git").resolve()),)
    assert seen["parent"] == policy("/w")


def test_terminal_tool_reuses_only_its_own_kind_of_shell(monkeypatch, carry):
    """Through terminal_tool itself: the call lands on the shell under its key."""
    class Shell(StubEnv):
        def __init__(self, name):
            super().__init__("/")
            self.name = name

        def execute(self, command, **kw):
            return {"output": self.name, "returncode": 0}

    names = iter(["plain", "fenced", "other"])
    monkeypatch.setattr(tt, "_create_environment", lambda **kw: Shell(next(names)))

    def run():
        return json.loads(tt.terminal_tool("true"))["output"]

    assert run() == "plain"
    carry(policy("/a"))
    assert run() == "fenced" == run()
    carry(policy("/b"))
    assert run() == "other"
    carry("")
    assert run() == "plain"


def test_tui_file_picker_lists_under_the_policy(monkeypatch, tmp_path):
    """git ls-files starts the program that ``core.fsmonitor`` names."""
    from tui_gateway import server

    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "a.txt").write_text("a", encoding="utf-8")
    policy, seen = fence.FencePolicy(), []
    monkeypatch.setattr(fence, "host_policy", lambda *_a: policy)
    monkeypatch.setattr(fence, "fenced_argv", lambda argv, given, _dir: seen.append((argv, given)) or argv)
    monkeypatch.setattr(server, "_fuzzy_cache", {})
    assert server._list_repo_files(str(repo)) == ["a.txt"]
    assert [(argv[0], "ls-files" in argv, given) for argv, given in seen] == [("git", True, policy)]
