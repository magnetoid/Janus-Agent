"""A log of what happened, newest last."""
from dataclasses import dataclass, field


@dataclass
class Event:
    name: str
    data: dict = field(default_factory=dict)


log = []


def emit(event):
    log.append(event)
