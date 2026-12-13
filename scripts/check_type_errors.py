#!/usr/bin/env python3
"""Fail when a file that passed the type check (ty) no longer does.

The files that had type errors when the rule came in are listed in
scripts/type_errors.txt. That list only gets shorter: a file that no longer
has errors fails the check until it is removed, and from then on stays clean.
Only errors count, not warnings.

Usage:
    python scripts/check_type_errors.py          # run ty, then check
    python scripts/check_type_errors.py ty.txt   # check saved `ty check --output-format concise` output
    python scripts/check_type_errors.py --prune  # drop files that are clean now
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

KNOWN = "scripts/type_errors.txt"
ERROR = re.compile(r"^(?P<file>[^:]+):\d+:\d+: error\[(?P<rule>[a-z-]+)\]")


def run_ty(root: Path) -> str:
    """The output of ty from the environment this script runs in."""
    ty = Path(sys.executable).with_name("ty.exe" if sys.platform == "win32" else "ty")
    done = subprocess.run(
        [str(ty), "check", "--output-format", "concise"], cwd=root, capture_output=True, text=True, encoding="utf-8"
    )
    return done.stdout + done.stderr


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("output", type=Path, nargs="?", help="saved ty output; without it ty is run")
    parser.add_argument("--prune", action="store_true", help="drop list entries that are no longer needed")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent, help=argparse.SUPPRESS)
    args = parser.parse_args()

    output = args.output.read_text(encoding="utf-8") if args.output else run_ty(args.root)
    finished = re.search(r"^(Found \d+ diagnostics?|All checks passed!)", output, re.MULTILINE)
    if not finished or "panicked" in output:
        print(f"ty did not finish, so its result says nothing:\n{output[-2000:]}")
        return 2

    errors: dict[str, list[str]] = {}
    rules = set()
    known_file = args.root / KNOWN
    lines = known_file.read_text(encoding="utf-8").splitlines()
    known = {line for line in lines if line and not line.startswith("#")}
    for line in output.splitlines():
        if match := ERROR.match(line):
            file = Path(match["file"]).as_posix()
            errors.setdefault(file, []).append(line)
            if file not in known:
                rules.add(match["rule"])

    unneeded = sorted(known - set(errors))
    if args.prune and unneeded:
        kept = [line for line in lines if line not in unneeded]
        known_file.write_text("\n".join(kept) + "\n", encoding="utf-8")
        print(f"Removed {len(unneeded)} files from {KNOWN}.")
        unneeded = []

    new = sorted(set(errors) - known)
    if new:
        print("These files had no type errors before. Fix the errors:")
        for file in new:
            print("\n".join(f"  {line}" for line in errors[file]))
        if "unresolved-import" in rules:
            print('For missing packages, install what CI has: uv pip install -e ".[all,dev]"')
    if unneeded:
        print(f"No type errors any more. Remove these from {KNOWN} with --prune:")
        for file in unneeded:
            print(f"  {file}")
    return 1 if new or unneeded else 0


if __name__ == "__main__":
    sys.exit(main())
