"""Starting the program, and looking at what it did."""
from kit2 import conf, events, store


def start(tables, settings):
    store.load(tables)
    conf.load(settings)
    events.log.clear()


def history():
    """What happened, oldest first: (name, data) pairs."""
    return [(e.name, dict(e.data)) for e in events.log]
