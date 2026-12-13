from kit1 import dates, store, text


def of(product):
    """Names of the suppliers of a product, in the order they were added."""
    return [store.get("suppliers", o["supplier"])["name"] for o in store.find("offers", product=product)
            if store.get("suppliers", o["supplier"])]


def cheapest(product):
    """The supplier with the lowest price; of equal ones, the one added first."""
    offers = store.find("offers", product=product)
    if not offers:
        return None
    return min(offers, key=lambda o: float(o["price"]))["supplier"]


def quiet(today, days=30):
    """Suppliers without a delivery for more than ``days`` days. One without a date counts as quiet."""
    out = []
    for s in store.find("suppliers"):
        last = dates.parse(s["last_delivery"])
        if last is None or dates.days(dates.parse(today), last) > days:
            out.append(s["id"])
    return out


def line(supplier):
    offers = store.find("offers", supplier=supplier)
    return f"{text.slug(supplier)}: {text.plural(len(offers), 'offer')}"
