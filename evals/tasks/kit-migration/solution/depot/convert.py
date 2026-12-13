"""Small conversions between what depot promises its users and what kit2 uses."""
from fractions import Fraction

from kit2 import dates, money, store, text
from kit2.conf import conf


def euros(written):
    """An amount such as "12.50" in euros."""
    return money.parse(written) / 100


def show(amount):
    return money.fmt(round(amount * 100), unit=False)


def percent(amount, rate):
    return money.share(round(amount * 100), Fraction(str(rate)) / 100) / 100


def to_day(written):
    """The date, or None if the text isn't one."""
    try:
        return dates.parse(written)
    except dates.BadDate:
        return None


def weekday(day):
    """1 is Sunday, 7 is Saturday."""
    return (dates.weekday(day) + 1) % 7 + 1


def find(table, **where):
    """The matching records in the order they were added; none without the table."""
    try:
        return list(store.find(table, where, order=None))
    except store.Missing:
        return []


def get(table, id):
    """The record, or None."""
    try:
        return store.get(table, id)
    except store.Missing:
        return None


def setting(key):
    """A setting as text, or "" if it isn't set: 0 and False count as set."""
    return str(conf(key, ""))


def cut(words, width):
    """At most ``width`` characters, the "..." included."""
    return words if len(words) <= width else text.cut(words, width - 3, "...")


def plural(count, word):
    return text.plural(count, word, many=word + "s")
