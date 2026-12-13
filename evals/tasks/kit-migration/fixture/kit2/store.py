"""Tables of records (dicts with an "id"), in memory."""
_tables = {}


class Missing(Exception):
    """No such table or record."""


def load(tables):
    _tables.clear()
    _tables.update({name: [dict(r) for r in rows] for name, rows in tables.items()})


def find(table, where=None, order="id"):
    """Yields the matching records, ordered by a field. order=None keeps the
    order in which they were added. Raises Missing if there is no such table."""
    if table not in _tables:
        raise Missing(table)
    rows = [dict(r) for r in _tables[table] if all(r.get(k) == v for k, v in (where or {}).items())]
    if order is not None:
        rows.sort(key=lambda r: r[order])
    return iter(rows)


def get(table, id):
    """The record; raises Missing."""
    for r in find(table, {"id": id}, order=None):
        return r
    raise Missing(f"{table}/{id}")


def put(table, record):
    """Adds the record, or replaces the one with its id. Returns the record it
    replaced, or None."""
    rows = _tables.setdefault(table, [])
    for i, r in enumerate(rows):
        if r["id"] == record["id"]:
            rows[i] = dict(record)
            return r
    rows.append(dict(record))
    return None
