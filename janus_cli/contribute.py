"""CLI subcommand: `janus contribute` — Janus fixes one bug of its own, on a local branch."""
from __future__ import annotations

import argparse


def register_cli(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("finding", nargs="?", help="Which finding to fix, as the list shows it (none: show the list)")
    parser.add_argument("--describe", metavar="BUG", help="Fix a bug you describe instead")
    parser.set_defaults(func=cmd_contribute)


def cmd_contribute(args) -> int:
    from agent.contribute import ContributionError, Finding, contribute, findings

    if args.describe and args.finding:
        print("Give a finding or --describe, not both.")
        return 2
    if args.describe:
        bug = " ".join(args.describe.split())
        if not bug:
            print("--describe needs a description.")
            return 2
        finding = Finding(f"described:{bug[:30]}", bug[:100], bug)
    else:
        found = findings()
        if not args.finding:
            for item in found:
                print(f"  {item.id:40} {item.title}")
            print("Fix one with `janus contribute <finding>`." if found
                  else 'Nothing found. Describe a bug with `janus contribute --describe "..."`.')
            return 0
        finding = next((item for item in found if item.id == args.finding), None)
        if finding is None:
            print(f"No finding {args.finding!r}. `janus contribute` lists them.")
            return 1
    try:
        made = contribute(finding, say=print)
    except ContributionError as exc:
        print(f"No contribution: {exc}")
        return 1
    print(f"\nOn branch {made['branch']} (${made['cost_usd']:.2f}). Nothing was pushed.")
    print(f"The pull request text: {made['pr_text']}")
    return 0
