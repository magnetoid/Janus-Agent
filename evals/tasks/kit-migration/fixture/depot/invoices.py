from datetime import timedelta

from depot import orders
from kit1 import dates, money, store
from kit1.conf import conf


def due(order):
    """The day an order must be paid, as text, or "" if its date is no date."""
    day = dates.parse(store.get("orders", order)["date"])
    if day is None:
        return ""
    return (day + timedelta(days=int(conf("pay_days") or 14))).isoformat()


def reminder(order, today):
    """The fee for a late payment, in euros: 2% for each full week, 0.0 if it isn't late."""
    last = dates.parse(due(order))
    now = dates.parse(today)
    if last is None or now is None or now <= last:
        return 0.0
    return money.percent(orders.total(order), 2 * (dates.days(last, now) // 7))


def lines(order):
    out = [f"{x['qty']:>3} x {x['product']:<6}{money.fmt(money.parse(x['price'])):>9}" for x in orders.lines(order)]
    return out + [f"total {money.fmt(orders.total(order)):>18}"]
