from depot.convert import euros, find, plural
from kit2 import text


def products(words):
    """Ids of the products whose name has all the words."""
    wanted = text.slug(words, "_").split("_")
    return [p["id"] for p in find("products") if all(w in text.slug(p["name"], "_").split("_") for w in wanted)]


def between(low, high):
    """Products by price; both ends are texts such as "2.50" and count."""
    low, high = euros(low), euros(high)
    return [p["id"] for p in find("products") if low <= euros(p["price"]) <= high]


def in_category(category):
    return [p["id"] for p in find("products", category=category)]


def hits(words):
    return plural(len(products(words)), "match")
