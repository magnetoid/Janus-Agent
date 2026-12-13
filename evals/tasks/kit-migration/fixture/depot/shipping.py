from datetime import timedelta

from depot import orders
from kit1 import dates, money
from kit1.conf import conf


def cost(order):
    """In euros. Free from the total in the settings on, if that is set."""
    free_from = conf("free_shipping")
    if free_from and orders.total(order) >= money.parse(free_from):
        return 0.0
    count = sum(x["qty"] for x in orders.lines(order))
    return round(money.parse(conf("shipping") or "4.90") + 0.35 * max(0, count - 1), 2)


def arrives(day, working_days=2):
    """The date, as text: Saturdays and Sundays don't count. "" for a bad date."""
    d = dates.parse(day)
    if d is None:
        return ""
    while working_days:
        d += timedelta(days=1)
        if dates.weekday(d) not in (1, 7):
            working_days -= 1
    return d.isoformat()
