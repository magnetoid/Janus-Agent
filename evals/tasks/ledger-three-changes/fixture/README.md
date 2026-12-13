# ledger

A small expense ledger, kept in a JSON file.

    python ledger.py add DATE AMOUNT CATEGORY [NOTE]   add an entry (DATE is YYYY-MM-DD)
    python ledger.py list                               every entry, oldest first
    python ledger.py report                             the total per category

The file is `ledger.json` in the current folder, or the one named by the
`LEDGER_FILE` environment variable. A missing file is an empty ledger.

Amounts are in euros and may be negative (a refund).
