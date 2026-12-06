"""Stak interpreter: python stack.py <file>. See SPEC.md."""
import re
import sys

WHITESPACE = " \t\r\n"
NUMBER = re.compile(r"-?[0-9]+")
CONTROL = {"if", "else", "then", "begin", "until", "do", "loop"}
RESERVED = CONTROL | {":", ";", '."'}
OPENER_OF = {"then": "if", "else": "if", "until": "begin", "loop": "do"}


class StakError(Exception):
    def __init__(self, line, message, status):
        super().__init__(message)
        self.line, self.message, self.status = line, message, status


def syntax(line, message):
    return StakError(line, message, 2)


def runtime(line, message):
    return StakError(line, message, 1)


# ---------------------------------------------------------------------------
# Lexer
# ---------------------------------------------------------------------------

class Lexer:
    def __init__(self, src):
        self.src = src
        self.pos = 0
        self.line = 1

    def _advance_to(self, end):
        self.line += self.src.count("\n", self.pos, end)
        self.pos = end

    def next_token(self):
        """The next (text, line) outside comments, or None at the end."""
        src = self.src
        while True:
            end = self.pos
            while end < len(src) and src[end] in WHITESPACE:
                end += 1
            self._advance_to(end)
            if self.pos >= len(src):
                return None
            end = self.pos
            while end < len(src) and src[end] not in WHITESPACE:
                end += 1
            text, line = src[self.pos:end], self.line
            self._advance_to(end)
            if text == "\\":
                nl = src.find("\n", self.pos)
                self._advance_to(len(src) if nl < 0 else nl)
                continue
            if text == "(":
                close = src.find(")", self.pos)
                if close < 0:
                    raise syntax(line, "unterminated comment")
                self._advance_to(close + 1)
                continue
            return text, line

    def read_string(self, line):
        """The text of a ." whose token was just read."""
        src = self.src
        if self.pos >= len(src) or src[self.pos] == "\n":
            raise syntax(line, "unterminated string")
        start = self.pos + 1
        quote = src.find('"', start)
        nl = src.find("\n", start)
        if quote < 0 or (0 <= nl < quote):
            raise syntax(line, "unterminated string")
        self._advance_to(quote + 1)
        return src[start:quote]


# ---------------------------------------------------------------------------
# Parser: nodes are tuples
#   ("num", n, line) ("word", name, line) ("str", text, line)
#   ("if", line, then_body, else_body) ("begin", line, body, until_line)
#   ("do", line, body) ("def", name, body, line)
# ---------------------------------------------------------------------------

class Frame:
    def __init__(self, kind, line, body, extra=None):
        self.kind, self.line, self.body, self.extra = kind, line, body, extra
        self.else_body = None


def parse(src):
    lex = Lexer(src)
    top = Frame("top", 0, [])
    frames = [top]
    while True:
        tok = lex.next_token()
        if tok is None:
            break
        text, line = tok
        cur = frames[-1]
        if text == ":":
            if len(frames) > 1:
                raise syntax(line, "nested definition")
            name_tok = lex.next_token()
            if name_tok is None:
                raise syntax(line, "unterminated definition")
            name, name_line = name_tok
            if NUMBER.fullmatch(name) or name in RESERVED:
                raise syntax(name_line, f"invalid name: {name}")
            frames.append(Frame("def", line, [], name))
        elif text == ";":
            if not any(f.kind == "def" for f in frames):
                raise syntax(line, "unexpected ;")
            if cur.kind != "def":
                raise syntax(cur.line, f"unmatched {cur.kind}")
            frames.pop()
            frames[-1].body.append(("def", cur.extra, cur.body, cur.line))
        elif text in ("if", "begin", "do"):
            frames.append(Frame(text, line, []))
        elif text == "else":
            if cur.kind != "if" or cur.else_body is not None:
                raise syntax(line, "unmatched else")
            cur.else_body = []
            cur.extra = cur.body
            cur.body = cur.else_body
        elif text in ("then", "until", "loop"):
            if cur.kind != OPENER_OF[text]:
                raise syntax(line, f"unmatched {text}")
            frames.pop()
            parent = frames[-1].body
            if text == "then":
                if cur.else_body is None:
                    parent.append(("if", cur.line, cur.body, []))
                else:
                    parent.append(("if", cur.line, cur.extra, cur.else_body))
            elif text == "until":
                parent.append(("begin", cur.line, cur.body, line))
            else:
                parent.append(("do", cur.line, cur.body))
        elif text == '."':
            cur.body.append(("str", lex.read_string(line), line))
        elif NUMBER.fullmatch(text):
            cur.body.append(("num", int(text), line))
        else:
            cur.body.append(("word", text, line))
    for frame in reversed(frames[1:]):
        if frame.kind != "def":
            raise syntax(frame.line, f"unmatched {frame.kind}")
    if len(frames) > 1:
        raise syntax(frames[-1].line, "unterminated definition")
    return top.body


# ---------------------------------------------------------------------------
# Runtime
# ---------------------------------------------------------------------------

def _trunc_div(a, b):
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b >= 0) else -q


class Machine:
    def __init__(self, out):
        self.stack = []
        self.words = {}
        self.loops = []
        self.out = out

    def need(self, n, word, line):
        if len(self.stack) < n:
            raise runtime(line, f"stack underflow in {word}")

    def pop(self):
        return self.stack.pop()

    def builtin(self, name, line):
        s = self.stack
        binary = {
            "+": lambda a, b: a + b,
            "-": lambda a, b: a - b,
            "*": lambda a, b: a * b,
            "=": lambda a, b: int(a == b),
            "<>": lambda a, b: int(a != b),
            "<": lambda a, b: int(a < b),
            ">": lambda a, b: int(a > b),
            "<=": lambda a, b: int(a <= b),
            ">=": lambda a, b: int(a >= b),
        }
        if name in binary:
            self.need(2, name, line)
            b = s.pop()
            a = s.pop()
            s.append(binary[name](a, b))
        elif name in ("/", "mod"):
            self.need(2, name, line)
            if s[-1] == 0:
                raise runtime(line, "division by zero")
            b = s.pop()
            a = s.pop()
            q = _trunc_div(a, b)
            s.append(q if name == "/" else a - b * q)
        elif name == "dup":
            self.need(1, name, line)
            s.append(s[-1])
        elif name == "drop":
            self.need(1, name, line)
            s.pop()
        elif name == "swap":
            self.need(2, name, line)
            s[-1], s[-2] = s[-2], s[-1]
        elif name == "over":
            self.need(2, name, line)
            s.append(s[-2])
        elif name == "rot":
            self.need(3, name, line)
            s.append(s.pop(-3))
        elif name == ".":
            self.need(1, name, line)
            self.out.write(f"{s.pop()}\n")
        elif name == "cr":
            self.out.write("\n")
        elif name == ".s":
            self.out.write(" ".join([f"<{len(s)}>"] + [str(v) for v in s]) + "\n")
        elif name == "i":
            if not self.loops:
                raise runtime(line, "i outside loop")
            s.append(self.loops[-1])
        else:
            raise runtime(line, f"unknown word: {name}")

    def run(self, nodes):
        for node in nodes:
            kind = node[0]
            if kind == "num":
                self.stack.append(node[1])
            elif kind == "word":
                body = self.words.get(node[1])
                if body is not None:
                    self.run(body)
                else:
                    self.builtin(node[1], node[2])
            elif kind == "str":
                self.out.write(node[1])
            elif kind == "if":
                self.need(1, "if", node[1])
                self.run(node[2] if self.stack.pop() != 0 else node[3])
            elif kind == "begin":
                while True:
                    self.run(node[2])
                    self.need(1, "until", node[3])
                    if self.stack.pop() != 0:
                        break
            elif kind == "do":
                self.need(2, "do", node[1])
                start = self.stack.pop()
                limit = self.stack.pop()
                for index in range(start, limit):
                    self.loops.append(index)
                    try:
                        self.run(node[2])
                    finally:
                        self.loops.pop()
            elif kind == "def":
                self.words[node[1]] = node[2]


def main(argv):
    if len(argv) != 1:
        print("usage: python stack.py <file>", file=sys.stderr)
        return 3
    try:
        with open(argv[0], encoding="utf-8", newline="") as fh:
            src = fh.read()
    except (OSError, UnicodeDecodeError):
        print("usage: python stack.py <file>", file=sys.stderr)
        return 3
    sys.setrecursionlimit(20000)
    try:
        program = parse(src)
        Machine(sys.stdout).run(program)
    except StakError as err:
        sys.stdout.flush()
        print(f"error: line {err.line}: {err.message}", file=sys.stderr)
        return err.status
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
