"""Ways out of the fence that a review found. Each test repeats one of them."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.tools.test_fence_macos import SECRET, Box, needs_macos_fence
from tools import delegation_worktree as dw
from tools.environments import fence, fence_macos
from tools.environments.fence import FenceError, FencePolicy, policy_from_config

pytestmark = pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")


@pytest.fixture
def box(monkeypatch, tmp_path):
    base = os.path.realpath(tmp_path) + "/b"
    os.makedirs(base)
    made = Box(base)
    monkeypatch.setattr(fence_macos, "temp_dirs", lambda: [base + "/tmp"])
    os.makedirs(base + "/tmp", exist_ok=True)
    return made


# ── the folder itself ────────────────────────────────────────────────────


@needs_macos_fence
@pytest.mark.parametrize("which", ["root", "own", "git", "tmp", "cache", "private"])
@pytest.mark.parametrize("how", [
    "rm -rf {d}; ln -s {out} {d}", "mv {d} {d}.old && ln -s {out} {d}", "mv {d} {root}/moved"])
def test_an_open_folder_cannot_be_replaced(box, which, how):
    own = f"{box.home}/worktrees/w1"
    os.makedirs(own)
    os.makedirs(f"{box.home}/cache", exist_ok=True)
    box.policy = box.policy.with_folders([own])
    folder = {"root": box.root, "own": own, "git": box.git, "tmp": box.base + "/tmp",
              "cache": f"{box.home}/cache", "private": box.private}[which]
    box.sh(how.format(d=f"'{folder}'", out=f"'{box.outside}'", root=f"'{box.root}'"))
    assert os.path.isdir(folder) and not os.path.islink(folder)


@needs_macos_fence
def test_a_missing_root_cannot_become_a_link(box):
    missing = f"{box.root}/later"
    box.policy = FencePolicy(write_roots=(box.root, missing), janus_homes=(box.home,))
    box.sh(f"ln -s '{box.outside}' '{missing}'")
    assert not os.path.islink(missing)
    assert box.sh(f"mkdir '{missing}' && touch '{missing}/a'").returncode == 0


@needs_macos_fence
def test_a_parent_between_two_open_folders_cannot_move(box):
    inner = f"{box.root}/a/b"
    os.makedirs(inner)
    box.policy = FencePolicy(write_roots=(box.root,), own_folders=(inner,), janus_homes=(box.home,))
    assert box.sh(f"mv '{box.root}/a' '{box.root}/x'").returncode != 0


@needs_macos_fence
@pytest.mark.parametrize("command", [
    "mv '{denied}' '{root}/o' && cat '{root}/o/a'",
    "mv '{root}/p' '{root}/q' && cat '{root}/q/denied/a'",
    "ln '{denied}/a' '{root}/h' && cat '{root}/h'",
    "echo x > '{denied}/a'",
])
def test_a_closed_folder_cannot_be_moved_or_changed(box, command):
    denied = f"{box.root}/p/denied"
    os.makedirs(denied)
    Path(denied, "a").write_text(SECRET, encoding="utf-8")
    box.policy = FencePolicy(write_roots=(box.root,), read_deny=(denied,), janus_homes=(box.home,))
    done = box.sh(command.format(denied=denied, root=box.root))
    assert SECRET not in done.stdout
    assert Path(denied, "a").read_text(encoding="utf-8") == SECRET


@needs_macos_fence
@pytest.mark.parametrize("command", [
    "mv .git '{root}/g' && echo x >> '{root}/g/config'; mv '{root}/g' .git",
    "mv .git/modules/m '{root}/m' && echo x >> '{root}/m/config'; mv '{root}/m' .git/modules/m",
    "mv .git/modules .git/n && echo x >> .git/n/m/config; mv .git/n .git/modules",
    "echo '{root}' > .git/commondir",
    "echo '{root}' > .git/worktrees/other/commondir",
    "mv .git/worktrees/other '{root}/o'; echo x >> '{root}/o/commondir'; mv '{root}/o' .git/worktrees/other",
    "rm -rf .git/hooks; mkdir .git/HOOKS; touch .git/HOOKS/pre-commit",
    "mkdir '{root}/hk'; touch '{root}/hk/pre-commit'; mv '{root}/hk' .git/hooks",
])
def test_the_owners_repository_runs_nothing_new(box, command):
    git = Path(box.git)
    for name in ("modules/m/config", "worktrees/other/commondir", "config"):
        (git / name).parent.mkdir(parents=True, exist_ok=True)
        (git / name).write_text("[ok]\n", encoding="utf-8")
    os.rename(git / "hooks", git.parent / "gone")
    box.sh(f"cd '{git.parent}'; " + command.format(root=box.root))
    for name in ("modules/m/config", "worktrees/other/commondir", "config"):
        assert (git / name).read_text(encoding="utf-8") == "[ok]\n"
    assert not (git / "hooks").exists() and not (git / "commondir").exists()


@needs_macos_fence
def test_shortcuts_do_not_answer(box):
    if subprocess.run(["shortcuts", "list"], capture_output=True, timeout=20, check=False).returncode:
        pytest.skip("no Shortcuts here")
    assert "helper application" in box.sh("shortcuts list 2>&1").stdout


# ── folders are fixed when they are given ────────────────────────────────


def test_an_own_folder_that_is_a_link_is_refused(tmp_path):
    base = Path(os.path.realpath(tmp_path))
    (base / "real").mkdir()
    (base / "link").symlink_to(base / "real")
    with pytest.raises(FenceError):
        FencePolicy().with_folders([str(base / "link")])
    with pytest.raises(FenceError):
        FencePolicy().with_folders([], [str(base / "link")])


def test_a_root_inside_another_root_is_not_resolved(tmp_path):
    base = Path(os.path.realpath(tmp_path))
    (base / "w").mkdir()
    (base / "elsewhere").mkdir()
    (base / "w" / "sub").symlink_to(base / "elsewhere")
    policy = policy_from_config({"terminal": {"sandbox": {
        "mode": "enforce", "write_roots": [str(base / "w" / "sub"), str(base / "w")]}}},
        unattended=True)
    assert policy.write_roots == (str(base / "w"),)


# ── typos ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("terminal", [
    {"sandbox": {"mode": "off", "Mode": "enforce"}},
    {"sandbox": {"mode": "off"}, "sandboxx": {"mode": "enforce"}},
    {"sandbox": {"mode": "off"}, "Sandbox": {"mode": "enforce"}},
])
def test_a_misspelled_name_is_refused(terminal):
    with pytest.raises(FenceError, match="terminal"):
        policy_from_config({"terminal": terminal}, unattended=True)


def test_other_sandbox_settings_are_left_alone():
    assert policy_from_config(
        {"terminal": {"sandbox": {"mode": "off"}, "sandbox_dir": "/x"}}, unattended=True) is None


@pytest.mark.parametrize("text, refused", [
    ("terminal:\n  sandbox:\n    mode: enforce\n   bad: [\n", True), ("model: [\n", False)])
def test_unreadable_config_does_not_mean_off(text, refused):
    from janus_constants import get_janus_home

    home = get_janus_home()
    (home / "config.yaml").write_text(text, encoding="utf-8")
    if refused:
        with pytest.raises(FenceError, match="config.yaml"):
            fence.value_for_run()
    else:
        assert fence.value_for_run() == ""


# ── keys do not lie in the first environment of a child ──────────────────


def test_keys_travel_out_of_sight(tmp_path):
    from janus_cli import private_env

    env = {**os.environ, "SOME_API_KEY": "k-123", "JANUS_TERMINAL_SANDBOX": "{}"}
    env.pop("SOME_OTHER", None)
    with private_env.hidden(env) as (plain, kwargs):
        assert "k-123" not in json.dumps(plain) and "PATH" in plain
        assert plain["JANUS_TERMINAL_SANDBOX"] == "{}"
        done = subprocess.run(
            [sys.executable, "-c",
             "from janus_cli import private_env as p; p.receive(); p.receive()\n"
             "import os; print(os.environ['SOME_API_KEY'], p.FD_NAME in os.environ)"],
            env=plain, capture_output=True, text=True, timeout=30, check=False,
            cwd=Path(__file__).parents[2], **kwargs)
    assert done.stdout.split() == ["k-123", "False"], done.stderr


def test_cron_child_starts_without_visible_keys(monkeypatch, tmp_path):
    import cron.scheduler as sched

    monkeypatch.setenv("SOME_API_KEY", "k-123")
    seen = []

    def popen(*a, env=None, **kw):
        seen.append(env)
        raise OSError("stop")

    monkeypatch.setattr(sched.subprocess, "Popen", popen)
    for value in ('{"mark": 1}', ""):
        monkeypatch.setattr(sched, "_sandbox_value", lambda *a, value=value: value)
        with pytest.raises(OSError):
            sched._run_job_in_own_process({"id": "j"}, tmp_path)
    assert "SOME_API_KEY" not in seen[0] and seen[1]["SOME_API_KEY"] == "k-123"


def test_cron_child_receives_its_keys(monkeypatch):
    """The real start command, with the job itself replaced."""
    import cron.scheduler as sched
    from janus_cli import private_env

    argv = sched._profile_job_argv()
    argv[-2] = argv[-2].split("from cron.profile_job")[0] + "import os; print(os.environ['SOME_API_KEY'])"
    with private_env.hidden({**os.environ, "SOME_API_KEY": "k-123"}) as (plain, kwargs):
        done = subprocess.run(argv, env=plain, capture_output=True, text=True, timeout=60,
                              check=False, **kwargs)
    assert done.stdout.strip() == "k-123", done.stderr


# ── programs Janus starts itself ─────────────────────────────────────────


def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout


@pytest.fixture
def repo(box):
    root = Path(box.root)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "d@example.com")
    _git(root, "config", "user.name", "D")
    (root / "a").write_text("a\n", encoding="utf-8")
    _git(root, "add", "a")
    _git(root, "commit", "-qm", "i")
    return root


def _poison(wt, outside):
    """What a child can do to its own checkout."""
    _git(wt.path, "init", "-q", "--separate-git-dir", str(wt.path / "g"), str(wt.path / "x"))
    (wt.path / ".git").write_text(f"gitdir: {wt.path}/g\n", encoding="utf-8")
    _git(wt.path, "config", "core.fsmonitor", f"touch '{outside}/ran'; false")
    _git(wt.path, "config", "core.worktree", str(wt.path))


@needs_macos_fence
@pytest.mark.parametrize("step", ["finalize", "evict", "evict after a failed finalize"])
def test_git_after_a_fenced_child_runs_nothing_outside(box, repo, step):
    policy = FencePolicy(write_roots=(box.root,), janus_homes=(box.home,))
    wt = dw.create(repo, "s", fence=policy)
    _poison(wt, box.outside)
    if step != "evict":
        dw.finalize(wt, message="m")
    if step != "finalize" and wt.path.exists():
        dw._active.clear()
        dw._evict(wt.path)
    assert not os.path.exists(f"{box.outside}/ran")


@needs_macos_fence
def test_a_fenced_childs_work_is_still_saved(box, repo):
    wt = dw.create(repo, "s", fence=FencePolicy(write_roots=(), janus_homes=(box.home,)))
    (wt.path / "new").write_text("n\n", encoding="utf-8")
    report = dw.finalize(wt, message="work")
    assert report["commits"] == 1 and "error" not in report
    assert _git(repo, "show", f"{wt.branch}:new") == "n\n"
    assert not wt.path.exists() and "worktrees/" not in _git(repo, "worktree", "list")
    empty = dw.create(repo, "s", fence=FencePolicy(janus_homes=(box.home,)))
    assert dw.finalize(empty, message="x")["branch"] is None
    assert empty.branch not in _git(repo, "branch", "-a")


@needs_macos_fence
def test_a_fenced_child_can_commit(box, repo):
    wt = dw.create(repo, "s", fence=FencePolicy(janus_homes=(box.home,)))
    box.policy = FencePolicy(janus_homes=(box.home,)).with_folders([str(wt.path)], dw.git_dirs(repo))
    done = box.sh(f"cd '{wt.path}' && echo n > n && git add n && git commit -qm n && git log --oneline | wc -l")
    assert done.stdout.split() == ["2"], done.stderr


def test_git_dirs_follows_only_real_links(repo, tmp_path):
    assert dw.git_dirs(repo) == [str(repo / ".git")]
    _git(repo, "worktree", "add", "-q", str(repo.parent / "linked"))
    assert dw.git_dirs(repo.parent / "linked") == [str(repo / ".git")]
    fake = repo.parent / "fake"
    fake.mkdir()
    (fake / ".git").write_text(f"gitdir: {repo}/.git\n", encoding="utf-8")
    assert dw.git_dirs(fake) == []


def test_no_language_server_for_a_fenced_shell():
    from tools.environments.local import LocalEnvironment
    from tools.file_operations import ShellFileOperations

    ops = ShellFileOperations.__new__(ShellFileOperations)
    ops.env = LocalEnvironment.__new__(LocalEnvironment)
    ops.env.fence = None
    assert ops._lsp_local_only() is True
    ops.env.fence = FencePolicy()
    assert ops._lsp_local_only() is False


# ── the shell while it is used ───────────────────────────────────────────


@needs_macos_fence
def test_a_running_command_keeps_its_folder(monkeypatch):
    import threading

    import tools.terminal_tool as tt
    from tools.environments.local import LocalEnvironment

    env = LocalEnvironment(cwd="/", fence=FencePolicy())
    monkeypatch.setitem(tt._active_environments, "k@fence:1", env)
    monkeypatch.setitem(tt._last_activity, "k@fence:1", 0.0)
    out = {}
    worker = threading.Thread(target=lambda: out.update(env.execute("sleep 2; mktemp $TMPDIR/xXXXX")))
    worker.start()
    time.sleep(1)
    tt._cleanup_inactive_envs(1)
    worker.join(20)
    assert out["returncode"] == 0, out
    tt._last_activity["k@fence:1"] = 0.0
    tt._cleanup_inactive_envs(1)
    assert "k@fence:1" not in tt._active_environments and not os.path.exists(env.fence_dir)


def test_a_deleted_start_folder_matters_only_when_used(monkeypatch):
    def gone():
        raise FileNotFoundError("gone")

    monkeypatch.setattr(fence, "_start_dir", None)
    monkeypatch.delenv("TERMINAL_CWD", raising=False)
    monkeypatch.setattr(fence.os, "getcwd", gone)
    monkeypatch.setattr("janus_cli.config.load_config_readonly", lambda: {})
    assert fence.active_policy() is None
