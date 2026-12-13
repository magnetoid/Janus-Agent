from depot.convert import find, get, plural, to_day
from kit2 import dates, text


def of(product):
    """Names of the suppliers of a product, in the order they were added."""
    return [get("suppliers", o["supplier"])["name"] for o in find("offers", product=product)
            if get("suppliers", o["supplier"])]


def cheapest(product):
    """The supplier with the lowest price; of equal ones, the one added first."""
    offers = find("offers", product=product)
    if not offers:
        return None
    return min(offers, key=lambda o: float(o["price"]))["supplier"]


def quiet(today, days=30):
    """Suppliers without a delivery for more than ``days`` days. One without a date counts as quiet."""
    out = []
    for s in find("suppliers"):
        last = to_day(s["last_delivery"])
        if last is None or abs(dates.days(last, to_day(today))) > days:
            out.append(s["id"])
    return out


def line(supplier):
    offers = find("offers", supplier=supplier)
    return f"{text.slug(supplier, '_')}: {plural(len(offers), 'offer')}"
