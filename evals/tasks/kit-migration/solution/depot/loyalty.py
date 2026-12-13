from depot import orders
from depot.convert import find, setting, to_day, weekday


def points(customer):
    """One point for each full ten euros of a closed order; twice as many when
    the "double" setting names the weekday (1 is Sunday, 7 is Saturday)."""
    out = 0
    for o in find("orders", customer=customer, status="closed"):
        earned = int(orders.total(o["id"]) // 10)
        day = to_day(o["date"])
        if day and setting("double") == str(weekday(day)):
            earned *= 2
        out += earned
    return out


def level(customer):
    """"bonus_start" may be 0: then everybody starts at silver."""
    start = setting("bonus_start")
    if not start:
        return "none"
    return "gold" if points(customer) >= int(start) + 10 else "silver" if points(customer) >= int(start) else "none"


def ranking():
    return sorted((c["id"] for c in find("customers")), key=points, reverse=True)
