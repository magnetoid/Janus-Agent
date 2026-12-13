from datetime import date


class BadDate(Exception):
    pass


def parse(text):
    """The date; raises BadDate if the text isn't one."""
    try:
        return date.fromisoformat(text)
    except (TypeError, ValueError):
        raise BadDate(text) from None


def days(a, b):
    """Days from a to b: negative when b is before a."""
    return (b - a).days


def weekday(day):
    """0 is Monday, 6 is Sunday."""
    return day.weekday()
