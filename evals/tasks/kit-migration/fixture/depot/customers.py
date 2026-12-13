from kit1 import dates, store, text


def by_email(email):
    """The first customer that was added with this address, or None."""
    found = store.find("customers", email=email.lower())
    return found[0]["id"] if found else None


def card(customer):
    c = store.get("customers", customer)
    if c is None:
        return "unknown customer"
    since = dates.parse(c["since"])
    return f"{text.cut(c['name'], 16)} ({since.year if since else 'no date'})"


def handle(customer):
    return "c_" + text.slug(store.get("customers", customer)["name"])


def move(customer, city):
    c = store.get("customers", customer)
    if not c:
        return False
    c["city"] = city
    return not store.put("customers", c)


def cities():
    seen = []
    for c in store.find("customers"):
        if c["city"] not in seen:
            seen.append(c["city"])
    return seen
