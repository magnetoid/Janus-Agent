"""Summarize a folder of access, application (JSON lines) and syslog files as JSON."""
import json
import re
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

MONTHS = {m: i for i, m in enumerate(
    "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(), start=1)}

ACCESS_RE = re.compile(
    r"(\S+) (\S+) (\S+) "
    r"\[(\d{2})/([A-Za-z]{3})/(\d{4}):(\d{2}):(\d{2}):(\d{2}) ([+-])(\d{2})(\d{2})\] "
    r'"([A-Z]+) (/\S*) HTTP/\d\.\d" '
    r"(\d{3}) (\d+|-) (\d+(?:\.\d{1,6})?)",
    re.ASCII,
)
ISO_RE = re.compile(
    r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:Z|([+-])(\d{2}):(\d{2}))", re.ASCII)
SYSLOG_RE = re.compile(
    r"<(\d{1,3})>(\S+) (\S+) ([A-Za-z0-9_.\-]+)(?:\[\d+\])?:(?: .*)?", re.ASCII)
LEVELS = {"DEBUG", "INFO", "WARN", "ERROR", "FATAL"}


def _utc(y, mo, d, h, mi, s, sign, oh, om):
    """A UTC datetime, or None if the date/time does not exist."""
    try:
        local = datetime(y, mo, d, h, mi, s)
    except ValueError:
        return None
    offset = timedelta(hours=oh, minutes=om)
    return (local - offset if sign == "+" else local + offset).replace(tzinfo=timezone.utc)


def parse_iso(text):
    if not isinstance(text, str):
        return None
    m = ISO_RE.fullmatch(text)
    if not m:
        return None
    y, mo, d, h, mi, s = (int(g) for g in m.groups()[:6])
    sign, oh, om = m.group(7), m.group(8), m.group(9)
    if sign is None:
        return _utc(y, mo, d, h, mi, s, "+", 0, 0)
    return _utc(y, mo, d, h, mi, s, sign, int(oh), int(om))


def parse_access(line):
    m = ACCESS_RE.fullmatch(line)
    if not m:
        return None
    g = m.groups()
    if g[4] not in MONTHS:
        return None
    ts = _utc(int(g[5]), MONTHS[g[4]], int(g[3]), int(g[6]), int(g[7]), int(g[8]),
              g[9], int(g[10]), int(g[11]))
    status = int(g[14])
    if ts is None or not 100 <= status <= 599:
        return None
    return {"ts": ts, "path": g[13].split("?", 1)[0], "status": status,
            "ms": Decimal(g[16]) * 1000}


def parse_app(line):
    try:
        obj = json.loads(line)
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    ts = parse_iso(obj.get("ts"))
    level, service = obj.get("level"), obj.get("service")
    if ts is None or not isinstance(level, str) or level.upper() not in LEVELS:
        return None
    if not isinstance(service, str) or not service:
        return None
    return {"ts": ts, "service": service, "error": level.upper() in ("ERROR", "FATAL")}


def parse_syslog(line):
    m = SYSLOG_RE.fullmatch(line)
    if not m:
        return None
    pri = int(m.group(1))
    ts = parse_iso(m.group(2))
    if pri > 191 or ts is None:
        return None
    return {"ts": ts, "service": m.group(4), "error": pri % 8 <= 3}


KINDS = ((".access.log", "access", parse_access),
         (".jsonl", "app", parse_app),
         (".syslog", "syslog", parse_syslog))


def summarize(folder):
    files = {"access": 0, "app": 0, "syslog": 0}
    total = parsed = 0
    malformed_by_file = {}
    by_class = {f"{c}xx": 0 for c in range(1, 6)}
    paths = Counter()
    errors = Counter()
    latencies = []
    stamps = []
    for path in sorted(folder.iterdir()):
        if not path.is_file():
            continue
        for suffix, kind, parse in KINDS:
            if path.name.endswith(suffix):
                break
        else:
            continue
        files[kind] += 1
        # Only \n ends a line (a \r before it is stripped with the whitespace).
        text = path.read_bytes().decode("utf-8")
        for raw in text.split("\n"):
            line = raw.strip()
            if not line:
                continue
            total += 1
            rec = parse(line)
            if rec is None:
                malformed_by_file[path.name] = malformed_by_file.get(path.name, 0) + 1
                continue
            parsed += 1
            stamps.append(rec["ts"])
            if kind == "access":
                by_class[f"{rec['status'] // 100}xx"] += 1
                paths[rec["path"]] += 1
                latencies.append(rec["ms"])
            elif rec["error"]:
                errors[rec["service"]] += 1

    top = sorted(paths.items(), key=lambda kv: (-kv[1], kv[0]))[:3]
    p95 = None
    if latencies:
        latencies.sort()
        rank = -(-95 * len(latencies) // 100)
        p95 = float(latencies[rank - 1].quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))
    span = None
    if stamps:
        lo, hi = min(stamps), max(stamps)
        fmt = "%Y-%m-%dT%H:%M:%SZ"
        span = {"start": lo.strftime(fmt), "end": hi.strftime(fmt),
                "seconds": int((hi - lo).total_seconds())}
    return {
        "files": files,
        "lines": {"total": total, "parsed": parsed, "malformed": total - parsed},
        "malformed_by_file": malformed_by_file,
        "requests": {"total": sum(by_class.values()), "by_class": by_class},
        "top_paths": [{"path": p, "count": c} for p, c in top],
        "errors_by_service": dict(errors),
        "p95_latency_ms": p95,
        "time_span": span,
    }


def main(argv):
    if len(argv) != 1 or not Path(argv[0]).is_dir():
        print("usage: summarize.py <folder>", file=sys.stderr)
        return 2
    print(json.dumps(summarize(Path(argv[0])), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
