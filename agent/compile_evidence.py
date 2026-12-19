"""Evidence for the procedure compiler: what the gateway looked like at past moments.

Phase 1 compiles one procedure, the gateway health check, so this gatherer is
written for it. It rebuilds snapshots from ``logs/gateway.log`` (local time) and
``logs/gateway-exit-diag.log`` (UTC): what a health check would have seen
shortly after each start, at each "Gateway stopped", and at each clean exit of
the event loop. Each snapshot has the shape the compiled tool's ``assess`` gets.

Every log line is redacted before it leaves this module; exit-diag records keep
only ``ts``, ``tag`` and ``pid`` (tracebacks carry paths and are not needed).
"""
from __future__ import annotations

import bisect
import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_TS = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)")
_EXITED = ("asyncio.run.returned", "gateway.exit_clean", "gateway.exit_nonzero")
_GATEWAY_CMD = "python -m janus_cli.main gateway run --replace"
_AFTER_START = timedelta(seconds=60)
_LOG_TAIL = 200


def _read_lines(path: Path) -> List[str]:
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []


def _line_stamp(line: str) -> Optional[str]:
    """"YYYY-MM-DD HH:MM:SS" from a text log line or a JSON one (logging.format: json)."""
    m = _TS.match(line)
    if m:
        return m.group(1)
    if line.startswith("{"):
        try:
            m = _TS.match(str(json.loads(line).get("ts", "")))
        except (ValueError, AttributeError):
            return None
        return m.group(1) if m else None
    return None


def _log_times(lines: List[str]) -> List[datetime]:
    """A timestamp for every line; lines without one inherit the previous line's."""
    out: List[datetime] = []
    last = datetime.min
    for ln in lines:
        stamp = _line_stamp(ln)
        if stamp:
            last = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S")
        out.append(last)
    return out


def _diag(lines: List[str]) -> List[Dict[str, Any]]:
    out = []
    for ln in lines:
        try:
            d = json.loads(ln)
            ts = datetime.fromisoformat(d["ts"]).astimezone().replace(tzinfo=None)
            out.append({"ts": ts.isoformat(), "tag": str(d.get("tag", "")),
                        "pid": d.get("pid"), "_t": ts})
        except (ValueError, KeyError, TypeError):
            continue
    return sorted(out, key=lambda d: d["_t"])


def _moments(lines: List[str], times: List[datetime], diag: List[Dict[str, Any]]) -> List[datetime]:
    found = set()
    for ln, t in zip(lines, times):
        if "Starting Janus Gateway" in ln:
            found.add(t + _AFTER_START)
        elif "Gateway stopped" in ln:
            found.add(t)
    found.update(d["_t"] for d in diag if d["tag"] in _EXITED)
    return sorted(found, reverse=True)


def _live_process(diag: List[Dict[str, Any]], at: datetime) -> Optional[Tuple[int, datetime]]:
    """The gateway pid that was running at ``at``: latest start, no atexit yet."""
    seen = [d for d in diag if d["_t"] <= at]
    starts = [d for d in seen if d["tag"] == "gateway.start"]
    if not starts:
        return None
    last = starts[-1]
    if any(d["tag"] == "atexit.hook" and d["pid"] == last["pid"] for d in seen):
        return None
    return last["pid"], last["_t"]


def _snapshot(at: datetime, lines: List[str], times: List[datetime],
              diag: List[Dict[str, Any]]) -> Dict[str, Any]:
    from agent.redact import redact_sensitive_text
    end = bisect.bisect_right(times, at)
    tail = [redact_sensitive_text(ln, force=True) for ln in lines[max(0, end - _LOG_TAIL):end]]
    run_start = max((i for i, ln in enumerate(tail) if "Starting Janus Gateway" in ln), default=0)
    live = _live_process(diag, at)
    procs = []
    if live:
        procs.append({"pid": live[0], "age_s": int((at - live[1]).total_seconds()),
                      "command": _GATEWAY_CMD})
    api_up = any("✓ api_server connected" in ln for ln in tail[run_start:])
    return {
        "at": at.isoformat(),
        "pidfile_pid": live[0] if live else None,
        "processes": procs,
        "log_lines": tail,
        "exit_diag": [{k: d[k] for k in ("ts", "tag", "pid")} for d in diag if d["_t"] <= at][-50:],
        "api_status": 200 if api_up else None,
    }


def gateway_snapshots(home: Path, *, max_snapshots: int = 40) -> List[Dict[str, Any]]:
    """Snapshots of the gateway at past moments, newest first, at most ``max_snapshots``."""
    logs = Path(home) / "logs"
    lines = _read_lines(logs / "gateway.log")
    if not lines:
        return []
    times = _log_times(lines)
    diag = _diag(_read_lines(logs / "gateway-exit-diag.log"))
    moments = _moments(lines, times, diag)[:max_snapshots]
    return [_snapshot(at, lines, times, diag) for at in moments]
