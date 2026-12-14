"""Scripts worth keeping: the saved ones are offered to each session, and long
inline Python is asked to be saved.

Off unless ``scripts.library`` is on. The library is the scripts directory
cron already runs from; nothing is indexed, a script's first docstring line
says what it does. The list goes into the system prompt once, when a session
starts, so names and descriptions are screened. The note about inline Python
is added to that call's own result; nothing sent before changes.

Local terminals only: a container or a remote host has no such directory.
"""
from __future__ import annotations

import ast
import io
import logging
import os
import re
import tokenize
from pathlib import Path
from typing import Any, Dict, List

logger = logging.getLogger(__name__)

_MAX_SHOWN = 12
_MAX_DESCRIPTION = 100
_MAX_READ = 20_000  # of a script, to find its description
_MIN_LINES = 8  # of inline code, before it is worth a file
_MAX_NOTES = 2  # per session
_SUFFIXES = (".py", ".sh")

_NAME_RE = re.compile(r"[A-Za-z0-9][\w.\-]*\Z", re.ASCII)
_TEXT_RE = re.compile(r"[\w .,:;()/'+%\-]+\Z")
# ``python - <<EOF``, ``python <<'EOF'`` or ``python -c "…"``: code that is gone after the call.
_INLINE_RE = re.compile(r"(?:^|[\s/;&|(])python[\d.]*(?:\s+-)?\s*(?:<<|\s-c\s)")


def enabled() -> bool:
    from agent.feature_flags import flag_enabled

    return flag_enabled("scripts", "library")


def scripts_dir() -> Path:
    from janus_constants import get_janus_home

    return get_janus_home() / "scripts"


def _local() -> bool:
    """Whether this run's terminal is this machine: a cron job may be sandboxed for itself."""
    try:
        from tools.terminal_tool import _resolve_terminal_env

        return _resolve_terminal_env() == "local"
    except Exception:
        return (os.getenv("TERMINAL_ENV") or "local").strip().lower() == "local"


def _docstring(head: str) -> str:
    """The module docstring in the start of a Python file, which may be cut off mid-statement."""
    try:
        for token in tokenize.generate_tokens(io.StringIO(head).readline):
            if token.type in (tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.ENCODING):
                continue
            value = ast.literal_eval(token.string) if token.type == tokenize.STRING else None
            return value if isinstance(value, str) else ""
    except (tokenize.TokenError, SyntaxError, ValueError):
        pass
    return ""


def _first_line(path: Path) -> str:
    """A script's own first words about itself; empty when it has none."""
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            head = handle.read(_MAX_READ)
    except OSError:
        return ""
    if path.suffix == ".py":
        doc = _docstring(head).strip()
        return doc.splitlines()[0].strip() if doc else ""
    for line in head.splitlines()[:10]:
        if line.startswith("#") and not line.startswith("#!"):
            return line.lstrip("# ").strip()
    return ""


def _description(path: Path) -> str:
    """The first line, when it may be shown in the prompt."""
    from agent.redact import redact_sensitive_text
    from tools.threat_patterns import first_threat_message

    line = _first_line(path)
    if (
        not line
        or len(line) > _MAX_DESCRIPTION
        or not _TEXT_RE.match(line)
        or redact_sensitive_text(line, force=True) != line
        or first_threat_message(line)
    ):
        return ""
    return line


def _saved() -> List[Path]:
    """The scripts in the library, newest first."""
    try:
        found = [
            p for p in scripts_dir().iterdir()
            if p.suffix in _SUFFIXES and _NAME_RE.match(p.name) and p.is_file()
        ]
    except OSError:
        return []
    return sorted(found, key=lambda p: (-p.stat().st_mtime, p.name))


def render() -> str:
    """The saved scripts, for the system prompt; empty when there are none."""
    if not enabled() or not _local():
        return ""
    lines = []
    for path in _saved()[:_MAX_SHOWN]:
        about = _description(path)
        lines.append(f"  `{path}`" + (f": {about}" if about else ""))
    if not lines:
        return ""
    return (
        "Scripts saved in earlier sessions. Use or improve one of these before writing new code for the same job "
        "(`--help` shows a script's arguments):\n" + "\n".join(lines)
    )


def _is_long_inline_python(command: Any) -> bool:
    found = _INLINE_RE.search(command) if isinstance(command, str) else None
    if found is None:
        return False
    code = command[found.end():]
    return sum(1 for line in code.splitlines() if line.strip()) > _MIN_LINES


def nudge(agent: Any, tool_name: str, args: Dict[str, Any]) -> str:
    """A note for the result of a call that ran long inline Python; empty otherwise. Never raises."""
    try:
        if tool_name != "terminal" or not isinstance(args, dict) or not _is_long_inline_python(args.get("command")):
            return ""
        if not enabled() or not _local():
            return ""
        given = getattr(agent, "_script_notes_given", 0)
        if given >= _MAX_NOTES:
            return ""
        agent._script_notes_given = given + 1
        return (
            f"\n\n[Note: this Python was typed inline and is gone after this call. If the job will come up again, "
            f"save it as a file in {scripts_dir()} with a one-line docstring saying what it does and its inputs as "
            f"command-line arguments, then run that file. Saved scripts are listed when a session starts.]"
        )
    except Exception as exc:
        logger.debug("script library: no note: %s", exc)
        return ""
