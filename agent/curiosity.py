"""Curiosity mode's start look.

While ``/curiosity`` is on for a conversation, each non-trivial turn first
looks through what Janus knows (ring 1) and the working folder (ring 2), asks
one auxiliary call what helps, and returns a short fenced note for the
current user message. The look runs in a worker thread bounded by
``curiosity.start_timeout_s`` and stops on an interrupt; any failure adds
nothing. Each look is logged (``curiosity_log``), and the turn's check
result is added at the end of the turn (``finish_turn``).
"""
from __future__ import annotations

import contextvars
import json
import logging
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from agent import curiosity_log
from agent.curiosity_condense import condense, render_note
from agent.curiosity_rings import around_items, known_items

logger = logging.getLogger(__name__)

_DEFAULTS = {"enabled": False, "start_look": True, "start_timeout_s": 12, "max_note_chars": 1500}
_QUERY_MAX = 500
_SEEN_PER_SESSION = 200
_SEEN_SESSIONS = 200
_seen_lock = threading.Lock()


class _Interrupted(Exception):
    pass


def _full_config() -> Dict[str, Any]:
    try:
        from janus_cli.config import load_config

        return load_config() or {}
    except Exception:
        return {}


def _config() -> Dict[str, Any]:
    section = _full_config().get("curiosity")
    return {**_DEFAULTS, **(section if isinstance(section, dict) else {})}


def _switched_on(agent: Any, cfg: Dict[str, Any]) -> bool:
    try:
        db = agent._get_session_db_for_recall()
    except Exception:
        db = None
    if db is None or not getattr(agent, "session_id", None):
        return bool(cfg.get("enabled"))
    from agent.curiosity_state import is_on

    try:
        return is_on(db, agent.session_id, {"curiosity": cfg})
    except Exception as exc:
        logger.debug("curiosity: switch not read: %s", exc)
        return False


# ── refs already shown to a session ─────────────────────────────────────────

def _seen_path() -> Path:
    from janus_constants import get_janus_home

    return get_janus_home() / "learning" / "curiosity_seen.json"


def _load_seen() -> Dict[str, List[str]]:
    try:
        data = json.loads(_seen_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _remember_seen(session_id: str, refs: List[str]) -> None:
    with _seen_lock:
        data = _load_seen()
        earlier = data.pop(session_id, None) or []
        data[session_id] = (earlier + refs)[-_SEEN_PER_SESSION:]
        while len(data) > _SEEN_SESSIONS:
            data.pop(next(iter(data)))
        path = _seen_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data), encoding="utf-8")
            os.replace(tmp, path)
        except OSError as exc:
            logger.debug("curiosity: seen refs not saved: %s", exc)


# ── the look ────────────────────────────────────────────────────────────────

def _query(user_message: str) -> str:
    from agent.redact import redact_sensitive_text

    return redact_sensitive_text((user_message or "")[:_QUERY_MAX], force=True)


def _workdir_and_backend() -> tuple:
    try:
        from tools.terminal_tool import _resolve_terminal_env

        backend = _resolve_terminal_env()
    except Exception:
        backend = "unknown"
    from agent.runtime_cwd import resolve_agent_cwd

    # The conversation's folder (a TUI/desktop project, a gateway session), with ~ expanded.
    return str(resolve_agent_cwd()), backend


def _look(agent: Any, query: str, cfg: Dict[str, Any], record: Dict[str, Any],
          where: tuple, deadline: float) -> List[Dict[str, Any]]:
    """Rings, then the keep call; the kept items. Fills ``record``. Raises _Interrupted.

    Runs in the worker thread. Stops at the first check after the deadline or an
    interrupt, so a look that ran out makes no keep call. It never marks refs
    as seen: only the caller does, once it uses the note.
    """
    def check() -> None:
        if getattr(agent, "_interrupt_requested", False) or time.monotonic() >= deadline:
            raise _Interrupted()

    session_id = agent.session_id
    db = agent._get_session_db_for_recall()
    ring1 = known_items(query, session_id=session_id, db=db)
    check()
    cwd, backend = where
    ring2 = around_items(query, cwd=cwd, backend=backend, deadline=deadline)
    check()
    record["found"] = {"1": len(ring1), "2": len(ring2)}
    seen = set(_load_seen().get(session_id, []))
    fresh = [i for i in ring1 + ring2 if i["ref"] not in seen]
    if not fresh:
        return []
    kept = condense(query, fresh, session_id=session_id,
                    timeout=max(0.1, deadline - time.monotonic()), agent=agent)
    check()
    return kept


def _log_skip(agent: Any, outcome: str) -> None:
    curiosity_log.append({"ts": time.time(), "session_id": agent.session_id,
                          "trigger": "start", "outcome": outcome})


def start_look(agent: Any, user_message: str) -> str:
    """The note to add to this turn's user message, or "" (off, skipped, nothing, failed)."""
    cfg = _config()
    if not cfg.get("start_look") or not isinstance(user_message, str) or not user_message.strip():
        return ""
    if getattr(agent, "_delegate_depth", 0):
        return ""  # a subagent's task is not a user turn
    if not _switched_on(agent, cfg):
        return ""
    from agent.task_complexity import classify_complexity

    if classify_complexity(user_message) == "simple":
        _log_skip(agent, "skipped_simple")
        return ""
    look_id = uuid.uuid4().hex[:12]
    agent._curiosity_look_id = look_id
    record: Dict[str, Any] = {"ts": time.time(), "look_id": look_id, "session_id": agent.session_id,
                              "trigger": "start", "rings": [1, 2], "found": {"1": 0, "2": 0},
                              "kept": 0, "note_chars": 0}
    box: Dict[str, Any] = {}
    # Read here, not in the worker: a new thread does not see this thread's
    # context variables (a cron job's sandbox backend, a profile's home).
    where = _workdir_and_backend()
    query = _query(user_message)
    started = time.monotonic()
    deadline = started + float(cfg["start_timeout_s"])

    def work() -> None:
        try:
            box["kept"] = _look(agent, query, cfg, record, where, deadline)
        except _Interrupted:
            box["stopped"] = True
        except Exception as exc:
            logger.info("curiosity: the look failed: %s", exc)
            box["error"] = True

    worker = threading.Thread(target=contextvars.copy_context().run, args=(work,),
                              name="curiosity-look", daemon=True)
    worker.start()
    interrupted = False
    while worker.is_alive() and time.monotonic() < deadline:
        if getattr(agent, "_interrupt_requested", False):
            interrupted = True
            break
        worker.join(0.05)
    interrupted = interrupted or bool(getattr(agent, "_interrupt_requested", False))
    if worker.is_alive() or ("stopped" in box and not interrupted):
        outcome, kept = ("interrupted" if interrupted else "timeout"), []
    elif interrupted:
        outcome, kept = "interrupted", []
    elif box.get("error"):
        outcome, kept = "error", []
    else:
        kept = box.get("kept") or []
        outcome = "note" if kept else "nothing"
    note = render_note(kept, int(cfg["max_note_chars"])) if kept else ""
    if note:
        _remember_seen(agent.session_id, [k["ref"] for k in kept])
    record.update(kept=len(kept), note_chars=len(note),
                  duration_s=round(time.monotonic() - started, 3), outcome=outcome)
    curiosity_log.append(record)
    return note


def append_note(messages: List[Dict[str, Any]], idx: int, note: str) -> None:
    """Add the note to the current user message, once; earlier messages never change."""
    if not note:
        return
    try:
        msg = messages[idx]
        if (msg.get("role") == "user" and isinstance(msg.get("content"), str)
                and note not in msg["content"]):
            msg["content"] = msg["content"] + "\n\n" + note
    except (IndexError, KeyError, TypeError, AttributeError):
        pass


def finish_turn(agent: Any, check: str) -> None:
    """Log how the turn that had a look ended: ``pass``, ``fail`` or ``none``."""
    look_id: Optional[str] = getattr(agent, "_curiosity_look_id", None)
    if not look_id:
        return
    agent._curiosity_look_id = None
    curiosity_log.append({"look_id": look_id, "check": check})
