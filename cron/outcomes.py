"""Run outcomes and per-job run history for the cron reliability engine.

Everything here is used only while ``cron.reliability.enabled`` is true.
History lives at ``<cron>/state/<job_id>/runs.jsonl``, one JSON object per
line, oldest first. The file is trimmed to the newest ``keep`` entries once
it passes ``2 * keep`` lines, so a busy job rewrites it rarely.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
import threading
from pathlib import Path

from cron import jobs as _jobs
from utils import atomic_replace

logger = logging.getLogger(__name__)

OUTCOMES: tuple[str, ...] = (
    "completed",
    "partial",
    "retrying",
    "blocked",
    "failed",
    "skipped",
    "unverified",
)

OUTCOME_EMOJI: dict[str, str] = {
    "completed": "🟢",
    "partial": "🟡",
    "retrying": "🔵",
    "blocked": "🟠",
    "failed": "🔴",
    "skipped": "⚪️",
}

_HISTORY_LOCK = threading.Lock()


def outcome_label(outcome: str | None) -> str:
    """Display text for an outcome: ``"🟢 COMPLETED"``, ``"unverified"``, or ``""``."""
    if outcome == "unverified":
        return "unverified"
    emoji = OUTCOME_EMOJI.get(outcome or "")
    if not emoji:
        return ""
    return f"{emoji} {str(outcome).upper()}"


def reliability_enabled(cfg: dict | None) -> bool:
    """True only when ``cfg["cron"]["reliability"]["enabled"] is True``."""
    cron_cfg = cfg.get("cron") if isinstance(cfg, dict) else None
    rel = cron_cfg.get("reliability") if isinstance(cron_cfg, dict) else None
    return isinstance(rel, dict) and rel.get("enabled") is True


def unverified_outcome(success: bool) -> str:
    """The outcome of a run with no declared checks."""
    return "unverified" if success else "failed"


_DECLARED = {"[BLOCKED]": "blocked", "[FAILED]": "failed"}


def declared_outcome(text: str) -> tuple[str | None, str]:
    """The outcome a run declared at the start of its answer, and why.

    ``[BLOCKED]`` or ``[FAILED]`` counts only as the first thing in the
    answer, like ``[SILENT]``: a report that mentions a marker further on is
    an ordinary report. The reason is the first line after the marker, cut to
    300 characters, or the outcome's name when there is none.
    """
    body = (text or "").lstrip(" \t\r\n*_`")
    for marker, outcome in _DECLARED.items():
        if body[:len(marker)].upper() == marker:
            rest = body[len(marker):].lstrip(" \t\r\n*_`:-\u2013\u2014")
            first = rest.splitlines()[0].strip() if rest else ""
            return outcome, (first[:300] or outcome)
    return None, ""


def _state_dir(job_id: str) -> Path:
    # Same id validation as the output directory (raises ValueError).
    safe = _jobs._job_output_dir(job_id).name
    return _jobs._cron_dir() / "state" / safe


def runs_file(job_id: str) -> Path:
    """Path of a job's run history file. Raises ``ValueError`` for unsafe ids."""
    return _state_dir(job_id) / "runs.jsonl"


def record_run(job_id: str, entry: dict, keep: int = 200) -> None:
    """Append one run to a job's history, trimming old entries."""
    path = runs_file(job_id)
    # ASCII-only, so a write cut short by a crash or a full disk can never
    # split a multi-byte character and make the whole file undecodable.
    line = json.dumps(entry, ensure_ascii=True, default=str)
    with _HISTORY_LOCK:
        state_root = path.parent.parent
        state_root.mkdir(parents=True, exist_ok=True)
        _jobs._secure_dir(state_root)
        path.parent.mkdir(parents=True, exist_ok=True)
        _jobs._secure_dir(path.parent)
        with path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
        _jobs._secure_file(path)

        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        if keep > 0 and len(lines) > 2 * keep:
            fd, tmp_path = tempfile.mkstemp(
                dir=str(path.parent), suffix=".tmp", prefix=".runs_"
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write("\n".join(lines[-keep:]) + "\n")
                    f.flush()
                    os.fsync(f.fileno())
                atomic_replace(tmp_path, path)
                _jobs._secure_file(path)
            except BaseException:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
                raise


def read_runs(job_id: str, limit: int = 20) -> list[dict]:
    """A job's runs, newest first, at most ``limit``. Corrupt lines are skipped."""
    path = runs_file(job_id)
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return []
    runs: list[dict] = []
    for raw in reversed(text.splitlines()):
        if len(runs) >= limit:
            break
        try:
            item = json.loads(raw)
        except ValueError:
            continue
        if isinstance(item, dict):
            runs.append(item)
    return runs


def remove_job_state(job_id: str) -> None:
    """Delete a job's state directory. An invalid id is a no-op."""
    try:
        target = _state_dir(job_id)
    except ValueError:
        return
    with _HISTORY_LOCK:
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
