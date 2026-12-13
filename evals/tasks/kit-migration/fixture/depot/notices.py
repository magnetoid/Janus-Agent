from depot import stock
from kit1 import store, text
from kit1.conf import conf


def low_stock():
    """The message for the buyers, or None when there is nothing to say."""
    ids = stock.low()
    if not ids or conf("notices") == "False":
        return None
    names = [store.get("products", i)["name"] if store.get("products", i) else i for i in ids]
    return f"{text.plural(len(ids), 'product')} running out: {text.cut(', '.join(names), 40)}"


def subject(order):
    shop = conf("shop") or "Depot"
    return f"[{shop}] Order {order}"


def footer():
    """The settings are typed in by hand; whatever is set there is shown."""
    return " | ".join(f"{k}: {conf(k)}" for k in ("shop", "phone", "vat", "saturdays") if conf(k))
