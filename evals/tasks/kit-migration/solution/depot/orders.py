from depot import prices, stock
from depot.convert import euros, find, get, plural, show
from kit2 import events, store


def lines(order):
    return find("lines", order=order)


def total(order):
    """In euros, without tax."""
    return round(sum(euros(x["price"]) * x["qty"] for x in lines(order)), 2)


def summary(order):
    found = lines(order)
    if not found:
        return f"{order}: empty"
    return f"{order}: {plural(len(found), 'line')}, {show(total(order))}"


def place(order, customer, day, wanted):
    """``wanted`` is a dict of product ids and counts. Returns the total."""
    for n, (product, qty) in enumerate(wanted.items(), 1):
        stock.take(product, qty)
        price = show(prices.unit_price(product))
        store.put("lines", {"id": f"{order}-{n}", "order": order, "product": product, "qty": qty, "price": price})
    store.put("orders", {"id": order, "customer": customer, "date": day, "status": "open"})
    events.emit(events.Event("placed", dict(order=order, total=total(order))))
    return total(order)


def open_orders():
    return [o["id"] for o in find("orders", status="open")]


def close(order):
    o = get("orders", order)
    if o is None or o["status"] != "open":
        return False
    store.put("orders", {**o, "status": "closed"})
    return True
