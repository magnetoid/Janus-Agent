"""main() builds the command line from one ``_register_*_command`` function per
command; each of them must be called, and must add what its name says."""
import argparse
import sys

import pytest

import janus_cli.main as cli_main


class _Built(Exception):
    pass


@pytest.fixture
def built_parser(monkeypatch):
    """The parser main() builds for ``janus version``, taken just before it parses."""
    def stop(self, *args, **kwargs):
        raise _Built(self)

    monkeypatch.setattr(sys, "argv", ["janus", "version"])
    monkeypatch.setattr(argparse.ArgumentParser, "parse_args", stop)
    with pytest.raises(_Built) as caught:
        cli_main.main()
    return caught.value.args[0]


def _commands(parser):
    action = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    return action.choices


def test_every_register_function_is_used(built_parser):
    commands = _commands(built_parser)
    names = [n for n in vars(cli_main) if n.startswith("_register_") and n.endswith("_command")]
    assert names
    for name in names:
        if name == "_register_plugin_command":  # adds whatever the plugins bring
            continue
        command = name[len("_register_"):-len("_command")]
        assert command in commands or command.replace("_", "-") in commands, name


def test_every_command_can_be_run(built_parser):
    # A command without a handler falls through to the top-level help.
    for name, sub in _commands(built_parser).items():
        assert callable(sub.get_default("func")), name
