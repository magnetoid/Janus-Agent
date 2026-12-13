from kit1 import money, store, text


def products(words):
    """Ids of the products whose name has all the words."""
    wanted = text.slug(words).split("_")
    return [p["id"] for p in store.find("products") if all(w in text.slug(p["name"]).split("_") for w in wanted)]


def between(low, high):
    """Products by price; both ends are texts such as "2.50" and count."""
    low, high = money.parse(low), money.parse(high)
    return [p["id"] for p in store.find("products") if low <= money.parse(p["price"]) <= high]


def in_category(category):
    return [p["id"] for p in store.find("products", category=category)]


def hits(words):
    return text.plural(len(products(words)), "match")
