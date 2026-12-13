from depot.convert import find, get, setting
from kit2 import events, store


class NotEnough(Exception):
    pass


def level(product):
    s = get("stock", product)
    return s["count"] if s else 0


def receive(product, count):
    """Returns True if the product had no stock record before."""
    new = store.put("stock", {"id": product, "count": level(product) + count}) is None
    events.emit(events.Event("received", dict(product=product, count=count, new=new)))
    return new


def take(product, count):
    left = level(product) - count
    if left < 0:
        raise NotEnough(f"{product}: {level(product)} left")
    store.put("stock", {"id": product, "count": left})
    if left <= int(setting("low_stock") or 3):
        events.emit(events.Event("low", dict(product=product, left=left)))
    return left


def low():
    """Ids of the products that are running out, in the order of the table."""
    limit = int(setting("low_stock") or 3)
    return [s["id"] for s in find("stock") if s["count"] <= limit]
