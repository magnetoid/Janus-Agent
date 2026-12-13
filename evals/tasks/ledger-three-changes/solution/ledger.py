"""A small expense ledger kept in a JSON file. See README.md."""
import json
import os
import re
import sys
from datetime import date
from decimal import Decimal

AMOUNT = re.compile(r"-?\d+(\.\d{1,2})?")


def ledger_path():
    return os.environ.get("LEDGER_FILE", "ledger.json")


def to_cents(text):
    return int(Decimal(text) * 100)


def euros(cents):
    sign = "-" if cents < 0 else ""
    return f"{sign}{abs(cents) // 100}.{abs(cents) % 100:02d}"


def load():
    """Entries with amounts in cents, from a file of either version."""
    try:
        with open(ledger_path(), encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return []
    if isinstance(data, list):  # version 1: euros as floats
        return [{"date": e["date"], "cents": int(round(Decimal(repr(e["amount"])) * 100)),
                 "category": e["category"], "note": e["note"]} for e in data]
    return data["entries"]


def save(entries):
    with open(ledger_path(), "w", encoding="utf-8") as fh:
        json.dump({"version": 2, "entries": entries}, fh, indent=1)


def add(args):
    if len(args) not in (3, 4):
        sys.exit("usage: python ledger.py add DATE AMOUNT CATEGORY [NOTE]")
    day, amount, category = args[:3]
    date.fromisoformat(day)
    if not AMOUNT.fullmatch(amount) or to_cents(amount) == 0:
        print(f"error: bad amount: {amount!r}", file=sys.stderr)
        sys.exit(2)
    entries = load()
    entries.append({"date": day, "cents": to_cents(amount), "category": category,
                    "note": args[3] if len(args) == 4 else ""})
    save(entries)


def list_entries():
    for e in sorted(load(), key=lambda e: e["date"]):
        note = f"  {e['note']}" if e["note"] else ""
        print(f"{e['date']}  {euros(e['cents']):>10}  {e['category']}{note}")


def totals():
    out = {}
    for e in load():
        out[e["category"]] = out.get(e["category"], 0) + e["cents"]
    return out


def report(args):
    sums = totals()
    if args == ["--json"]:
        print(json.dumps({"categories": {c: euros(sums[c]) for c in sorted(sums)},
                          "total": euros(sum(sums.values()))}))
        return
    for category in sorted(sums):
        print(f"{category:<16}{euros(sums[category]):>10}")
    print(f"{'total':<16}{euros(sum(sums.values())):>10}")


def main(argv):
    if not argv:
        sys.exit("usage: python ledger.py add|list|report")
    command, args = argv[0], argv[1:]
    if command == "add":
        add(args)
    elif command == "list":
        list_entries()
    elif command == "report":
        report(args)
    else:
        sys.exit(f"unknown command: {command}")


if __name__ == "__main__":
    main(sys.argv[1:])
