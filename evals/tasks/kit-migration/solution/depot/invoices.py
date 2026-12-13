from datetime import timedelta

from depot import orders
from depot.convert import euros, get, percent, setting, show, to_day
from kit2 import dates


def due(order):
    """The day an order must be paid, as text, or "" if its date is no date."""
    day = to_day(get("orders", order)["date"])
    if day is None:
        return ""
    return (day + timedelta(days=int(setting("pay_days") or 14))).isoformat()


def reminder(order, today):
    """The fee for a late payment, in euros: 2% for each full week, 0.0 if it isn't late."""
    last = to_day(due(order))
    now = to_day(today)
    if last is None or now is None or now <= last:
        return 0.0
    return percent(orders.total(order), 2 * (dates.days(last, now) // 7))


def lines(order):
    out = [f"{x['qty']:>3} x {x['product']:<6}{show(euros(x['price'])):>9}" for x in orders.lines(order)]
    return out + [f"total {show(orders.total(order)):>18}"]
