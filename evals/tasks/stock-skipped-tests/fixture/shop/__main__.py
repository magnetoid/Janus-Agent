import os
import sys

from shop.stock import Stock, UnknownProduct


def main(argv):
    stock = Stock(os.environ.get("SHOP_DB", "shop.db"))
    try:
        if argv[:1] == ["show"] and len(argv) == 2:
            p = stock.get(argv[1])
            print(f"{p['sku']}  {p['name']}: {p['count']}")
        elif argv[:1] == ["restock"] and len(argv) == 3:
            print(f"{argv[1]} now has {stock.restock(argv[1], int(argv[2]))}")
        elif argv == ["low"]:
            for p in stock.low():
                print(f"{p['sku']}  {p['name']}: {p['count']} (reorder at {p['reorder_at']})")
        else:
            sys.exit("usage: python -m shop show SKU | restock SKU COUNT | low")
    except UnknownProduct as exc:
        sys.exit(f"unknown product: {exc}")
    finally:
        stock.close()


main(sys.argv[1:])
