"""What works in a directory: the commands that ran there and exited 0.

After each turn the test, build and project commands the evidence ledger saw
succeed are saved; the next session in that directory starts knowing them. Off
unless ``agent.environment_card`` is on. No model call, nothing is probed or
run. The lines end up in the system prompt, so only plain commands qualify, and
the store is screened again when it is read.

Local terminals only: the directory of a container or a remote host may be a
different one each time.
"""
from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

_MAX_SHOWN = 8
_MAX_COMMANDS = 20  # kept per directory
_MAX_PLACES = 100
_MAX_LENGTH = 120
_MAX_WORDS = 6  # not room for much of an instruction

# One simple command: no quotes, pipes, substitutions or comments.
_PLAIN_RE = re.compile(r"[\w./:=@+,\- \[\]]+\Z", re.ASCII)
_INTERPRETER_RE = re.compile(r"(python[\d.]*|node|bun|deno|ruby|perl|php|lua|bash|sh|zsh)\Z")
# Worked once is no reason to suggest these again.
_RISKY_RE = re.compile(
    r"(?:\b|_)(deploy|publish|release|push|upload|delete|remove|destroy|drop|reset|wipe|purge|prod|production|migrate|rm)(?:\b|_)",
    re.I,
)


def enabled() -> bool:
    from agent.feature_flags import flag_enabled

    return flag_enabled("agent", "environment_card")


def store_path() -> Path:
    from janus_constants import get_janus_home

    return get_janus_home() / "learning" / "environment_cards.json"


def _here() -> Optional[Path]:
    """The directory commands run in, when it is a project on this machine."""
    from agent.runtime_cwd import resolve_agent_cwd

    try:
        from tools.terminal_tool import _resolve_terminal_env

        backend = _resolve_terminal_env()  # a cron job may be sandboxed for itself
    except Exception:
        backend = (os.getenv("TERMINAL_ENV") or "local").strip().lower()
    if backend != "local":
        return None
    here = Path(os.path.realpath(resolve_agent_cwd()))
    return None if here in (Path(os.path.realpath(Path.home())), Path(here.anchor)) else here


def _is_plain(command: Any) -> bool:
    """Whether a command may be shown in the prompt."""
    from agent.redact import redact_sensitive_text
    from tools.threat_patterns import first_threat_message

    return (
        isinstance(command, str)
        and len(command) <= _MAX_LENGTH
        and len(command.split()) <= _MAX_WORDS
        and bool(_PLAIN_RE.match(command))
        and not _RISKY_RE.search(command)
        and redact_sensitive_text(command, force=True) == command
        and not first_threat_message(command)
    )


def _runs_the_project(command: str, here: Path) -> bool:
    """A test or build, or a program of the project itself."""
    from agent.check_commands import check_runs

    if check_runs(command, 0):
        return True
    words = [w for w in command.split() if "=" not in w]
    if len(words) > 1 and _INTERPRETER_RE.match(words[0]):
        words = words[1:]
    program = words[0] if words else ""
    return ("/" in program or program != command.split()[0]) and not os.path.isabs(program) and (here / program).is_file()


def _load() -> Dict[str, Dict[str, int]]:
    try:
        data = json.loads(store_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {
        where: {c: n for c, n in commands.items() if isinstance(n, int)}
        for where, commands in (data.items() if isinstance(data, dict) else ())
        if isinstance(commands, dict)
    }


def note_turn(agent: Any) -> None:
    """Remember which of a turn's commands worked here, and forget those that no longer do."""
    evidence = getattr(agent, "_turn_evidence", None)
    if evidence is None or getattr(agent, "_delegate_depth", 0) or not enabled():
        return
    if (getattr(agent, "platform", None) or "cli") not in ("cli", "tui"):
        return  # a chat's commands, possibly a stranger's, are not for the prompt of other sessions
    here = _here()
    if here is None:
        return
    ran = {c: code for c, code in evidence.exit_codes(str(here)).items() if _is_plain(c) and _runs_the_project(c, here)}
    if not ran:
        return
    from agent.store_lock import atomic_write_text, locked_store

    path = store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with locked_store(path):
        data = _load()
        known = data.pop(str(here), {})  # put back last: the newest directories are kept
        for command, code in ran.items():
            if code == 0:
                known[command] = known.get(command, 0) + 1
            else:
                known.pop(command, None)
        if len(known) > _MAX_COMMANDS:
            # This turn's first, so that a full card can still learn.
            best = sorted(known, key=lambda c: (c not in ran, -known[c], c))[:_MAX_COMMANDS]
            known = {c: known[c] for c in best}
        if known:
            data[str(here)] = known
        data = dict(list(data.items())[-_MAX_PLACES:])
        atomic_write_text(path, json.dumps(data, indent=1))


def render() -> str:
    """The card of the current directory, for the system prompt; empty when there is none."""
    if not enabled() or (here := _here()) is None:
        return ""
    known = {c: n for c, n in _load().get(str(here), {}).items() if _is_plain(c)}
    best = sorted(known, key=lambda c: (-known[c], c))[:_MAX_SHOWN]
    if not best:
        return ""
    return "Commands that worked in this directory in earlier sessions:\n" + "\n".join(f"  `{c}`" for c in best)


# ── The directory's test command, as what "done" means there ───────────────
# ``completion.done_when_from_env``. The card's own pick is the agent's: work
# checked against it is never learned from as a success. Confirmed by the
# user (``janus done-when confirm``), it counts as theirs.


def confirmed_path() -> Path:
    from janus_constants import get_janus_home

    return get_janus_home() / "learning" / "confirmed_checks.json"


def _runs_tests(command: Any) -> bool:
    """One plain command that runs the tests."""
    from agent.check_commands import check_runs

    return _is_plain(command) and any(run.kind == "tests" for run in check_runs(command, 0))


def check_command() -> str:
    """The test command that worked here most often; empty when the card has none."""
    if not enabled() or (here := _here()) is None:
        return ""
    known = {c: n for c, n in _load().get(str(here), {}).items() if _runs_tests(c)}
    return min(known, key=lambda c: (-known[c], c), default="")


def _load_confirmed() -> Dict[str, str]:
    try:
        data = json.loads(confirmed_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {where: c for where, c in (data.items() if isinstance(data, dict) else ()) if isinstance(c, str)}


def confirmed() -> str:
    """The test command the user confirmed for this directory; empty when there is none."""
    if (here := _here()) is None:
        return ""
    command = _load_confirmed().get(str(here), "")
    return command if _runs_tests(command) else ""


def confirm(command: Optional[str] = None) -> str:
    """Make ``command``, or the card's pick, the user's own criterion here. Raises ValueError when it can't be."""
    here = _here()
    if here is None:
        raise ValueError("this is not a project directory on a local terminal")
    command = (command or "").strip() if command is not None else check_command()
    if not command:
        raise ValueError("no test command is known for this directory yet; name one")
    if not _runs_tests(command):
        raise ValueError(f"not one plain test command: {command!r}")
    from agent.store_lock import atomic_write_text, locked_store

    path = confirmed_path()
    with locked_store(path):
        data = _load_confirmed()
        data.pop(str(here), None)
        data[str(here)] = command
        atomic_write_text(path, json.dumps(dict(list(data.items())[-_MAX_PLACES:]), indent=1))
    return command


def forget() -> bool:
    """Take back the confirmation for this directory; False when there was none."""
    here = _here()
    if here is None:
        return False
    from agent.store_lock import atomic_write_text, locked_store

    path = confirmed_path()
    with locked_store(path):
        data = _load_confirmed()
        if data.pop(str(here), None) is None:
            return False
        atomic_write_text(path, json.dumps(data, indent=1))
    return True


def criterion() -> Optional[tuple]:
    """``(command, confirmed)`` for this directory, or None. Needs the card to be on."""
    if not enabled():
        return None
    if command := confirmed():
        return command, True
    command = check_command()
    return (command, False) if command else None
