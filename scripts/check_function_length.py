#!/usr/bin/env python3
"""Fail when a function of Janus itself is longer than 200 lines.

The functions that were longer when the rule came in are listed in
scripts/long_functions.txt. That list only gets shorter: an entry that is no
longer needed fails the check as well, so a function that was split cannot
quietly grow back.

Usage:
    python scripts/check_function_length.py           # what CI runs
    python scripts/check_function_length.py --prune   # drop entries no longer needed
"""

from __future__ import annotations

import argparse
import ast
import sys
from pathlib import Path
from typing import Iterator

LIMIT = 200
FOLDERS = ("acp_adapter", "agent", "cron", "gateway", "janus_cli", "providers", "tools", "tui_gateway")
KNOWN = "scripts/long_functions.txt"


def functions(node: ast.AST, prefix: str = "") -> Iterator[tuple[str, int, int]]:
    """(dotted name, first line, length) of every function below ``node``."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield prefix + child.name, child.lineno, (child.end_lineno or child.lineno) - child.lineno + 1
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield from functions(child, f"{prefix}{child.name}.")
        else:
            yield from functions(child, prefix)


def long_functions(root: Path) -> dict[str, str]:
    """``path::name`` of every long function, with where it is and how long."""
    files = [*root.glob("*.py"), *(p for folder in FOLDERS for p in (root / folder).rglob("*.py"))]
    found = {}
    for path in sorted(files):
        relative = path.relative_to(root).as_posix()
        for name, line, length in functions(ast.parse(path.read_text(encoding="utf-8-sig"))):
            if length > LIMIT:
                found[f"{relative}::{name}"] = f"{relative}:{line}: {length} lines"
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--prune", action="store_true", help="drop list entries that are no longer needed")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent, help=argparse.SUPPRESS)
    args = parser.parse_args()

    found = long_functions(args.root)
    known_file = args.root / KNOWN
    lines = known_file.read_text(encoding="utf-8").splitlines()
    known = {line for line in lines if line and not line.startswith("#")}
    unneeded = sorted(known - set(found))
    if args.prune and unneeded:
        kept = [line for line in lines if line not in unneeded]
        known_file.write_text("\n".join(kept) + "\n", encoding="utf-8")
        print(f"Removed {len(unneeded)} entries from {KNOWN}.")
        unneeded = []

    new = sorted(set(found) - known)
    if new:
        print(f"Longer than {LIMIT} lines. Split these into named steps:")
        for name in new:
            print(f"  {found[name]}  {name}")
    if unneeded:
        print(f"No longer long, or gone. Remove these from {KNOWN} with --prune:")
        for name in unneeded:
            print(f"  {name}")
    return 1 if new or unneeded else 0


if __name__ == "__main__":
    sys.exit(main())
