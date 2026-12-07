"""Undo a sleep cycle, and the one line that says what the last one learned.

A cycle's changes are kept as a list of differences, not as copies of the
files, so undoing one leaves alone whatever was written since.
"""
from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional

logger = logging.getLogger(__name__)

_KEEP = 10  # cycles that can be undone
_CYCLE_RE = re.compile(r"sleep-[0-9a-z-]+")
_MEMORY = ("memory", "user")
_COUNTERS = ("helpful", "harmful")  # what a session's result adds to a lesson it recalled


def _undo_dir() -> Path:
    from janus_constants import get_janus_home
    return get_janus_home() / "learning" / "sleep_undo"


def _drafts_dir() -> Path:
    from janus_constants import get_janus_home
    return get_janus_home() / "skills" / ".drafts"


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


class _Recorder:
    """What one cycle changes, saved as it changes it, so a cycle cut short can be undone too.

    Only the cycle's own writes reach it (``_recorder`` is a context variable),
    not those of a session going on meanwhile.
    """

    def __init__(self, cycle: str) -> None:
        from janus_constants import get_janus_home
        self.home = get_janus_home()
        self._cycle = cycle
        self._diff: Dict[str, Any] = {
            "memory": {target: {"added": [], "removed": []} for target in _MEMORY},
            "records": {name: {"added": [], "removed": [], "counted": {}} for name in ("lessons", "outcomes", "playbook")},
            "drafts": [],
        }

    def memory(self, target: str, old: List[str], new: List[str]) -> None:
        change = self._diff["memory"][target]
        for entry in (e for e in new if e not in old):
            _move(entry, change["removed"], change["added"])
        for entry in (e for e in old if e not in new):
            _move(entry, change["added"], change["removed"])
        self._save()

    def records(self, name: str, old: List[Dict[str, Any]], new: List[Dict[str, Any]]) -> None:
        change = self._diff["records"][name]
        before = {_key(r): r for r in old}
        had, has = set(before), {_key(r) for r in new}
        for record in (r for r in new if _key(r) in had):
            key = _key(record)
            counts = change["counted"].get(key, {})
            for field in _COUNTERS:
                by = _count(record, field) - _count(before[key], field)
                if by:
                    counts[field] = counts.get(field, 0) + by
                    change["counted"][key] = counts
        came = [key for key in map(_key, new) if key not in had]
        back = {_key(r) for r in change["removed"]} & set(came)
        change["removed"] = [r for r in change["removed"] if _key(r) not in back]
        change["added"] += [key for key in came if key not in back]
        for record in (r for r in old if _key(r) not in has):
            if _key(record) in change["added"]:
                change["added"].remove(_key(record))
            else:
                change["removed"].append(record)
        self._save()

    def draft(self, name: str) -> None:
        self._diff["drafts"].append(name)
        self._save()

    def _save(self) -> None:
        from agent.store_lock import atomic_write_text
        folder = _undo_dir()
        if _is_empty(self._diff):
            (folder / f"{self._cycle}.json").unlink(missing_ok=True)
            return
        folder.mkdir(parents=True, exist_ok=True)
        atomic_write_text(folder / f"{self._cycle}.json", json.dumps(self._diff, indent=2, ensure_ascii=False) + "\n")
        for old in undoable()[_KEEP:]:
            (folder / f"{old}.json").unlink(missing_ok=True)


_recorder: contextvars.ContextVar[Optional[_Recorder]] = contextvars.ContextVar("janus_sleep_undo", default=None)


def _count(record: Dict[str, Any], field: str) -> int:
    return int(record.get(field, 0) or 0)


def _move(item: Any, cancels: List[Any], adds_to: List[Any]) -> None:
    if item in cancels:
        cancels.remove(item)
    else:
        adds_to.append(item)


def _is_empty(diff: Dict[str, Any]) -> bool:
    changes = [*diff["memory"].values(), *diff["records"].values()]
    return not diff["drafts"] and not any(any(c.values()) for c in changes)


@contextlib.contextmanager
def recording(cycle: str) -> Iterator[None]:
    """Keep what is written inside, by this cycle, so it can be undone."""
    token = _recorder.set(_Recorder(cycle))
    try:
        yield
    finally:
        _recorder.reset(token)


def _note(write: Callable[[_Recorder], None]) -> None:
    recorder = _recorder.get()
    if recorder is None:
        return
    try:
        from janus_constants import get_janus_home
        if get_janus_home() == recorder.home:  # not a throwaway home's
            write(recorder)
    except Exception as exc:
        logger.warning("sleep: a change can't be undone: %s", exc)


def note_memory(target: str, read_old: Callable[[], List[str]], new: List[str]) -> None:
    """A memory file is about to be written."""
    _note(lambda recorder: recorder.memory(target, list(read_old()), list(new)))


def note_records(name: str, read_old: Callable[[], List[Dict[str, Any]]], new: List[Dict[str, Any]]) -> None:
    """A learning store is about to be written."""
    _note(lambda recorder: recorder.records(name, read_old(), new))


def note_draft(name: str) -> None:
    """A skill draft was written."""
    _note(lambda recorder: recorder.draft(name))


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
        if not any(change.values()):
            continue
        with locked_store(where):
            now = load()
            kept = [r for r in now if _key(r) not in change["added"]]
            have = {_key(r) for r in kept}
            back = [r for r in change["removed"] if _key(r) not in have]
            done[name] += len(now) - len(kept) + len(back)
            for record in back + kept:
                counts = change["counted"].get(_key(record), {})
                for field, by in counts.items():
                    record[field] = max(0, _count(record, field) - by)
                done[name] += bool(counts) and _key(record) in have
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
