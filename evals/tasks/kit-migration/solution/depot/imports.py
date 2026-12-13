from depot.convert import euros, show, to_day
from kit2 import events, store, text


def products(lines):
    """Reads "name;price;category" lines. Returns (added, replaced, skipped)."""
    added = replaced = skipped = 0
    for line in lines:
        name, _, rest = line.partition(";")
        price, _, category = rest.partition(";")
        try:
            price = show(euros(price))
        except ValueError:
            skipped += 1
            continue
        if store.put("products", {"id": text.slug(name, "_"), "name": name, "price": price, "category": category}) is None:
            added += 1
        else:
            replaced += 1
    events.emit(events.Event("import", dict(added=added, replaced=replaced, skipped=skipped)))
    return added, replaced, skipped


def holidays(days):
    """Adds the texts that are dates; returns those that aren't."""
    bad = []
    for day in days:
        if to_day(day):
            store.put("holidays", {"id": day})
        else:
            bad.append(day)
    return bad
