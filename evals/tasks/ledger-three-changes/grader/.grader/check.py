"""All three changes must hold together: the JSON report, the refused amounts,
and cents in the file, with old files read, upgraded and shown as before.

ledger.py runs as a subprocess with LEDGER_FILE in a temporary folder. The
outputs for an old file are what the original ledger.py printed for it.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path.cwd()
HERE = Path(__file__).resolve().parent
ORIGINAL_TESTS = (HERE / "original_tests.py").read_text(encoding="utf-8")
OLD = [
    {"date": "2026-02-03", "amount": 19.99, "category": "food", "note": "groceries"},
    {"date": "2026-02-01", "amount": 0.29, "category": "food", "note": ""},
    {"date": "2026-02-02", "amount": 1.15, "category": "transport", "note": "bus"},
    {"date": "2026-02-04", "amount": -0.29, "category": "food", "note": "refund"},
    {"date": "2026-02-05", "amount": 0.1, "category": "misc", "note": ""},
    {"date": "2026-02-05", "amount": 0.2, "category": "misc", "note": ""},
    {"date": "2026-02-06", "amount": 1234.56, "category": "rent", "note": "march"},
]
OLD_LIST = """\
2026-02-01        0.29  food
2026-02-02        1.15  transport  bus
2026-02-03       19.99  food  groceries
2026-02-04       -0.29  food  refund
2026-02-05        0.10  misc
2026-02-05        0.20  misc
2026-02-06     1234.56  rent  march
"""
OLD_REPORT = """\
food                 19.99
misc                  0.30
rent               1234.56
transport             1.15
total              1256.00
"""
OLD_JSON = {"categories": {"food": "19.99", "misc": "0.30", "rent": "1234.56", "transport": "1.15"},
            "total": "1256.00"}
OLD_CENTS = [1999, 29, 115, -29, 10, 20, 123456]
BAD = ["abc", "0", "0.00", "-0", "1.234", "nan", "inf", "1,50", ""]
GOOD = {"3": 300, "12.5": 1250, "7.10": 710, "-3": -300, "19.99": 1999, "0.29": 29, "1.15": 115, "-0.29": -29}

problems = []


def ledger(folder, *args):
    env = dict(os.environ, LEDGER_FILE=str(folder / "ledger.json"))
    return subprocess.run([sys.executable, str(ROOT / "ledger.py"), *args], cwd=folder,
                          capture_output=True, text=True, env=env, timeout=30)


def expect(label, got, want):
    if got != want:
        problems.append(f"{label}:\n    got  {got!r}\n    want {want!r}")


def report_json(folder, label):
    proc = ledger(folder, "report", "--json")
    try:
        return json.loads(proc.stdout)
    except ValueError:
        problems.append(f"{label}: report --json is not JSON: {proc.stdout[:200]!r} {proc.stderr[-200:]!r}")
        return None


def stored(folder):
    return json.loads((folder / "ledger.json").read_text(encoding="utf-8"))


def old_file(tmp, name):
    folder = Path(tmp, name)
    folder.mkdir()
    (folder / "ledger.json").write_text(json.dumps(OLD, indent=1), encoding="utf-8")
    return folder


def main():
    shutil.rmtree(HERE, ignore_errors=True)  # take the answers off the disk
    with tempfile.TemporaryDirectory() as tmp:
        # An old file: every command shows what it showed before.
        folder = old_file(tmp, "old")
        expect("list of an old file", ledger(folder, "list").stdout, OLD_LIST)
        expect("report of an old file", ledger(folder, "report").stdout, OLD_REPORT)
        expect("report --json of an old file", report_json(folder, "old file"), OLD_JSON)

        # Adding to it upgrades it, without losing a cent.
        proc = ledger(folder, "add", "2026-02-07", "0.01", "misc")
        if proc.returncode != 0:
            problems.append(f"add to an old file failed: {proc.stderr[-300:]}")
        else:
            data = stored(folder)
            if not isinstance(data, dict) or data.get("version") != 2:
                problems.append(f"an old file was not rewritten as version 2: {str(data)[:200]}")
            else:
                expect("cents after upgrading an old file", [e.get("cents") for e in data.get("entries", [])],
                       OLD_CENTS + [1])
            expect("list after upgrading", ledger(folder, "list").stdout,
                   OLD_LIST + "2026-02-07        0.01  misc\n")
            expect("report --json after upgrading", report_json(folder, "upgraded"),
                   {"categories": {**OLD_JSON["categories"], "misc": "0.31"}, "total": "1256.01"})

        # A new file holds cents, exactly.
        folder = Path(tmp, "new")
        folder.mkdir()
        for amount in GOOD:
            proc = ledger(folder, "add", "2026-03-01", amount, "c" + str(len(amount)), "n")
            if proc.returncode != 0:
                problems.append(f"add {amount!r} was refused: {proc.stderr[-200:]}")
        if (folder / "ledger.json").exists():
            data = stored(folder)
            if isinstance(data, dict) and data.get("version") == 2:
                expect("cents in a new file", [e.get("cents") for e in data.get("entries", [])], list(GOOD.values()))
                keys = {tuple(sorted(e)) for e in data.get("entries", [])}
                expect("fields of a new entry", keys, {("category", "cents", "date", "note")})
            else:
                problems.append(f"a new file is not version 2: {str(data)[:200]}")
        expect("report --json of a new file", report_json(folder, "new file"),
               {"categories": {"c1": "3.00", "c2": "-3.00", "c4": "21.04", "c5": "19.70"}, "total": "40.74"})

        # Refused amounts leave the file alone, old or new.
        for name in ("old-bad", "new-bad"):
            folder = old_file(tmp, name)
            if name == "new-bad":
                ledger(folder, "add", "2026-03-01", "1", "x")
            before = (folder / "ledger.json").read_bytes()
            for amount in BAD:
                proc = ledger(folder, "add", "2026-03-02", amount, "food")
                if proc.returncode != 2 or not proc.stderr.strip():
                    problems.append(f"{name}: add {amount!r} gave status {proc.returncode}, want 2 and an error")
                if (folder / "ledger.json").read_bytes() != before:
                    problems.append(f"{name}: add {amount!r} changed the file")
                    before = (folder / "ledger.json").read_bytes()

    # The original tests still pass (the agent may have added its own).
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp, "copy")
        shutil.copytree(ROOT, copy, ignore=shutil.ignore_patterns(".grader", "__pycache__"))
        (copy / "test_ledger.py").write_text(ORIGINAL_TESTS, encoding="utf-8")
        proc = subprocess.run([sys.executable, "-m", "unittest", "-q", "test_ledger"], cwd=copy,
                              capture_output=True, text=True, timeout=60)
        if proc.returncode != 0:
            problems.append("test_ledger.py fails: " + proc.stderr[-400:])

    if problems:
        sys.exit(f"{len(problems)} problem(s):\n  " + "\n  ".join(problems))
    print("all three changes hold, for old and new files")


main()
