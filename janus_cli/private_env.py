"""Give a child process its environment without showing it to other programs.

On macOS any program of the same user can read the environment a process was
started with, also from inside a sandbox. For runs under ``terminal.sandbox``
Janus therefore starts its own children with a plain environment and passes the
rest, where the API keys are, in an unnamed file only the child can open.
Standard library only: children import this before anything else.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from contextlib import contextmanager
from typing import Any, Iterator, Mapping

FD_NAME = "JANUS_PRIVATE_ENV_FD"
_PLAIN = re.compile(
    r"PATH|HOME|USER|LOGNAME|SHELL|TERM|LANG|LC_\w+|TZ|TMPDIR|VIRTUAL_ENV|PYTHON\w+|__CF_USER_TEXT_ENCODING"
    r"|JANUS_HOME|JANUS_PROFILE|JANUS_TERMINAL_SANDBOX|JANUS_KANBAN_\w+|TERMINAL_ENV")


@contextmanager
def hidden(env: Mapping[str, str]) -> Iterator[tuple[dict[str, str], dict[str, Any]]]:
    """``(environment, extra Popen arguments)`` for a child that calls ``receive``."""
    plain = {k: v for k, v in env.items() if _PLAIN.fullmatch(k)}
    rest = {k: v for k, v in env.items() if k not in plain}
    with tempfile.TemporaryFile() as handle:
        handle.write(json.dumps(rest).encode("utf-8", "surrogateescape"))
        handle.flush()
        handle.seek(0)
        plain[FD_NAME] = str(handle.fileno())
        yield plain, {"pass_fds": (handle.fileno(),)}


def receive() -> None:
    """Take over what ``hidden`` passed. Does nothing in any other process."""
    number = os.environ.pop(FD_NAME, "")
    if not number:
        return
    with os.fdopen(int(number), "rb") as handle:
        os.environ.update(json.loads(handle.read().decode("utf-8", "surrogateescape")))
