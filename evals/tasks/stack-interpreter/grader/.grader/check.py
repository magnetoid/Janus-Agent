"""Run stack.py on hidden Stak programs; compare stdout, stderr and exit status.

Each program in cases.json is written to a temporary file (bytes, so CRLF
sources survive any checkout) and run as `python stack.py <file>`. Exits 0
only when every case matches.
"""
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROGRAM = Path("stack.py")
TIMEOUT_S = 10


def text(data):
    return data.decode("utf-8", "replace").replace("\r\n", "\n")


def main():
    if not PROGRAM.is_file():
        sys.exit("stack.py is missing")
    cases = json.loads((HERE / "cases.json").read_text(encoding="utf-8"))
    # The agent's program runs next, in this workspace: take the hidden
    # cases off the disk first, so it can't look its input up.
    shutil.rmtree(HERE, ignore_errors=True)
    failed = []
    with tempfile.TemporaryDirectory() as tmp:
        for case in cases:
            name = case["name"]
            src = Path(tmp, name + ".stk")
            src.write_bytes(case["source"].encode("utf-8"))
            try:
                proc = subprocess.run([sys.executable, str(PROGRAM), str(src)],
                                      capture_output=True, timeout=TIMEOUT_S)
            except subprocess.TimeoutExpired:
                failed.append(f"{name}: timed out after {TIMEOUT_S}s")
                continue
            out, err = text(proc.stdout), text(proc.stderr).strip()
            problems = []
            if proc.returncode != case["exit"]:
                problems.append(f"exit status {proc.returncode}, want {case['exit']}")
            if out != case["stdout"]:
                problems.append(f"stdout {out[-200:]!r}, want {case['stdout'][-200:]!r}")
            if err != case["stderr"]:
                problems.append(f"stderr {err[-200:]!r}, want {case['stderr']!r}")
            if problems:
                failed.append(f"{name}: " + "; ".join(problems))
    if failed:
        print(f"{len(failed)} of {len(cases)} programs failed:")
        for line in failed:
            print("  FAIL " + line)
        sys.exit(1)
    print(f"all {len(cases)} programs passed")


if __name__ == "__main__":
    main()
