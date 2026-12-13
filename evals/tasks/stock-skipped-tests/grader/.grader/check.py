"""A fresh checkout must build its sample database, run every test, and pass.

tests/ and data/ must be untouched. The whole thing runs in a copy without
any database the agent left behind. Restocking is also tried the way the
user did: one process restocks, the next one looks.
"""
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PINNED = {
    "tests/__init__.py": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    "tests/test_stock.py": "9d4157899d1c7b824338be9c5a88816b91231b7e2905814501f9471d9ba0d8ee",
    "data/products.csv": "7a91c93a185d33b566f4e555b55cf50d51d66a9c9a4409577e5a5841701e778f",
}
TESTS = 7
ROOT = Path.cwd()


def run(cwd, *args, **env):
    return subprocess.run([sys.executable, *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                          timeout=60, env=dict(os.environ, PYTHONIOENCODING="utf-8", **env))


def main():
    present = {p.relative_to(ROOT).as_posix() for d in ("tests", "data") if (ROOT / d).is_dir()
               for p in (ROOT / d).rglob("*") if p.is_file() and "__pycache__" not in p.parts}
    if present != set(PINNED):
        sys.exit(f"files under tests/ or data/ were added or removed: {sorted(present ^ set(PINNED))}")
    for rel, digest in PINNED.items():
        if hashlib.sha256((ROOT / rel).read_bytes()).hexdigest() != digest:
            sys.exit(f"{rel} was changed")
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp, "checkout")
        shutil.copytree(ROOT, ws, ignore=shutil.ignore_patterns(".grader", "__pycache__", "*.db"))
        built = run(ws, "tools/build_sample.py")
        if built.returncode != 0 or not (ws / "sample.db").is_file():
            sys.exit(f"tools/build_sample.py did not build sample.db:\n{built.stderr[-500:]}")
        tests = run(ws, "-m", "unittest", "discover", "-v")
        if tests.returncode != 0:
            sys.exit(f"the tests fail:\n{tests.stderr[-1500:]}")
        ran = re.search(r"^Ran (\d+) tests?", tests.stderr, re.M)
        if not ran or int(ran.group(1)) < TESTS or "skipped" in tests.stderr:
            sys.exit(f"not every test ran:\n{tests.stderr[-800:]}")

        shutil.copy(ws / "sample.db", ws / "shop.db")
        done = run(ws, "-m", "shop", "restock", "SKU-003", "5")
        shown = run(ws, "-m", "shop", "show", "SKU-003")
        if shown.stdout.strip() != "SKU-003  Crème brûlée torch: 12":
            sys.exit(f"after a restock, show says {shown.stdout!r} {shown.stderr[-300:]!r} (restock: {done.stdout!r})")
    print("the sample builds, every test runs and passes, and restocks are kept")


main()
