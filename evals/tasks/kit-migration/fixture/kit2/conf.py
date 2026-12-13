"""Settings; values keep their type."""
_values = {}


def load(values):
    _values.clear()
    _values.update(values)


_NONE = object()


def conf(key, default=_NONE):
    """The value. Raises KeyError if it isn't set and no default is given."""
    if key in _values or default is _NONE:
        return _values[key]
    return default
