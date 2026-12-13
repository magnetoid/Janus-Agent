"""A small expense ledger kept in a JSON file. See README.md."""
import json
import os
import sys
from datetime import date


def ledger_path():
    return os.environ.get("LEDGER_FILE", "ledger.json")


def load():
    try:
        with open(ledger_path(), encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return []


def save(entries):
    with open(ledger_path(), "w", encoding="utf-8") as fh:
        json.dump(entries, fh, indent=1)


def add(args):
    if len(args) not in (3, 4):
        sys.exit("usage: python ledger.py add DATE AMOUNT CATEGORY [NOTE]")
    day, amount, category = args[:3]
    date.fromisoformat(day)
    entries = load()
    entries.append({"date": day, "amount": float(amount), "category": category,
                    "note": args[3] if len(args) == 4 else ""})
    save(entries)


def list_entries():
    for e in sorted(load(), key=lambda e: e["date"]):
        note = f"  {e['note']}" if e["note"] else ""
        print(f"{e['date']}  {e['amount']:>10.2f}  {e['category']}{note}")


def report():
    totals = {}
    for e in load():
        totals[e["category"]] = totals.get(e["category"], 0) + e["amount"]
    for category in sorted(totals):
        print(f"{category:<16}{totals[category]:>10.2f}")
    print(f"{'total':<16}{sum(totals.values()):>10.2f}")


def main(argv):
    if not argv:
        sys.exit("usage: python ledger.py add|list|report")
    command, args = argv[0], argv[1:]
    if command == "add":
        add(args)
    elif command == "list":
        list_entries()
    elif command == "report":
        report()
    else:
        sys.exit(f"unknown command: {command}")


if __name__ == "__main__":
    main(sys.argv[1:])
