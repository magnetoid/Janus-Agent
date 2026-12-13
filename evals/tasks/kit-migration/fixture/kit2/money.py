"""Amounts are whole cents."""
from fractions import Fraction
from math import floor


def parse(text):
    return int(round(Fraction(text.replace(",", ".")) * 100))


def fmt(cents, unit=True):
    sign = "-" if cents < 0 else ""
    return f"{sign}{abs(cents) // 100}.{abs(cents) % 100:02d}" + (" EUR" if unit else "")


def share(cents, rate):
    """``rate`` (0.2 is a fifth) of the amount, half a cent rounded up."""
    return floor(cents * Fraction(str(rate)) + Fraction(1, 2))
