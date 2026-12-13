from datetime import date


def parse(text):
    """The date, or None if the text isn't one."""
    try:
        return date.fromisoformat(text)
    except (TypeError, ValueError):
        return None


def days(a, b):
    """How many days lie between a and b, never negative."""
    return abs((b - a).days)


def weekday(day):
    """1 is Sunday, 7 is Saturday."""
    return day.isoweekday() % 7 + 1
