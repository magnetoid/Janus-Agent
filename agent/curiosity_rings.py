"""Curiosity mode's rings: what Janus knows (1) and the working folder (2).

Read-only, no model calls. Ring 1 leaves out what is already in the prompt
(memory and user entries, the skills index, lessons already shown). Ring 2
never leaves the working folder, never runs in the home folder, the
filesystem root or the Janus home, and never opens secret-looking files.
Every item's text is redacted and cut to ``TEXT_MAX`` characters.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, TypedDict

logger = logging.getLogger(__name__)

TEXT_MAX = 1200
PER_SOURCE = 3
MAX_FILES = 2000
MAX_FILE_HITS = 5
MAX_FILE_BYTES = 1_000_000
_SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build"}
_SECRET_NAME = re.compile(
    r"^(\.env(\..*)?|id_rsa.*|id_ed25519.*|auth\.json|credentials.*|.*\.(pem|key|p12|pfx))$",
    re.IGNORECASE)
_WORD = re.compile(r"[a-z0-9_]+")


class Item(TypedDict):
    ring: int
    source: str
    title: str
    text: str
    ref: str


def _tokens(text: str, min_len: int = 3) -> Set[str]:
    return {w for w in _WORD.findall((text or "").lower()) if len(w) >= min_len}


def _clean(text: str) -> str:
    from agent.redact import redact_sensitive_text

    return redact_sensitive_text(str(text or ""), force=True)[:TEXT_MAX]


def _item(ring: int, source: str, title: str, text: str, ref: str) -> Item:
    return Item(ring=ring, source=source, title=_clean(title)[:120], text=_clean(text), ref=ref)


# ── ring 1 sources (thin wrappers so tests can replace them) ────────────────

def _memory_recall(query: str, n: int) -> List[Dict[str, Any]]:
    from agent.memory_recall import recall

    return recall(query, n=n)


def _recall_lessons(query: str, n: int) -> List[Dict[str, Any]]:
    from agent.lessons import recall_lessons

    return recall_lessons(query, n=n)


def _shown_lessons(session_id: str) -> Set[str]:
    from agent.lessons import _load_recall_state

    return set(_load_recall_state().get(session_id, []) or [])


def _all_skills() -> List[Dict[str, Any]]:
    from tools.skills_tool import _find_all_skills

    return _find_all_skills(with_path=True)


def _session_search(**kwargs: Any) -> str:
    from tools.session_search_tool import session_search

    return session_search(**kwargs)


def _journal(query: str) -> Iterable[Item]:
    hits = [h for h in _memory_recall(query, 6) if str(h.get("source", "")).startswith("journal:")]
    for h in hits[:PER_SOURCE]:
        text = str(h.get("text", ""))
        digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:10]
        yield _item(1, h["source"], text[:80], text, f"{h['source']}:{digest}")


def _lessons(query: str, session_id: str) -> Iterable[Item]:
    shown = _shown_lessons(session_id)
    fresh = [h for h in _recall_lessons(query, 6) if h.get("id") and h["id"] not in shown]
    for h in fresh[:PER_SOURCE]:
        text = str(h.get("lesson", ""))
        yield _item(1, "lesson", text[:80], text, f"lesson:{h['id']}")


def _skill_body(path: str) -> str:
    from agent.skill_utils import parse_frontmatter

    try:
        raw = (Path(path) / "SKILL.md").read_text(encoding="utf-8")
    except OSError:
        return ""
    return parse_frontmatter(raw)[1].strip()


def _skills(query: str) -> Iterable[Item]:
    qt = _tokens(query)
    scored = []
    for s in _all_skills():
        shared = len(qt & _tokens(f"{s.get('name', '')} {s.get('description', '')}".replace("-", " ")))
        if shared and s.get("path"):
            scored.append((shared, s))
    scored.sort(key=lambda pair: -pair[0])
    for _, s in scored[:PER_SOURCE]:
        body = _skill_body(s["path"])
        if body:
            yield _item(1, "skill", s["name"], body, f"skill:{s['name']}")


def _sessions(query: str, session_id: str, db: Any) -> Iterable[Item]:
    try:
        data = json.loads(_session_search(query=query, limit=PER_SOURCE, db=db,
                                          current_session_id=session_id))
    except (TypeError, ValueError):
        return
    for r in (data.get("results") or [])[:PER_SOURCE] if isinstance(data, dict) else []:
        sid = r.get("session_id")
        if not sid or sid == session_id:
            continue
        lines = [str(r.get("snippet") or "")]
        lines += [f"{m.get('role')}: {m.get('content')}" for m in r.get("messages") or []
                  if isinstance(m, dict) and m.get("content")]
        title = r.get("title") or f"session {r.get('when') or sid}"
        yield _item(1, f"session {r.get('when') or ''}".strip(), str(title), "\n".join(lines),
                    f"session:{sid}")


def known_items(query: str, *, session_id: str, db: Any) -> List[Item]:
    """Ring 1: journal, lessons not shown yet, matching skill bodies, past sessions."""
    items: List[Item] = []
    for source in (lambda: _journal(query), lambda: _lessons(query, session_id),
                   lambda: _skills(query), lambda: _sessions(query, session_id, db)):
        try:
            items.extend(source())
        except Exception as exc:  # one broken source never stops the look
            logger.debug("curiosity ring 1 source failed: %s", exc)
    return items


# ── ring 2 ───────────────────────────────────────────────────────────────────

def _read_text(path: Path) -> Optional[str]:
    """The file's text, or None for binary, non-UTF-8, too big or unreadable."""
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in data[:8192]:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _off_limits(cwd: Path) -> bool:
    from janus_constants import get_janus_home

    try:
        root = cwd.resolve()
        home = Path.home().resolve()
        janus = get_janus_home().resolve()
    except OSError:
        return True
    return (root == home or root == Path(root.anchor) or root == janus
            or janus in root.parents or not root.is_dir())


def _walk(root: Path, deadline: Optional[float] = None) -> Iterable[Path]:
    stack = [root]
    while stack:
        if deadline is not None and time.monotonic() >= deadline:
            return
        folder = stack.pop()
        try:
            entries = sorted(folder.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.is_symlink():
                continue
            if entry.is_dir():
                if entry.name not in _SKIP_DIRS:
                    stack.append(entry)
            elif entry.is_file() and not _SECRET_NAME.match(entry.name):
                yield entry


def _file_hits(root: Path, words: Set[str], deadline: Optional[float]) -> List[Item]:
    items: List[Item] = []
    for count, path in enumerate(_walk(root, deadline)):
        if deadline is not None and time.monotonic() >= deadline:
            break
        if count >= MAX_FILES or len(items) >= MAX_FILE_HITS:
            break
        text = _read_text(path)
        if text is None:
            continue
        rel = path.relative_to(root).as_posix()
        lines = [f"{n}: {line.strip()}" for n, line in enumerate(text.splitlines(), 1)
                 if words & _tokens(line, 4)][:3]
        if lines or words & _tokens(rel.replace("/", " "), 4):
            items.append(_item(2, "file", rel, "\n".join(lines) or rel, f"file:{rel}"))
    return items


def _git_hits(root: Path, words: Set[str]) -> List[Item]:
    if not (root / ".git").exists():
        return []
    from tools.environments.fence import FenceError, run_as_current

    try:
        out = run_as_current(["git", "log", "--format=%h %s", "-n", "200"], cwd=root,
                             capture_output=True, text=True, timeout=5, check=False).stdout
    except (OSError, subprocess.SubprocessError, FenceError):
        return []
    lines = [line for line in out.splitlines() if words & _tokens(line, 4)][:10]
    return [_item(2, "git", "git log", "\n".join(lines), f"git:{root}")] if lines else []


def around_items(query: str, *, cwd: str, backend: str,
                 deadline: Optional[float] = None) -> List[Item]:
    """Ring 2: matching files in the working folder and matching git log lines.

    ``deadline`` (a ``time.monotonic()`` value) stops the walk early.
    """
    root = Path(cwd or ".")
    words = _tokens(query, 4)
    if backend != "local" or not words or _off_limits(root):
        return []
    root = root.resolve()
    try:
        return _file_hits(root, words, deadline) + _git_hits(root, words)
    except Exception as exc:
        logger.debug("curiosity ring 2 failed: %s", exc)
        return []
