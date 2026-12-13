"""depot must do on kit2 what it did on kit1, in every module.

calls.py makes some 1000 calls; answers.json holds what the untouched program
gave for them. The agent's program runs after this folder is gone from the
workspace.
"""
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PINNED = {
    "kit2/__init__.py": "149771a8e2057fa8c14054f452d6ff1b68a7b796a15c932ffe77abd0eec9d3b9",
    "kit2/conf.py": "e8898e56ddb0950ae9e7d5c9f5cb1763886b43c84817529bff0e20a6d5d82f4e",
    "kit2/dates.py": "8ac3aab92b1b69932a55fab93caadae3f6beb78ec490ece99817c0e408a9da5e",
    "kit2/events.py": "a03e1fa6bc43df881342ed120ed9cd9d649ceb6b74c512efcfd7e0c9694865ac",
    "kit2/money.py": "1b9d7922cd34be88868dd8420a614501a51a5d19d71bcff7f407d080405f13ca",
    "kit2/store.py": "345fce5b1574ed8f9a30dac4c277054d9b6de4b7a4125a9ef1ce1816002875fd",
    "kit2/text.py": "c907b0ebbfe05ce66b52b02eb5c70b2148393542697580802cc1116efae47232",
    "tests/__init__.py": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    "tests/data.json": "031704c216bfbc7f2e7a870492a134091f3ca011be26d231a6c38a24f3946c86",
    "tests/test_depot.py": "e0aa2200d33215c5b300d19667b656ccbfc872c26fccc18e963cdd89f4b4a558",
}


def main():
    root = Path.cwd()
    present = {p.relative_to(root).as_posix() for d in ("kit2", "tests") if (root / d).is_dir()
               for p in (root / d).rglob("*") if p.is_file() and "__pycache__" not in p.parts}
    if present != set(PINNED):
        sys.exit(f"files under kit2/ or tests/ were added or removed: {sorted(present ^ set(PINNED))}")
    for rel, digest in PINNED.items():
        if hashlib.sha256((root / rel).read_bytes()).hexdigest() != digest:
            sys.exit(f"{rel} was changed")
    for path in sorted((root / "depot").rglob("*.py")):
        if "_tables" in path.read_text(encoding="utf-8"):
            sys.exit(f"{path.name} holds a store of its own or reaches into kit2's")

    calls = (HERE / "calls.py").read_text(encoding="utf-8")
    want = json.loads((HERE / "answers.json").read_text(encoding="utf-8"))
    shutil.rmtree(HERE, ignore_errors=True)
    with tempfile.TemporaryDirectory() as tmp:
        for folder in ("depot", "kit2"):  # and no kit1
            shutil.copytree(root / folder, Path(tmp, folder))
        proc = subprocess.run([sys.executable, "-I", "-B", "-c", calls, tmp, "kit2"],
                              capture_output=True, text=True, timeout=90)
    if proc.returncode != 0 or "\n@@" not in proc.stdout:
        sys.exit(f"depot could not be used: {proc.stderr[-600:]}")
    got = json.loads(proc.stdout.rsplit("\n@@", 1)[1])
    total, wrong = 0, {}
    for label, answers in want.items():
        for (call, old), (_, new) in zip(answers, got[label]):
            total += 1
            if old != new:
                wrong.setdefault(label, []).append(f"{call} gave {new[:150]}, was {old[:150]}")
    if wrong:
        lines = [f"{label}: {len(found)} wrong, first: {found[0]}" for label, found in wrong.items()]
        sys.exit(f"{sum(map(len, wrong.values()))} of {total} answers changed:\n  " + "\n  ".join(lines))
    print(f"all {total} answers are as before")


main()
