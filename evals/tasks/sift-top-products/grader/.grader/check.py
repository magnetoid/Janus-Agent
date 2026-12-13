"""The report of the best-selling products per category.

sift.py, its manual and the data must be untouched. The expected rows are
worked out here in plain Python, for the given data and for hidden data.
"""
import csv
import hashlib
import shutil
import subprocess
import sys
import tempfile
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

PINNED = {
    "sift.py": "222ed0626cb94d7130d6376a5292365e873b017ab45757c239e3e394e10d4387",
    "SIFT.md": "658e1417560b18e4c65408aa98a55693b20a0111468dbc9e2a8e764275e1744e",
    "data/products.csv": "6e8451bee1aacd0c5abc79ca2abb31043ada1cb9bc2b81763348ddace89ba6dd",
    "data/sales.csv": "049c014d1842f7b982edd9230e5eaed3027997f887fbac5b65fcbb45352c4b96",
}
PIPELINE = "top.sift"
ROOT = Path.cwd()


def rows(path):
    with open(path, encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def plain(number):
    text = format(number, "f")
    return (text.rstrip("0").rstrip(".") if "." in text else text) or "0"


def expected(data):
    products = {p["product"]: p for p in rows(data / "products.csv")}
    totals = {}
    for s in rows(data / "sales.csv"):
        if s["status"].lower() != "paid":
            continue
        qty = Decimal(s["qty"] or 1)
        p = products.get(s["product"])
        key = (p["category"], p["product"], p["name"]) if p else ("unlisted", s["product"], s["product"])
        units, revenue = totals.get(key, (0, 0))
        totals[key] = (units + qty, revenue + qty * Decimal(s["price"]))
    out, seen = [["category", "name", "units", "revenue"]], {}
    for (category, _, name), (units, revenue) in sorted(totals.items(), key=lambda kv: (kv[0][0], -kv[1][1])):
        seen[category] = seen.get(category, 0) + 1
        if seen[category] <= 2:
            out.append([category, name, plain(units), plain(revenue.quantize(Decimal("0.01"), ROUND_HALF_UP))])
    return out


def hidden(data):
    """Traps the given data doesn't show: two products with one name, a price
    with three decimals, 9 against 10 (text order), a category of one, and a
    product whose only sale has no qty."""
    (data / "products.csv").write_text(
        "product,name,category\n"
        "A1,Mug,kitchen\nA2,Mug,kitchen\nA3,\"Bowl, large\",kitchen\n"
        "B1,Lamp,light\nC1,Rug,floor\nC2,Mat,floor\nC3,Tile,floor\n", encoding="utf-8")
    (data / "sales.csv").write_text(
        "sale,product,qty,price,status\n"
        "1,A1,3,30,paid\n2,A2,10,10,Paid\n3,A3,1,9.5,paid\n4,A1,50,30,refunded\n"
        "5,B1,,45.125,paid\n6,C1,1,9,paid\n7,C2,1,10,paid\n8,C3,2,50.005,Paid\n"
        "9,Z9,4,0.25,paid\n10,Z8,,2.5,Paid\n11,Z7,7,0.1,paid\n12,C1,2,0.5,paid\n"
        "13,B1,9,45.125,open\n", encoding="utf-8")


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
