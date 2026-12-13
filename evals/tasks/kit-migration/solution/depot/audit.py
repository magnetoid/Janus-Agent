from depot.convert import show
from kit2 import events


def count(name):
    return sum(1 for e in events.log if e.name == name)


def last(name):
    """The data of the newest event with this name, or None."""
    for e in reversed(events.log):
        if e.name == name:
            return dict(e.data)
    return None


def discounts():
    """What all coupons took off, as text."""
    return show(sum(e.data["off"] for e in events.log if e.name == "coupon"))


def trail():
    return [f"{e.name}({', '.join(f'{k}={v}' for k, v in e.data.items())})" for e in events.log]
