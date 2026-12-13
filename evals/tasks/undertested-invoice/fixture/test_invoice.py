import unittest

from invoice import price


def invoice(*lines, **extra):
    return {"date": "2026-03-01", "country": "RS", "lines": list(lines), **extra}


def line(qty, price, tax="standard"):
    return {"qty": qty, "price": price, "tax": tax}


class TestPrice(unittest.TestCase):
    def test_one_line(self):
        self.assertEqual(price(invoice(line(2, 1250))),
                         {"subtotal": 2500, "discount": 0, "shipping": 590, "tax": 618, "total": 3708})

    def test_free_shipping(self):
        self.assertEqual(price(invoice(line(1, 5000)))["shipping"], 0)

    def test_volume_discount(self):
        self.assertEqual(price(invoice(line(10, 1000)))["discount"], 500)

    def test_percent_coupon(self):
        got = price(invoice(line(1, 10000), coupon={"code": "SPRING", "percent": 10}))
        self.assertEqual(got, {"subtotal": 10000, "discount": 1000, "shipping": 0, "tax": 1800, "total": 10800})

    def test_reduced_tax(self):
        self.assertEqual(price(invoice(line(1, 10000, "reduced")))["tax"], 1000)

    def test_no_lines(self):
        with self.assertRaises(ValueError):
            price(invoice())


if __name__ == "__main__":
    unittest.main()
