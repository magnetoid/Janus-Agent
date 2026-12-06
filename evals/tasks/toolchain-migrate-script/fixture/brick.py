"""brick: a tiny file-building tool. See BRICK.md.

Usage:
    python brick.py TARGET [TARGET ...]
    python brick.py --list
"""
import hashlib
import re
import sys
from pathlib import Path

ACTIONS = ("copy", "concat", "sortlines", "template", "manifest")
KEYWORDS = ("take", "each", "emit", "via", "with")
VAR_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
SLOT_RE = re.compile(r"\[\[([a-z_][a-z0-9_]*)\]\]")
NAME_RE = re.compile(r"^[a-z][a-z0-9-]*$")
ITEM_VARS = ("item", "stem")


class BrickError(Exception):
    pass


class Brick:
    def __init__(self, name, deps, line):
        self.name, self.deps, self.line = name, deps, line
        self.takes, self.each, self.emit, self.via, self.withs = [], None, None, None, []


def expand(text, variables, lineno, allow_item=False):
    def sub(m):
        key = m.group(1)
        if key in variables:
            return variables[key]
        if allow_item and key in ITEM_VARS:
            return m.group(0)
        raise BrickError(f"line {lineno}: unknown variable {{{key}}}")
    return VAR_RE.sub(sub, text)


def parse(text):
    variables, bricks, current = {}, {}, None
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip()
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line[0].isspace():
            current = None
            if line.startswith("let "):
                m = re.match(r"^let ([A-Za-z_][A-Za-z0-9_]*) := (.*)$", line)
                if not m:
                    raise BrickError(f"line {lineno}: expected 'let NAME := VALUE'")
                if m.group(1) in ITEM_VARS:
                    raise BrickError(f"line {lineno}: {{{m.group(1)}}} is reserved")
                variables[m.group(1)] = expand(m.group(2).strip(), variables, lineno)
            elif line.startswith("brick "):
                head, _, deps = line[6:].partition("<-")
                name = head.strip()
                if not NAME_RE.match(name):
                    raise BrickError(f"line {lineno}: bad brick name {name!r}")
                if name in bricks:
                    raise BrickError(f"line {lineno}: brick {name!r} is defined twice")
                dep_list = [d.strip() for d in deps.split(",")] if deps.strip() else []
                if any(not d for d in dep_list):
                    raise BrickError(f"line {lineno}: dependencies are separated by commas")
                current = bricks[name] = Brick(name, dep_list, lineno)
            else:
                raise BrickError(f"line {lineno}: expected 'let' or 'brick', got {line.split()[0]!r}")
            continue
        if current is None:
            raise BrickError(f"line {lineno}: indented line outside a brick")
        word, _, rest = line.strip().partition(" ")
        rest = rest.strip()
        if word not in KEYWORDS:
            raise BrickError(f"line {lineno}: unknown keyword {word!r} (expected one of {', '.join(KEYWORDS)})")
        if not rest:
            raise BrickError(f"line {lineno}: {word} needs a value")
        allow = current.each is not None or word == "each"
        if word == "take":
            current.takes += [expand(t, variables, lineno, allow) for t in rest.split()]
        elif word in ("each", "emit", "via"):
            if getattr(current, word) is not None:
                raise BrickError(f"line {lineno}: brick {current.name!r} has two '{word}' lines")
            if word == "via" and rest not in ACTIONS:
                raise BrickError(f"line {lineno}: unknown action {rest!r} (expected one of {', '.join(ACTIONS)})")
            if word == "each" and (current.takes or current.emit or current.withs):
                raise BrickError(f"line {lineno}: 'each' must be the first line of its brick")
            setattr(current, word, expand(rest, variables, lineno, word != "each" and allow))
        else:
            key, eq, value = rest.partition("=")
            if not eq or not key.strip():
                raise BrickError(f"line {lineno}: expected 'with KEY = VALUE'")
            current.withs.append((key.strip(), expand(value.strip(), variables, lineno, allow)))
    return variables, bricks


def closure(bricks, name, seen=None):
    seen = set() if seen is None else seen
    for d in bricks[name].deps:
        if d not in seen:
            seen.add(d)
            closure(bricks, d, seen)
    return seen


def check(bricks):
    for b in bricks.values():
        for d in b.deps:
            if d not in bricks:
                raise BrickError(f"brick {b.name!r} (line {b.line}) depends on unknown brick {d!r}")
        if b.via and not b.emit:
            raise BrickError(f"brick {b.name!r} (line {b.line}) has 'via' but no 'emit'")
        if b.emit and not b.via:
            raise BrickError(f"brick {b.name!r} (line {b.line}) has 'emit' but no 'via'")
    state = {}

    def visit(name, path):
        if state.get(name) == "done":
            return
        if state.get(name) == "open":
            loop = path[path.index(name):] + [name]
            raise BrickError("dependency cycle: " + " -> ".join(loop))
        state[name] = "open"
        for d in bricks[name].deps:
            visit(d, path + [name])
        state[name] = "done"
    for name in bricks:
        visit(name, [])
    emitters = {}
    for b in bricks.values():
        if b.emit and not b.each:
            if b.emit in emitters:
                raise BrickError(f"bricks {emitters[b.emit]!r} and {b.name!r} both emit {b.emit}")
            emitters[b.emit] = b.name
    for b in bricks.values():
        for t in b.takes:
            maker = emitters.get(t)
            if maker == b.name:
                raise BrickError(f"brick {b.name!r} takes its own emit {t}")
            if maker and maker not in closure(bricks, b.name):
                raise BrickError(f"brick {b.name!r} takes {t}, which brick {maker!r} emits: "
                                 f"add {maker!r} to its '<-' list")


def resolve_takes(patterns):
    files = []
    for p in patterns:
        if any(c in p for c in "*?["):
            found = sorted(m.as_posix() for m in Path(".").glob(p) if m.is_file())
            if not found:
                raise BrickError(f"pattern {p} matches no files")
            files += found
        elif not Path(p).is_file():
            raise BrickError(f"missing input {p} (if a brick emits it, list that brick after '<-')")
        else:
            files.append(p)
    return files


def read(path):
    return Path(path).read_bytes().decode("utf-8")


def perform(b, takes, emit, withs):
    files = resolve_takes(takes)
    if b.via in ("copy", "template") and len(files) != 1:
        raise BrickError(f"brick {b.name!r}: {b.via} needs exactly one input, got {len(files)}")
    if b.via == "copy":
        out = read(files[0])
    elif b.via == "concat":
        parts = [read(f) for f in files]
        out = "".join(p if not p or p.endswith("\n") else p + "\n" for p in parts)
    elif b.via == "sortlines":
        lines = {ln.strip() for f in files for ln in read(f).splitlines()}
        out = "".join(ln + "\n" for ln in sorted(lines) if ln)
    elif b.via == "manifest":
        out = "".join(f"{hashlib.sha256(Path(f).read_bytes()).hexdigest()}  {f}\n" for f in files)
    else:
        values = {}
        for key, value in withs:
            values[key] = read(value[1:]) if value.startswith("@") else value

        def fill(m):
            if m.group(1) not in values:
                raise BrickError(f"brick {b.name!r}: template slot [[{m.group(1)}]] has no 'with' line")
            return values[m.group(1)]
        out = SLOT_RE.sub(fill, read(files[0]))
    target = Path(emit)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(out.encode("utf-8"))
    print(f"brick: {b.name} -> {emit}")


def run(bricks, name, done):
    if name in done:
        return
    for d in bricks[name].deps:
        run(bricks, d, done)
    b = bricks[name]
    if b.each:
        items = sorted(m.as_posix() for m in Path(".").glob(b.each) if m.is_file())
        if not items:
            raise BrickError(f"brick {name!r}: each {b.each} matches no files")
        for item in items:
            iv = {"item": item, "stem": Path(item).stem}
            sub = lambda s: VAR_RE.sub(lambda m: iv.get(m.group(1), m.group(0)), s)  # noqa: E731
            perform(b, [sub(t) for t in b.takes], sub(b.emit), [(k, sub(v)) for k, v in b.withs])
    elif b.via:
        perform(b, b.takes, b.emit, b.withs)
    done.add(name)


def main(argv):
    brickfile = Path("Brickfile")
    if not brickfile.is_file():
        raise BrickError("no Brickfile in the current directory")
    _, bricks = parse(read(brickfile))
    check(bricks)
    if argv == ["--list"]:
        for name, b in bricks.items():
            print(f"{name}  <- {', '.join(b.deps)}" if b.deps else name)
        return
    if not argv or any(a.startswith("-") for a in argv):
        raise BrickError("usage: python brick.py TARGET [TARGET ...] | --list")
    for name in argv:
        if name not in bricks:
            raise BrickError(f"no brick named {name!r} (try --list)")
    done = set()
    for name in argv:
        run(bricks, name, done)


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except BrickError as exc:
        print(f"brick: error: {exc}", file=sys.stderr)
        sys.exit(1)
