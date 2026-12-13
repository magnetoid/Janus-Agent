"""Starting the program, and looking at what it did."""
from kit1 import conf, events, store


def start(tables, settings):
    store.load(tables)
    conf.load(settings)
    events.log.clear()


def history():
    """What happened, oldest first: (name, data) pairs."""
    return [(name, dict(data)) for name, data in events.log]
