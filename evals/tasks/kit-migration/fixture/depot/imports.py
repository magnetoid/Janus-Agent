from kit1 import dates, events, money, store, text


def products(lines):
    """Reads "name;price;category" lines. Returns (added, replaced, skipped)."""
    added = replaced = skipped = 0
    for line in lines:
        name, _, rest = line.partition(";")
        price, _, category = rest.partition(";")
        try:
            price = money.fmt(money.parse(price))
        except ValueError:
            skipped += 1
            continue
        if store.put("products", {"id": text.slug(name), "name": name, "price": price, "category": category}):
            added += 1
        else:
            replaced += 1
    events.emit("import", added=added, replaced=replaced, skipped=skipped)
    return added, replaced, skipped


def holidays(days):
    """Adds the texts that are dates; returns those that aren't."""
    bad = []
    for day in days:
        if dates.parse(day):
            store.put("holidays", {"id": day})
        else:
            bad.append(day)
    return bad
