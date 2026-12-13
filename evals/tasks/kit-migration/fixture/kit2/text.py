import re


def slug(text, sep="-"):
    """"Blue Cup (L)" gives "blue-cup-l"."""
    return re.sub(r"[^a-z0-9]+", sep, text.lower()).strip(sep)


def cut(text, width, end="…"):
    """At most ``width`` characters, and ``end`` after them if any were left out."""
    return text if len(text) <= width else text[:width] + end


def plural(count, word, many=None):
    """"1 box", "2 boxes" with many="boxes". Without it, adds s, or es after s, x, ch and sh."""
    if count == 1:
        return f"1 {word}"
    return f"{count} {many or word + ('es' if re.search('(s|x|ch|sh)$', word) else 's')}"
