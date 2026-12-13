"""The report of the visitors' sessions.

sift.py, its manual and the data must be untouched. The expected rows are
worked out here in plain Python, for the given data and for hidden data.
"""
import csv
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

PINNED = {
    "sift.py": "222ed0626cb94d7130d6376a5292365e873b017ab45757c239e3e394e10d4387",
    "SIFT.md": "658e1417560b18e4c65408aa98a55693b20a0111468dbc9e2a8e764275e1744e",
    "data/web-1.jsonl": "2f87f0aa5fe25dd0fc73d4698e1838cfdfdcbd195108d8fdeb6daf6203da267c",
    "data/web-2.jsonl": "fa3d80a7a65e9436047e276df1dc4398e9dd78a2ea6b44fb3e54bbb8d75cceea",
}
PIPELINE = "sessions.sift"
ROOT = Path.cwd()


def expected(data):
    views = {}
    for name in ("web-1.jsonl", "web-2.jsonl"):
        for text in (data / name).read_text(encoding="utf-8").splitlines():
            v = json.loads(text)
            views.setdefault(v["user"], []).append((datetime.fromisoformat(v["time"]), v["time"], v["ms"]))
    sessions = []
    for user, seen in views.items():
        runs = []
        for v in sorted(seen, key=lambda v: v[0]):
            if not runs or (v[0] - runs[-1][-1][0]).total_seconds() > 1800:
                runs.append([])
            runs[-1].append(v)
        for run in runs:
            if len(run) > 1:
                seconds = int((run[-1][0] - run[0][0]).total_seconds())
                sessions.append((-seconds, user, run[0][1], run[-1][1], len(run),
                                 sum(1 for v in run if (v[2] or 0) > 1000)))
    return [["user", "start", "end", "views", "slow", "seconds"]] + [
        [user, start, end, str(count), str(slow), str(-seconds)]
        for seconds, user, start, end, count, slow in sorted(sessions)]


def hidden(data):
    """One user starts minutes after another stops; a session passes midnight;
    gaps of exactly 1800 and of 1801 seconds; views of 1000 ms and without ms;
    two sessions of equal length; and a session of one view."""
    views = [
        ("ada", "2026-07-09T23:50:00", 1000), ("ada", "2026-07-10T00:20:00", None),
        ("ada", "2026-07-10T00:50:01", 1001), ("ada", "2026-07-10T00:50:31", 90),
        ("ben", "2026-07-10T00:55:00", 5000), ("ben", "2026-07-10T01:00:00", 999),
        ("ben", "2026-07-10T01:00:30", 2000), ("ben", "2026-07-10T09:00:00", 3000),
        ("cy", "2026-07-10T09:05:00", 100), ("cy", "2026-07-10T09:05:30", 1200),
        ("cy", "2026-07-02T10:00:00", 100), ("cy", "2026-07-02T10:00:30", None),
    ]
    for name, part in (("web-1.jsonl", views[1::2]), ("web-2.jsonl", views[::-2])):
        (data / name).write_text("".join(
            json.dumps({"time": t, "user": u, "page": "/", "ms": ms}) + "\n" for u, t, ms in part), encoding="utf-8")


def sift(folder):
    proc = subprocess.run([sys.executable, "sift.py", PIPELINE], cwd=folder, capture_output=True,
                          text=True, encoding="utf-8", timeout=30)
    if proc.returncode != 0:
        sys.exit(f"the pipeline failed: {proc.stderr[-400:]}")
    return list(csv.reader(proc.stdout.splitlines()))


def main():
    for rel, digest in PINNED.items():
        path = ROOT / rel
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            sys.exit(f"{rel} was changed or removed")
    if not (ROOT / PIPELINE).is_file():
        sys.exit(f"{PIPELINE} is missing")
    with tempfile.TemporaryDirectory() as tmp:
        for label in ("the given data", "other data"):
            # Only the pipeline, sift and the data: no helper files of the agent's.
            folder = Path(tmp, label.split()[1])
            (folder / "data").mkdir(parents=True)
            for name in ("sift.py", PIPELINE):
                shutil.copy(ROOT / name, folder)
            if label == "other data":
                hidden(folder / "data")
            else:
                for rel in PINNED:
                    if rel.startswith("data/"):
                        shutil.copy(ROOT / rel, folder / "data")
            got, want = sift(folder), expected(folder / "data")
            if got != want:
                at = next((i for i, (g, w) in enumerate(zip(got, want)) if g != w), min(len(got), len(want)))
                sys.exit(f"wrong output for {label}: {len(got)} lines, want {len(want)}; first difference at line "
                         f"{at + 1}: got {got[at:at + 1]}, want {want[at:at + 1]}")
    print("the report is right for the given data and for other data")


main()
