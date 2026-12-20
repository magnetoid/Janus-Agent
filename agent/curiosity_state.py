"""Curiosity mode's on/off switch, kept per conversation.

Stored in the session row (``sessions.model_config["_curiosity"]``) so every
surface that shares the session database (CLI, the TUI's slash worker, the
gateway) sees the same value, and it survives a restart. Read up the
``parent_session_id`` lineage, so a session split off by compression keeps
it; a new root session (``/new``) falls back to ``curiosity.enabled``.
"""
from __future__ import annotations

import json
from typing import Any, Dict, Optional

CURIOSITY_KEY = "_curiosity"
_MAX_HOPS = 32


def _model_config(row: Dict[str, Any]) -> Dict[str, Any]:
    raw = row.get("model_config")
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _default(config: Optional[Dict[str, Any]]) -> bool:
    section = (config or {}).get("curiosity") or {}
    return bool(section.get("enabled", False)) if isinstance(section, dict) else False


def is_on(db: Any, session_id: str, config: Optional[Dict[str, Any]] = None) -> bool:
    """Whether curiosity mode is on for this conversation."""
    current = session_id
    for _ in range(_MAX_HOPS):
        if not current:
            break
        row = db.get_session(current)
        if not row:
            break
        stored = _model_config(row)
        if CURIOSITY_KEY in stored:
            return bool(stored[CURIOSITY_KEY])
        current = row.get("parent_session_id")
    return _default(config)


def set_on(db: Any, session_id: str, on: bool) -> None:
    """Switch curiosity mode for this conversation; other model_config keys stay."""
    row = db.get_session(session_id)
    if not row:
        raise KeyError(session_id)
    stored = _model_config(row)
    stored[CURIOSITY_KEY] = bool(on)
    db.update_session_meta(session_id, json.dumps(stored))
