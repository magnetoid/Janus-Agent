"""Which saved scripts failed when they last ran, so the list of scripts can say so.

Part of the script library (``scripts.library``). Only a failure is kept, and
only until the script works again or is changed. The mark goes into the system
prompt, so nothing the script printed is kept: the exit code, the day, and the
type of a Python error.

A command counts only when its exit code is surely the script's own.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shlex
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

from agent import script_library as library

logger = logging.getLogger(__name__)

_INTERPRETER_RE = re.compile(r"(?:python[\d.]*|bash|sh|zsh)(?:\.exe)?\Z")
_ASSIGNMENT_RE = re.compile(r"[A-Za-z_]\w*=")
_ERROR_RE = re.compile(r"[A-Za-z_]{1,40}\Z", re.ASCII)
_RAISED_RE = re.compile(r"^(?:[A-Za-z_]\w*\.)*([A-Za-z_]{1,34}(?:Error|Exception))(?::|\s*$)", re.MULTILINE | re.ASCII)
_HELP = ("--help", "-h")


def runs_path() -> Path:
    from janus_constants import get_janus_home

    return get_janus_home() / "learning" / "script_runs.json"


def _load() -> Dict[str, Dict[str, Any]]:
    try:
        data = json.loads(runs_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in (data.items() if isinstance(data, dict) else ()) if isinstance(v, dict)}


def _is_fault(exit_code: int) -> bool:
    """Not wrong arguments (2), a time limit or a command that never started (124-127), or a signal."""
    return exit_code == 1 or 2 < exit_code < 124


def _fenced() -> bool:
    """Inside the terminal sandbox a failure says nothing sure about the script."""
    from tools.environments.fence import host_policy

    policy = host_policy()
    return policy is not None and not policy.report


def failures() -> Dict[str, str]:
    """What to say about each script whose last run failed and that has not changed since."""
    found = {}
    for name, entry in _load().items():
        code, error = entry.get("exit"), entry.get("error")
        try:
            on = date.fromisoformat(str(entry.get("on"))).isoformat()
            changed = (library.scripts_dir() / name).stat().st_mtime_ns != entry.get("mtime")
        except (OSError, ValueError):
            continue
        if changed or not isinstance(code, int) or not _is_fault(code):
            continue
        kind = f", {error}" if isinstance(error, str) and _ERROR_RE.match(error) else ""
        found[name] = f"last run failed on {on} with exit {int(code)}{kind}"
    return found


def record(path: Path, exit_code: int, output: str) -> None:
    """Remember how a run of a library script ended. Never raises."""
    try:
        if not library.enabled() or path.resolve().parent != library.scripts_dir().resolve():
            return
        if exit_code != 0 and not _is_fault(exit_code):
            return
        if exit_code == 0 and path.name not in _load():
            return
        if exit_code != 0 and _fenced():
            return
        from agent.store_lock import atomic_write_text, locked_store

        store = runs_path()
        with locked_store(store):
            data = {name: entry for name, entry in _load().items() if (library.scripts_dir() / name).is_file()}
            data.pop(path.name, None)
            if exit_code != 0:
                raised = _RAISED_RE.findall(output) if "Traceback (most recent call last)" in output else []
                data[path.name] = {
                    "exit": exit_code,
                    "error": raised[-1] if raised else "",
                    "on": date.today().isoformat(),
                    "mtime": path.stat().st_mtime_ns,
                }
            atomic_write_text(store, json.dumps(data, indent=1))
    except Exception as exc:
        logger.debug("script library: run of %s not recorded: %s", path, exc)


def _expand(word: str) -> Path:
    return Path(os.path.expandvars(word)).expanduser()


def _script_word(words: List[str]) -> Optional[str]:
    """The script a simple command runs; None when it runs something else or only asks for help."""
    while words and _ASSIGNMENT_RE.match(words[0]):
        words = words[1:]
    if words and _INTERPRETER_RE.match(Path(words[0]).name):
        words = words[1:]
        while words and words[0] in ("-u", "-I", "-B", "-E", "-s", "-e", "-x"):
            words = words[1:]
    if not words or words[0].startswith("-") or any(word in _HELP for word in words[1:]):
        return None
    return words[0]


def _steps(command: str) -> Optional[List[List[str]]]:
    """The commands joined by ``&&``, without harmless redirections; None for any other shell syntax."""
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    steps: List[List[str]] = [[]]
    tokens = iter(lexer)
    for token in tokens:
        if token == "&&":
            steps.append([])
        elif token and set(token) <= set("<>&") and token != "&":
            # A file that cannot be opened ends the command before the script starts.
            target = next(tokens, "")
            if target != "/dev/null" and not (token in (">&", "<&") and target.isdigit()):
                return None
        elif token.startswith(("|", ";", "(", ")", "&")):
            return None
        else:
            steps[-1].append(token)
    return steps


def _script_run(command: str, base: Path) -> Optional[Path]:
    """The library script whose own exit code this command ends with; None when that is not sure."""
    if not command.strip() or "\n" in command.strip():
        return None
    steps = _steps(command)
    if not steps:
        return None
    here = None
    for step in steps[:-1]:
        # A failing cd would end the command with its own exit code. The first must be absolute:
        # the folder the shell was in before the command is no longer known.
        if len(step) != 2 or step[0] != "cd":
            return None
        there = _expand(step[1])
        if here is None and not there.is_absolute():
            return None
        here = (here or base) / there
        if not here.is_dir():
            return None
    word = _script_word(steps[-1])
    if word is None:
        return None
    path = ((here or base) / _expand(word)).resolve()
    if path.parent == library.scripts_dir().resolve() and path.suffix in library.SUFFIXES and path.is_file():
        return path
    return None


def record_call(agent: Any, tool_name: str, args: Any, result: Any) -> None:
    """Remember how a terminal call that ran a library script ended. Never raises."""
    try:
        if tool_name != "terminal" or not isinstance(args, dict) or args.get("background"):
            return
        command = args.get("command")
        if not isinstance(command, str) or not any(suffix in command for suffix in library.SUFFIXES):
            return
        if not library.enabled() or not library.is_local():
            return
        from agent.evidence import _as_dict, _exit_code
        from tools.file_tools import _resolve_path_for_task

        data = _as_dict(result)
        code = _exit_code(data)
        base = _resolve_path_for_task(
            str(args.get("workdir") or "."), getattr(agent, "_current_task_id", None) or "default"
        )
        path = _script_run(command, base) if code is not None else None
        if path is not None and code is not None:
            record(path, code, str(data.get("output") or ""))
    except Exception as exc:
        logger.debug("script library: run not recorded: %s", exc)
