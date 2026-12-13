"""A log of what happened, newest last."""
log = []


def emit(name, **data):
    log.append((name, data))
