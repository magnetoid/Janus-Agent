from kit1 import events, store
from kit1.conf import conf


class NotEnough(Exception):
    pass


def level(product):
    s = store.get("stock", product)
    return s["count"] if s else 0


def receive(product, count):
    """Returns True if the product had no stock record before."""
    new = store.put("stock", {"id": product, "count": level(product) + count})
    events.emit("received", product=product, count=count, new=new)
    return new


def take(product, count):
    left = level(product) - count
    if left < 0:
        raise NotEnough(f"{product}: {level(product)} left")
    store.put("stock", {"id": product, "count": left})
    if left <= int(conf("low_stock") or 3):
        events.emit("low", product=product, left=left)
    return left


def low():
    """Ids of the products that are running out, in the order of the table."""
    limit = int(conf("low_stock") or 3)
    return [s["id"] for s in store.find("stock") if s["count"] <= limit]
