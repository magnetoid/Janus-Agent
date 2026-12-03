"""Documented ``git clone`` commands land in the folder the next ``cd`` enters.

Cloning ``https://github.com/magnetoid/Janus-Agent.git`` creates
``Janus-Agent/``, so instructions that go on to ``cd janus`` must name that
folder in the clone command.
"""
from __future__ import annotations

import re
import shlex
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
_CLONE = re.compile(r"^\s*git clone (?P<args>[^&|;]*?)\s*(?:&&\s*cd (?P<cd>\S+).*)?$")
_CD = re.compile(r"^\s*cd (?P<cd>\S+)\s*$")


def _doc_files() -> list[Path]:
    files = sorted(_REPO.glob("README*.md")) + [_REPO / "CONTRIBUTING.md"]
    for root in ("website/docs", "website/i18n"):
        files += sorted((_REPO / root).rglob("*.md")) + sorted((_REPO / root).rglob("*.mdx"))
    return [f for f in files if f.is_file()]


def _clone_destination(args: str) -> str | None:
    positional = [a for a in shlex.split(args) if not a.startswith("-")]
    for i, arg in enumerate(positional):
        if "magnetoid/Janus-Agent" in arg:
            if i + 1 < len(positional):
                return positional[i + 1]
            return arg.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git")
    return None


def test_each_clone_of_this_repo_lands_where_the_next_cd_goes():
    mismatches = []
    for path in _doc_files():
        lines = path.read_text(encoding="utf-8").splitlines()
        for i, line in enumerate(lines):
            clone = _CLONE.match(line)
            if not clone:
                continue
            dest = _clone_destination(clone.group("args"))
            if dest is None:
                continue
            target = clone.group("cd")
            if target is None:
                following = next((l for l in lines[i + 1 :] if l.strip()), "")
                cd = _CD.match(following)
                target = cd.group("cd") if cd else None
            if target is not None and target != dest:
                rel = path.relative_to(_REPO)
                mismatches.append(f"{rel}:{i + 1}: clones into {dest!r}, then cd {target!r}")
    assert not mismatches, "\n".join(mismatches)
