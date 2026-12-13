from kit1 import events, money


def count(name):
    return sum(1 for n, _ in events.log if n == name)


def last(name):
    """The data of the newest event with this name, or None."""
    for n, data in reversed(events.log):
        if n == name:
            return dict(data)
    return None


def discounts():
    """What all coupons took off, as text."""
    return money.fmt(sum(data["off"] for n, data in events.log if n == "coupon"))


def trail():
    return [f"{n}({', '.join(f'{k}={v}' for k, v in data.items())})" for n, data in events.log]
