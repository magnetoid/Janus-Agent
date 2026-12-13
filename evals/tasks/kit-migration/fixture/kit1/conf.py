"""Settings; every value is a string."""
_values = {}


def load(values):
    _values.clear()
    _values.update({k: str(v) for k, v in values.items()})


def conf(key):
    """The value, or "" if it isn't set."""
    return _values.get(key, "")
