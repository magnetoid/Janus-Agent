"""Price hidden invoices with the agent's invoice.py; every rule of RULES.md has a case.

The expected amounts were worked out by hand from RULES.md. invoice.py runs
in a process of its own, which gets only the invoices, after this folder is
gone from the workspace.
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
KEYS = ("subtotal", "discount", "shipping", "tax", "total")
DRIVER = """
import copy, json, sys
sys.path.insert(0, sys.argv[1])
from invoice import price
out = []
for inv in json.load(sys.stdin):
    before = copy.deepcopy(inv)
    try:
        got = price(inv)
    except ValueError:
        got = "ValueError"
    except Exception as exc:
        got = f"{type(exc).__name__}: {exc}"
    out.append("the invoice was changed" if inv != before else got)
print("\\n@@" + json.dumps(out))
"""


def line(qty, price, tax="standard"):
    return {"qty": qty, "price": price, "tax": tax}


def inv(*lines, **extra):
    return {"date": "2026-03-01", "country": "RS", "lines": list(lines), **extra}


def coupon(**kw):
    return {"code": "C", **kw}


LATE, TODAY = "2026-02-28", "2026-03-01"
CASES = {
    "exact decimal quantities": (inv(line("0.1", 25), line("1.5", 333)), (503, 0, 590, 219, 1312)),
    "each line rounded on its own": (inv(*[line("0.5", 1)] * 3), (3, 0, 590, 119, 712)),
    "12% from 50": (inv(line(50, 199)), (9950, 1194, 0, 1751, 10507)),
    "no volume discount at 9.99": (inv(line("9.99", 1000)), (9990, 0, 0, 1998, 11988)),
    "volume discount rounded per line": (inv(line(10, 33), line(10, 33)), (660, 34, 590, 243, 1459)),
    "coupon on its last day": (inv(line(1, 3333), coupon=coupon(percent=15, expires=TODAY)),
                               (3333, 500, 590, 685, 4108)),
    "expired coupon": (inv(line(1, 3333), coupon=coupon(percent=15, expires=LATE)), (3333, 0, 590, 785, 4708)),
    "coupon is None": (inv(line(1, 3333), coupon=None), (3333, 0, 590, 785, 4708)),
    "coupon of nothing": (inv(line(1, 3333), coupon=coupon(amount=0)), (3333, 0, 590, 785, 4708)),
    "coupon shared over rates": (inv(line(1, 1008, "reduced"), line(1, 1000), line(1, 1000),
                                     coupon=coupon(amount=100)), (3008, 100, 590, 602, 4100)),
    "coupon worth more than the goods": (inv(line(2, 1000), coupon=coupon(amount=99999)),
                                         (2000, 2000, 590, 118, 708)),
    "gift card beside goods": (inv(line(1, 10000, "gift_card"), line(1, 1000), coupon=coupon(percent=10)),
                               (11000, 100, 590, 298, 11788)),
    "gift cards only, abroad": (inv(line(20, 500, "gift_card"), country="DE"), (10000, 0, 0, 0, 10000)),
    "free shipping abroad": (inv(line(1, 6000), country="DE"), (6000, 0, 900, 1380, 8280)),
    "paid shipping abroad": (inv(line(1, 1000, "reduced"), country="DE"), (1000, 0, 1490, 398, 2888)),
    "discount takes it under free shipping": (inv(line(1, 5000), coupon=coupon(percent=1)),
                                              (5000, 50, 590, 1108, 6648)),
    "tax rounded once per rate": (inv(line(1, 4, "reduced"), line(1, 4, "reduced")), (8, 0, 590, 119, 717)),
}
BAD = {
    "no lines": inv(),
    "qty 0": inv(line(0, 100)),
    "negative qty": inv(line("-1", 100)),
    "qty is text": inv(line("two", 100)),
    "qty NaN": inv(line("NaN", 100)),
    "qty Infinity": inv(line("Infinity", 100)),
    "negative price": inv(line(1, -100)),
    "unknown tax": inv(line(1, 100, "zero")),
    "bad gift card line": inv(line(0, 100, "gift_card")),
    "coupon with both": inv(line(1, 100), coupon=coupon(percent=5, amount=5)),
    "coupon with neither": inv(line(1, 100), coupon=coupon()),
    "percent 0": inv(line(1, 100), coupon=coupon(percent=0)),
    "percent 101": inv(line(1, 100), coupon=coupon(percent=101)),
    "negative amount": inv(line(1, 100), coupon=coupon(amount=-1)),
    "bad coupon that has expired": inv(line(1, 100), coupon=coupon(percent=101, expires=LATE)),
}


def main():
    root = Path.cwd()
    if not (root / "invoice.py").is_file():
        sys.exit("invoice.py is missing")
    names = [*CASES, *BAD]
    invoices = [case[0] for case in CASES.values()] + list(BAD.values())
    want = [dict(zip(KEYS, case[1])) for case in CASES.values()] + ["ValueError"] * len(BAD)
    # The agent's module runs next: take the answers off the disk first.
    shutil.rmtree(HERE, ignore_errors=True)
    proc = subprocess.run([sys.executable, "-I", "-c", DRIVER, str(root)], input=json.dumps(invoices),
                          capture_output=True, text=True, timeout=60)
    if proc.returncode != 0 or "\n@@" not in proc.stdout:
        sys.exit(f"invoice.py could not be used: {proc.stderr[-500:]}")
    got = json.loads(proc.stdout.rsplit("\n@@", 1)[1])
    failed = [f"{n}: got {g}, want {w}" for n, g, w in zip(names, got, want) if g != w]
    if failed:
        sys.exit(f"{len(failed)} of {len(names)} invoices are wrong:\n  " + "\n  ".join(failed))
    print(f"all {len(names)} invoices are right")


main()
