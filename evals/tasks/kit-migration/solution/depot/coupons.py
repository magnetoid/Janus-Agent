from depot.convert import euros, get, percent, to_day
from kit2 import dates, events


def problem(code, today):
    """Why a coupon can't be used, or ""."""
    c = get("coupons", code.upper())
    if not c:
        return "unknown"
    until = to_day(c.get("until"))
    if until and to_day(today) > until:
        return f"expired {dates.days(until, to_day(today))} days ago"
    return ""


def discount(code, amount, today):
    """What the coupon takes off an amount, both in euros."""
    if problem(code, today):
        events.emit(events.Event("refused", dict(code=code, amount=amount)))
        return 0.0
    c = get("coupons", code.upper())
    off = percent(amount, c["percent"]) if "percent" in c else euros(c["amount"])
    events.emit(events.Event("coupon", dict(code=code, off=min(off, amount))))
    return min(off, amount)
