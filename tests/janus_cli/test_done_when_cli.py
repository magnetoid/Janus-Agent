"""`janus done-when`: see, confirm and take back a directory's test command."""
import argparse
import json
from types import SimpleNamespace

import pytest

from agent import environment_card as card
from agent.evidence import TurnEvidence
from agent.turn_result import finalize_turn
from janus_cli import done_when


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    here = tmp_path / "project"
    here.mkdir()
    monkeypatch.setenv("TERMINAL_CWD", str(here))
    monkeypatch.delenv("TERMINAL_ENV", raising=False)
    monkeypatch.setenv("JANUS_FLAG_AGENT__ENVIRONMENT_CARD", "1")
    return here


def _ran(command):
    evidence = TurnEvidence()
    evidence.record("terminal", {"command": command}, json.dumps({"output": "", "exit_code": 0}), is_error=False)
    finalize_turn(SimpleNamespace(_turn_evidence=evidence, session_id="s"), {"completed": True})


def _run(*argv):
    parser = argparse.ArgumentParser()
    done_when.register_cli(parser)
    args = parser.parse_args(list(argv))
    return args.func(args)


def test_it_shows_what_would_be_asked_and_that_nobody_confirmed_it(workspace, capsys):
    _ran("pytest -q")
    assert _run() == 0
    out = capsys.readouterr().out
    assert "pytest -q" in out and "not confirmed" in out


def test_confirm_then_forget(workspace, capsys):
    _ran("pytest -q")
    assert _run("confirm") == 0
    assert card.confirmed() == "pytest -q"
    assert _run() == 0
    assert "not confirmed" not in capsys.readouterr().out
    assert _run("forget") == 0
    assert card.confirmed() == ""


def test_confirm_takes_a_command_in_words(workspace):
    assert _run("confirm", "make", "test") == 0
    assert card.confirmed() == "make test"


def test_the_commands_own_options_are_part_of_it(workspace):
    assert _run("confirm", "pytest", "-q", "--maxfail=1") == 0
    assert card.confirmed() == "pytest -q --maxfail=1"


def test_through_the_real_command_line_too(workspace, monkeypatch):
    from janus_cli import main as cli

    monkeypatch.setattr("sys.argv", ["janus", "done-when", "confirm", "pytest", "-q"])
    cli.main()
    assert card.confirmed() == "pytest -q"


def test_a_command_that_is_no_test_is_refused(workspace, capsys):
    assert _run("confirm", "ls") == 1
    assert card.confirmed() == "" and "ls" in capsys.readouterr().out


def test_nothing_known_says_how_to_start(workspace, capsys):
    assert _run() == 0
    assert "janus done-when confirm" in capsys.readouterr().out


def test_the_command_is_one_the_parser_knows():
    from janus_cli.main import _BUILTIN_SUBCOMMANDS

    assert "done-when" in _BUILTIN_SUBCOMMANDS
