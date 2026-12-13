"""A spreadsheet engine. See SPEC.md; the section numbers below are its."""
import re
from fractions import Fraction
from math import floor

MAX_ROW = 9999


class SheetError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code

    def __eq__(self, other):
        return isinstance(other, SheetError) and other.code == self.code

    def __hash__(self):
        return hash(self.code)

    def __repr__(self):
        return f"SheetError({self.code!r})"


# ---------------------------------------------------------------- 1. values

NUMBER = re.compile(r"([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)(%?)")
NAME = re.compile(r"\$?([A-Za-z]{1,2})\$?([1-9]\d{0,3})")


def read_number(text):
    m = NUMBER.fullmatch(text.strip(" "))
    if not m:
        return None
    return Fraction(m[1]) / (100 if m[2] else 1)


def read_typed(text):
    """What a typed cell that is not a formula holds."""
    if text == "":
        return None
    if text.startswith("'"):
        return text[1:]
    if text.lower() in ("true", "false"):
        return text.lower() == "true"
    number = read_number(text)
    return text if number is None else number


def column(letters):
    n = 0
    for c in letters.upper():
        n = n * 26 + ord(c) - 64
    return n


def cell(name):
    m = NAME.fullmatch(name) if isinstance(name, str) and "$" not in name else None
    if not m:
        raise ValueError(f"bad cell name: {name!r}")
    return int(m[2]), column(m[1])


def kind(v):
    if v is None:
        return "empty"
    if isinstance(v, bool):
        return "logical"
    return "text" if isinstance(v, str) else "number"


# ----------------------------------------------------------- 3. conversions

def number(v):
    if v is None:
        return Fraction(0)
    if isinstance(v, str):
        v = read_number(v)
        if v is None:
            raise SheetError("#VALUE!")
    return Fraction(v)


def logical(v):
    if isinstance(v, str):
        if v.lower() in ("true", "false"):
            return v.lower() == "true"
        raise SheetError("#VALUE!")
    return bool(v)


def round_half_away(x, places):
    scale = Fraction(10) ** places
    whole = floor(abs(x) * scale + Fraction(1, 2))
    return (-whole if x < 0 else whole) / scale


def text(v):
    if v is None:
        return ""
    if isinstance(v, SheetError):
        return v.code
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, str):
        return v
    units = int(round_half_away(Fraction(v), 10) * 10**10)
    whole, part = divmod(abs(units), 10**10)
    out = f"{whole}.{part:010d}".rstrip("0").rstrip(".")
    return "-" + out if units < 0 else out


# -------------------------------------------------------------- 2. formulas

TOKEN = re.compile(r"""
    (?P<num>(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)
  | (?P<str>"(?:[^"]|"")*")
  | (?P<ref>\$?[A-Za-z]{1,2}\$?[1-9]\d{0,3}(?![A-Za-z0-9_.$]))
  | (?P<bad>\#REF!)
  | (?P<name>[A-Za-z_][A-Za-z0-9_.]*)
  | (?P<op><>|<=|>=|[-+*/^&=<>%(),:])
""", re.X)


class Parser:
    """Turns a formula into nested tuples; ``refs`` lists its cell names and ranges
    as (start, end, first corner, last corner or None) in the text."""

    def __init__(self, source):
        self.source, self.tokens, self.at, self.refs = source, [], 0, []
        pos = 1
        while True:
            while pos < len(source) and source[pos] == " ":
                pos += 1
            if pos == len(source):
                break
            m = TOKEN.match(source, pos)
            if not m:
                raise SheetError("#PARSE!")
            self.tokens.append((m.lastgroup, m.group(), pos, m.end()))
            pos = m.end()
        self.tokens.append(("end", "", pos, pos))

    def parse(self):
        node = self.binary(0)
        if self.tokens[self.at][0] != "end":
            raise SheetError("#PARSE!")
        return node

    LEVELS = [("=", "<>", "<", ">", "<=", ">="), ("&",), ("+", "-"), ("*", "/"), ("^",)]

    def is_op(self, *ops):
        group, value = self.tokens[self.at][:2]
        return group == "op" and value in ops

    def binary(self, level):
        if level == len(self.LEVELS):
            return self.percent()
        left = self.binary(level + 1)
        while self.is_op(*self.LEVELS[level]):
            op = self.tokens[self.at][1]
            self.at += 1
            left = ("op", op, left, self.binary(level + 1))
        return left

    def percent(self):
        node = self.unary()
        while self.is_op("%"):
            self.at += 1
            node = ("percent", node)
        return node

    def unary(self):
        if self.is_op("-", "+"):
            op = self.tokens[self.at][1]
            self.at += 1
            return ("sign", op, self.unary())
        return self.primary()

    def expect(self, op):
        if not self.is_op(op):
            raise SheetError("#PARSE!")
        self.at += 1

    def primary(self):
        group, value, start, end = self.tokens[self.at]
        self.at += 1
        if group == "num":
            return ("value", Fraction(value))
        if group == "str":
            return ("value", value[1:-1].replace('""', '"'))
        if group == "bad":
            return ("error", "#REF!")
        if group == "op" and value == "(":
            node = self.binary(0)
            self.expect(")")
            return node
        if group in ("ref", "name") and self.is_op("("):
            return self.call(value.upper())
        if group == "name":
            if value.upper() in ("TRUE", "FALSE"):
                return ("value", value.upper() == "TRUE")
            return ("error", "#NAME?")
        if group != "ref":
            raise SheetError("#PARSE!")
        if not self.is_op(":"):
            self.refs.append((start, end, value, None))
            return ("cell", cell(value.replace("$", "")))
        self.at += 1
        group, other, _, end = self.tokens[self.at]
        if group != "ref":
            raise SheetError("#PARSE!")
        self.at += 1
        self.refs.append((start, end, value, other))
        (r1, c1), (r2, c2) = cell(value.replace("$", "")), cell(other.replace("$", ""))
        return ("range", min(r1, r2), min(c1, c2), max(r1, r2), max(c1, c2))

    def call(self, name):
        self.expect("(")
        args = []
        if not self.is_op(")"):
            args.append(self.binary(0))
            while self.is_op(","):
                self.at += 1
                args.append(self.binary(0))
        self.expect(")")
        return ("call", name, args)


def depends_on(node, out):
    if node[0] == "cell":
        out.add(node[1])
    elif node[0] == "range":
        _, r1, c1, r2, c2 = node
        out.update((r, c) for r in range(r1, r2 + 1) for c in range(c1, c2 + 1))
    elif node[0] == "call":
        for a in node[2]:
            depends_on(a, out)
    else:
        for a in node[1:]:
            if isinstance(a, tuple):
                depends_on(a, out)
    return out


# ------------------------------------------------------------- 4. operators

ORDER = {"number": 0, "text": 1, "logical": 2}


def order(a, b):
    """-1, 0 or 1."""
    if a is None and b is None:
        return 0
    blank = {"number": 0, "text": "", "logical": False}
    a = blank[kind(b)] if a is None else a
    b = blank[kind(a)] if b is None else b
    ka, kb = kind(a), kind(b)
    if ka != kb:
        a, b = ORDER[ka], ORDER[kb]
    elif ka == "text":
        a, b = a.lower(), b.lower()
    return (a > b) - (a < b)


def holds(op, a, b):
    o = order(a, b)
    return {"=": o == 0, "<>": o != 0, "<": o < 0, ">": o > 0, "<=": o <= 0, ">=": o >= 0}[op]


def operate(op, a, b):
    if op in ("=", "<>", "<", ">", "<=", ">="):
        return holds(op, a, b)
    if op == "&":
        return text(a) + text(b)
    a, b = number(a), number(b)
    if op == "+":
        return a + b
    if op == "-":
        return a - b
    if op == "*":
        return a * b
    if op == "/":
        if b == 0:
            raise SheetError("#DIV/0!")
        return a / b
    if b.denominator != 1 or abs(b) > 1000 or (a == 0 and b == 0):
        raise SheetError("#NUM!")
    if a == 0 and b < 0:
        raise SheetError("#DIV/0!")
    return a ** int(b)


# -------------------------------------------------------- 5 and 6. functions

def condition(v):
    """A SUMIF condition as a test of one cell's value."""
    op = "="
    if isinstance(v, str):
        m = re.match(r"<>|<=|>=|=|<|>", v)
        if m:
            op, v = m[0], v[m.end():]
        v = read_typed(v)

    def test(x):
        if isinstance(x, SheetError):
            return False
        if x is None or kind(x) != kind(v):
            return op == "<>"
        return holds(op, x, v)
    return test


def f_round(x, n=0):
    return round_half_away(number(x), int(number(n)))


def f_mod(x, y):
    x, y = number(x), number(y)
    if y == 0:
        raise SheetError("#DIV/0!")
    return x - y * floor(x / y)


def size(n, least=0):
    n = int(number(n))
    if n < least:
        raise SheetError("#VALUE!")
    return n


def f_left(t, n=1):
    return text(t)[:size(n)]


def f_right(t, n=1):
    t, n = text(t), size(n)
    return t[max(0, len(t) - n):]


def f_mid(t, start, n):
    start = size(start, 1)
    return text(t)[start - 1:start - 1 + size(n)]


def f_find(what, t):
    at = text(t).find(text(what))
    if at < 0:
        raise SheetError("#VALUE!")
    return at + 1


def f_substitute(t, old, new):
    return text(t).replace(text(old), text(new)) if text(old) else text(t)


# name: (function, least arguments, most arguments); all take single values
SIMPLE = {
    "NOT": (lambda x: not logical(x), 1, 1),
    "ABS": (lambda x: abs(number(x)), 1, 1),
    "INT": (lambda x: floor(number(x)), 1, 1),
    "MOD": (f_mod, 2, 2),
    "ROUND": (f_round, 1, 2),
    "LEN": (lambda t: len(text(t)), 1, 1),
    "UPPER": (lambda t: text(t).upper(), 1, 1),
    "LOWER": (lambda t: text(t).lower(), 1, 1),
    "TRIM": (lambda t: re.sub(" +", " ", text(t)).strip(" "), 1, 1),
    "LEFT": (f_left, 1, 2),
    "RIGHT": (f_right, 1, 2),
    "MID": (f_mid, 3, 3),
    "FIND": (f_find, 2, 2),
    "SUBSTITUTE": (f_substitute, 3, 3),
}


class Evaluator:
    """Works out one formula; every cell it names already has its value."""

    def __init__(self, values):
        self.values = values

    def value(self, node):
        """A single value; raises SheetError."""
        what = node[0]
        if what == "value":
            return node[1]
        if what == "error":
            raise SheetError(node[1])
        if what == "cell":
            return self.checked(self.values.get(node[1]))
        if what == "range":
            raise SheetError("#VALUE!")
        if what == "op":
            left = self.value(node[2])
            return operate(node[1], left, self.value(node[3]))
        if what == "percent":
            return number(self.value(node[1])) / 100
        if what == "sign":
            v = number(self.value(node[2]))
            return -v if node[1] == "-" else v
        return self.call(node[1], node[2])

    @staticmethod
    def checked(v):
        if isinstance(v, SheetError):
            raise v
        return v

    def attempt(self, node):
        """Like value(), with an error as a value."""
        try:
            return self.value(node)
        except SheetError as err:
            return err

    def grid(self, node):
        if node[0] == "cell":
            (r, c) = node[1]
            node = ("range", r, c, r, c)
        if node[0] != "range":
            self.value(node)
            raise SheetError("#VALUE!")
        _, r1, c1, r2, c2 = node
        return [[self.values.get((r, c)) for c in range(c1, c2 + 1)] for r in range(r1, r2 + 1)]

    def many(self, args):
        """(value, whether it stands in a cell) for functions over many values."""
        for a in args:
            if a[0] in ("cell", "range"):
                for row in self.grid(a):
                    for v in row:
                        yield v, True
            else:
                yield self.attempt(a), False

    def numbers(self, args):
        for v, in_cell in self.many(args):
            self.checked(v)
            if not in_cell:
                yield number(v)
            elif kind(v) == "number":
                yield v

    def call(self, name, args):
        n = len(args)

        def takes(least, most):
            if not least <= n <= most:
                raise SheetError("#VALUE!")

        if name in SIMPLE:
            function, least, most = SIMPLE[name]
            takes(least, most)
            return function(*[self.value(a) for a in args])
        if name in ("SUM", "AVERAGE", "MIN", "MAX"):
            takes(1, n)
            found = list(self.numbers(args))
            if name == "SUM":
                return sum(found, Fraction(0))
            if name == "AVERAGE":
                return operate("/", sum(found, Fraction(0)), len(found))
            return (min if name == "MIN" else max)(found, default=0)
        if name == "COUNT":
            takes(1, n)
            return sum(1 for v, in_cell in self.many(args) if self.counts(v, in_cell))
        if name == "COUNTA":
            takes(1, n)
            return sum(1 for v, _ in self.many(args) if v is not None)
        if name in ("AND", "OR"):
            takes(1, n)
            found = [logical(self.value(a)) for a in args]
            return all(found) if name == "AND" else any(found)
        if name == "IF":
            takes(2, 3)
            if logical(self.value(args[0])):
                return self.value(args[1])
            return self.value(args[2]) if n == 3 else False
        if name == "IFERROR":
            takes(2, 2)
            v = self.attempt(args[0])
            return self.value(args[1]) if isinstance(v, SheetError) else v
        if name == "ISBLANK":
            takes(1, 1)
            return self.attempt(args[0]) is None
        if name in ("SUMIF", "COUNTIF"):
            takes(2, 3 if name == "SUMIF" else 2)
            grid = self.grid(args[0])
            test = condition(self.value(args[1]))
            if name == "COUNTIF":
                return sum(test(v) for row in grid for v in row)
            sums = self.grid(args[2]) if n == 3 else grid
            if (len(sums), len(sums[0])) != (len(grid), len(grid[0])):
                raise SheetError("#VALUE!")
            total = Fraction(0)
            for row, sum_row in zip(grid, sums):
                for v, s in zip(row, sum_row):
                    if test(v) and kind(self.checked(s)) == "number":
                        total += s
            return total
        if name == "VLOOKUP":
            takes(3, 3)
            x, grid, n = self.value(args[0]), self.grid(args[1]), int(number(self.value(args[2])))
            if not 1 <= n <= len(grid[0]):
                raise SheetError("#REF!")
            for row in grid:
                if not isinstance(row[0], SheetError) and order(x, row[0]) == 0:
                    return self.checked(row[n - 1])
            raise SheetError("#VALUE!")
        raise SheetError("#NAME?")

    @staticmethod
    def counts(v, in_cell):
        if isinstance(v, SheetError):
            return False
        if in_cell:
            return kind(v) == "number"
        try:
            number(v)
        except SheetError:
            return False
        return True


# ---------------------------------------------------- 7, 8 and 9. the sheet

class Sheet:
    def __init__(self):
        self._raw = {}
        self._parsed = {}
        self._values = {}

    def set(self, name, typed):
        at = cell(name)
        self._values = {}
        self._parsed.pop(at, None)
        if typed == "":
            self._raw.pop(at, None)
        else:
            self._raw[at] = typed

    def clear(self, name):
        self.set(name, "")

    def raw(self, name):
        return self._raw.get(cell(name), "")

    def show(self, name):
        return text(self.get(name))

    def get(self, name):
        at = cell(name)
        self._work_out(at)
        return self._values.get(at)

    def _formula(self, at):
        """(tree, cells it names) or None for a cell without a formula."""
        if at not in self._parsed:
            raw = self._raw.get(at, "")
            if raw.startswith("="):
                try:
                    tree = Parser(raw).parse()
                except SheetError as err:
                    tree = ("error", err.code)
                self._parsed[at] = (tree, depends_on(tree, set()))
            else:
                self._parsed[at] = None
        return self._parsed[at]

    def _work_out(self, start):
        """Tarjan's strongly connected components, without recursion: a component
        comes out after everything it depends on, and a loop is one component."""
        if start in self._values or start not in self._raw:
            return
        index, low, stack, on_stack = {}, {}, [], set()

        def needs(at):
            formula = self._formula(at)
            return iter([a for a in formula[1] if a in self._raw] if formula else [])

        def enter(at):
            index[at] = low[at] = len(index)
            stack.append(at)
            on_stack.add(at)
            work.append((at, needs(at)))

        work = []
        enter(start)
        while work:
            at, rest = work[-1]
            for other in rest:
                if other in self._values:
                    continue
                if other not in index:
                    enter(other)
                    break
                if other in on_stack:
                    low[at] = min(low[at], index[other])
            else:
                work.pop()
                if work:
                    low[work[-1][0]] = min(low[work[-1][0]], low[at])
                if low[at] == index[at]:
                    loop = []
                    while not loop or loop[-1] != at:
                        loop.append(stack.pop())
                        on_stack.discard(loop[-1])
                    self._settle(loop)

    def _settle(self, loop):
        first = loop[0]
        formula = self._formula(first)
        if len(loop) > 1 or (formula and first in formula[1]):
            for at in loop:
                self._values[at] = SheetError("#CYCLE!")
        elif formula is None:
            self._values[first] = read_typed(self._raw[first])
        else:
            v = Evaluator(self._values).attempt(formula[0])
            self._values[first] = 0 if v is None else v

    # -- rows

    def insert_row(self, n):
        self._shift(n, lambda r: r + 1 if r >= n else r, lambda lo, hi: (lo + (lo >= n), hi + (hi >= n)))

    def delete_row(self, n):
        def corners(lo, hi):
            return (None, None) if lo == hi == n else (lo - (lo > n), hi - (hi >= n))
        self._shift(n, lambda r: None if r == n else r - (r > n), corners)

    def _shift(self, n, move, corners):
        if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= MAX_ROW:
            raise ValueError(f"bad row: {n!r}")
        moved = {}
        for (r, c), raw in self._raw.items():
            to = move(r)
            if to is not None and to <= MAX_ROW:
                moved[to, c] = self._rewrite(raw, move, corners)
        self._raw, self._parsed, self._values = moved, {}, {}

    @staticmethod
    def _rewrite(raw, move, corners):
        if not raw.startswith("="):
            return raw
        try:
            parser = Parser(raw)
            parser.parse()
        except SheetError:
            return raw

        def renamed(name, row):
            return re.sub(r"\d+$", str(row), name)

        for start, end, first, last in reversed(parser.refs):
            row = int(re.search(r"\d+$", first)[0])
            if last is None:
                to = move(row)
                new = "#REF!" if to is None or to > MAX_ROW else renamed(first, to)
            else:
                other = int(re.search(r"\d+$", last)[0])
                lo, hi = corners(min(row, other), max(row, other))
                if lo is None or lo > MAX_ROW:
                    new = "#REF!"
                else:
                    hi = min(hi, MAX_ROW)
                    a, b = (lo, hi) if row <= other else (hi, lo)
                    middle = raw[start + len(first):end - len(last)]
                    new = renamed(first, a) + middle + renamed(last, b)
            raw = raw[:start] + new + raw[end:]
        return raw
