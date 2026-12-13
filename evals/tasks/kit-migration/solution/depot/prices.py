from depot.convert import euros, find, get, percent, setting, show
from kit2 import store


def unit_price(product):
    """In euros, or None for an unknown product."""
    p = get("products", product)
    return euros(p["price"]) if p else None


def with_tax(product):
    price = unit_price(product)
    if price is None:
        return None
    return round(price + percent(price, float(setting("vat") or 20)), 2)


def price_list():
    return [f"{p['name']}: {show(euros(p['price']))}" for p in find("products")]


def raise_prices(rate):
    """Raises every price by ``rate`` percent; returns the sum of the increases."""
    added = 0
    for p in find("products"):
        old = euros(p["price"])
        more = percent(old, rate)
        added += more
        store.put("products", {**p, "price": show(old + more)})
    return round(added, 2)
