# Pricing an invoice

`price(invoice)` takes a dict and returns a dict of five whole numbers, all in
cents: `subtotal`, `discount`, `shipping`, `tax` and `total`. It never changes
the dict it is given.

```python
{
    "date": "2026-03-01",
    "country": "RS",
    "lines": [{"qty": 2, "price": 1250, "tax": "standard"}],
    "coupon": {"code": "SPRING", "percent": 10, "expires": "2026-03-31"},
}
```

`coupon` may be missing or `None`. Every rounding below is to a whole cent,
half a cent rounded up, unless the rule says otherwise. Amounts are exact: a
quantity of `"0.1"` is one tenth, not the nearest binary fraction.

## 1. Lines

- `qty` is an int or a string holding a decimal number such as `"1.5"`.
- `price` is the price of one unit, in whole cents.
- A line's amount is `qty x price`, rounded. Each line is rounded on its own.
- `subtotal` is the sum of the line amounts, before any discount.
- `tax` is `"standard"`, `"reduced"` or `"gift_card"`.

## 2. Volume discount

A line with `qty` of 10 or more gets 5% off its amount, and one with 50 or
more gets 12% off. The discount is rounded for each line.

## 3. Coupon

A coupon has either `percent` (a whole number from 1 to 100) or `amount` (in
cents). It applies to what is left of the lines after the volume discount.

- The coupon still works on the day it `expires`, and not after it. An expired
  coupon is ignored. A coupon without `expires` never runs out.
- A `percent` coupon's value is rounded once, on the sum.
- An `amount` coupon is never worth more than that sum.

`discount` is the sum of the volume discounts and the coupon's value.

## 4. Gift cards

A line with `tax` of `"gift_card"` gets no volume discount, is left out of the
sum the coupon applies to, carries no tax, and does not count towards free
shipping. It is part of `subtotal` and `total`.

## 5. Shipping

- 590 when the goods (every line that is not a gift card, after all discounts)
  come to less than 5000, otherwise free.
- Countries other than `"RS"` pay 900 more, also when shipping is otherwise
  free.
- An invoice with gift cards only has no shipping at all, whatever the country.

## 6. Tax

Prices do not include tax. The rate is 20% for standard lines and for
shipping, and 10% for reduced lines.

The coupon's value is shared out over the lines it applies to, in proportion
to their amounts after the volume discount. Each share is rounded **down**;
the cents left over go one each to those lines in invoice order, starting
with the first. A line is taxed on what is left after its share.

Tax is worked out once per rate, on the sum of everything taxed at that rate,
and rounded. `tax` is the sum over the rates.

`total` is `subtotal - discount + shipping + tax`.

## 7. Bad invoices

`price` raises `ValueError` when:

- there are no lines;
- a `qty` is zero, negative or not a number (`"NaN"` and `"Infinity"` are not
  numbers here), or a `price` is negative;
- `tax` is not one of the three values;
- a coupon has both `percent` and `amount`, or neither, or a `percent` outside
  1 to 100, or a negative `amount`. This holds for an expired coupon too.
