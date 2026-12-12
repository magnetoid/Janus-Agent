"""When a tool turns a call down or it fails, the result says what to do next.

The error text alone made the agent send the same call again: it polled one
dead process id in dozens of runs and re-read files that did not exist. Each
test checks the part the agent can act on, not the wording.
"""
import json
import time

import pytest

import tools.approval as approval
import tools.terminal_tool as terminal_tool
from tools.environments.local import LocalEnvironment
from tools.file_operations import ShellFileOperations
from tools.process_registry import ProcessSession, process_registry


# --- commands refused in cron ------------------------------------------------

@pytest.fixture
def cron_deny(monkeypatch):
    monkeypatch.setattr(approval, "_is_cron_session", lambda: True)
    monkeypatch.setattr(approval, "_get_cron_approval_mode", lambda: "deny")


GUARDS = [approval.check_dangerous_command, approval.check_all_command_guards]


@pytest.mark.parametrize("guard", GUARDS)
@pytest.mark.parametrize("command", [
    """python3 -c "print(open('a.json').read())" """,
    "python3 << 'EOF'\nprint(1)\nEOF",
])
def test_inline_script_refused_in_cron_names_the_file_tools(cron_deny, guard, command):
    result = guard(command, "local")
    assert result["approved"] is False
    assert "read_file" in result["message"] and "search_files" in result["message"]


@pytest.mark.parametrize("guard", GUARDS)
def test_shell_wrapper_refused_in_cron_says_to_drop_the_wrapper(cron_deny, guard):
    message = guard("bash -lc 'ls -la'", "local")["message"]
    assert "without the" in message and "-c" in message
    assert "read_file" not in message


@pytest.mark.parametrize("guard", GUARDS)
def test_other_refusals_get_no_route_around_them(cron_deny, guard):
    message = guard("rm -rf /var/data", "local")["message"]
    assert message.startswith("BLOCKED")
    assert "read_file" not in message and "without the" not in message


# --- a command that waits for approval ---------------------------------------

def test_command_waiting_for_approval_says_it_did_not_run(monkeypatch):
    monkeypatch.setattr(terminal_tool, "_check_all_guards", lambda *a, **k: {
        "approved": False, "status": "pending_approval", "command": "x", "description": "d"})
    result = json.loads(terminal_tool.terminal_tool("echo hi"))
    assert result["status"] == "pending_approval"
    assert "not run" in result["hint"] and "approval" in result["hint"]


# --- timeouts ----------------------------------------------------------------

def test_timeout_names_the_limit_and_the_ways_past_it():
    result = json.loads(terminal_tool.terminal_tool("sleep 5", timeout=1))
    assert result["exit_code"] == 124
    assert "1s" in result["hint"]
    assert str(terminal_tool.FOREGROUND_MAX_TIMEOUT) in result["hint"]
    assert "background=true" in result["hint"]


def test_timeout_at_the_ceiling_offers_only_the_background(monkeypatch):
    monkeypatch.setattr(terminal_tool, "FOREGROUND_MAX_TIMEOUT", 1)
    hint = json.loads(terminal_tool.terminal_tool("sleep 5", timeout=1))["hint"]
    assert "background=true" in hint and "higher timeout" not in hint


def test_a_command_that_itself_exits_124_gets_no_timeout_hint():
    result = json.loads(terminal_tool.terminal_tool("exit 124"))
    assert result["exit_code"] == 124 and "hint" not in result


# --- unknown process ids -----------------------------------------------------

@pytest.fixture
def processes(monkeypatch):
    monkeypatch.setattr(process_registry, "_running", {})
    monkeypatch.setattr(process_registry, "_finished", {})

    def add(sid, task_id, exited=False):
        session = ProcessSession(id=sid, command=f"run {sid}", task_id=task_id, started_at=time.time())
        session.exited = exited
        (process_registry._finished if exited else process_registry._running)[sid] = session

    return add


def _process(**args):
    from tools.process_registry import _handle_process
    return json.loads(_handle_process(args, task_id="t1"))


@pytest.mark.parametrize("action", ["poll", "log", "wait", "kill", "write", "submit", "close"])
def test_unknown_process_lists_this_tasks_processes_only(processes, action):
    processes("proc_live", "t1")
    processes("proc_done", "t1", exited=True)
    processes("proc_other", "t2")
    result = _process(action=action, session_id="proc_gone")
    assert result["status"] == "not_found"
    assert "proc_live" in result["hint"] and "proc_done" in result["hint"]
    assert "proc_other" not in json.dumps(result)


def test_unknown_process_with_none_left_says_not_to_ask_again(processes):
    hint = _process(action="poll", session_id="proc_gone")["hint"]
    assert "again" in hint and "no background processes" in hint


# --- files that are not there ------------------------------------------------

@pytest.fixture
def files(tmp_path):
    return ShellFileOperations(LocalEnvironment(cwd=str(tmp_path)), cwd=str(tmp_path))


def test_missing_file_in_a_missing_folder_names_the_folder_that_exists(files, tmp_path):
    (tmp_path / "skills" / "books").mkdir(parents=True)
    result = files.read_file(str(tmp_path / "skills" / "books" / "references" / "deep" / "notes.md"))
    assert result.error.startswith("File not found")
    assert str(tmp_path / "skills" / "books") in result.hint
    assert "does not exist" in result.hint


def test_missing_relative_file_says_where_it_looked(files, tmp_path):
    result = files.read_file("state.json")
    assert str(tmp_path) in result.hint


def test_missing_file_finds_a_near_name_in_a_large_folder(files, tmp_path):
    for i in range(80):
        (tmp_path / f"a{i:03}.txt").write_text("x", encoding="utf-8")
    (tmp_path / "report.yaml").write_text("x", encoding="utf-8")
    result = files.read_file(str(tmp_path / "report.yml"))
    assert str(tmp_path / "report.yaml") in result.similar_files


@pytest.mark.parametrize("path", ["sub/missing.txt", "sub/nope/missing.txt"])
def test_looking_for_a_missing_file_leaves_the_working_folder_alone(files, tmp_path, path):
    """The backend keeps the folder a command ends in; the lookup must not move it."""
    (tmp_path / "sub").mkdir()
    (tmp_path / "here.txt").write_text("hello\n", encoding="utf-8")
    before = files.env.cwd
    assert files.read_file(path).error
    assert files.env.cwd == before
    assert "hello" in files.read_file("here.txt").content


def test_a_file_that_is_there_gets_no_hint(files, tmp_path):
    (tmp_path / "a.txt").write_text("hello\n", encoding="utf-8")
    result = files.read_file(str(tmp_path / "a.txt"))
    assert not result.error and not result.hint
