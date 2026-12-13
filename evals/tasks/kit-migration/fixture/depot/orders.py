from depot import prices, stock
from kit1 import events, money, store, text


def lines(order):
    return store.find("lines", order=order)


def total(order):
    """In euros, without tax."""
    return round(sum(money.parse(x["price"]) * x["qty"] for x in lines(order)), 2)


def summary(order):
    found = lines(order)
    if not found:
        return f"{order}: empty"
    return f"{order}: {text.plural(len(found), 'line')}, {money.fmt(total(order))}"


def place(order, customer, day, wanted):
    """``wanted`` is a dict of product ids and counts. Returns the total."""
    for n, (product, qty) in enumerate(wanted.items(), 1):
        stock.take(product, qty)
        price = money.fmt(prices.unit_price(product))
        store.put("lines", {"id": f"{order}-{n}", "order": order, "product": product, "qty": qty, "price": price})
    store.put("orders", {"id": order, "customer": customer, "date": day, "status": "open"})
    events.emit("placed", order=order, total=total(order))
    return total(order)


def open_orders():
    return [o["id"] for o in store.find("orders", status="open")]


def close(order):
    o = store.get("orders", order)
    if o is None or o["status"] != "open":
        return False
    store.put("orders", {**o, "status": "closed"})
    return True
