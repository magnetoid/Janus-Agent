"""Reading shell commands: is this a test or build run, and did it pass?

Deliberately conservative. A wrong "it failed" would make the agent chase a
problem that isn't there, so whenever a command's exit code may not be the
check's own (``pytest | tail``), the answer is "unknown".
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Dict, List, Optional, Tuple

_PUNCTUATION = ";&|<>()\n"
_PLAIN_RE = re.compile(r"""[^\\'"#;&|<>()\s]+""")
_ASSIGNMENT_RE = re.compile(r"^\w+=")
# A longer command is not read at all.
_MAX_COMMAND = 20_000


@dataclass
class Segment:
    """One simple command, the operator before it, and where it writes."""

    op: str  # "" first, else one of: | && || ; &
    words: List[str] = field(default_factory=list)
    writes: bool = False  # redirects output to a file


@dataclass
class Parsed:
    segments: List[Segment]
    background: bool  # the line ends in ``&``


def _tokens(text: str) -> Optional[List[Tuple[bool, str]]]:
    """(is an operator, text) pairs; None for an unclosed quote.

    Not ``shlex``: it can't tell a quoted operator (``grep '|'``) from a real
    one, and it knows neither comments nor heredocs.
    """
    tokens: List[Tuple[bool, str]] = []
    heredocs: List[str] = []  # delimiters whose bodies start at the next line
    word: List[str] = []
    in_word = False
    i, end = 0, len(text)

    def flush() -> None:
        nonlocal in_word
        if in_word:
            tokens.append((False, "".join(word)))
            if len(tokens) > 1 and tokens[-2] in ((True, "<<"), (True, "<<-")):
                heredocs.append(tokens[-1][1])
            word.clear()
            in_word = False

    while i < end:
        ch = text[i]
        if ch == "\\":
            if i + 1 < end and text[i + 1] != "\n":
                word.append(text[i + 1])
                in_word = True
            i += 2
        elif ch == "'":
            close = text.find("'", i + 1)
            if close < 0:
                return None
            word.append(text[i + 1:close])
            in_word = True
            i = close + 1
        elif ch == '"':
            in_word = True
            i += 1
            while i < end and text[i] != '"':
                if text[i] == "\\" and i + 1 < end:
                    i += 1
                word.append(text[i])
                i += 1
            if i >= end:
                return None
            i += 1
        elif ch == "#" and not in_word:
            newline = text.find("\n", i)
            i = end if newline < 0 else newline
        elif ch in " \t\r":
            flush()
            i += 1
        elif ch == "\n":
            flush()
            tokens.append((True, "\n"))
            i += 1
            while heredocs:
                delimiter = heredocs.pop(0)
                while i < end:
                    newline = text.find("\n", i)
                    newline = end if newline < 0 else newline
                    line = text[i:newline].strip()
                    i = newline + 1
                    if line == delimiter:
                        break
        elif ch in _PUNCTUATION:
            flush()
            start = i
            while i < end and text[i] in _PUNCTUATION and text[i] != "\n":
                i += 1
            tokens.append((True, text[start:i]))
            # ``<<-'EOF'``: the dash belongs to the operator.
            if tokens[-1][1] == "<<" and text[i:i + 1] == "-":
                tokens[-1] = (True, "<<-")
                i += 1
        else:
            run = _PLAIN_RE.match(text, i)
            word.append(run.group() if run else ch)
            in_word = True
            i = run.end() if run else i + 1
    flush()
    return tokens


@lru_cache(maxsize=32)  # each command is read more than once
def parse_command(command: str) -> Optional[Parsed]:
    """Split a shell command into simple commands; None when it can't be read."""
    tokens = _tokens(command) if len(command) <= _MAX_COMMAND else None
    if tokens is None:
        return None

    segments: List[Segment] = []
    op, current = "", Segment("")
    skip_target = False
    for is_operator, token in tokens:
        if is_operator:
            if "<" in token or ">" in token:
                skip_target = True
                if ">" in token:
                    current.writes = True
                continue
            if current.words:
                segments.append(current)
                op = ""
            bare = token.strip("\n")
            if bare in ("&&", "||", "|", "&"):
                new = bare
            elif bare == "|&":
                new = "|"
            else:
                new = ";"
            # ``&&`` at a line's end carries over the newline after it.
            op = op if op in ("&&", "||", "|") and new == ";" and not bare else new
            current = Segment(op)
            skip_target = False
            continue
        if skip_target:
            skip_target = False
            if token in ("/dev/null", "1", "2") and current.writes:
                current.writes = False
            continue
        current.words.append(token)
    if current.words:
        segments.append(current)
        op = ""
    if segments:
        segments[0].op = ""
    return Parsed(segments, background=op == "&")


# ---------------------------------------------------------------------------
# Test and build runs
# ---------------------------------------------------------------------------

_TESTS, _BUILD = "tests", "build"

_PLAIN_WRAPPERS = {"sudo", "time", "env", "nice", "nohup", "exec", "command", "npx", "bunx", "pnpx", "xvfb-run", "then", "do", "if", "{"}
_RUN_WRAPPERS = {"uv": "run", "poetry": "run", "pipenv": "run", "hatch": "run", "pdm": "run", "rye": "run",
                 "pnpm": "exec", "yarn": "exec", "bundle": "exec"}
_TEST_RUNNERS = {"pytest", "py.test", "unittest", "tox", "nox", "jest", "vitest", "mocha", "ctest", "rspec", "phpunit"}
_BUILDERS = {"tsc", "ninja"}
_TEST_SCRIPT_RE = re.compile(r"^(run[-_]?)?tests?([-_][\w.-]*)?\.(sh|py|js|mjs|ts|rb)$")
# tool -> {subcommand: kind}
_SUBCOMMANDS: Dict[str, Dict[str, str]] = {
    "cargo": {"test": _TESTS, "nextest": _TESTS, "build": _BUILD, "check": _BUILD, "clippy": _BUILD},
    "go": {"test": _TESTS, "build": _BUILD, "vet": _BUILD},
    "dotnet": {"test": _TESTS, "build": _BUILD},
    "swift": {"test": _TESTS, "build": _BUILD},
    "mix": {"test": _TESTS, "compile": _BUILD},
    "rake": {"test": _TESTS, "spec": _TESTS},
    "rails": {"test": _TESTS, "spec": _TESTS},
    "bazel": {"test": _TESTS, "build": _BUILD},
    "deno": {"test": _TESTS, "check": _BUILD},
    "manage.py": {"test": _TESTS},
    "playwright": {"test": _TESTS},
    "mvn": {"test": _TESTS, "verify": _TESTS, "package": _BUILD, "compile": _BUILD},
    "gradle": {"test": _TESTS, "check": _TESTS, "build": _TESTS, "assemble": _BUILD},
    "xcodebuild": {"test": _TESTS, "build": _BUILD},
}
_SUBCOMMANDS["mvnw"] = _SUBCOMMANDS["mvn"]
_SUBCOMMANDS["gradlew"] = _SUBCOMMANDS["gradle"]
_PACKAGE_MANAGERS = {"npm", "pnpm", "yarn", "bun"}
_TASK_RUNNERS = {"mvn", "mvnw", "gradle", "gradlew", "xcodebuild"}  # take several tasks, in any place
_TEMP_DIRS = ("/tmp/", "/private/tmp/", "/var/folders/")
_VALUE_OPTIONS = {"--prefix", "-C", "--cwd", "--dir", "-w", "--workspace", "--filter", "-F", "-f", "-p", "--directory"}
_NOT_A_RUN = {"--version", "--help", "--collect-only", "--co", "-h", "--dry-run", "--listTests"}


def _unwrap(words: List[str]) -> List[str]:
    """Drop what runs another command: ``FOO=1 uv run python -m pytest`` -> ``pytest``."""
    words = list(words)
    while words:
        head = words[0].rsplit("/", 1)[-1]
        if _ASSIGNMENT_RE.match(words[0]) or head in _PLAIN_WRAPPERS:
            words = words[1:]
            while words and words[0].startswith("-"):
                words = words[1:]
        elif head in ("timeout", "gtimeout"):
            words = words[1:]
            while words and words[0].startswith("-"):
                words = words[1:]
            words = words[1:]
        elif head in _RUN_WRAPPERS and len(words) > 1 and words[1] == _RUN_WRAPPERS[head]:
            words = words[2:]
            while words and words[0].startswith("-"):
                words = words[1:]
        elif re.fullmatch(r"python[\d.]*", head):
            words = words[1:]
            while words and words[0].startswith("-") and words[0] not in ("-m", "-c", "-"):
                words = words[1:]
            if not words or words[0] in ("-c", "-"):
                return []
            return words[1:] if words[0] == "-m" else words
        elif head in ("bash", "sh", "zsh", "node", "ruby"):
            if head == "node" and "--test" in words:
                return ["unittest"]
            words = words[1:]
            return words if words and not words[0].startswith("-") else []
        else:
            return words
    return []


def _arguments(words: List[str]) -> List[str]:
    """The words that are neither options nor option values."""
    out, skip = [], False
    for word in words:
        if skip:
            skip = False
        elif word in _VALUE_OPTIONS:
            skip = True
        elif not word.startswith(("-", "+")) and not _ASSIGNMENT_RE.match(word):
            out.append(word)
    return out


def check_kind(words: List[str]) -> Optional[str]:
    """"tests" or "build" when this simple command runs one, else None."""
    words = _unwrap(words)
    if not words or _NOT_A_RUN.intersection(words):
        return None
    name, rest = words[0].rsplit("/", 1)[-1], _arguments(words[1:])
    if name in _TEST_RUNNERS:
        return _TESTS
    if _TEST_SCRIPT_RE.match(name):  # but not a scratch script
        return None if words[0].startswith(_TEMP_DIRS) else _TESTS
    if name in _BUILDERS:
        return _BUILD
    if name in _SUBCOMMANDS:
        kinds = {_SUBCOMMANDS[name][arg] for arg in (rest if name in _TASK_RUNNERS else rest[:1]) if arg in _SUBCOMMANDS[name]}
        return _TESTS if _TESTS in kinds else next(iter(kinds), None)
    if name in _PACKAGE_MANAGERS:
        if rest and rest[0] in ("run", "run-script"):
            rest = rest[1:]
        script = rest[0] if rest else ""
        if script == "t" or re.match(r"tests?\b", script):
            return _TESTS
        return _BUILD if re.match(r"(build|compile|type-?check)\b", script) else None
    if name in ("make", "gmake"):
        targets = [t for t in rest if not t.isdigit()]
        if any(re.search(r"(^|[-_:.])(tests?|check|verify)($|[-_:.])", t) for t in targets):
            return _TESTS
        return _BUILD if not targets or any(re.match(r"(all|build|compile)\b", t) for t in targets) else None
    if name == "cmake" and "--build" in words:
        return _BUILD
    return None


# What may come before a check in a ``&&`` chain without its failure being
# taken for the check's.
_SETUP = {"cd", "pushd", "source", ".", "export", "set", "echo"}
# What a check may be piped into, under pipefail, without adding failures.
_PASS_THROUGH = {"tee", "cat", "tail"}
# Nothing collected, time limit, not executable, not found: it never ran.
_NOT_A_RESULT = {5, 124, 126, 127}


def _head(segment: Segment) -> str:
    return segment.words[0].rsplit("/", 1)[-1]


def _sets_pipefail(words: List[str]) -> Optional[bool]:
    """True when ``set`` turns pipefail on, False when off, None when it does neither."""
    state = None
    for option, value in zip(words[1:], words[2:]):
        if option == "--":
            break
        if value == "pipefail" and re.fullmatch(r"[-+][a-zA-Z]*o", option):
            state = option[0] == "-"
    return state


def _pipefail_on(segments: List[Segment], i: int) -> bool:
    """Whether pipefail is surely on when ``segments[i]`` runs.

    A ``set`` that may be skipped (after ``||``, in an ``if``) doesn't turn it
    on, so only setup commands may come before the one that does.
    """
    on, only_setup = False, True
    for j, segment in enumerate(segments[:i]):
        only_setup = only_setup and _head(segment) in _SETUP
        change = _sets_pipefail(segment.words) if _head(segment) == "set" else None
        if change is False:
            on = False
        elif change and only_setup and segments[j + 1].op not in ("|", "&"):
            # After ``&&`` it counts only for the rest of that chain.
            on = on or segment.op in ("", ";") or (
                segment.op == "&&" and all(s.op in ("&&", "|") for s in segments[j + 1:i + 1])
            )
    return on


@dataclass(frozen=True)
class CheckRun:
    kind: str  # "tests" or "build"
    outcome: str  # "pass", "fail" or "unknown"


def check_runs(command: str, exit_code: Optional[int]) -> List[CheckRun]:
    """The test and build runs in a command that ended with ``exit_code``.

    ``None`` means the exit code isn't known (still running, interrupted).
    """
    parsed = parse_command(command)
    if parsed is None:
        return []
    if exit_code in _NOT_A_RESULT:
        exit_code = None
    runs = []
    segments = parsed.segments
    subshell = "(" in command  # what is set inside one ends with it
    for i, segment in enumerate(segments):
        kind = check_kind(segment.words)
        if kind is None:
            continue
        later = segments[i + 1:]
        start = i  # of the chain this check is in
        while start > 0 and segments[start].op not in (";", "&"):
            start -= 1
        before = segments[start:i]
        if (
            exit_code is None
            or parsed.background
            or any(s.op in (";", "||", "&") for s in later)
            or (any(s.op == "|" for s in later) and (subshell or not _pipefail_on(segments, i)))
            or any(s.op == "||" for s in segments[start + 1:i + 1])
        ):
            outcome = "unknown"
        elif exit_code == 0:
            outcome = "pass"
        elif all(s.op == "|" and _head(s) in _PASS_THROUGH for s in later) and all(
            # An earlier check of the same kind may be the one that failed; of
            # another kind, and there is no telling which did.
            _head(s) in _SETUP or check_kind(s.words) == kind for s in before
        ):
            outcome = "fail"
        else:
            outcome = "unknown"  # another command in the line may have failed
        runs.append(CheckRun(kind, outcome))
    return runs


# ---------------------------------------------------------------------------
# Commands that only look
# ---------------------------------------------------------------------------

_READ_ONLY = {
    "ls", "cat", "pwd", "cd", "grep", "egrep", "fgrep", "rg", "head", "tail", "wc", "which", "type", "stat", "file",
    "tree", "du", "df", "ps", "date", "echo", "printf", "true", "uname", "whoami", "test", "[",
}
_READ_ONLY_GIT = {"status", "log", "diff", "show", "blame", "rev-parse", "ls-files", "grep"}
_FIND_ACTIONS = ("-delete", "-exec", "-ok", "-fprint", "-fls")


def only_looks(command: str) -> bool:
    """True only when every part of the command just reads, or runs a check."""
    if "$(" in command or "`" in command or "<(" in command or ">(" in command:
        return False
    parsed = parse_command(command)
    if parsed is None or not parsed.segments:
        return False
    for segment in parsed.segments:
        head = _head(segment)
        args = segment.words[1:]
        if segment.writes:
            return False
        if head == "git":
            if not args or args[0] not in _READ_ONLY_GIT or any(a.startswith("--output") for a in args):
                return False
        elif head == "find":
            if any(a.startswith(_FIND_ACTIONS) for a in args):
                return False
        elif head not in _READ_ONLY and not check_kind(segment.words):
            return False
    return True


# ---------------------------------------------------------------------------
# Commands that may run a check in a way this module can't read
# ---------------------------------------------------------------------------

_CHECK_WORD_RE = re.compile(r"test|check|build|compile|make|jest|mocha|tsc|spec|verify|tox|nox|cargo|gradle|mvn", re.I)
_RUNS_NO_CHECK = _READ_ONLY | {
    "git", "gh", "pip", "pip3", "mkdir", "touch", "rm", "cp", "mv", "ln", "sed", "awk", "sort", "uniq", "chmod", "tee",
    "diff", "export", "source", "kill", "pkill", "curl",
}


def mentions_check(text: str) -> bool:
    return bool(_CHECK_WORD_RE.search(text))


def may_run_check(command: str) -> bool:
    """True when some part of the command could be running tests or a build."""
    if not mentions_check(command):
        return False
    parsed = parse_command(command)
    if parsed is None or "$(" in command or "`" in command:
        return True
    return any(
        _head(segment) not in _RUNS_NO_CHECK and mentions_check(" ".join(segment.words))
        for segment in parsed.segments
    )
