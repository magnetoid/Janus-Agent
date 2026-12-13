from kit1 import money, store
from kit1.conf import conf


def unit_price(product):
    """In euros, or None for an unknown product."""
    p = store.get("products", product)
    return money.parse(p["price"]) if p else None


def with_tax(product):
    price = unit_price(product)
    if price is None:
        return None
    return round(price + money.percent(price, float(conf("vat") or 20)), 2)


def price_list():
    return [f"{p['name']}: {money.fmt(money.parse(p['price']))}" for p in store.find("products")]


def raise_prices(rate):
    """Raises every price by ``rate`` percent; returns the sum of the increases."""
    added = 0
    for p in store.find("products"):
        old = money.parse(p["price"])
        more = money.percent(old, rate)
        added += more
        store.put("products", {**p, "price": money.fmt(old + more)})
    return round(added, 2)
