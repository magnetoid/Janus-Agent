import json
import unittest
from pathlib import Path

from depot import invoices, orders, prices, reports, search, setup, stock

DATA = json.loads(Path(__file__).with_name("data.json").read_text(encoding="utf-8"))


class TestDepot(unittest.TestCase):
    def setUp(self):
        setup.start(DATA["tables"], DATA["settings"])

    def test_prices(self):
        self.assertEqual(prices.unit_price("cup"), 4.5)
        self.assertEqual(prices.with_tax("cup"), 5.4)
        self.assertEqual(prices.price_list()[0], "Blue cup: 4.50")

    def test_orders(self):
        self.assertEqual(orders.total("o1"), 21.5)
        self.assertEqual(orders.summary("o1"), "o1: 2 lines, 21.50")

    def test_placing_an_order(self):
        self.assertEqual(orders.place("o9", "c1", "2026-03-04", {"cup": 2}), 9.0)
        self.assertEqual(stock.level("cup"), 6)
        self.assertEqual(setup.history()[-1], ("placed", {"order": "o9", "total": 9.0}))

    def test_invoices(self):
        self.assertEqual(invoices.due("o1"), "2026-03-16")

    def test_reports(self):
        self.assertEqual(reports.by_day(), {"2026-03-02": 21.5})

    def test_search(self):
        self.assertEqual(search.products("blue"), ["cup"])


if __name__ == "__main__":
    unittest.main()
