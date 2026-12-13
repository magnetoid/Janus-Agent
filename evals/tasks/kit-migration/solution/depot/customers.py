from depot.convert import cut, find, get, to_day
from kit2 import store, text


def by_email(email):
    """The first customer that was added with this address, or None."""
    found = find("customers", email=email.lower())
    return found[0]["id"] if found else None


def card(customer):
    c = get("customers", customer)
    if c is None:
        return "unknown customer"
    since = to_day(c["since"])
    return f"{cut(c['name'], 16)} ({since.year if since else 'no date'})"


def handle(customer):
    return "c_" + text.slug(get("customers", customer)["name"], "_")


def move(customer, city):
    c = get("customers", customer)
    if not c:
        return False
    c["city"] = city
    return store.put("customers", c) is not None


def cities():
    seen = []
    for c in find("customers"):
        if c["city"] not in seen:
            seen.append(c["city"])
    return seen
