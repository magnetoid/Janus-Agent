# shop

Stock keeping for a small shop, in an SQLite file (`shop.db`, or the file named
by `SHOP_DB`).

    python -m shop show SKU            the product and how many there are
    python -m shop restock SKU COUNT   add COUNT pieces
    python -m shop low                 products that need ordering: at or below
                                       their reorder level, fewest left first

## Tests

    python tools/build_sample.py       builds sample.db from data/products.csv
    python -m unittest discover -v     runs the tests

The tests copy `sample.db`, so they never change it. It is not in version
control: build it once after checking out.
