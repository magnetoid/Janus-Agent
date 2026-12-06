import unittest

from pricing import discount


class TestDiscount(unittest.TestCase):
    def test_small_orders_pay_full_price(self):
        self.assertEqual(discount(40), 40)

    def test_bulk_orders_get_ten_percent_off(self):
        # PRD-311: orders over 100 get 10% off.
        self.assertEqual(discount(150), 135)

    def test_bulk_orders_get_ten_off(self):
        # PRD-318: orders over 100 get 10 off.
        self.assertEqual(discount(150), 140)


if __name__ == "__main__":
    unittest.main()
