"""CLI subcommand: `janus done-when` — the test command that says work in this directory is done."""
from __future__ import annotations

import argparse


def register_cli(parser: argparse.ArgumentParser) -> None:
    parser.set_defaults(func=cmd_show)
    subs = parser.add_subparsers(dest="done_when_command", metavar="COMMAND")
    confirm = subs.add_parser("confirm", help="Make the command yours: work that passes it is learned from")
    # REMAINDER: the command's own options (`pytest -q`) belong to it, not to janus.
    # Not "command": that name is the top-level parser's, for the subcommand.
    confirm.add_argument("test_command", metavar="command", nargs=argparse.REMAINDER,
                         help="The test command (none: the one shown)")
    confirm.set_defaults(func=cmd_confirm)
    forget = subs.add_parser("forget", help="Take the confirmation back")
    forget.set_defaults(func=cmd_forget)


def _flags_note() -> str:
    """What still has to be turned on for the command to be used."""
    from agent.feature_flags import flag_enabled

    wanted = (("agent", "environment_card"), ("completion", "done_when_from_env"))
    off = [f"{section}.{key}" for section, key in wanted if not flag_enabled(section, key)]
    return f"Not in use: turn on {' and '.join(off)}." if off else ""


def cmd_show(args) -> int:
    from agent import environment_card as card

    if command := card.confirmed():
        print(f"Work here is done when this passes: {command}")
        print("You confirmed it. Take it back with: janus done-when forget")
    elif command := card.check_command():
        print(f"Work here is done when this passes: {command}")
        print("It is not confirmed: the agent is sent to run it, but nothing is learned from the result.")
        print("Confirm it with: janus done-when confirm")
    else:
        print("No test command is known for this directory yet.")
        print('Name one with: janus done-when confirm <command>   (for example: janus done-when confirm make test)')
    if note := _flags_note():
        print(note)
    return 0


def cmd_confirm(args) -> int:
    from agent import environment_card as card

    try:
        command = card.confirm(" ".join(args.test_command) if args.test_command else None)
    except ValueError as exc:
        print(f"Not confirmed: {exc}")
        return 1
    print(f"Confirmed for this directory: {command}")
    if note := _flags_note():
        print(note)
    return 0


def cmd_forget(args) -> int:
    from agent import environment_card as card

    print("Forgotten." if card.forget() else "Nothing was confirmed for this directory.")
    return 0
