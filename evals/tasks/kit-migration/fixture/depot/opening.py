from datetime import timedelta

from kit1 import dates, store
from kit1.conf import conf

NAMES = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]


def day_name(day):
    d = dates.parse(day)
    return NAMES[dates.weekday(d) - 1] if d else "?"


def is_open(day):
    d = dates.parse(day)
    if d is None or store.get("holidays", day):
        return False
    if dates.weekday(d) == 7:
        return conf("saturdays") == "True"
    return dates.weekday(d) != 1


def next_open(day):
    d = dates.parse(day)
    while not is_open(d.isoformat()):
        d += timedelta(days=1)
    return d.isoformat()
