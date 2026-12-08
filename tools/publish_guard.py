"""Spot shell commands that push to a main branch or publish a release.

Used by ``tools.approval`` for runs with nobody watching (cron, headless,
kanban workers) when ``approvals.unattended_publish`` is ``deny``. Work on
other branches still goes through: ``git push origin my-branch`` is fine.

This stops an agent that follows the obvious route, not one that hides it: a
script file that runs ``git push`` inside is not read.
"""
from __future__ import annotations

import re
import shlex
from typing import List, Optional

_PROTECTED = {"main", "master"}
_OPERATORS = set(";&|()<>\n")
# Words that run the command that follows them.
_WRAPPERS = {"sudo", "env", "command", "exec", "nohup", "time", "timeout", "nice",
             "xargs", "then", "do", "else", "if", "while", "until", "!", "{"}
_SHELLS = {"sh", "bash", "zsh", "ksh", "dash"}
# git options that take a value, before the subcommand and after `push`.
_GIT_VALUE_OPTS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"}
_PUSH_VALUE_OPTS = {"-o", "--push-option", "--receive-pack", "--exec", "--repo"}
# tool -> subcommands that publish
_PUBLISHERS = {
    "npm": {"publish"}, "pnpm": {"publish"}, "yarn": {"publish"}, "bun": {"publish"},
    "uv": {"publish"}, "poetry": {"publish"}, "flit": {"publish"}, "hatch": {"publish"},
    "cargo": {"publish"}, "twine": {"upload"}, "gem": {"push"}, "docker": {"push"},
}
_MAX_DEPTH = 4


def _tokens(command: str) -> List[str]:
    text = command.replace("\\\n", " ")
    # A newline outside quotes ends a command; inside quotes it stays in its token.
    lexer = shlex.shlex(text, posix=True, punctuation_chars=";&|()<>\n`")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        return list(lexer)
    except ValueError:  # unbalanced quotes: read it without them
        return re.findall(r"[;&|()<>\n`]+|[^\s;&|()<>`]+", text.replace('"', " ").replace("'", " "))


def _segments(command: str) -> List[List[str]]:
    out: List[List[str]] = [[]]
    for tok in _tokens(command):
        if tok and all(ch in _OPERATORS or ch == "`" for ch in tok):
            out.append([])
        else:
            out[-1].append(tok)
    return [seg for seg in out if seg]


def _name(token: str) -> str:
    return token.rsplit("/", 1)[-1]


def _drop_prefix(words: List[str]) -> List[str]:
    """Skip ``VAR=x`` and wrappers such as ``sudo -u me`` / ``timeout 60``."""
    i, wrapped = 0, False
    while i < len(words):
        word = words[i]
        if re.match(r"^[A-Za-z_]\w*=", word):
            i += 1
        elif _name(word) in _WRAPPERS:
            wrapped, i = True, i + 1
        elif wrapped and (word.startswith("-") or re.match(r"^\d+[smhd]?$", word)):
            i += 1
        else:
            break
    return words[i:]


def _check_push(args: List[str]) -> Optional[str]:
    positional, i, repo_opt = [], 0, False
    while i < len(args):
        arg = args[i]
        if arg in {"--all", "--mirror", "--branches", "--tags", "--follow-tags"}:
            return f"git push {arg}"
        if arg in {"-n", "--dry-run"}:
            return None
        if arg == "--repo" or arg.startswith("--repo="):
            repo_opt = True
        if arg in _PUSH_VALUE_OPTS:
            i += 2
            continue
        if not arg.startswith("-"):
            positional.append(arg)
        i += 1
    refs = positional if repo_opt else positional[1:]
    if not refs:
        return "git push without a branch name"
    for ref in refs:
        target = ref.lstrip("+").rsplit(":", 1)[-1]
        if target.startswith("refs/tags/"):
            return "git push of a tag"
        branch = target[len("refs/heads/"):] if target.startswith("refs/heads/") else target
        if branch.lower() in _PROTECTED:
            return f"git push to {branch}"
        if branch in {"", "HEAD", "@", "tag"} or any(ch in branch for ch in "$*"):
            return "git push without a plain branch name"
    return None


def _check_git(args: List[str]) -> Optional[str]:
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in _GIT_VALUE_OPTS else 1
    return _check_push(args[i + 1:]) if i < len(args) and args[i] == "push" else None


def _check_gh(args: List[str]) -> Optional[str]:
    words = [a for a in args if not a.startswith("-")]
    if "pr" in words and "merge" in words:
        return "gh pr merge"
    if "release" in words and "create" in words:
        return "gh release create"
    if words[:1] == ["api"] and any(re.search(r"pulls/[^/]+/merge\b|/merges\b", w) for w in words):
        return "merge through gh api"
    return None


def publish_reason(command: str, _depth: int = 0) -> Optional[str]:
    """What ``command`` would publish, or None when it publishes nothing."""
    if not command or _depth > _MAX_DEPTH:
        return None
    for segment in _segments(command):
        words = _drop_prefix(segment)
        if not words:
            continue
        prog, args = _name(words[0]), words[1:]
        reason = None
        if prog == "git":
            reason = _check_git(args)
        elif prog == "gh":
            reason = _check_gh(args)
        elif prog == "eval":
            reason = publish_reason(" ".join(args), _depth + 1)
        elif prog in _SHELLS:
            for i, arg in enumerate(args[:-1]):
                if re.match(r"^-[a-z]*c$", arg):
                    reason = publish_reason(args[i + 1], _depth + 1)
                    break
        elif re.match(r"^python[\d.]*$", prog) and args[:1] == ["-m"]:
            if args[1:2] == ["twine"] and "upload" in args:
                reason = "twine upload"
        elif prog in _PUBLISHERS and "--dry-run" not in args:
            # First plain word only: `npm run publish` is a project script, and
            # `docker image push` is rare enough to spell out.
            plain = [a for a in args if not a.startswith("-")]
            hit = plain[:1] and plain[0] in _PUBLISHERS[prog]
            if hit or (prog == "docker" and plain[:2] == ["image", "push"]):
                reason = f"{prog} {' '.join(plain[:1])}"
        if reason:
            return reason
        # "$(...)" and backticks inside quotes stay inside one token.
        for word in segment:
            if "$(" in word or "`" in word:
                for inner in re.findall(r"\$\(([^()]*)\)|`([^`]*)`", word):
                    reason = publish_reason(inner[0] or inner[1], _depth + 1)
                    if reason:
                        return reason
    return None
