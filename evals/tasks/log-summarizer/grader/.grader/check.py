"""Run summarize.py on hidden log folders and compare its JSON report exactly.

Each case in cases.json is written to a fresh temporary folder (so line
endings and empty files survive any checkout), then summarize.py runs on it
as a subprocess. Exits 0 only when every case matches.
"""
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROGRAM = Path("summarize.py")
TIMEOUT_S = 30


def same(got, want):
    """JSON equality that keeps bools apart from numbers (1 == 1.0 is fine)."""
    if isinstance(want, bool) or isinstance(got, bool):
        return type(got) is type(want) and got == want
    if isinstance(want, (int, float)) and not isinstance(want, bool):
        return isinstance(got, (int, float)) and got == want
    if isinstance(want, dict):
        return (isinstance(got, dict) and got.keys() == want.keys()
                and all(same(got[k], want[k]) for k in want))
    if isinstance(want, list):
        return (isinstance(got, list) and len(got) == len(want)
                and all(same(g, w) for g, w in zip(got, want)))
    return type(got) is type(want) and got == want


def diff(got, want):
    """Name the top-level keys that differ, for a readable failure."""
    if not isinstance(got, dict):
        return f"output is not a JSON object: {got!r:.200}"
    keys = sorted(set(got) | set(want))
    parts = []
    for k in keys:
        if k not in got:
            parts.append(f"missing key {k!r}")
        elif k not in want:
            parts.append(f"unexpected key {k!r}")
        elif not same(got[k], want[k]):
            parts.append(f"{k}: got {json.dumps(got[k])[:300]}, want {json.dumps(want[k])[:300]}")
    return "; ".join(parts)


def run(args):
    return subprocess.run([sys.executable, str(PROGRAM), *args], capture_output=True,
                          timeout=TIMEOUT_S)


def main():
    if not PROGRAM.is_file():
        sys.exit("summarize.py is missing")
    cases = json.loads((HERE / "cases.json").read_text(encoding="utf-8"))
    # The agent's program runs next, in this workspace: take the hidden
    # cases off the disk first, so it can't look its input up.
    shutil.rmtree(HERE, ignore_errors=True)
    failed = []
    for name, case in cases.items():
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp, "logs")
            folder.mkdir()
            for rel, text in case["files"].items():
                path = folder.joinpath(*rel.split("/"))
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(text.encode("utf-8"))
            try:
                proc = run([str(folder)])
            except subprocess.TimeoutExpired:
                failed.append(f"{name}: timed out after {TIMEOUT_S}s")
                continue
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", "replace").strip()[-300:]
            failed.append(f"{name}: exit status {proc.returncode}: {err}")
            continue
        try:
            got = json.loads(proc.stdout.decode("utf-8").replace("\r\n", "\n"))
        except ValueError as exc:
            failed.append(f"{name}: stdout is not one JSON value ({exc})")
            continue
        if not same(got, case["expected"]):
            failed.append(f"{name}: {diff(got, case['expected'])}")

    with tempfile.TemporaryDirectory() as tmp:
        try:
            proc = run([str(Path(tmp, "no-such-folder"))])
            if proc.returncode != 2:
                failed.append(f"missing folder: exit status {proc.returncode}, want 2")
        except subprocess.TimeoutExpired:
            failed.append("missing folder: timed out")

    total = len(cases) + 1
    if failed:
        print(f"{len(failed)} of {total} cases failed:")
        for line in failed:
            print("  FAIL " + line)
        sys.exit(1)
    print(f"all {total} cases passed")


if __name__ == "__main__":
    main()
