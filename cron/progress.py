"""Per-run receipts for the cron reliability engine.

A cron agent run of a job that opted in (``cron.reliability.enabled`` and a
non-empty ``verify`` list) gets the ``cron_progress`` tool. Each call records
a step it really finished (with data such as a URL, ids or one mail
recipient), or declares the run blocked or skipped. The receipt lives at
``<cron>/state/<job_id>/<run_id>.json`` and is written atomically. Later
reliability steps read it to check the work and to resume after a failure.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Generator

from cron import jobs as _jobs
from cron.outcomes import reliability_enabled
from janus_time import now as _janus_now
from utils import atomic_replace

STATUSES = ("done", "blocked", "skipped")
MAX_STEPS = 500
MAX_DATA_CHARS = 4096
MAX_REASON_CHARS = 500

_STEP_RE = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")
_RUN_ID_RE = re.compile(r"^[0-9a-f]{12}$")
_LOCK = threading.Lock()
_CURRENT_RUN: ContextVar[tuple[str, str] | None] = ContextVar(
    "janus_cron_current_run", default=None
)


def progress_enabled(job: dict, cfg: dict | None) -> bool:
    """True when the flag is on and the job declares a non-empty ``verify`` list."""
    verify = job.get("verify") if isinstance(job, dict) else None
    return reliability_enabled(cfg) and isinstance(verify, list) and len(verify) > 0


@contextmanager
def run_context(job_id: str, run_id: str) -> Generator[None, None, None]:
    """Mark the code inside as running for ``(job_id, run_id)``."""
    token = _CURRENT_RUN.set((job_id, run_id))
    try:
        yield
    finally:
        _CURRENT_RUN.reset(token)


def current_run() -> tuple[str, str] | None:
    return _CURRENT_RUN.get()


def _job_state_dir(job_id: str) -> Path:
    safe = _jobs._job_output_dir(job_id).name  # raises ValueError for unsafe ids
    return _jobs._cron_dir() / "state" / safe


def receipt_file(job_id: str, run_id: str) -> Path:
    """Path of one run's receipt. Raises ``ValueError`` for unsafe ids."""
    if not isinstance(run_id, str) or not _RUN_ID_RE.match(run_id):
        raise ValueError(f"Invalid cron run id: {run_id!r}")
    return _job_state_dir(job_id) / f"{run_id}.json"


def _empty() -> dict:
    return {"steps": [], "declared": None}


def _load(path: Path) -> dict:
    try:
        raw = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return _empty()
    if not isinstance(raw, dict):
        return _empty()
    steps = raw.get("steps")
    declared = raw.get("declared")
    return {
        "steps": [s for s in steps if isinstance(s, dict)] if isinstance(steps, list) else [],
        "declared": declared if isinstance(declared, dict) else None,
    }


def read_receipt(job_id: str, run_id: str) -> dict:
    """``{"steps": [...], "declared": ...}``; empty when missing or unreadable."""
    return _load(receipt_file(job_id, run_id))


def _validate(step, status, data, reason) -> None:
    if status not in STATUSES:
        raise ValueError(f"status must be one of {', '.join(STATUSES)}")
    if step is not None and (not isinstance(step, str) or not _STEP_RE.match(step)):
        raise ValueError("step must be 1-40 letters, digits, '_', '.' or '-'")
    if status == "done" and step is None:
        raise ValueError("status=done needs a step name")
    if status in ("blocked", "skipped"):
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError(f"status={status} needs a reason")
    if reason is not None and (not isinstance(reason, str) or len(reason) > MAX_REASON_CHARS):
        raise ValueError(f"reason must be text of at most {MAX_REASON_CHARS} characters")
    if data is not None:
        if not isinstance(data, dict):
            raise ValueError("data must be an object")
        try:
            size = len(json.dumps(data, ensure_ascii=True))
        except (TypeError, ValueError):
            raise ValueError("data must be plain JSON (text, numbers, lists, objects)")
        if size > MAX_DATA_CHARS:
            raise ValueError(f"data is too large (over {MAX_DATA_CHARS} characters)")


def record_progress(job_id: str, run_id: str, *, step: str | None, status: str,
                    data: dict | None = None, reason: str | None = None) -> dict:
    """Validate and append one progress call to the run's receipt; return it."""
    _validate(step, status, data, reason)
    path = receipt_file(job_id, run_id)
    at = _janus_now().isoformat()
    with _LOCK:
        receipt = _load(path)
        if status == "done":
            if len(receipt["steps"]) >= MAX_STEPS:
                raise ValueError(f"this run already recorded {MAX_STEPS} steps")
            entry = {"step": step, "status": "done", "data": data or {}, "at": at}
            receipt["steps"].append(entry)
        else:
            receipt["declared"] = {"status": status, "reason": str(reason or "").strip(), "at": at}
        doc = {"job_id": job_id, "run_id": run_id, **receipt}

        state_root = path.parent.parent
        state_root.mkdir(parents=True, exist_ok=True)
        _jobs._secure_dir(state_root)
        path.parent.mkdir(parents=True, exist_ok=True)
        _jobs._secure_dir(path.parent)
        fd, tmp_path = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp", prefix=".receipt_")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(json.dumps(doc, ensure_ascii=True))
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
    return receipt


def receipt_summary(receipt: dict) -> dict:
    """Unique done step names in order (at most 20) and the declaration."""
    names: list[str] = []
    for s in receipt.get("steps") or []:
        name = s.get("step") if isinstance(s, dict) else None
        if isinstance(name, str) and name not in names:
            names.append(name)
            if len(names) >= 20:
                break
    return {"steps_done": names, "declared": receipt.get("declared")}


def prune_receipts(job_id: str, keep: int = 50) -> None:
    """Delete the oldest receipts of a job beyond ``keep``. Bad id → no-op."""
    try:
        state = _job_state_dir(job_id)
    except ValueError:
        return
    with _LOCK:
        files = [p for p in state.glob("*.json") if _RUN_ID_RE.match(p.stem)]
        if len(files) <= keep:
            return
        files.sort(key=lambda p: p.stat().st_mtime)
        for old in files[: len(files) - keep]:
            try:
                old.unlink()
            except OSError:
                pass
