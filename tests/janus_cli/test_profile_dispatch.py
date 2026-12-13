"""`janus profile <action>` hands each action to one ``_profile_*`` function."""
import argparse

import pytest

import janus_cli.main as cli_main


def _profile_actions():
    parser = argparse.ArgumentParser()
    cli_main._register_profile_command(parser.add_subparsers(dest="command"))
    top = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    sub = next(
        a for a in top.choices["profile"]._actions
        if isinstance(a, argparse._SubParsersAction)
    )
    return sorted(sub.choices)


@pytest.fixture
def handlers(monkeypatch):
    """Every ``_profile_*`` function replaced by a recorder."""
    called = []
    names = [
        n for n, v in vars(cli_main).items()
        if n.startswith("_profile_") and callable(v)
    ]
    assert names
    for name in names:
        monkeypatch.setattr(
            cli_main, name, lambda *a, _name=name, **k: called.append(_name)
        )
    return called


@pytest.mark.parametrize("action", _profile_actions() + [None])
def test_each_profile_action_reaches_one_handler(action, handlers):
    cli_main.cmd_profile(argparse.Namespace(profile_action=action))
    assert len(handlers) == 1, f"profile {action!r} ran {handlers}"


def test_different_actions_reach_different_handlers(handlers):
    seen = {}
    for action in _profile_actions():
        if action in ("bind", "here", "unbind"):  # one function serves the three
            continue
        handlers.clear()
        cli_main.cmd_profile(argparse.Namespace(profile_action=action))
        seen[action] = tuple(handlers)
    assert len(set(seen.values())) == len(seen), seen
