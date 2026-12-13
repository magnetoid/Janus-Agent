from depot import orders
from kit1 import dates, store
from kit1.conf import conf


def points(customer):
    """One point for each full ten euros of a closed order; twice as many when
    the "double" setting names the weekday (1 is Sunday, 7 is Saturday)."""
    out = 0
    for o in store.find("orders", customer=customer, status="closed"):
        earned = int(orders.total(o["id"]) // 10)
        day = dates.parse(o["date"])
        if day and conf("double") == str(dates.weekday(day)):
            earned *= 2
        out += earned
    return out


def level(customer):
    """"bonus_start" may be 0: then everybody starts at silver."""
    start = conf("bonus_start")
    if not start:
        return "none"
    return "gold" if points(customer) >= int(start) + 10 else "silver" if points(customer) >= int(start) else "none"


def ranking():
    return sorted((c["id"] for c in store.find("customers")), key=points, reverse=True)
