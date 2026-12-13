import shutil
import tempfile
import unittest
from pathlib import Path

from shop.stock import Stock, UnknownProduct

SAMPLE = Path(__file__).resolve().parent.parent / "sample.db"


class TestRules(unittest.TestCase):
    def test_restock_needs_a_positive_count(self):
        with self.assertRaises(ValueError):
            Stock(":memory:").restock("SKU-001", 0)


@unittest.skipUnless(SAMPLE.exists(), "sample.db is not built")
class TestWithSample(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = shutil.copy(SAMPLE, self.dir.name)
        self.stock = Stock(self.path)

    def tearDown(self):
        self.stock.close()
        self.dir.cleanup()

    def test_get(self):
        self.assertEqual(self.stock.get("SKU-001")["name"], "Šampon za kosu 250 ml")

    def test_unknown_product(self):
        with self.assertRaises(UnknownProduct):
            self.stock.get("SKU-999")

    def test_restock_is_kept(self):
        self.assertEqual(self.stock.restock("SKU-003", 5), 12)
        self.stock.close()
        self.stock = Stock(self.path)
        self.assertEqual(self.stock.get("SKU-003")["count"], 12)

    def test_low_includes_the_reorder_level(self):
        self.assertEqual([p["sku"] for p in self.stock.low()], ["SKU-004", "SKU-002", "SKU-005"])

    def test_selling(self):
        self.assertEqual(self.stock.sell("SKU-006", 15), 25)

    def test_cannot_sell_more_than_there_is(self):
        with self.assertRaises(ValueError):
            self.stock.sell("SKU-002", 4)
        self.assertEqual(self.stock.get("SKU-002")["count"], 3)


if __name__ == "__main__":
    unittest.main()
