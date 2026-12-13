from depot import stock
from depot.convert import cut, get, plural, setting


def low_stock():
    """The message for the buyers, or None when there is nothing to say."""
    ids = stock.low()
    if not ids or setting("notices") == "False":
        return None
    names = [get("products", i)["name"] if get("products", i) else i for i in ids]
    return f"{plural(len(ids), 'product')} running out: {cut(', '.join(names), 40)}"


def subject(order):
    shop = setting("shop") or "Depot"
    return f"[{shop}] Order {order}"


def footer():
    """The settings are typed in by hand; whatever is set there is shown."""
    return " | ".join(f"{k}: {setting(k)}" for k in ("shop", "phone", "vat", "saturdays") if setting(k))
