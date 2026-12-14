"""The note about saving inline Python reaches the model with the tool's result."""
from tests.run_agent import test_completion_gate as loop

_call, _say = loop._call, loop._say
run = loop.run  # the fixture that runs a scripted turn through the real loop

LONG = "\n".join(f"print({i})" for i in range(12))


def _tool_results(turn):
    return [m["content"] for m in turn.result["messages"] if m["role"] == "tool"]


def test_the_note_follows_the_result_and_changes_nothing_sent_before(run, monkeypatch):
    monkeypatch.setenv("JANUS_FLAG_SCRIPTS__LIBRARY", "1")
    monkeypatch.delenv("TERMINAL_ENV", raising=False)
    turn = run(_call("terminal", command=f"python3 - <<'E'\n{LONG}\nE"), _say("Done."), codes=[0], mode="off")
    (result,) = _tool_results(turn)
    assert "exit_code" in result and "scripts" in result.split("exit_code")[-1]
    assert turn.sent[1][:len(turn.sent[0])] == turn.sent[0]


def test_off_leaves_the_result_as_it_was(run, monkeypatch):
    monkeypatch.setenv("JANUS_FLAG_SCRIPTS__LIBRARY", "0")
    turn = run(_call("terminal", command=f"python3 - <<'E'\n{LONG}\nE"), _say("Done."), codes=[0], mode="off")
    (result,) = _tool_results(turn)
    assert result.rstrip().endswith("}")


def test_a_script_saved_by_the_agent_is_checked(run, monkeypatch):
    from agent.script_library import scripts_dir

    monkeypatch.setenv("JANUS_FLAG_SCRIPTS__LIBRARY", "1")
    monkeypatch.delenv("TERMINAL_ENV", raising=False)
    folder = scripts_dir()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "a.py").write_text("print(1)\n", encoding="utf-8")
    turn = run(_call("terminal", command=f"cp /tmp/a.py {folder}/a.py"), _say("Done."), codes=[0], mode="off")
    (result,) = _tool_results(turn)
    assert "docstring" in result and "--help" in result
    assert turn.sent[1][:len(turn.sent[0])] == turn.sent[0]


def test_a_failed_run_of_a_saved_script_is_remembered(run, monkeypatch):
    from agent import script_library as library

    monkeypatch.setenv("JANUS_FLAG_SCRIPTS__LIBRARY", "1")
    monkeypatch.delenv("TERMINAL_ENV", raising=False)
    library.scripts_dir().mkdir(parents=True, exist_ok=True)
    (library.scripts_dir() / "a.py").write_text('"""Report."""\n', encoding="utf-8")
    command = f"python3 {library.scripts_dir()}/a.py"
    run(_call("terminal", command=command), _say("Done."), codes=[1], mode="off")
    assert "last run failed" in library.render()
