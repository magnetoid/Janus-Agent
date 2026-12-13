from depot.convert import cut, find, get, plural, setting
from kit2 import text


def shelf(product):
    p = get("products", product)
    width = int(setting("label_width") or 14)
    return [cut(p["name"], width), p["id"].upper().rjust(width)]


def file_name(product):
    return text.slug(get("products", product)["name"], "_") + ".png"


def all_files():
    return sorted(file_name(p["id"]) for p in find("products"))


def box(product, count):
    return f"{cut(get('products', product)['name'], 10)} - {plural(count, 'box')}"
