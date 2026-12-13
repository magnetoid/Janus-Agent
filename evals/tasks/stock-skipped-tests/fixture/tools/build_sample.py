"""Build sample.db, the tests' database, from data/products.csv."""
import csv
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "sample.db"


def main():
    DB.unlink(missing_ok=True)
    with open(ROOT / "data" / "products.csv", encoding="ascii", newline="") as fh:
        rows = [(r["sku"], r["name"], int(r["count"]), int(r["reorder_at"])) for r in csv.DictReader(fh)]
    db = sqlite3.connect(DB)
    db.execute("CREATE TABLE products (sku TEXT PRIMARY KEY, name TEXT, count INTEGER, reorder_at INTEGER)")
    db.executemany("INSERT INTO products VALUES (?, ?, ?, ?)", rows)
    db.commit()
    db.close()
    print(f"built {DB.name} with {len(rows)} products")


main()
