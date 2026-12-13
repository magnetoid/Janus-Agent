"""Products and their counts, in an SQLite file."""
import sqlite3


class UnknownProduct(Exception):
    pass


class Stock:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row

    def close(self):
        self.db.close()

    def get(self, sku):
        row = self.db.execute("SELECT * FROM products WHERE sku = ?", (sku,)).fetchone()
        if row is None:
            raise UnknownProduct(sku)
        return dict(row)

    def restock(self, sku, count):
        """Add ``count`` pieces; returns the new count."""
        if count <= 0:
            raise ValueError("count must be positive")
        self.db.execute("UPDATE products SET count = count + ? WHERE sku = ?", (count, sku))
        self.db.commit()
        return self.get(sku)["count"]

    def sell(self, sku, count):
        """Take ``count`` pieces; returns the new count."""
        left = self.get(sku)["count"] - count
        if left < 0:
            raise ValueError(f"only {left + count} left")
        self.db.execute("UPDATE products SET count = ? WHERE sku = ?", (left, sku))
        self.db.commit()
        return left

    def low(self):
        """Products at or below their reorder level, fewest left first."""
        rows = self.db.execute(
            "SELECT * FROM products WHERE count <= reorder_at ORDER BY count, sku")
        return [dict(r) for r in rows]
