import re


def slug(text):
    """"Blue Cup (L)" gives "blue_cup_l"."""
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def cut(text, width):
    """At most ``width`` characters, the "..." of a shortened text included."""
    return text if len(text) <= width else text[:width - 3] + "..."


def plural(count, word):
    """"1 box", "2 boxs": just adds an s."""
    return f"{count} {word}" if count == 1 else f"{count} {word}s"
