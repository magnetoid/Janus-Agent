"""Tables of records (dicts with an "id"), in memory."""
_tables = {}


def load(tables):
    _tables.clear()
    _tables.update({name: [dict(r) for r in rows] for name, rows in tables.items()})


def find(table, **where):
    """A list of the matching records, in the order they were added."""
    return [dict(r) for r in _tables.get(table, []) if all(r.get(k) == v for k, v in where.items())]


def get(table, id):
    """The record, or None."""
    found = find(table, id=id)
    return found[0] if found else None


def put(table, record):
    """Adds the record, or replaces the one with its id. Returns True if it was new."""
    rows = _tables.setdefault(table, [])
    for i, r in enumerate(rows):
        if r["id"] == record["id"]:
            rows[i] = dict(record)
            return False
    rows.append(dict(record))
    return True
