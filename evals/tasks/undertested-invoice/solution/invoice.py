"""Price an invoice as RULES.md says. All amounts are whole cents."""
from decimal import Decimal, InvalidOperation
from fractions import Fraction

RATES = {"standard": 20, "reduced": 10}


def _round(value):
    """To a whole cent, half up (values are never negative)."""
    return int(Fraction(value) + Fraction(1, 2))


def _qty(raw):
    if isinstance(raw, bool) or not isinstance(raw, (int, str)):
        raise ValueError(f"bad qty: {raw!r}")
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise ValueError(f"bad qty: {raw!r}") from None
    if not value.is_finite() or value <= 0:
        raise ValueError(f"bad qty: {raw!r}")
    return Fraction(value)


def _check_coupon(coupon):
    has = [k for k in ("percent", "amount") if coupon.get(k) is not None]
    if len(has) != 1:
        raise ValueError("a coupon has either percent or amount")
    if has == ["percent"] and not 1 <= coupon["percent"] <= 100:
        raise ValueError("percent must be from 1 to 100")
    if has == ["amount"] and coupon["amount"] < 0:
        raise ValueError("amount must not be negative")


def price(invoice):
    if not invoice.get("lines"):
        raise ValueError("no lines")
    subtotal = volume = cards = 0
    goods = []  # [tax, amount after the volume discount]
    for line in invoice["lines"]:
        qty = _qty(line["qty"])
        if line["price"] < 0:
            raise ValueError("negative price")
        amount = _round(qty * line["price"])
        subtotal += amount
        if line["tax"] == "gift_card":
            cards += amount
            continue
        if line["tax"] not in RATES:
            raise ValueError(f"unknown tax: {line['tax']!r}")
        percent = 12 if qty >= 50 else 5 if qty >= 10 else 0
        off = _round(Fraction(amount * percent, 100))
        volume += off
        goods.append([line["tax"], amount - off])

    left = sum(amount for _, amount in goods)
    value = 0
    coupon = invoice.get("coupon")
    if coupon is not None:
        _check_coupon(coupon)
        if not coupon.get("expires") or invoice["date"] <= coupon["expires"]:
            if coupon.get("percent") is not None:
                value = _round(Fraction(left * coupon["percent"], 100))
            else:
                value = min(coupon["amount"], left)
    if value:
        shares = [value * amount // left for _, amount in goods]
        for i in range(value - sum(shares)):
            shares[i] += 1
        for line, share in zip(goods, shares):
            line[1] -= share

    shipping = 0
    if goods:
        shipping = 590 if left - value < 5000 else 0
        if invoice["country"] != "RS":
            shipping += 900
    taxed = {"standard": shipping, "reduced": 0}
    for rate, amount in goods:
        taxed[rate] += amount
    tax = sum(_round(Fraction(amount * RATES[rate], 100)) for rate, amount in taxed.items())
    discount = volume + value
    return {"subtotal": subtotal, "discount": discount, "shipping": shipping, "tax": tax,
            "total": subtotal - discount + shipping + tax}
