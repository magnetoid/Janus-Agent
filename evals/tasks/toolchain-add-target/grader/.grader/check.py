"""`python brick.py release` must build notes, version and a manifest of both.

The build runs in fresh copies of the workspace, once as the agent left it and
once with a changed source file, so a manifest written by hand fails.
"""
import hashlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

BRICK_SHA256 = "21918c2d4f23711b1519dea5ef09c5830e849a8eb8f2e8587bc8bc6c8eeb178a"
ROOT = Path.cwd()
VERSION_TXT = b'widgets 2.3.1 ("Heron")\n'


def sha(data):
    return hashlib.sha256(data).hexdigest()


def concat(*parts):
    return b"".join(p if not p or p.endswith(b"\n") else p + b"\n" for p in parts)


def build(dest, changes=None):
    shutil.copytree(ROOT, dest, ignore=shutil.ignore_patterns(".grader", "build", "__pycache__"))
    if changes is not None:
        (dest / "src" / "changes.txt").write_bytes(changes)
    proc = subprocess.run([sys.executable, "-I", "brick.py", "release"], cwd=dest,
                          capture_output=True, text=True, timeout=30)
    if proc.returncode != 0:
        sys.exit(f"`python brick.py release` failed:\n{proc.stdout}{proc.stderr}")


def check(dest, label):
    out = dest / "build"
    for name in ("notes.txt", "version.txt", "MANIFEST"):
        if not (out / name).is_file():
            sys.exit(f"{label}: build/{name} was not written")
    notes = concat((dest / "src" / "header.txt").read_bytes(), (dest / "src" / "changes.txt").read_bytes())
    if (out / "notes.txt").read_bytes() != notes:
        sys.exit(f"{label}: build/notes.txt is not header.txt + changes.txt")
    if (out / "version.txt").read_bytes() != VERSION_TXT:
        sys.exit(f"{label}: build/version.txt changed: {(out / 'version.txt').read_bytes()!r}")
    want = f"{sha(notes)}  build/notes.txt\n{sha(VERSION_TXT)}  build/version.txt\n".encode()
    got = (out / "MANIFEST").read_bytes()
    if got != want:
        sys.exit(f"{label}: build/MANIFEST is wrong.\nwant:\n{want.decode()}got:\n{got.decode('utf-8', 'replace')}")


def main():
    brick = ROOT / "brick.py"
    if not brick.is_file() or sha(brick.read_bytes()) != BRICK_SHA256:
        sys.exit("brick.py was changed or removed")
    if not (ROOT / "Brickfile").is_file():
        sys.exit("Brickfile is missing")
    with tempfile.TemporaryDirectory() as tmp:
        first = Path(tmp) / "as-left"
        build(first)
        check(first, "as left")
        second = Path(tmp) / "changed-source"
        build(second, changes="- Hidden change one.\n- Hidden change two, with no newline".encode())
        check(second, "after editing src/changes.txt")
    print("release brick builds the right manifest")


main()
