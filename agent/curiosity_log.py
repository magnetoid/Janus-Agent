"""Curiosity mode's log: one line per look, one more for the turn's outcome.

``$JANUS_HOME/learning/curiosity.jsonl``. A look line has a ``session_id``;
the outcome line written at the end of the turn has only ``look_id`` and
``check``. Best-effort: never raises.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict

logger = logging.getLogger(__name__)


def log_path() -> Path:
    from janus_constants import get_janus_home

    return get_janus_home() / "learning" / "curiosity.jsonl"


def append(record: Dict[str, Any]) -> None:
    try:
        path = log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception as exc:
        logger.debug("curiosity log not written: %s", exc)


def session_counts(session_id: str) -> Dict[str, int]:
    counts = {"looks": 0, "notes": 0, "web_calls": 0}
    try:
        lines = log_path().read_text(encoding="utf-8").splitlines()
    except OSError:
        return counts
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or row.get("session_id") != session_id or not row.get("look_id"):
            continue
        counts["looks"] += 1
        counts["notes"] += 1 if row.get("kept") else 0
        counts["web_calls"] += int(row.get("web_calls") or 0)
    return counts
