from kit1 import store, text
from kit1.conf import conf


def shelf(product):
    p = store.get("products", product)
    width = int(conf("label_width") or 14)
    return [text.cut(p["name"], width), p["id"].upper().rjust(width)]


def file_name(product):
    return text.slug(store.get("products", product)["name"]) + ".png"


def all_files():
    return sorted(file_name(p["id"]) for p in store.find("products"))


def box(product, count):
    return f"{text.cut(store.get('products', product)['name'], 10)} - {text.plural(count, 'box')}"
