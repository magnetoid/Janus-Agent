"""What sleep and reviews learn starts as a draft (``sleep.learn_from_results``).

A draft lesson is tried out, one per turn and marked untested, until a session
that recalled it passes its check; a draft skill stays under ``skills/.drafts/``
until the usual promotion gates pass. A sleep draft nothing proved within
``sleep.draft_days`` is set aside, never deleted.
"""
from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

logger = logging.getLogger(__name__)

PROVENANCE_FILE = ".sleep.json"
_DRAFT_DAYS = 30.0

_cycle: contextvars.ContextVar[Optional[Dict[str, Any]]] = contextvars.ContextVar("janus_sleep_cycle", default=None)
# The skills made so far by a review whose skills must be drafts.
_review_drafts: contextvars.ContextVar[Optional[List[Path]]] = contextvars.ContextVar("janus_review_drafts", default=None)


def on() -> bool:
    from agent import sleep
    return sleep._learn_from_results()


# --- sleep ---

@contextlib.contextmanager
def cycle(cycle_id: str, sessions: List[str]) -> Iterator[None]:
    """What is learned inside came from this sleep cycle and these sessions."""
    token = _cycle.set({"cycle": cycle_id, "sessions": [s for s in sessions if s]})
    try:
        yield
    finally:
        _cycle.reset(token)


def provenance() -> Dict[str, Any]:
    """The fields that mark something learned now as a sleep cycle's draft; {} outside one."""
    current = _cycle.get()
    return {"draft": True, **current} if current else {}


def current_cycle() -> Optional[str]:
    current = _cycle.get()
    return current["cycle"] if current else None


def mark_skill(draft_dir: Path) -> None:
    current = _cycle.get()
    if current:
        (draft_dir / PROVENANCE_FILE).write_text(
            json.dumps({**current, "ts": datetime.now(timezone.utc).isoformat()}) + "\n", encoding="utf-8")


def _days() -> float:
    from agent.sleep import _config
    try:
        return float(_config("sleep", "draft_days", _DRAFT_DAYS))
    except (TypeError, ValueError):
        return _DRAFT_DAYS


def _is_stale(ts: Any, now: datetime) -> bool:
    try:
        made = datetime.fromisoformat(str(ts))
    except ValueError:
        return False
    if made.tzinfo is None:
        made = made.astimezone()
    days = _days()
    return days > 0 and (now - made).total_seconds() > days * 86400


def expire(*, now: Optional[datetime] = None) -> int:
    """Set aside sleep's drafts that nothing proved in time; how many."""
    now = now or datetime.now(timezone.utc)
    count = 0
    try:
        from agent import lessons
        from agent.store_lock import locked_store
        with locked_store(lessons.get_lessons_path()):
            records = lessons.load()
            stale = [r for r in records
                     if r.get("draft") and not r.get("expired") and _is_stale(r.get("ts"), now)]
            for rec in stale:
                rec["expired"] = True
            if stale:
                lessons._save(records)
            count += len(stale)
        from agent import outcome_tracker
        helped = {s.removeprefix("draft:") for r in outcome_tracker.load()
                  if r.get("success") and r.get("source") == "verified"
                  for s in r.get("skills") or [] if s.startswith("draft:")}
        from janus_constants import get_janus_home
        skills = get_janus_home() / "skills"
        for marker in sorted((skills / ".drafts").glob(f"*/{PROVENANCE_FILE}")):
            try:
                made = json.loads(marker.read_text(encoding="utf-8")).get("ts")
            except (OSError, ValueError, AttributeError):
                continue
            if not _is_stale(made, now) or marker.parent.name in helped:
                continue
            archive = skills / ".archive"
            archive.mkdir(parents=True, exist_ok=True)
            base = target = archive / f"{marker.parent.name}-{now:%Y%m%d-%H%M%S}"
            n = 2
            while target.exists():
                target = base.with_name(f"{base.name}-{n}")
                n += 1
            shutil.move(str(marker.parent), str(target))
            count += 1
    except Exception as exc:
        logger.debug("could not expire drafts: %s", exc)
    return count


# --- background review ---

@contextlib.contextmanager
def review(verified: bool) -> Iterator[None]:
    """A background review of a turn whose work did, or didn't, pass its check."""
    token = _review_drafts.set(None if verified else [])
    try:
        yield
    finally:
        _review_drafts.reset(token)


def review_drafts() -> bool:
    """Whether a skill the current background review creates must be a draft."""
    return _review_drafts.get() is not None and on()


def add_review_draft(draft_dir: Path) -> None:
    made = _review_drafts.get()
    if made is not None:
        made.append(draft_dir)


def own_review_draft(name: str) -> Optional[Path]:
    """The draft skill of this name that the current background review made, to finish it."""
    return next((d for d in _review_drafts.get() or [] if d.name == name and (d / "SKILL.md").is_file()), None)
