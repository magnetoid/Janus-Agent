"""sift: run a pipeline over records. The manual is SIFT.md."""
import csv
import io
import json
import re
import sys
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

TOKEN = re.compile(r"""\s*(?:(?P<num>\d+(?:\.\d+)?)|(?P<str>'[^']*')|(?P<name>[a-z_][a-z0-9_]*)|(?P<op><=|>=|!=|=|<|>|[-+*/(),]))""")
AGGREGATES = ("count", "sum", "min", "max", "first", "last")


class SiftError(Exception):
    pass


def to_num(value):
    if isinstance(value, Decimal) or value is None:
        return value
    try:
        number = Decimal(value.strip())
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def show(value):
    if value is None:
        return ""
    if isinstance(value, Decimal):
        text = format(value, "f")
        return (text.rstrip("0").rstrip(".") if "." in text else text) or "0"
    return value


class Parser:
    """Expressions become functions of (record, state)."""

    def __init__(self, text):
        self.text, self.tokens, pos = text, [], 0
        text = text.rstrip()
        while pos < len(text):
            m = TOKEN.match(text, pos)
            if not m:
                raise SiftError(f"can't read {text[pos:].strip()!r}")
            self.tokens.append((m.lastgroup, m.group(m.lastgroup)))
            pos = m.end()
        self.tokens.append(("end", ""))
        self.at = 0

    def peek(self):
        return self.tokens[self.at]

    def take(self, value=None):
        kind, text = self.tokens[self.at]
        if value is not None and text != value:
            raise SiftError(f"expected {value!r} in {self.text.strip()!r}")
        self.at += 1
        return kind, text

    def whole(self):
        node = self.either()
        if self.peek()[0] != "end":
            raise SiftError(f"unexpected {self.peek()[1]!r} in {self.text.strip()!r}")
        return node

    def either(self):
        left = self.both()
        while self.peek() == ("name", "or"):
            self.take()
            left = (lambda a, b: lambda r, s: truth(a(r, s)) | truth(b(r, s)))(left, self.both())
        return left

    def both(self):
        left = self.negated()
        while self.peek() == ("name", "and"):
            self.take()
            left = (lambda a, b: lambda r, s: truth(a(r, s)) & truth(b(r, s)))(left, self.negated())
        return left

    def negated(self):
        if self.peek() == ("name", "not"):
            self.take()
            inner = self.negated()
            return lambda r, s: not truth(inner(r, s))
        return self.compared()

    def compared(self):
        left = self.added()
        if self.peek()[1] in ("=", "!=", "<", ">", "<=", ">=") and self.peek()[0] == "op":
            op = self.take()[1]
            right = self.added()
            return lambda r, s: compare(op, left(r, s), right(r, s))
        return left

    def added(self):
        left = self.multiplied()
        while self.peek() in (("op", "+"), ("op", "-")):
            op = self.take()[1]
            left = (lambda o, a, b: lambda r, s: arith(o, a(r, s), b(r, s)))(op, left, self.multiplied())
        return left

    def multiplied(self):
        left = self.single()
        while self.peek() in (("op", "*"), ("op", "/")):
            op = self.take()[1]
            left = (lambda o, a, b: lambda r, s: arith(o, a(r, s), b(r, s)))(op, left, self.single())
        return left

    def single(self):
        kind, text = self.take()
        if kind == "num":
            return lambda r, s, v=Decimal(text): v
        if kind == "str":
            return lambda r, s, v=text[1:-1]: v
        if text == "(":
            inner = self.either()
            self.take(")")
            return inner
        if text == "-":
            inner = self.single()
            return lambda r, s: arith("-", Decimal(0), inner(r, s))
        if kind != "name":
            raise SiftError(f"unexpected {text!r} in {self.text.strip()!r}")
        if self.peek()[1] != "(":
            return lambda r, s: field(r, text)
        self.take("(")
        args = []
        while self.peek()[1] != ")":
            args.append(self.either())
            if self.peek()[1] == ",":
                self.take()
        self.take(")")
        return call(text, args)


def field(record, name):
    if name not in record:
        raise SiftError(f"no field {name!r}; there are: {', '.join(record)}")
    return record[name]


def truth(value):
    if isinstance(value, bool):
        return value
    raise SiftError("a condition must be a comparison")


def compare(op, a, b):
    if a is None or b is None:
        same = a is None and b is None
        return same if op == "=" else not same if op == "!=" else False
    if type(a) is not type(b):
        return op == "!="
    return {"=": a == b, "!=": a != b, "<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b}[op]


def arith(op, a, b):
    if a is None or b is None:
        return None
    if isinstance(a, str) and isinstance(b, str) and op == "+":
        return a + b
    if not isinstance(a, Decimal) or not isinstance(b, Decimal):
        raise SiftError(f"can't work out {show(a)!r} {op} {show(b)!r}: use num()")
    if op == "/":
        return None if b == 0 else a / b
    return {"+": a + b, "-": a - b, "*": a * b}[op]


def call(name, args):
    sizes = {"num": 1, "text": 1, "lower": 1, "len": 1, "cut": 3, "round": 2, "if": 3, "or_else": 2,
             "prev": 1, "running": 1, "row": 0}
    if name not in sizes:
        raise SiftError(f"no function {name!r}")
    if len(args) != sizes[name]:
        raise SiftError(f"{name}() takes {sizes[name]} value(s)")
    key = object()  # this use's own memory, for prev() and running()

    def run(r, s):
        if name == "row":
            return Decimal(s["row"])
        if name == "if":
            return args[1](r, s) if truth(args[0](r, s)) else args[2](r, s)
        values = [a(r, s) for a in args]
        a = values[0]
        if name == "prev":
            before, s[key] = s.get(key), a
            return before
        if name == "running":
            s[key] = s.get(key, Decimal(0)) + (a if a is not None else 0)
            return s[key]
        if name == "or_else":
            return values[1] if a is None else a
        if a is None:
            return None
        if name == "num":
            return to_num(a)
        if name == "round":
            return a.quantize(Decimal(1).scaleb(-int(values[1])), ROUND_HALF_UP)
        a = show(a)
        if name == "len":
            return Decimal(len(a))
        if name == "lower":
            return a.lower()
        if name == "cut":
            return a[int(values[1]):int(values[2])]
        return a

    return run


def assignment(text, where):
    name, eq, rest = text.partition("=")
    if not eq or not re.fullmatch(r"[a-z_][a-z0-9_]*", name.strip()):
        raise SiftError(f"{where} needs NAME = VALUE")
    return name.strip(), rest


def names(text):
    return [n.strip() for n in text.split(",") if n.strip()]


def sort_key(value):
    return (isinstance(value, str), value)


def do_sort(records, text):
    for name in reversed(names(text)):
        down = name.startswith("-")
        name = name.lstrip("-")
        known = [r for r in records if field(r, name) is not None]
        empty = [r for r in records if r[name] is None]
        records = sorted(known, key=lambda r: sort_key(r[name]), reverse=down) + empty
    return records


def do_group(records, text):
    keys, colon, parts = text.partition(":")
    keys = names(keys)
    wanted = []
    for part in re.split(r",(?![^()]*\))", parts) if colon else []:
        name, call_text = assignment(part, "group")
        m = re.fullmatch(r"\s*([a-z]+)\((.*)\)\s*", call_text)
        if not m or m[1] not in AGGREGATES:
            raise SiftError(f"group can use only {', '.join(AGGREGATES)}")
        wanted.append((name, m[1], Parser(m[2]).whole() if m[2].strip() else None))
    groups = {}
    for i, r in enumerate(records, 1):
        groups.setdefault(tuple(field(r, k) for k in keys), []).append((r, {"row": i}))
    out = []
    for key, members in groups.items():
        rec = dict(zip(keys, key))
        for name, agg, expr in wanted:
            if expr is None:
                if agg != "count":
                    raise SiftError(f"{agg}() needs a value")
                rec[name] = Decimal(len(members))
                continue
            values = [expr(r, s) for r, s in members]
            known = [v for v in values if v is not None]
            if agg == "count":
                rec[name] = Decimal(len(known))
            elif agg == "first":
                rec[name] = values[0]
            elif agg == "last":
                rec[name] = values[-1]
            elif agg == "sum":
                if any(not isinstance(v, Decimal) for v in known):
                    raise SiftError("sum() adds numbers: use num()")
                rec[name] = sum(known, Decimal(0))
            else:
                rec[name] = {"min": min, "max": max}[agg](known, key=sort_key) if known else None
        out.append(rec)
    return out


def do_join(records, text):
    m = re.fullmatch(r"(\S+)\s+on\s+([a-z_][a-z0-9_]*)", text.strip())
    if not m:
        raise SiftError("join needs FILE on FIELD")
    others, key = read(m[1]), m[2]
    table, extra = {}, []
    for o in others:
        table.setdefault(field(o, key), o)
        extra = [n for n in o if n != key]
    return [{**r, **{n: table.get(field(r, key), {}).get(n) for n in extra}} for r in records]


def read(path):
    with open(path, encoding="utf-8", newline="") as fh:
        if path.endswith(".jsonl"):
            rows = [json.loads(x, parse_float=Decimal, parse_int=Decimal) for x in fh if x.strip()]
            return [{k: v if v is None or isinstance(v, Decimal) else str(v) for k, v in r.items()} for r in rows]
        return [{k: v if v else None for k, v in r.items()} for r in csv.DictReader(fh)]


def write(records, how):
    out = io.StringIO()
    if how == "csv":
        if records:
            w = csv.writer(out, lineterminator="\n")
            w.writerow(records[0])
            w.writerows([show(v) for v in r.values()] for r in records)
    elif how == "jsonl":
        for r in records:
            out.write(json.dumps({k: show(v) if v is not None else None for k, v in r.items()}, ensure_ascii=False) + "\n")
    else:
        raise SiftError(f"can't write {how!r}: csv or jsonl")
    sys.stdout.buffer.write(out.getvalue().encode("utf-8"))


def per_record(records, text):
    node = Parser(text).whole()
    state = {}
    for i, r in enumerate(records, 1):
        state["row"] = i
        yield r, node(r, state)


def run(lines):
    records, how = [], "csv"
    for number, line in enumerate(lines, 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        word, _, rest = line.partition(" ")
        try:
            if word == "from":
                records = [r for path in rest.split() for r in read(path)]
            elif word in ("keep", "drop"):
                records = [r for r, v in list(per_record(records, rest)) if truth(v) is (word == "keep")]
            elif word == "let":
                name, expr = assignment(rest, "let")
                values = list(per_record(records, expr))
                if any(isinstance(v, bool) for _, v in values):
                    raise SiftError("a condition is not a value: use if(CONDITION, A, B)")
                records = [{**r, name: v} for r, v in values]
            elif word == "pick":
                records = [{n: field(r, n) for n in names(rest)} for r in records]
            elif word == "sort":
                records = do_sort(records, rest)
            elif word == "group":
                records = do_group(records, rest)
            elif word == "join":
                records = do_join(records, rest)
            elif word == "limit":
                m = re.fullmatch(r"(\d+)(?:\s+per\s+(.+))?", rest.strip())
                if not m:
                    raise SiftError("limit needs a number")
                seen, kept = {}, []
                for r in records:
                    key = tuple(field(r, n) for n in names(m[2] or ""))
                    seen[key] = seen.get(key, 0) + 1
                    if seen[key] <= int(m[1]):
                        kept.append(r)
                records = kept
            elif word == "to":
                how = rest.strip()
            else:
                raise SiftError(f"no stage {word!r}")
        except (SiftError, OSError, ValueError) as exc:
            sys.exit(f"sift: line {number}: {exc}")
    write(records, how)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python sift.py PIPELINE.sift")
    with open(sys.argv[1], encoding="utf-8") as source:
        run(source.read().splitlines())
