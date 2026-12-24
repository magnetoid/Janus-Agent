#!/usr/bin/env python3
"""Check that a report's [n] citations and its source list agree.

Usage: check_citations.py REPORT.md [--notes DIR]

A source is a line that starts with "[n] " and holds a URL. With --notes, every
source must also appear on a "Source: <url>" line in one of the DIR/*.md files,
which is how the research notes record a page that was opened.

This checks the bookkeeping only, not whether a page supports the claim.
Exit code: 0 consistent, 1 problems found, 2 cannot read the input.
"""

import argparse
import re
import sys
from pathlib import Path

CODE = re.compile(r"^(```|~~~).*?^\1|`[^`\n]*`", re.MULTILINE | re.DOTALL)
ENTRY = re.compile(r"^\s*(?:[-*]\s+)?\[(\d+)\]\s+(.*)$")
CITATION = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\](?!\()")
URL = re.compile(r"https?://[^\s<>\]]+")
OPENED = re.compile(r"^\s*(?:[-*]\s+)?\**Source:?\**:?\s*<?(https?://[^\s<>]+)", re.MULTILINE | re.IGNORECASE)


def normalise(url: str) -> str:
    url = url.split("#", 1)[0].rstrip(".,;")
    if url.endswith(")") and "(" not in url:
        url = url[:-1]
    return url.rstrip("/")


def find_problems(report: str, opened: "set[str] | None") -> "list[str]":
    problems: "list[str]" = []
    sources: "dict[int, str]" = {}
    cited: "set[int]" = set()
    for line in CODE.sub("", report).splitlines():
        entry = ENTRY.match(line)
        if not entry:
            for group in CITATION.findall(line):
                cited.update(int(n) for n in group.split(","))
            continue
        number = int(entry.group(1))
        if number in sources:
            problems.append(f"[{number}] is listed twice as a source")
            continue
        url = URL.search(entry.group(2))
        sources[number] = normalise(url.group(0)) if url else ""
        if not url:
            problems.append(f"[{number}] has no URL")
        elif opened is not None and sources[number] not in opened:
            problems.append(f"[{number}] is not in the notes as an opened page: {sources[number]}")

    if not cited:
        problems.append("the report cites no sources")
    problems += [f"[{n}] is cited but not listed" for n in sorted(cited - sources.keys())]
    problems += [f"[{n}] is listed but never cited" for n in sorted(sources.keys() - cited)]
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description="Check a report's citations.")
    parser.add_argument("report", type=Path)
    parser.add_argument("--notes", type=Path, help="folder with the research notes")
    args = parser.parse_args()

    opened = None
    try:
        report = args.report.read_text(encoding="utf-8")
        if args.notes:
            if not args.notes.is_dir():
                raise OSError(f"no such folder: {args.notes}")
            opened = {
                normalise(url)
                for note in args.notes.glob("*.md")
                for url in OPENED.findall(note.read_text(encoding="utf-8"))
            }
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    problems = find_problems(report, opened)
    print("\n".join(problems) if problems else "citations are consistent")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
