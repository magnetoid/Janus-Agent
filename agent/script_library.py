"""Scripts worth keeping: the saved ones are offered to each session, long
inline Python is asked to be saved, and a script is checked when it is saved.
A script whose last run failed is marked (``agent.script_runs``).

Off unless ``scripts.library`` is on. The library is the scripts directory
cron already runs from; nothing is indexed, a script's first docstring line
says what it does. The list goes into the system prompt once, when a session
starts, so names and descriptions are screened. The notes are added to the
result of the call they are about; nothing sent before changes.

The check only reads a script. Running it, even with ``--help``, would do the
whole job of one that never looks at its arguments, unasked.

Local terminals only: a container or a remote host has no such directory.
"""
from __future__ import annotations

import ast
import io
import logging
import os
import re
import shutil
import subprocess
import time
import tokenize
from pathlib import Path
from typing import Any, Dict, List

logger = logging.getLogger(__name__)

_MAX_SHOWN = 12
_MAX_DESCRIPTION = 100
_MAX_READ = 20_000  # of a script, to find its description
_MIN_LINES = 8  # of inline code, before it is worth a file
_MAX_NOTES = 2  # per session
_MAX_CHECKED = 500_000  # bytes of a script that is checked when saved
_JUST_SAVED = 300  # seconds
SUFFIXES = (".py", ".sh")
_SAVES = ("write_file", "patch", "terminal", "execute_code")
_PATCHED_RE = re.compile(r"^\*\*\*\s*(?:Update|Add|Move)\s+File:\s*(.+)$", re.MULTILINE)

_NAME_RE = re.compile(r"[A-Za-z0-9][\w.\-]*\Z", re.ASCII)
_TEXT_RE = re.compile(r"[\w .,:;()/'+%\-]+\Z")
# ``python - <<EOF``, ``python <<'EOF'`` or ``python -c "…"``: code that is gone after the call.
_INLINE_RE = re.compile(r"(?:^|[\s/;&|(])python[\d.]*(?:\s+-)?\s*(?:<<|\s-c\s)")
# What gives a Python script its ``--help``.
_PY_HELP_RE = re.compile(
    r"^\s*(?:import|from)\s.*\b(?:argparse|click|typer|fire|docopt)\b|['\"]--help['\"]", re.MULTILINE
)


def enabled() -> bool:
    from agent.feature_flags import flag_enabled

    return flag_enabled("scripts", "library")


def scripts_dir() -> Path:
    from janus_constants import get_janus_home

    return get_janus_home() / "scripts"


def is_local() -> bool:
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


def _head(path: Path) -> str:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            return handle.read(_MAX_READ)
    except OSError:
        return ""


def _has_help(path: Path, head: str) -> bool:
    return bool(_PY_HELP_RE.search(head)) if path.suffix == ".py" else "--help" in head


def _first_line(path: Path, head: str) -> str:
    """A script's own first words about itself; empty when it has none."""
    if path.suffix == ".py":
        doc = _docstring(head).strip()
        return doc.splitlines()[0].strip() if doc else ""
    for line in head.splitlines()[:10]:
        if line.startswith("#") and not line.startswith("#!"):
            return line.lstrip("# ").strip()
    return ""


def _description(path: Path, head: str) -> str:
    """The first line, when it may be shown in the prompt."""
    from agent.redact import redact_sensitive_text
    from tools.threat_patterns import first_threat_message

    line = _first_line(path, head)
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
            if p.suffix in SUFFIXES and _NAME_RE.match(p.name) and p.is_file()
        ]
    except OSError:
        return []
    return sorted(found, key=lambda p: (-p.stat().st_mtime, p.name))


def render() -> str:
    """The saved scripts, for the system prompt; empty when there are none."""
    if not enabled() or not is_local():
        return ""
    from agent.script_runs import failures

    failed = failures()
    lines = []
    for path in _saved()[:_MAX_SHOWN]:
        head = _head(path)
        about = _description(path, head)
        line = f"  `{path}`" + (f": {about}" if about else "")
        warnings = [] if _has_help(path, head) else ["no --help: read it first"]
        if path.name in failed:
            warnings.append(f"{failed[path.name]}: fix it before you rely on it")
        lines.append(f"{line} ({'; '.join(warnings)})" if warnings else line)
    if not lines:
        return ""
    return (
        "Scripts saved in earlier sessions. Use or improve one of these before writing new code for the same job "
        "(`--help` shows a script's arguments, unless it is marked as having none):\n" + "\n".join(lines)
    )


def _is_long_inline_python(command: Any) -> bool:
    found = _INLINE_RE.search(command) if isinstance(command, str) else None
    if found is None:
        return False
    code = command[found.end():]
    return sum(1 for line in code.splitlines() if line.strip()) > _MIN_LINES


def _parse_error(path: Path) -> str:
    """Why the script cannot run at all; empty when it parses or that cannot be told."""
    if path.stat().st_size > _MAX_CHECKED:
        return ""
    if path.suffix == ".py":
        try:
            ast.parse(path.read_bytes())
        except SyntaxError as exc:
            return f"{exc.msg}, line {exc.lineno}"
        except ValueError as exc:
            return str(exc)
        return ""
    bash = shutil.which("bash")
    if bash is None:
        return ""
    # -n reads the commands and runs none of them.
    done = subprocess.run(
        [bash, "-n", str(path)], capture_output=True, text=True, encoding="utf-8", errors="replace",
        stdin=subprocess.DEVNULL, timeout=5,
    )
    said = done.stderr.strip().splitlines()
    return "" if done.returncode == 0 else (said[0][:200] if said else "bash -n failed")


def _lacks(path: Path) -> List[str]:
    """What keeps a saved script from being used again."""
    error = _parse_error(path)
    if error:
        return [f"it does not parse ({error})"]
    head = _head(path)
    found = []
    if not _description(path, head):
        where = "docstring" if path.suffix == ".py" else "comment"
        found.append(f"its first {where} line must say what it does, in plain words, at most {_MAX_DESCRIPTION} characters")
    if not _has_help(path, head):
        how = " through argparse" if path.suffix == ".py" else ""
        found.append(f"it has no --help: take its inputs as arguments{how}, so that asking for help does not run the job")
    return found


def _named_paths(tool_name: str, args: Dict[str, Any]) -> List[str]:
    """The files a file tool was told to write."""
    if tool_name == "patch" and args.get("mode") == "patch":
        return [found.split("->")[-1].strip() for found in _PATCHED_RE.findall(str(args.get("patch") or ""))]
    return [str(args.get("path") or "")]


def _names_library(text: str, task_id: str) -> bool:
    """Whether a command or code works in the scripts folder: it names the folder, or runs inside it."""
    from tools.file_tools import _resolve_base_dir, _resolve_path_for_task

    folder = scripts_dir().resolve()
    if str(scripts_dir()) in text or str(folder) in text or _resolve_base_dir(task_id) == folder:
        return True
    for word in re.findall(r"[^\s'\"`;&|()<>=,]+", text):
        if folder.name in word:
            path = _resolve_path_for_task(os.path.expandvars(word), task_id)
            if path == folder or folder in path.parents:
                return True
    return False


def _just_saved(agent: Any, tool_name: str, args: Dict[str, Any]) -> List[Path]:
    """The scripts in the library this call wrote: it names them, and they changed a moment ago."""
    from tools.file_tools import _resolve_path_for_task

    recent = []
    for path in _saved():
        stat = path.stat()
        # A move or a copy can keep the old modification time; the change time is new.
        if time.time() - max(stat.st_ctime, stat.st_mtime) <= _JUST_SAVED:
            recent.append(path)
    if not recent:
        return []
    task_id = getattr(agent, "_current_task_id", None) or "default"
    if tool_name in ("write_file", "patch"):
        written = {_resolve_path_for_task(name, task_id) for name in _named_paths(tool_name, args) if name}
        return [path for path in recent if path.resolve() in written]
    text = str(args.get("command" if tool_name == "terminal" else "code") or "")
    named = [p for p in recent if re.search(rf"(?<![\w.\-]){re.escape(p.name)}(?![\w\-])", text)]
    return named if named and _names_library(text, task_id) else []


def _saved_note(agent: Any, tool_name: str, args: Dict[str, Any]) -> str:
    """What a script saved by this call still lacks; each thing is said once."""
    notes = []
    for path in _just_saved(agent, tool_name, args):
        lacks = _lacks(path)
        said = agent.__dict__.setdefault("_script_checks_said", {})
        if said.get(path.name) == lacks:
            continue
        said[path.name] = lacks
        if lacks:
            notes.append(f"\n\n[Note: {path} is in the script library. Fix before relying on it: {'; '.join(lacks)}.]")
        else:
            notes.append(
                f"\n\n[Note: {path} is in the script library and will be offered to later sessions. "
                f"Run it once, if a run is safe, to see that it works.]"
            )
    return "".join(notes)


def _inline_note(agent: Any, tool_name: str, args: Dict[str, Any]) -> str:
    """The advice to save long inline Python."""
    if tool_name != "terminal" or not _is_long_inline_python(args.get("command")):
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


def nudge(agent: Any, tool_name: str, args: Dict[str, Any]) -> str:
    """The notes for the result of a call that saved a script or ran long inline Python. Never raises."""
    try:
        if tool_name not in _SAVES or not isinstance(args, dict) or not enabled() or not is_local():
            return ""
        return _saved_note(agent, tool_name, args) or _inline_note(agent, tool_name, args)
    except Exception as exc:
        logger.debug("script library: no note: %s", exc)
        return ""
