"""Reading shell commands: is this a test or build run, and did it pass?

Deliberately conservative. A wrong "it failed" would make the agent chase a
problem that isn't there, so whenever a command's exit code may not be the
check's own (``pytest | tail``), the answer is "unknown".
"""
from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Dict, List, Optional

_PUNCTUATION = ";&|<>()\n"
_HEREDOC_RE = re.compile(r"<<-?\s*(['\"]?)(\w+)\1([^\n]*)\n.*?^\s*\2\s*$", re.S | re.M)
_COMMENT_LINE_RE = re.compile(r"^\s*#.*$", re.M)
# shlex reads one character at a time: a longer command isn't worth the wait.
_MAX_COMMAND = 4000
_ASSIGNMENT_RE = re.compile(r"^\w+=")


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


@lru_cache(maxsize=32)  # each command is read more than once
def parse_command(command: str) -> Optional[Parsed]:
    """Split a shell command into simple commands; None when it can't be read."""
    text = _HEREDOC_RE.sub(r"\3\n", command.replace("\\\n", " "))
    text = _COMMENT_LINE_RE.sub("", text)
    if len(text) > _MAX_COMMAND:
        return None
    lexer = shlex.shlex(text, posix=True, punctuation_chars=_PUNCTUATION)
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        tokens = list(lexer)
    except ValueError:
        return None

    segments: List[Segment] = []
    op, current = "", Segment("")
    skip_target = False
    for token in tokens:
        if token and all(ch in _PUNCTUATION for ch in token):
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

_PLAIN_WRAPPERS = {"sudo", "time", "env", "nice", "nohup", "exec", "command", "npx", "bunx", "pnpx", "xvfb-run", "then", "do"}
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
_VALUE_OPTIONS = {"--prefix", "-C", "--cwd", "--dir", "-w", "--workspace", "--filter", "-F", "-f", "-p", "--directory"}
_NOT_A_RUN = {"--version", "--help", "--collect-only", "--co", "--dry-run", "--listTests"}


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
    if name in _TEST_RUNNERS or _TEST_SCRIPT_RE.match(name):
        return _TESTS
    if name in _BUILDERS:
        return _BUILD
    if name in _SUBCOMMANDS:
        kinds = {_SUBCOMMANDS[name][arg] for arg in rest if arg in _SUBCOMMANDS[name]}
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
        if any(re.search(r"test|check|verify", t) for t in targets):
            return _TESTS
        return _BUILD if not targets or any(re.match(r"(all|build|compile)\b", t) for t in targets) else None
    if name == "cmake" and "--build" in words:
        return _BUILD
    return None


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
    runs = []
    segments = parsed.segments
    pipefail = "pipefail" in command
    for i, segment in enumerate(segments):
        kind = check_kind(segment.words)
        if kind is None:
            continue
        later = [s.op for s in segments[i + 1:]]
        if (
            exit_code is None
            or parsed.background
            or any(op in (";", "||", "&") for op in later)
            or ("|" in later and not pipefail)
            or any(s.op == "||" for s in segments[: i + 1])
        ):
            outcome = "unknown"
        elif exit_code == 0:
            outcome = "pass"
        else:
            # A command after ``&&`` may be the one that failed.
            outcome = "unknown" if "&&" in later else "fail"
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


def is_read_only(command: str) -> bool:
    """True only when every part of the command is known to change nothing."""
    if "$(" in command or "`" in command or "<(" in command or ">(" in command:
        return False
    parsed = parse_command(command)
    if parsed is None or not parsed.segments:
        return False
    for segment in parsed.segments:
        head = segment.words[0].rsplit("/", 1)[-1]
        args = segment.words[1:]
        if segment.writes:
            return False
        if head == "git":
            if not args or args[0] not in _READ_ONLY_GIT or any(a.startswith("--output") for a in args):
                return False
        elif head == "find":
            if any(a.startswith(_FIND_ACTIONS) for a in args):
                return False
        elif head not in _READ_ONLY:
            return False
    return True
