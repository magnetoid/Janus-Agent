from kit1 import dates, events, money, store


def problem(code, today):
    """Why a coupon can't be used, or ""."""
    c = store.get("coupons", code.upper())
    if not c:
        return "unknown"
    until = dates.parse(c.get("until"))
    if until and dates.parse(today) > until:
        return f"expired {dates.days(dates.parse(today), until)} days ago"
    return ""


def discount(code, amount, today):
    """What the coupon takes off an amount, both in euros."""
    if problem(code, today):
        events.emit("refused", code=code, amount=amount)
        return 0.0
    c = store.get("coupons", code.upper())
    off = money.percent(amount, c["percent"]) if "percent" in c else money.parse(c["amount"])
    events.emit("coupon", code=code, off=min(off, amount))
    return min(off, amount)
