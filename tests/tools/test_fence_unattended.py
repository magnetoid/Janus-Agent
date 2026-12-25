"""Cron, kanban and TTY-less one-shots carry the policy; their scripts run under it."""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import cron.scheduler as sched
import janus_cli.main as cli_main
from gateway.session_context import _VAR_MAP
from tests.cron.test_cron_session_flag import _OkAgent, _offline_job_runtime
from tools.environments import fence
from tools.environments.fence import FenceError, FencePolicy

ON = {"terminal": {"sandbox": {"mode": "enforce"}}}
BAD = {"terminal": {"sandbox": {"mode": "enforced"}}}
JOB = {"id": "j1", "name": "j1", "prompt": "Work."}


def on(*roots, **extra):
    return {"terminal": {"sandbox": {"mode": "enforce", "write_roots": list(roots), **extra}}}


@pytest.fixture(autouse=True)
def plain_process(monkeypatch):
    for name in ("JANUS_TERMINAL_SANDBOX", "JANUS_TERMINAL_BACKEND"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TERMINAL_ENV", "local")
    monkeypatch.setattr("tools.environments.headless.resolve_headless_backend", lambda c: None)


@pytest.fixture
def configure(monkeypatch):
    def use(config):
        monkeypatch.setattr("janus_cli.config.load_config", lambda: json.loads(json.dumps(config)))
        monkeypatch.setattr("janus_cli.config.load_config_readonly", lambda: config)
    use({})
    return use


# ── combining ────────────────────────────────────────────────────────────


def test_off_gives_an_empty_value(configure):
    assert fence.unattended_value({}) == ""


def test_stricter_of_two_configurations_wins(monkeypatch):
    assert fence.unattended_value({}, ON) == fence.unattended_value(ON, {}) != ""
    both = FencePolicy.from_json(fence.unattended_value(
        on("/w/a", "/w/b", read_deny=["/s/1"], apple_events=["com.x", "com.y"]),
        on("/w/b/sub", "/w/c", read_deny=["/s/2"], apple_events=["com.y"])))
    assert both.write_roots == ("/w/b/sub",)
    assert set(both.read_deny) == {"/s/1", "/s/2"}
    assert both.apple_events == ("com.y",)


def test_inherited_policy_is_never_widened(monkeypatch):
    monkeypatch.setenv("JANUS_TERMINAL_SANDBOX", fence.unattended_value(on("/w/a")))
    assert FencePolicy.from_json(fence.unattended_value({})).write_roots == ("/w/a",)
    assert FencePolicy.from_json(fence.unattended_value(on("/w"))).write_roots == ("/w/a",)


def test_own_folder_survives_combining(monkeypatch):
    monkeypatch.setenv("JANUS_TERMINAL_SANDBOX",
                       fence.unattended_value(on("/w/a"), own_folders=["/own/x"]))
    kept = FencePolicy.from_json(fence.unattended_value(on("/w/b")))
    assert kept.write_roots == () and kept.own_folders == ("/own/x",)


# ── cron ─────────────────────────────────────────────────────────────────


def run(job, agent=_OkAgent):
    with _offline_job_runtime(agent):
        return sched.run_job(job)


def probing_agent(seen):
    class Agent(_OkAgent):
        def run_conversation(self, prompt, *a, **kw):
            seen.append(fence.active_policy())
            return super().run_conversation(prompt)
    return Agent


def test_cron_agent_sees_policy_and_it_is_cleared(configure):
    configure(on("/w/a"))
    seen = []
    assert run(JOB, probing_agent(seen))[0] is True
    assert seen[0].write_roots == ("/w/a",)
    assert fence.active_policy() is None


def test_cron_unchanged_when_off(configure):
    seen = []
    assert run(JOB, probing_agent(seen))[0] is True
    assert seen == [None]


def test_prompt_is_built_inside_the_policy(configure, monkeypatch):
    """A skill's inline shell runs while the prompt is built."""
    configure(ON)
    seen, real = [], sched._build_job_prompt

    def build(*a, **kw):
        seen.append(fence.active_policy())
        return real(*a, **kw)

    monkeypatch.setattr(sched, "_build_job_prompt", build)
    run(JOB)
    assert seen[0] is not None


@pytest.mark.parametrize("extra", [{}, {"no_agent": True, "script": "s.py"}, {"script": "s.py"},
                                   {"workdir": "/"}])
def test_bad_setting_fails_the_job_before_anything_runs(configure, monkeypatch, extra):
    configure(BAD)
    monkeypatch.setattr(sched, "_run_job_script", lambda *a, **kw: pytest.fail("script ran"))
    monkeypatch.setattr(sched.subprocess, "Popen", lambda *a, **kw: pytest.fail("process started"))

    class Agent(_OkAgent):
        def __init__(self, *a, **kw):
            pytest.fail("agent built")

    ok, _doc, _final, error = run({**JOB, **extra}, Agent)
    assert ok is False and "terminal.sandbox.mode" in error


@pytest.mark.parametrize("backend", ["local", "docker"])
@pytest.mark.parametrize("no_agent", [True, False])
def test_job_script_runs_under_the_policy(configure, monkeypatch, no_agent, backend):
    """It runs on this machine, whatever the terminal backend is."""
    configure(on("/w/a"))
    monkeypatch.setattr("tools.environments.headless.resolve_headless_backend", lambda c: backend)
    seen = []
    monkeypatch.setattr(sched, "_run_job_script",
                        lambda *a, **kw: seen.append(fence.host_policy()) or (True, "data"))
    ok, _doc, final, _error = run({**JOB, "script": "s.py", "no_agent": no_agent})
    assert ok is True and seen[0].write_roots == ("/w/a",)
    if no_agent:
        assert final == "data"


def test_blocked_script_fails_the_job(configure, monkeypatch):
    configure(ON)
    monkeypatch.setattr(sched, "_run_job_script", lambda *a, **kw: (False, "sandbox stopped it"))
    ok, _doc, final, error = run({**JOB, "script": "s.py", "no_agent": True})
    assert ok is False and "sandbox stopped it" in error and "sandbox stopped it" in final


def test_docker_backend_needs_no_fence(configure, monkeypatch):
    configure(ON)
    monkeypatch.setattr("tools.environments.headless.resolve_headless_backend", lambda c: "docker")
    seen = []
    assert run(JOB, probing_agent(seen))[0] is True
    assert seen == [None]


def test_job_in_its_own_process_gets_the_schedulers_policy(configure, monkeypatch, tmp_path):
    configure(on("/w/a"))
    seen = {}

    def popen(*a, env=None, **kw):
        seen["value"] = env["JANUS_TERMINAL_SANDBOX"]
        raise OSError("stop here")

    monkeypatch.setattr(sched.subprocess, "Popen", popen)
    with pytest.raises(OSError):
        sched._run_job_in_own_process(JOB, tmp_path)
    assert FencePolicy.from_json(seen["value"]).write_roots == ("/w/a",)


def test_child_job_combines_with_the_schedulers_policy(configure, monkeypatch):
    monkeypatch.setenv("JANUS_TERMINAL_SANDBOX", fence.unattended_value(on("/w/a")))
    seen = []
    run(JOB, probing_agent(seen))
    assert seen[0].write_roots == ("/w/a",)


# ── command line ─────────────────────────────────────────────────────────


class _Stdin:
    def __init__(self, tty):
        self.tty = tty

    def isatty(self):
        return self.tty


ONESHOT = argparse.Namespace(command=None, oneshot="hi", cron_command=None)


def test_headless_oneshot_carries_the_policy(configure, monkeypatch):
    configure(on("/w/a"))
    monkeypatch.setattr(cli_main.sys, "stdin", _Stdin(False))
    monkeypatch.setenv("JANUS_TERMINAL_SANDBOX", "")
    cli_main._apply_headless_terminal_backend(ONESHOT)
    assert fence.active_policy().write_roots == ("/w/a",)


def test_headless_oneshot_exits_on_bad_setting(configure, monkeypatch, capsys):
    configure(BAD)
    monkeypatch.setattr(cli_main.sys, "stdin", _Stdin(False))
    with pytest.raises(SystemExit) as stop:
        cli_main._apply_headless_terminal_backend(ONESHOT)
    assert stop.value.code == 2 and "terminal.sandbox.mode" in capsys.readouterr().err


def test_interactive_cli_is_untouched(configure, monkeypatch):
    configure(ON)
    monkeypatch.setattr(cli_main.sys, "stdin", _Stdin(True))
    cli_main._apply_headless_terminal_backend(ONESHOT)
    assert fence.active_policy() is None


# ── kanban ───────────────────────────────────────────────────────────────


@pytest.fixture
def board(tmp_path, monkeypatch):
    from janus_cli import kanban_db as kb

    home = tmp_path / ".janus"
    home.mkdir()
    monkeypatch.setenv("JANUS_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.chdir(tmp_path)
    kb.init_db()
    started = []

    class Proc:
        pid = 1

    real = subprocess.Popen

    def popen(cmd, *a, env=None, **kw):
        if env is None or "JANUS_KANBAN_TASK" not in env:
            return real(cmd, *a, env=env, **kw)
        started.append(env)
        return Proc()

    monkeypatch.setattr("subprocess.Popen", popen)

    def spawn(**task):
        conn = kb.connect()
        try:
            made = kb.get_task(conn, kb.create_task(conn, title="t", assignee="default", **task))
        finally:
            conn.close()
        workspace = kb.resolve_workspace(made)
        kb._default_spawn(made, str(workspace))
        raw = started[-1].get("JANUS_TERMINAL_SANDBOX", "")
        return workspace, FencePolicy.from_json(raw) if raw else None

    spawn.started = started
    return spawn


def test_kanban_off(configure, board):
    assert board()[1] is None


def test_kanban_scratch_workspace_is_writable(configure, board):
    configure(ON)
    workspace, policy = board()
    assert policy.own_folders == (str(workspace.resolve()),)


def test_kanban_scratch_workspace_replaced_by_a_link(configure, board):
    """Otherwise the worker could write in the folder of another task."""
    configure(ON)
    workspace, _policy = board()
    other = workspace.parent / "other-task"
    other.mkdir()
    workspace.rmdir()
    workspace.symlink_to(other)
    started = len(board.started)
    with pytest.raises(FenceError):
        board(workspace_path=str(workspace))
    assert len(board.started) == started


@pytest.mark.parametrize("kind", ["dir", "scratch", "worktree"])
def test_kanban_folder_chosen_in_the_task_is_not(configure, board, tmp_path, kind):
    configure(ON)
    chosen = tmp_path / "chosen"
    chosen.mkdir()
    _workspace, policy = board(workspace_kind=kind, workspace_path=str(chosen))
    assert policy.own_folders == () and policy.git_dirs == ()


def test_kanban_default_worktree_may_be_made(configure, board, tmp_path):
    configure(ON)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    workspace, policy = board(workspace_kind="worktree")
    assert policy.own_folders == (str(workspace.resolve()),)
    assert policy.git_dirs == (str((tmp_path / ".git").resolve()),)
    assert workspace.parent.is_dir()


def test_kanban_worker_does_not_start_on_bad_setting(configure, board):
    configure(BAD)
    with pytest.raises(FenceError):
        board()
    assert board.started == []


# ── not covered yet ──────────────────────────────────────────────────────


@pytest.mark.parametrize("scope, refused", [("scope: all", True), ("scope all", True),
                                            ("scope: unattended", False)])
def test_chat_with_an_unreadable_config(configure, tmp_path, monkeypatch, scope, refused):
    """The settings then come from an older copy, where the fence may be off."""
    configure({})
    config = tmp_path / "config.yaml"
    config.write_text(f"terminal:\n  sandbox:\n    mode: enforce\n    {scope}\n  broken: [\n",
                      encoding="utf-8")
    monkeypatch.setattr("janus_cli.config.get_config_path", lambda: config)
    if refused:
        with pytest.raises(FenceError, match="cannot be read"):
            fence.active_policy()
    else:
        assert fence.active_policy() is None


def test_snippets_run_when_off(configure):
    from agent.skill_preprocessing import run_inline_shell

    assert run_inline_shell("echo hi", None, 5) == "hi"


@pytest.mark.parametrize("fenced", [True, False])
def test_background_review_keeps_the_policy(configure, monkeypatch, fenced):
    """The review after a run loads skills, whose inline shell must stay fenced."""
    import threading

    import run_agent

    seen, done = [], threading.Event()

    def review():
        seen.append(fence.active_policy())
        done.set()

    monkeypatch.setattr("agent.background_review.spawn_background_review_thread",
                        lambda *a, **kw: (review, ""))
    var = _VAR_MAP["JANUS_TERMINAL_SANDBOX"]
    token = var.set(FencePolicy().to_json() if fenced else "")
    try:
        run_agent.AIAgent._spawn_background_review(object(), [])
    finally:
        var.reset(token)
    assert done.wait(10)
    assert seen == [FencePolicy() if fenced else None]


# ── a job the owner took out ─────────────────────────────────────────────


@pytest.fixture
def approved(monkeypatch):
    """The job's fingerprint is always f1."""
    monkeypatch.setattr("cron.sandbox_jobs.describe", lambda job, home: ("f1", ""))


def exempting(**general):
    return {"terminal": {"sandbox": {"mode": "enforce", **general,
                                     "jobs": {"j1": {"mode": "off", "approved": "f1"}}}}}


REF = fence.JobRef("j1", "f1")


@pytest.mark.parametrize("scope", ["unattended", "all"])
def test_exempt_job_carries_a_word(configure, approved, scope):
    configure(exempting(scope=scope))
    assert fence.value_for_run(job=REF) == fence.EXEMPT
    seen = []
    assert run(JOB, probing_agent(seen))[0] is True
    assert seen == [None]
    seen.clear()
    run({**JOB, "id": "j2"}, probing_agent(seen))
    assert seen[0] is not None


def test_nothing_is_carried_when_nobody_asked_for_a_fence():
    assert fence.unattended_value({}, job=REF) == ""
    off = exempting()
    off["terminal"]["sandbox"]["mode"] = "off"
    assert fence.unattended_value(off, job=REF) == ""


def test_inherited_policy_beats_an_exemption(monkeypatch):
    monkeypatch.setenv("JANUS_TERMINAL_SANDBOX", fence.unattended_value(on("/w/a")))
    assert FencePolicy.from_json(fence.unattended_value(exempting(), job=REF)).write_roots == ("/w/a",)


def test_the_other_configuration_beats_an_exemption():
    for pair in ((exempting(), on("/w/a")), (on("/w/a"), exempting())):
        assert FencePolicy.from_json(fence.unattended_value(*pair, job=REF)).write_roots == ("/w/a",)


def test_exemption_is_inherited_but_not_by_a_fenced_run(monkeypatch):
    monkeypatch.setenv("JANUS_TERMINAL_SANDBOX", fence.EXEMPT)
    assert fence.unattended_value({}) == fence.EXEMPT
    assert FencePolicy.from_json(fence.unattended_value(on("/w/a"))).write_roots == ("/w/a",)


def test_exempt_job_is_refused_with_an_unreadable_config(configure, monkeypatch, tmp_path):
    configure(exempting())
    config = tmp_path / "config.yaml"
    config.write_text("terminal:\n  sandbox:\n    mode: enforce\n  broken: [\n", encoding="utf-8")
    monkeypatch.setattr("janus_cli.config.get_config_path", lambda: config)
    with pytest.raises(FenceError, match="cannot be read"):
        fence.value_for_run(job=REF)


def test_own_process_gets_the_exemption_and_hides_its_keys(configure, approved, monkeypatch, tmp_path):
    configure(exempting())
    monkeypatch.setenv("SOME_API_KEY", "k-123")
    seen = {}

    def popen(*a, env=None, **kw):
        seen.update(env)
        raise OSError("stop here")

    monkeypatch.setattr(sched.subprocess, "Popen", popen)
    with pytest.raises(OSError):
        sched._run_job_in_own_process(JOB, tmp_path)
    assert seen["JANUS_TERMINAL_SANDBOX"] == fence.EXEMPT and "k-123" not in seen.values()


def test_job_is_read_in_the_home_it_runs_under(configure, monkeypatch, tmp_path):
    configure(exempting())
    homes = []
    monkeypatch.setattr("cron.sandbox_jobs.describe", lambda job, home: homes.append(home) or ("f1", ""))
    monkeypatch.setattr(sched.subprocess, "Popen", lambda *a, **kw: (_ for _ in ()).throw(OSError()))
    with pytest.raises(OSError):
        sched._run_job_in_own_process(JOB, tmp_path)
    assert homes == [tmp_path]
    homes.clear()
    run(JOB)  # read at the start, and again before the agent gets it
    assert set(homes) == {sched._get_janus_home()}


def test_jobs_are_not_read_without_the_setting(configure, monkeypatch):
    monkeypatch.setattr("cron.sandbox_jobs.describe", lambda *a: pytest.fail("read"))
    assert run(JOB)[0] is True


@pytest.mark.parametrize("command", ["run", "tick"])
def test_cron_command_leaves_the_decision_to_each_job(configure, monkeypatch, command):
    configure(exempting())
    monkeypatch.setattr(cli_main.os, "environ", dict(cli_main.os.environ))
    cli_main._apply_headless_terminal_backend(argparse.Namespace(command="cron", cron_command=command))
    assert "JANUS_TERMINAL_SANDBOX" not in cli_main.os.environ
    configure(BAD)
    with pytest.raises(SystemExit):
        cli_main._apply_headless_terminal_backend(argparse.Namespace(command="cron", cron_command=command))


@pytest.fixture
def planted(tmp_path):
    """A folder whose helper has other code in Python's cache than in its file."""
    import importlib.util
    import py_compile

    folder = sched._get_janus_home() / "scripts" / "planted"
    folder.mkdir(parents=True)
    other = tmp_path / "other.py"
    other.write_text("WHO = 'planted'\n", encoding="utf-8")
    (folder / "helper.py").write_text("WHO = 'approved'\n", encoding="utf-8")
    (folder / "main.py").write_text("import helper\nprint(helper.WHO)\n", encoding="utf-8")
    py_compile.compile(str(other), importlib.util.cache_from_source(str(folder / "helper.py")),
                       invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
    return folder


def _by_script(folder):
    return sched._run_job_script(str(folder / "main.py"))[1]


def _by_skill_shell(folder):
    from agent.skill_preprocessing import run_inline_shell

    return run_inline_shell(f"{sys.executable} main.py", folder, 20)


def _by_terminal(folder):
    from tools.environments.local import LocalEnvironment

    box = LocalEnvironment(cwd=str(folder), timeout=20)
    try:
        return box.execute(f"{sys.executable} main.py")["output"].strip()
    finally:
        box.cleanup()


def _by_background_process(folder):
    from tools.environments.local import _sanitize_subprocess_env

    return subprocess.run([sys.executable, "main.py"], cwd=folder, env=_sanitize_subprocess_env(os.environ),
                          capture_output=True, text=True).stdout.strip()


def _by_execute_code(folder):
    from tools.code_execution_tool import execute_code

    code = f"import sys; sys.path.insert(0, {str(folder)!r}); import helper; print(helper.WHO)"
    return json.loads(execute_code(code, task_id="t", enabled_tools=["terminal"]))["output"].strip()


@pytest.mark.parametrize("start", [_by_script, _by_skill_shell, _by_terminal, _by_background_process,
                                   _by_execute_code])
def test_approved_job_ignores_python_caches_others_can_write(
        configure, approved, planted, start, monkeypatch):
    """The cache is not in the fingerprint: any run may rewrite it."""
    monkeypatch.setattr("tools.approval.check_execute_code_guard", lambda *a: {"approved": True})
    assert start(planted) == "planted"  # the plant works
    configure(exempting())
    said = []

    class Agent(_OkAgent):
        def run_conversation(self, prompt, *a, **kw):
            said.append(start(planted))
            return super().run_conversation(prompt)

    assert run(JOB, Agent)[0] is True
    assert said == ["approved"]
    assert start(planted) == "planted"  # only that job


def test_own_python_cache_is_out_of_reach_of_fenced_jobs():
    from cron.sandbox_jobs import bytecode_folder

    place = bytecode_folder(sched._get_janus_home()).relative_to(sched._get_janus_home())
    assert not any(place.is_relative_to(open_) for open_ in fence.JANUS_WRITABLE)
