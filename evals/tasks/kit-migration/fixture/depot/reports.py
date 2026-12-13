from depot import orders
from kit1 import dates, money, store, text


def by_day():
    """{date: total in euros} of the closed orders; orders with a bad date are under "?"."""
    out = {}
    for o in store.find("orders", status="closed"):
        key = o["date"] if dates.parse(o["date"]) else "?"
        out[key] = round(out.get(key, 0) + orders.total(o["id"]), 2)
    return out


def best(count=3):
    """The products sold most. Of equal ones, the one sold first comes first."""
    sold = {}
    for x in store.find("lines"):
        sold[x["product"]] = sold.get(x["product"], 0) + x["qty"]
    return sorted(sold, key=lambda p: -sold[p])[:count]


def table():
    rows = []
    for c in store.find("customers"):
        spent = sum(orders.total(o["id"]) for o in store.find("orders", customer=c["id"]))
        if spent:
            rows.append(f"{text.cut(c['name'], 12):<12} {money.fmt(spent):>9}")
    return "\n".join(rows)


def average():
    """The average order in euros, rounded to cents; 0.0 without orders."""
    found = [orders.total(o["id"]) for o in store.find("orders")]
    return round(sum(found) / len(found), 2) if found else 0.0
