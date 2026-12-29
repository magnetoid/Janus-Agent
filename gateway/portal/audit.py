"""What portal mode writes down: who did what, never what was said."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import traceback
from pathlib import Path
from typing import Any

from gateway.portal.runs import Outcome, Run

logger = logging.getLogger(__name__)
_OWN_LOGGERS = "gateway.portal"


class AuditLog:
    """One JSON line per tool call and per run. Opened anew for each line, so
    the file can be rotated at any time."""

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def write(self, event: str, **facts: Any) -> None:
        line = json.dumps({"time": round(time.time(), 3), "event": event, **facts}) + "\n"
        try:
            with self._lock:
                handle = os.open(self._path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
                try:
                    os.write(handle, line.encode())
                finally:
                    os.close(handle)
        except OSError as exc:
            log_failure("audit log", exc)

    def tool(self, run: Run, *, tool: Any, outcome: str, seconds: float) -> None:
        self.write("tool", **_who(run), tool=tool, outcome=outcome, seconds=round(seconds, 3))

    def run(self, run: Run, outcome: Outcome) -> None:
        self.write("run", **_who(run), outcome=outcome.status, code=(outcome.error or {}).get("code"),
                   seconds=round(time.time() - run.created_at, 3),
                   **{key: outcome.usage.get(key, 0) for key in ("input_tokens", "output_tokens", "total_tokens")})


def _who(run: Run) -> dict[str, Any]:
    return {"user_id": run.owner.user_id, "org_id": run.owner.org_id,
            "session_id": run.session_id, "run_id": run.id}


def log_failure(what: str, exc: BaseException) -> None:
    """Log where something failed, without its message: that may quote a person."""
    places = " < ".join(f"{frame.filename}:{frame.lineno} {frame.name}"
                        for frame in reversed(traceback.extract_tb(exc.__traceback__)))
    logger.error("portal %s failed: %s at %s", what, type(exc).__name__, places)


def withhold_text_from_logs() -> None:
    """From now on, keep the text of every other logger out of the logs.

    The agent and its libraries log previews, arguments and provider errors in
    many places. Checking each one would hold until the next one is added, so
    the whole process keeps only where a line came from and the error's type.
    """
    make = logging.getLogRecordFactory()

    def factory(name: str, level: int, path: str, line: int, message: Any, args: Any,
                exc_info: Any, *rest: Any, **extra: Any) -> logging.LogRecord:
        if name == _OWN_LOGGERS or name.startswith(f"{_OWN_LOGGERS}."):
            return make(name, level, path, line, message, args, exc_info, *rest, **extra)
        kind = f" ({exc_info[0].__name__})" if isinstance(exc_info, tuple) and exc_info[0] else ""
        text = f"{os.path.basename(path)}:{line}{kind} [text withheld in portal mode]"
        return make(name, level, path, line, text, None, None, *rest, **extra)

    logging.setLogRecordFactory(factory)
