"""Isolated eval runs: one child process per task (plan step 0.3).

Each task runs in a child process with a throwaway JANUS_HOME and the task's
workspace as its working directory. The parent's working directory,
environment and real home never change, and nothing the task started outlives
it.
"""
import dataclasses
import io
import json
import os
import shutil
import sys
import textwrap
import time
from pathlib import Path

import psutil
import pytest
import yaml

from agent import eval_worker
from agent import evals as evals_mod
from agent.eval_worker import prepare_home, run_spec_isolated
from agent.evals import EvalSpec, run_evals


def _spec(**kw):
    kw.setdefault("name", "t")
    kw.setdefault("prompt", "p")
    kw.setdefault("checks", [{"type": "contains", "value": "ok"}])
    return EvalSpec(**kw)


def _fake_child(tmp_path: Path, body: str) -> list:
    """A child command that runs ``body``, then writes its ``result`` dict.

    It follows the real worker's protocol: the spec arrives as JSON on stdin,
    and the result file's path is the last argument.
    """
    script = tmp_path / "fake_child.py"
    script.write_text(
        "import json, os, subprocess, sys, time\n"
        "payload = json.loads(sys.stdin.read())\n"
        "result_path = sys.argv[-1]\n"
        + textwrap.dedent(body)
        + "\ntmp = result_path + '.tmp'\n"
        "with open(tmp, 'w', encoding='utf-8') as fh:\n"
        "    json.dump(result, fh)\n"
        "os.replace(tmp, result_path)\n",
        encoding="utf-8",
    )
    return [sys.executable, str(script)]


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


@pytest.fixture
def home(tmp_path):
    base = tmp_path / "base"
    base.mkdir()
    created = prepare_home(base)
    yield created
    shutil.rmtree(created, ignore_errors=True)


@pytest.fixture
def workspace(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    return ws


# ---------------------------------------------------------------------------
# The throwaway home
# ---------------------------------------------------------------------------

def test_override_visible_through_real_load_config(tmp_path, monkeypatch):
    base = tmp_path / "base"
    base.mkdir()
    (base / "config.yaml").write_text(
        yaml.safe_dump({"agent": {"max_turns": 30}, "display": {"skin": "classic"}}),
        encoding="utf-8",
    )
    home = prepare_home(base, overrides={"agent.max_turns": 7, "memory.memory_enabled": False})
    try:
        monkeypatch.setenv("JANUS_HOME", str(home))
        from janus_cli.config import load_config

        config = load_config()
        assert config["agent"]["max_turns"] == 7
        assert config["memory"]["memory_enabled"] is False
        # The rest of the base config comes along.
        assert config["display"]["skin"] == "classic"
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_override_through_a_setting_that_is_not_a_section_is_rejected(tmp_path):
    base = tmp_path / "base"
    base.mkdir()
    (base / "config.yaml").write_text("agent:\n  max_turns: 30\n", encoding="utf-8")
    with pytest.raises(ValueError):
        prepare_home(base, overrides={"agent.max_turns.limit": 7})


@pytest.mark.skipif(os.name == "nt", reason="needs symlinks")
def test_skills_come_along_but_links_do_not(tmp_path):
    # The agent is measured with what it has learned; nothing a link points
    # at outside the home is copied in.
    base = tmp_path / "base"
    (base / "skills" / "deploy").mkdir(parents=True)
    (base / "skills" / "deploy" / "SKILL.md").write_text("# deploy\n", encoding="utf-8")
    outside = tmp_path / "outside"
    (outside / "linked-skill").mkdir(parents=True)
    (outside / "linked-skill" / "SKILL.md").write_text("# linked\n", encoding="utf-8")
    (outside / "secret.txt").write_text("secret\n", encoding="utf-8")
    (base / "skills" / "linked-skill").symlink_to(outside / "linked-skill")
    (base / "skills" / "deploy" / "notes.md").symlink_to(outside / "secret.txt")

    home = prepare_home(base)
    try:
        assert (home / "skills" / "deploy" / "SKILL.md").read_text(encoding="utf-8") == "# deploy\n"
        assert not os.path.lexists(home / "skills" / "linked-skill")
        assert not os.path.lexists(home / "skills" / "deploy" / "notes.md")
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_an_external_memory_provider_is_left_out(tmp_path):
    # An external provider (mem0, honcho, ...) scopes memories by account, not
    # by home, so a run would read and write the user's real memories. The
    # throwaway home keeps only the built-in, file-based memory.
    import yaml

    base = tmp_path / "base"
    base.mkdir()
    (base / "config.yaml").write_text(
        "memory:\n  provider: mem0\n  memory_enabled: true\n", encoding="utf-8"
    )
    home = prepare_home(base)
    try:
        memory = yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8"))["memory"]
        assert memory["provider"] == ""
        assert memory["memory_enabled"] is True
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_a_caller_may_still_choose_a_memory_provider(tmp_path):
    import yaml

    base = tmp_path / "base"
    base.mkdir()
    (base / "config.yaml").write_text("memory:\n  provider: mem0\n", encoding="utf-8")
    home = prepare_home(base, overrides={"memory.provider": "holographic"})
    try:
        memory = yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8"))["memory"]
        assert memory["provider"] == "holographic"
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_a_home_without_skills_gets_none(tmp_path):
    base = tmp_path / "base"
    base.mkdir()
    home = prepare_home(base)
    try:
        assert not (home / "skills").exists()
    finally:
        shutil.rmtree(home, ignore_errors=True)


def test_base_home_untouched(tmp_path):
    base = tmp_path / "base"
    (base / "memories").mkdir(parents=True)
    (base / "config.yaml").write_text("agent:\n  max_turns: 30\n", encoding="utf-8")
    (base / ".env").write_text("SOME_API_KEY=secret\n", encoding="utf-8")
    (base / "auth.json").write_text("{}", encoding="utf-8")
    (base / "memories" / "MEMORY.md").write_text("remember me\n", encoding="utf-8")

    def snapshot():
        return {
            str(p.relative_to(base)): p.read_bytes()
            for p in sorted(base.rglob("*"))
            if p.is_file()
        }

    before = snapshot()
    home = prepare_home(base, overrides={"agent.max_turns": 3})
    try:
        # Secrets stay where they are: the child inherits the environment.
        assert (home / ".env").read_text(encoding="utf-8") == ""
        assert not (home / "auth.json").exists()
        assert not home.resolve().is_relative_to(base.resolve())
        ws = tmp_path / "ws"
        ws.mkdir()
        child = _fake_child(tmp_path, """
            home = os.environ["JANUS_HOME"]
            os.makedirs(os.path.join(home, "memories"), exist_ok=True)
            with open(os.path.join(home, "memories", "MEMORY.md"), "a", encoding="utf-8") as fh:
                fh.write("learned in the eval\\n")
            result = {"final_response": "ok", "messages": []}
        """)
        run_spec_isolated(_spec(), home=home, workspace=ws, timeout_s=30, child_argv=child)
        memory = (home / "memories" / "MEMORY.md").read_text(encoding="utf-8")
        assert memory == "learned in the eval\n"
    finally:
        shutil.rmtree(home, ignore_errors=True)
    assert snapshot() == before


def test_repo_env_file_does_not_override_inherited_keys(tmp_path, monkeypatch):
    # The child loads its home's .env, then the repo's .env. With no home
    # .env the repo's would override the keys the child inherited.
    from janus_cli.env_loader import load_janus_dotenv

    base = tmp_path / "base"
    base.mkdir()
    home = prepare_home(base)
    try:
        repo_env = tmp_path / "repo.env"
        repo_env.write_text("EVAL_WORKER_TEST_KEY=from-the-repo\n", encoding="utf-8")
        monkeypatch.setenv("EVAL_WORKER_TEST_KEY", "from-the-parent")
        monkeypatch.setenv("JANUS_HOME", str(home))
        load_janus_dotenv(janus_home=home, project_env=repo_env)
        assert os.environ["EVAL_WORKER_TEST_KEY"] == "from-the-parent"
    finally:
        shutil.rmtree(home, ignore_errors=True)


# ---------------------------------------------------------------------------
# The child process
# ---------------------------------------------------------------------------

def test_child_writes_land_in_workspace_parent_cwd_and_env_unchanged(tmp_path, home, workspace):
    cwd_before = os.getcwd()
    env_before = dict(os.environ)
    child = _fake_child(tmp_path, """
        with open("out.txt", "w", encoding="utf-8") as fh:
            fh.write("written by the task")
        keys = ("JANUS_HOME", "TERMINAL_CWD", "JANUS_WRITE_SAFE_ROOT")
        result = {
            "final_response": "ok",
            "messages": [],
            "cwd": os.getcwd(),
            "env": {k: os.environ.get(k) for k in keys},
        }
    """)
    run = run_spec_isolated(_spec(), home=home, workspace=workspace, timeout_s=30, child_argv=child)

    assert (workspace / "out.txt").read_text(encoding="utf-8") == "written by the task"
    assert Path(run["cwd"]).resolve() == workspace.resolve()
    assert run["env"] == {
        "JANUS_HOME": str(home),
        "TERMINAL_CWD": str(workspace),
        "JANUS_WRITE_SAFE_ROOT": str(workspace),
    }
    assert run["workspace"] == str(workspace)
    assert os.getcwd() == cwd_before
    assert dict(os.environ) == env_before


def test_relative_home_and_workspace_mean_the_callers_directories(tmp_path, monkeypatch):
    # The child starts in the workspace, so a relative path handed to it as is
    # would name a directory inside the workspace instead.
    monkeypatch.chdir(tmp_path)
    Path("shared-home").mkdir()
    Path("ws").mkdir()
    child = _fake_child(tmp_path, """
        open(os.path.join(os.environ["JANUS_HOME"], "note"), "w").write("x")
        open(os.path.join(os.environ["TERMINAL_CWD"], "out"), "w").write("x")
        result = {"final_response": "ok", "messages": []}
    """)

    run_spec_isolated(_spec(), home=Path("shared-home"), workspace=Path("ws"), timeout_s=30, child_argv=child)

    assert (tmp_path / "shared-home" / "note").exists()
    assert (tmp_path / "ws" / "out").exists()
    assert not (tmp_path / "ws" / "shared-home").exists()


def test_an_isolated_run_reports_its_home(tmp_path, home, workspace):
    child = _fake_child(tmp_path, """
        result = {"final_response": "ok", "messages": []}
    """)
    run = run_spec_isolated(_spec(), home=home, workspace=workspace, timeout_s=30, child_argv=child)
    assert run["home"] == str(home)


def test_grader_absent_during_run(tmp_path, home, workspace):
    task = tmp_path / "task"
    (task / "fixture").mkdir(parents=True)
    (task / "fixture" / "input.txt").write_text("data", encoding="utf-8")
    (task / "grader").mkdir()
    (task / "grader" / "check.py").write_text("print('graded')\n", encoding="utf-8")
    spec = _spec(fixture=str(task / "fixture"), grader=str(task / "grader"))
    child = _fake_child(tmp_path, """
        result = {
            "final_response": "ok",
            "messages": [],
            "saw_fixture": os.path.exists("input.txt"),
            "saw_grader": os.path.exists("check.py"),
        }
    """)
    run = run_spec_isolated(spec, home=home, workspace=workspace, timeout_s=30, child_argv=child)

    assert run["saw_fixture"] is True
    assert run["saw_grader"] is False
    assert (workspace / "check.py").read_text(encoding="utf-8") == "print('graded')\n"


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks can need privileges on Windows")
def test_grader_never_writes_through_links_the_task_made(tmp_path, home, workspace):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "check.py").write_text("keep", encoding="utf-8")
    grader = tmp_path / "grader"
    (grader / "tests").mkdir(parents=True)
    (grader / "check.py").write_text("graded", encoding="utf-8")
    (grader / "tests" / "test_x.py").write_text("graded", encoding="utf-8")
    child = _fake_child(tmp_path, f"""
        os.symlink({str(outside / "check.py")!r}, "check.py")
        os.symlink({str(outside)!r}, "tests")
        result = {{"final_response": "ok", "messages": []}}
    """)
    run_spec_isolated(_spec(grader=str(grader)), home=home, workspace=workspace, timeout_s=30, child_argv=child)

    assert (outside / "check.py").read_text(encoding="utf-8") == "keep"
    assert not (outside / "test_x.py").exists()
    assert not (workspace / "check.py").is_symlink()
    assert (workspace / "check.py").read_text(encoding="utf-8") == "graded"
    assert (workspace / "tests" / "test_x.py").read_text(encoding="utf-8") == "graded"


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks can need privileges on Windows")
def test_grader_is_not_copied_into_a_workspace_the_task_replaced(tmp_path, home, workspace):
    outside = tmp_path / "outside"
    outside.mkdir()
    grader = tmp_path / "grader"
    grader.mkdir()
    (grader / "check.py").write_text("graded", encoding="utf-8")
    child = _fake_child(tmp_path, f"""
        import shutil
        ws = os.getcwd()
        os.chdir("..")
        shutil.rmtree(ws)
        os.symlink({str(outside)!r}, ws)
        result = {{"final_response": "ok", "messages": []}}
    """)
    with pytest.raises(RuntimeError, match="replaced its workspace"):
        run_spec_isolated(_spec(grader=str(grader)), home=home, workspace=workspace, timeout_s=30, child_argv=child)
    assert list(outside.iterdir()) == []


def test_a_lingering_child_is_stopped_once_its_result_is_in(tmp_path, home, workspace):
    pid_file = tmp_path / "child.pid"
    child = _fake_child(tmp_path, f"""
        with open({str(pid_file)!r}, "w", encoding="utf-8") as fh:
            fh.write(str(os.getpid()))
        result = {{"final_response": "ok", "messages": []}}
        with open(result_path + ".tmp", "w", encoding="utf-8") as fh:
            json.dump(result, fh)
        os.replace(result_path + ".tmp", result_path)
        time.sleep(60)  # e.g. a thread that will not let the process exit
    """)
    started = time.monotonic()
    run = run_spec_isolated(_spec(), home=home, workspace=workspace, timeout_s=60, child_argv=child)
    assert run["final_response"] == "ok"
    assert time.monotonic() - started < 20
    assert _wait_gone(int(pid_file.read_text(encoding="utf-8")))


# The process outlives the worker, so it is no longer in this test's process
# tree; it carries this run's id, which is what the kill looks for.
@pytest.mark.live_system_guard_bypass
def test_processes_in_their_own_session_are_stopped_too(tmp_path, home, workspace):
    # The terminal tool starts every command in a session of its own, out of
    # the worker's process group.
    pid_file = tmp_path / "server.pid"
    child = _fake_child(tmp_path, f"""
        p = subprocess.Popen(
            [sys.executable, "-c", "import time\\nwhile True:\\n    open('tick.txt', 'a').write('x')\\n    time.sleep(0.05)"],
            start_new_session=True,
        )
        with open({str(pid_file)!r}, "w", encoding="utf-8") as fh:
            fh.write(str(p.pid))
        time.sleep(0.3)
        result = {{"final_response": "ok", "messages": []}}
    """)
    run_spec_isolated(_spec(), home=home, workspace=workspace, timeout_s=30, child_argv=child)
    assert _wait_gone(int(pid_file.read_text(encoding="utf-8")))
    size = (workspace / "tick.txt").stat().st_size
    time.sleep(0.3)
    assert (workspace / "tick.txt").stat().st_size == size


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no SIGTERM to catch")
def test_a_timed_out_child_may_clean_up_before_it_is_killed(tmp_path, home, workspace):
    marker = tmp_path / "cleaned"
    child = _fake_child(tmp_path, f"""
        import signal
        def stop(signum, frame):
            open({str(marker)!r}, "w").write("yes")
            sys.exit(143)
        signal.signal(signal.SIGTERM, stop)
        time.sleep(60)
        result = {{}}
    """)
    with pytest.raises(RuntimeError, match="timed out"):
        run_spec_isolated(_spec(), home=home, workspace=workspace, timeout_s=2, child_argv=child)
    assert marker.read_text(encoding="utf-8") == "yes"


def test_child_main_releases_task_resources_before_its_result(tmp_path, monkeypatch):
    from tools import terminal_tool
    from tools.process_registry import process_registry

    result_path = tmp_path / "result.json"
    calls = []
    monkeypatch.setattr(evals_mod, "_default_agent_runner", lambda spec: {"final_response": "ok", "messages": []})
    monkeypatch.setattr(process_registry, "kill_all", lambda *a, **k: calls.append(("processes", result_path.exists())) or 0)
    monkeypatch.setattr(terminal_tool, "cleanup_all_environments", lambda: calls.append(("sandboxes", result_path.exists())))
    payload = json.dumps({"spec": dataclasses.asdict(_spec())}).encode("utf-8")
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(payload), encoding="utf-8"))

    eval_worker.child_main([str(result_path)])
    assert calls == [("processes", False), ("sandboxes", False)]


def test_a_child_that_dies_without_a_result_is_an_error(tmp_path, home, workspace):
    child = _fake_child(tmp_path, """
        print("something broke")
        sys.exit(3)
    """)
    with pytest.raises(RuntimeError, match="exited with code 3") as excinfo:
        run_spec_isolated(_spec(), home=home, workspace=workspace, timeout_s=30, child_argv=child)
    assert "something broke" in str(excinfo.value)


@pytest.mark.timeout(180)
def test_real_worker_reports_the_agent_error(home, workspace):
    # The real child process, end to end without a model: the agent cannot
    # start with a provider that does not exist, and that error comes back.
    spec = _spec(provider="no-such-provider", model="m")
    with pytest.raises(RuntimeError, match="no-such-provider"):
        run_spec_isolated(spec, home=home, workspace=workspace, timeout_s=150)


def test_child_main_writes_what_the_runner_returned(tmp_path, monkeypatch):
    seen = {}

    def fake_runner(spec):
        seen["spec"] = spec
        return {"final_response": "ok", "messages": [], "model": object()}

    monkeypatch.setattr(evals_mod, "_default_agent_runner", fake_runner)
    spec = _spec(
        followups=[{"prompt": "and then?", "new_session": False}],
        fixture="/tasks/t/fixture",
        grader="/tasks/t/grader",
    )
    payload = json.dumps({"spec": dataclasses.asdict(spec)}).encode("utf-8")
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(payload), encoding="utf-8"))
    result_path = tmp_path / "result.json"

    assert eval_worker.child_main([str(result_path)]) == 0
    result = json.loads(result_path.read_text(encoding="utf-8"))
    assert result["final_response"] == "ok"
    assert isinstance(result["model"], str)  # what JSON can't hold is sent as text
    assert seen["spec"] == spec


def test_child_main_reports_a_runner_exception(tmp_path, monkeypatch):
    def broken_runner(spec):
        raise RuntimeError("no model configured")

    monkeypatch.setattr(evals_mod, "_default_agent_runner", broken_runner)
    payload = json.dumps({"spec": dataclasses.asdict(_spec())}).encode("utf-8")
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(payload), encoding="utf-8"))
    result_path = tmp_path / "result.json"

    eval_worker.child_main([str(result_path)])
    result = json.loads(result_path.read_text(encoding="utf-8"))
    assert result == {"exception": "RuntimeError: no model configured"}


# ---------------------------------------------------------------------------
# run_evals(isolated=True)
# ---------------------------------------------------------------------------

def test_isolated_run_evals_grades_the_workspace(tmp_path, monkeypatch):
    cwd_file = tmp_path / "child.cwd"
    child = _fake_child(tmp_path, f"""
        with open("report.md", "w", encoding="utf-8") as fh:
            fh.write("Total: 42")
        with open({str(cwd_file)!r}, "w", encoding="utf-8") as fh:
            fh.write(os.getcwd())
        result = {{"final_response": "done", "messages": []}}
    """)
    monkeypatch.setattr(eval_worker, "_child_argv", lambda: child)
    spec = _spec(checks=[{"type": "file_contains", "path": "report.md", "value": "total: 42"}])

    summary = run_evals([spec], save_results=False, isolated=True, timeout_s=30)

    assert summary["results"][0]["passed"] is True, summary["results"][0]
    # The task's workspace is removed once it has been graded.
    assert not Path(cwd_file.read_text(encoding="utf-8")).exists()


# The worker stops first, which leaves the process it started outside this
# test's process tree; the kill by run id may still find it there, dying.
@pytest.mark.live_system_guard_bypass
def test_timeout_kills_child_and_yields_error_row(tmp_path, monkeypatch):
    pid_file = tmp_path / "grandchild.pid"
    cwd_file = tmp_path / "child.cwd"
    child = _fake_child(tmp_path, f"""
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        with open({str(pid_file)!r}, "w", encoding="utf-8") as fh:
            fh.write(str(p.pid))
        with open({str(cwd_file)!r}, "w", encoding="utf-8") as fh:
            fh.write(os.getcwd())
        time.sleep(60)
        result = {{}}
    """)
    monkeypatch.setattr(eval_worker, "_child_argv", lambda: child)
    homes = []
    real_prepare_home = eval_worker.prepare_home

    def recording_prepare_home(base, **kwargs):
        homes.append(real_prepare_home(base, **kwargs))
        return homes[-1]

    monkeypatch.setattr(eval_worker, "prepare_home", recording_prepare_home)
    started = time.monotonic()

    summary = run_evals([_spec()], save_results=False, isolated=True, timeout_s=5)

    row = summary["results"][0]
    assert row["passed"] is False
    assert row["error"].startswith("timed out after 5s"), row["error"]
    assert time.monotonic() - started < 30
    assert _wait_gone(int(pid_file.read_text(encoding="utf-8")))
    # The suite's home and the task's workspace are gone too.
    assert len(homes) == 1 and not homes[0].exists()
    assert not Path(cwd_file.read_text(encoding="utf-8")).exists()


def test_each_isolated_spec_gets_a_fresh_home(tmp_path, monkeypatch):
    seen_file = tmp_path / "seen.txt"
    child = _fake_child(tmp_path, f"""
        home = os.environ["JANUS_HOME"]
        note = os.path.join(home, "left-by-an-earlier-task")
        with open({str(seen_file)!r}, "a", encoding="utf-8") as fh:
            fh.write(("seen" if os.path.exists(note) else "clean") + "\\n")
        open(note, "w").write("x")
        result = {{"final_response": "ok", "messages": []}}
    """)
    monkeypatch.setattr(eval_worker, "_child_argv", lambda: child)

    run_evals([_spec(name="a"), _spec(name="b")], save_results=False, isolated=True, timeout_s=30)

    assert seen_file.read_text(encoding="utf-8").split() == ["clean", "clean"]


def test_isolated_runs_take_no_injected_runner():
    with pytest.raises(ValueError):
        run_evals([_spec()], agent_runner=lambda s: {}, save_results=False, isolated=True)


def test_the_default_runner_sends_isolated_specs_to_the_worker(tmp_path, monkeypatch):
    child = _fake_child(tmp_path, """
        result = {"final_response": "ok from the worker", "messages": []}
    """)
    monkeypatch.setattr(eval_worker, "_child_argv", lambda: child)
    in_process = []

    def fake_default(spec):
        in_process.append(spec.name)
        return {"final_response": "ok in process", "messages": []}

    monkeypatch.setattr(evals_mod, "_default_agent_runner", fake_default)
    specs = [_spec(name="apart", isolated=True), _spec(name="here")]

    summary = run_evals(specs, save_results=False, timeout_s=30)

    assert in_process == ["here"]
    assert summary["passed"] == 2
