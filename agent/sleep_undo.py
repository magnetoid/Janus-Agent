"""Undo a sleep cycle, and the one line that says what the last one learned.

A cycle's changes are kept as a list of differences, not as copies of the
files, so undoing one leaves alone whatever was written since.
"""
from __future__ import annotations

import contextlib
import json
import logging
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

logger = logging.getLogger(__name__)

_KEEP = 10  # cycles that can be undone
_CYCLE_RE = re.compile(r"sleep-[0-9a-z-]+")
_MEMORY = ("memory", "user")


def _undo_dir() -> Path:
    from janus_constants import get_janus_home
    return get_janus_home() / "learning" / "sleep_undo"


def _drafts_dir() -> Path:
    from janus_constants import get_janus_home
    return get_janus_home() / "skills" / ".drafts"


def _memory_entries() -> Dict[str, List[str]]:
    from tools.memory_tool import MemoryStore
    store = MemoryStore()
    return {target: list(store._read_file(store._path_for(target))) for target in _MEMORY}


def _record_stores() -> Dict[str, Any]:
    from agent import lessons, outcome_tracker, playbook
    return {
        "lessons": (lessons.load, lessons._save, lessons.get_lessons_path()),
        "outcomes": (outcome_tracker.load, outcome_tracker._save, outcome_tracker.get_outcomes_path()),
        "playbook": (playbook.load, playbook._save, playbook.get_playbook_path()),
    }


def _key(record: Dict[str, Any]) -> str:
    """A record's identity: its id, so a counter that moved doesn't make it another one."""
    return str(record.get("id") or json.dumps(record, sort_keys=True, default=str))


def _state() -> Dict[str, Any]:
    drafts = _drafts_dir()
    return {
        "memory": _memory_entries(),
        "records": {name: load() for name, (load, _, _) in _record_stores().items()},
        "drafts": sorted(p.name for p in drafts.iterdir() if p.is_dir()) if drafts.is_dir() else [],
    }


def _difference(before: Dict[str, Any], after: Dict[str, Any]) -> Dict[str, Any]:
    memory, records = {}, {}
    for target in _MEMORY:
        old, new = before["memory"][target], after["memory"][target]
        memory[target] = {"added": [e for e in new if e not in old], "removed": [e for e in old if e not in new]}
    for name, new in after["records"].items():
        old = before["records"][name]
        had, has = {_key(r) for r in old}, {_key(r) for r in new}
        records[name] = {"added": [_key(r) for r in new if _key(r) not in had],
                         "removed": [r for r in old if _key(r) not in has]}
    return {"memory": memory, "records": records,
            "drafts": [d for d in after["drafts"] if d not in before["drafts"]]}


def _is_empty(diff: Dict[str, Any]) -> bool:
    changes = [*diff["memory"].values(), *diff["records"].values()]
    return not diff["drafts"] and not any(c["added"] or c["removed"] for c in changes)


@contextlib.contextmanager
def recording(cycle: str) -> Iterator[None]:
    """Keep what changes inside so the cycle can be undone. Never raises of its own."""
    try:
        before: Optional[Dict[str, Any]] = _state()
    except Exception as exc:
        logger.warning("sleep: this cycle can't be undone: %s", exc)
        before = None
    try:
        yield
    finally:
        if before is not None:
            try:
                _save(cycle, _difference(before, _state()))
            except Exception as exc:
                logger.warning("sleep: this cycle can't be undone: %s", exc)


def _save(cycle: str, diff: Dict[str, Any]) -> None:
    if _is_empty(diff):
        return
    from agent.store_lock import atomic_write_text
    folder = _undo_dir()
    folder.mkdir(parents=True, exist_ok=True)
    atomic_write_text(folder / f"{cycle}.json", json.dumps(diff, indent=2, ensure_ascii=False) + "\n")
    for old in undoable()[_KEEP:]:
        (folder / f"{old}.json").unlink(missing_ok=True)


def undoable() -> List[str]:
    """The cycles that can be undone, newest first."""
    folder = _undo_dir()
    return sorted((p.stem for p in folder.glob("sleep-*.json")), reverse=True) if folder.is_dir() else []


def undo(cycle: str) -> Dict[str, int]:
    """Take back what a cycle changed; what was changed, by kind. ValueError if it can't be undone."""
    # The name reaches the file system, so only a cycle's own form will do.
    if not _CYCLE_RE.fullmatch(cycle) or cycle not in undoable():
        raise ValueError(f"no cycle {cycle!r} to undo")
    path = _undo_dir() / f"{cycle}.json"
    diff = json.loads(path.read_text(encoding="utf-8"))
    done = {"memory": 0, "lessons": 0, "outcomes": 0, "playbook": 0, "drafts": 0}

    from tools.memory_tool import MemoryStore
    store = MemoryStore()
    for target in _MEMORY:
        change = diff["memory"][target]
        if not change["added"] and not change["removed"]:
            continue
        where = store._path_for(target)
        with store._file_lock(where):
            now = list(store._read_file(where))
            kept = [e for e in now if e not in change["added"]]
            restored = kept + [e for e in change["removed"] if e not in kept]
            done["memory"] += len(set(now) ^ set(restored))
            store._write_file(where, restored)

    from agent.store_lock import locked_store
    for name, (load, save, where) in _record_stores().items():
        change = diff["records"][name]
        if not change["added"] and not change["removed"]:
            continue
        with locked_store(where):
            now = load()
            kept = [r for r in now if _key(r) not in change["added"]]
            have = {_key(r) for r in kept}
            back = [r for r in change["removed"] if _key(r) not in have]
            done[name] += len(now) - len(kept) + len(back)
            save(back + kept)

    drafts = _drafts_dir()
    for name in diff["drafts"]:
        draft = drafts / name
        if Path(name).name != name or not draft.is_dir():
            continue  # since promoted, or removed
        archive = drafts.parent / ".archive"
        archive.mkdir(parents=True, exist_ok=True)
        shutil.move(str(draft), str(archive / f"{name}-{datetime.now():%Y%m%d-%H%M%S%f}"))
        done["drafts"] += 1
    path.unlink()
    return done


# --- the notice ---

def take_notice() -> str:
    """What the last cycle learned, once per cycle; "" if there is nothing to say. Never raises.

    For the screen only: it must not reach the model, whose prompt stays as it is.
    """
    try:
        from agent.sleep import _config, load_sleep_state, save_sleep_state
        if _config("sleep", "notice", False) is not True:
            return ""
        state = load_sleep_state()
        report = state.get("last_report") or {}
        cycle = report.get("cycle") or ""
        if not cycle or state.get("noticed") == cycle or cycle not in undoable():
            return ""
        state["noticed"] = cycle
        save_sleep_state(state)
        lessons = int(report.get("lessons") or 0) + int(report.get("contrast_lessons") or 0)
        counts = [(int(report.get("graduated_facts") or 0), "fact"), (lessons, "lesson"),
                  (int(report.get("graduated_skills") or 0), "skill draft")]
        learned = ", ".join(f"{n} {what}{'' if n == 1 else 's'}" for n, what in counts if n) or "tidied its memory"
        verb = "" if learned.startswith("tidied") else "learned "
        return (f"While you were away, Janus {verb}{learned} (${float(report.get('cost_usd') or 0):.2f}). "
                f"Undo: janus sleep undo {cycle}")
    except Exception as exc:
        logger.debug("no sleep notice: %s", exc)
        return ""
