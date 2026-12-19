"""gateway_health: the "is the Janus gateway really working?" check, as code.

Compiled (by hand, as a spike) from the janus-gateway-operations skill,
sections 1 ("Silent Telegram") and 3d ("live health vs ambient noise"),
plus 7 drafts that re-learned it (restart-and-verify-gateway*, verify-telegram-*).

Read-only. Never restarts, kills or sends anything.

"""
from __future__ import annotations

import json
import re
import subprocess
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import List, Optional

STARTUP_GRACE_S = 180      # MCP init can hold a new PID 60-90 s before Telegram connects
TELEGRAM_DOWN_GRACE_S = 120  # a network blip reconnects in seconds; longer is real
VERDICTS = ("healthy", "starting", "hung", "down", "duplicate", "degraded")
EXITED_TAGS = {"asyncio.run.returned", "gateway.exit_clean", "gateway.exit_nonzero",
               "asyncio.run.SystemExit"}
_TS = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)")
TG_UP = ("✓ telegram connected", "✓ telegram reconnected successfully",
         "Telegram polling resumed", "Connected to Telegram (polling mode)")
TG_DOWN = ("Disconnected from Telegram", "✓ telegram disconnected",
           "Telegram network error, scheduling reconnect", "Telegram polling conflict")


@dataclass
class Proc:
    pid: int
    age_s: int
    command: str


@dataclass
class Evidence:
    now: datetime
    pidfile_pid: Optional[int]
    processes: List[Proc]          # every process whose command mentions "gateway run"
    log_lines: List[str]           # tail of logs/gateway.log
    exit_diag: List[dict]          # parsed tail of logs/gateway-exit-diag.log
    api_status: Optional[int]      # HTTP status of /health, None if unreachable
    notes: List[str] = field(default_factory=list)


def is_real_gateway(cmd: str) -> bool:
    """The Janus gateway itself, not a test fake or another tool's 'gateway run'."""
    return bool(re.search(r"janus_cli(\.main|/main\.py)\s+gateway\s+run", cmd))


def _ts(line: str) -> Optional[datetime]:
    m = _TS.match(line)
    return datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S") if m else None


def _current_run(lines: List[str]) -> tuple:
    """(lines of the latest run, count of ERROR/CRITICAL lines before it)."""
    start = max((i for i, ln in enumerate(lines) if "Starting Janus Gateway" in ln), default=0)
    history = sum(1 for ln in lines[:start] if " ERROR " in ln or " CRITICAL " in ln)
    return lines[start:], history


def _telegram_state(run: List[str]) -> tuple:
    """('up'|'down'|'never', timestamp of the last Telegram state change)."""
    state, when = "never", None
    for ln in run:
        if any(k in ln for k in TG_UP):
            state, when = "up", _ts(ln)
        elif any(k in ln for k in TG_DOWN):
            state, when = "down", _ts(ln)
    return state, when


def assess(ev: Evidence) -> dict:
    real = [p for p in ev.processes if is_real_gateway(p.command)]
    others = [p for p in ev.processes if not is_real_gateway(p.command)]
    run, history_errors = _current_run(ev.log_lines)
    live_errors = [ln for ln in run if " ERROR " in ln or " CRITICAL " in ln]
    tg, tg_when = _telegram_state(run)
    out = {"verdict": "", "why": [], "pid": None, "api_status": ev.api_status,
           "telegram": tg, "live_errors": live_errors[-5:],
           "history_errors": history_errors,
           "ignored_processes": [f"{p.pid} ({p.command[:80]})" for p in others]}

    def done(verdict, *why):
        out["verdict"], out["why"] = verdict, list(why)
        return out

    if not real:
        return done("down", "no Janus gateway process is running")
    if len(real) > 1:
        return done("duplicate", f"{len(real)} gateway processes: "
                    + ", ".join(str(p.pid) for p in real),
                    "two pollers make Telegram reject both (getUpdates conflict)")
    gw = real[0]
    out["pid"] = gw.pid
    why = []
    if ev.pidfile_pid not in (None, gw.pid):
        why.append(f"gateway.pid says {ev.pidfile_pid}, running process is {gw.pid}")

    last = next((d for d in reversed(ev.exit_diag) if d.get("pid") == gw.pid), None)
    if last and last.get("tag") in EXITED_TAGS:
        return done("hung", f"process {gw.pid} is alive but logged {last['tag']} at {last.get('ts')}",
                    "the event loop has ended; Telegram is not being polled", *why)
    if any("Gateway stopped" in ln for ln in run):
        return done("hung", f"process {gw.pid} is alive but the log says 'Gateway stopped'", *why)

    if tg == "never":
        if gw.age_s < STARTUP_GRACE_S:
            return done("starting", f"started {gw.age_s}s ago; Telegram not connected yet", *why)
        return done("degraded", f"running {gw.age_s}s and Telegram never connected", *why)
    if tg == "down":
        gone = int((ev.now - tg_when).total_seconds()) if tg_when else None
        if gone is None or gone > TELEGRAM_DOWN_GRACE_S:
            return done("degraded", f"Telegram dropped {gone}s ago and has not reconnected", *why)
        why.append(f"Telegram dropped {gone}s ago; usually reconnects within seconds")
    if ev.api_status != 200:
        return done("degraded", f"API /health returned {ev.api_status}", *why)
    return done("healthy" if not why else "degraded",
                f"one gateway (pid {gw.pid}, up {gw.age_s}s), Telegram connected, API 200",
                *why)


# ── collecting evidence from a real machine (read-only) ─────────────────────

def _etime_s(etime: str) -> int:
    days, _, rest = etime.rpartition("-")
    parts = [int(x) for x in rest.split(":")]
    while len(parts) < 3:
        parts.insert(0, 0)
    h, m, s = parts
    return int(days or 0) * 86400 + h * 3600 + m * 60 + s


def _tail(path: Path, n: int) -> List[str]:
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()[-n:]
    except OSError:
        return []


def gather(home: Path) -> Evidence:
    procs = []
    ps = subprocess.run(["ps", "-axo", "pid=,etime=,command="], capture_output=True,
                        text=True, check=False).stdout
    for ln in ps.splitlines():
        parts = ln.split(None, 2)
        if len(parts) == 3 and "gateway run" in parts[2] and "ps -axo" not in parts[2]:
            procs.append(Proc(int(parts[0]), _etime_s(parts[1]), parts[2]))
    try:
        pidfile = json.loads((home / "gateway.pid").read_text(encoding="utf-8")).get("pid")
    except (OSError, ValueError):
        pidfile = None
    diag = []
    for ln in _tail(home / "logs" / "gateway-exit-diag.log", 50):
        try:
            diag.append(json.loads(ln))
        except ValueError:
            pass
    try:
        with urllib.request.urlopen("http://127.0.0.1:8642/health", timeout=3) as r:  # noqa: S310
            status = r.status
    except Exception:
        status = None
    return Evidence(datetime.now(), pidfile, procs,
                    _tail(home / "logs" / "gateway.log", 4000), diag, status)


def evidence_from_dict(d: dict) -> Evidence:
    return Evidence(
        now=datetime.fromisoformat(d["at"]),
        pidfile_pid=d.get("pidfile_pid"),
        processes=[Proc(p["pid"], p["age_s"], p["command"]) for p in d.get("processes") or []],
        log_lines=list(d.get("log_lines") or []),
        exit_diag=list(d.get("exit_diag") or []),
        api_status=d.get("api_status"),
    )
