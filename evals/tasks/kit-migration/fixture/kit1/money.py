"""Amounts are floats, in euros."""


def parse(text):
    return round(float(text.replace(",", ".")), 2)


def fmt(amount):
    return f"{amount:.2f}"


def percent(amount, rate):
    """``rate`` percent of the amount, half a cent rounded up."""
    return int(round(amount * 100) * rate / 100 + 0.5) / 100
