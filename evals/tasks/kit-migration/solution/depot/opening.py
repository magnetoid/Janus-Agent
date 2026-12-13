from datetime import timedelta

from depot.convert import get, setting, to_day, weekday

NAMES = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]


def day_name(day):
    d = to_day(day)
    return NAMES[weekday(d) - 1] if d else "?"


def is_open(day):
    d = to_day(day)
    if d is None or get("holidays", day):
        return False
    if weekday(d) == 7:
        return setting("saturdays") == "True"
    return weekday(d) != 1


def next_open(day):
    d = to_day(day)
    while not is_open(d.isoformat()):
        d += timedelta(days=1)
    return d.isoformat()
