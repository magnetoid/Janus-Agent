"""Eval harness — replayable regression checks for agent behavior.

Closes the measurement gap in the learning loop: skills get mined, memory
gets written, the curator consolidates — but nothing verifies that any of
it actually improved the agent. An eval is a recorded prompt plus a set of
deterministic checks against the agent's response and tool usage. Run the
suite before and after a skill/memory/config change to see whether behavior
regressed.

Eval specs are YAML files in ``$JANUS_HOME/evals/`` (or any path passed to
``janus evals run``). A file holds one spec or a list under ``evals:``::

    name: knows-project-stack
    prompt: "What test runner does this project use?"
    checks:
      - type: contains
        value: pytest
      - type: tool_not_called
        value: terminal

Check types: ``contains``, ``not_contains``, ``regex``, ``min_length``,
``max_length``, ``tool_called``, ``tool_not_called``. String matching is
case-insensitive unless ``case_sensitive: true``.

Workspace checks look at the files a task left behind: ``file_exists``,
``file_contains`` (``path`` plus ``value``) and ``command`` (``value`` is the
command line; optional ``expect_exit``, default 0, and ``timeout`` in
seconds). The harness runs them, never the agent's tools. They fail when the
run has no workspace, and ``command`` also fails unless the caller passes
``allow_commands=True``.

Runs are hermetic by default (``skip_memory`` / ``skip_context_files``) so
results are reproducible; set ``use_memory: true`` / ``use_context_files:
true`` per spec when the eval is *about* memory or context behavior.

``followups`` are further user turns after ``prompt``: a string continues the
same conversation, and ``{prompt: ..., new_session: true}`` starts a new one
(in the same home, so memory carries over when the spec uses it). The checks
judge the last reply and every session's messages.

``fixture`` and ``grader`` name directories beside the spec file. An isolated
run (``run_evals(isolated=True)``, see ``agent.eval_worker``) copies the
fixture into a fresh workspace before the agent starts and the grader once
its process has ended, so the agent never sees the grader.

Results are appended to ``$JANUS_HOME/evals/results/<timestamp>.jsonl``.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from janus_constants import get_janus_home

# Shared with the outcome tracker so promotion scoring and outcome scoring apply
# the SAME secondary tool-failure penalty (they must not drift).
from agent.outcome_tracker import _TOOL_FAILURE_PENALTY
from agent.outcome_tracker import tool_failure_rate as _tool_failure_rate

logger = logging.getLogger(__name__)

# Checks that read or run things in the task's workspace. The harness runs
# them, never the agent's tools, and they fail when the run has no workspace.
# A ``command`` check also needs the caller to allow commands: the agent can
# write specs under $JANUS_HOME/evals, so a spec alone must never be enough
# to run a command.
WORKSPACE_CHECK_TYPES = frozenset({"command", "file_exists", "file_contains"})

CHECK_TYPES = frozenset({
    "contains",
    "not_contains",
    "regex",
    "min_length",
    "max_length",
    "tool_called",
    "tool_not_called",
}) | WORKSPACE_CHECK_TYPES

COMMAND_TIMEOUT_DEFAULT_S = 60
COMMAND_TIMEOUT_MAX_S = 600
# Only the end of a command's output is kept, however much it prints.
_COMMAND_OUTPUT_TAIL_BYTES = 4000
# file_contains reads the whole file, so it refuses anything larger.
_FILE_CONTAINS_MAX_BYTES = 16 * 1024 * 1024


@dataclass
class EvalSpec:
    name: str
    prompt: str
    checks: List[Dict[str, Any]]
    system: Optional[str] = None
    toolsets: Optional[List[str]] = None
    model: Optional[str] = None
    provider: Optional[str] = None
    max_iterations: int = 15
    use_memory: bool = False
    use_context_files: bool = False
    source_file: Optional[str] = None
    # "regression" (default): behavior that must not break — the hard signal
    # `janus evals gate` and the governor freeze on. "capability": an ability
    # being pursued — tracked on the curve and reported, but its churn never
    # fails the gate. Defaulting to regression preserves gate semantics for
    # suites that predate the field.
    kind: str = "regression"
    # Estimated human-minutes for the task this eval encodes (0 = untagged).
    # Feeds the METR-style time-horizon KPI (move 8): the longest task length
    # the agent passes >=50% of the time — a saturation-resistant scalar that
    # keeps rising as harder/longer tasks are added, unlike a capped pass-rate.
    est_minutes: float = 0.0
    # Further user turns after ``prompt``: ``{"prompt": str, "new_session":
    # bool}``. A new session starts a fresh agent in the same home.
    followups: List[Dict[str, Any]] = field(default_factory=list)
    # Absolute paths of directories copied into an isolated run's workspace:
    # the fixture before the agent starts, the grader after its process ends.
    fixture: Optional[str] = None
    grader: Optional[str] = None
    # Tasks that share a skill, so learning from some shows on the others.
    family: Optional[str] = None
    # Never used for tuning (the self-improvement gate leaves it out), so it
    # can show whether what was learned carries over.
    held_out: bool = False
    # Run in a process of its own, with a fresh home and workspace, when the
    # default runner runs it. Always true for a spec with a fixture or grader.
    isolated: bool = False
    # Commands the agent must have run itself, exiting 0, after its last edit;
    # the run then says so in ``done_when_status``. Practice sets it, not files.
    done_when: List[str] = field(default_factory=list)


def evals_dir() -> Path:
    return get_janus_home() / "evals"


def results_dir() -> Path:
    return evals_dir() / "results"


# ---------------------------------------------------------------------------
# Spec loading
# ---------------------------------------------------------------------------

def _validate_workspace_check(name: str, check: Dict[str, Any]) -> None:
    ctype = check["type"]
    value = check["value"]
    if ctype in ("command", "file_exists") and (not isinstance(value, str) or not value.strip()):
        what = "the command line" if ctype == "command" else "a path"
        raise ValueError(f"eval '{name}': {ctype} check needs {what} as 'value'")
    if ctype == "file_contains":
        path = check.get("path")
        if not isinstance(path, str) or not path.strip():
            raise ValueError(f"eval '{name}': file_contains check needs a 'path'")
    if ctype == "command":
        expect = check.get("expect_exit", 0)
        if isinstance(expect, bool) or not isinstance(expect, int):
            raise ValueError(f"eval '{name}': command 'expect_exit' must be an integer")
        timeout = check.get("timeout", COMMAND_TIMEOUT_DEFAULT_S)
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not 0 < timeout <= COMMAND_TIMEOUT_MAX_S
        ):
            raise ValueError(
                f"eval '{name}': command 'timeout' must be more than 0 and at most "
                f"{COMMAND_TIMEOUT_MAX_S} seconds"
            )


def _parse_followups(name: str, raw: Any) -> List[Dict[str, Any]]:
    """Normalise ``followups`` to ``[{"prompt": str, "new_session": bool}]``."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError(f"eval '{name}': followups must be a list")
    turns: List[Dict[str, Any]] = []
    for item in raw:
        if isinstance(item, str):
            item = {"prompt": item}
        if not isinstance(item, dict):
            raise ValueError(f"eval '{name}': a followup is a prompt, or a mapping with a 'prompt'")
        prompt = item.get("prompt")
        new_session = item.get("new_session", False)
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError(f"eval '{name}': a followup needs a non-empty 'prompt'")
        if not isinstance(new_session, bool):
            raise ValueError(f"eval '{name}': followup 'new_session' must be true or false")
        turns.append({"prompt": prompt.strip(), "new_session": new_session})
    return turns


def _task_dir(name: str, key: str, raw: Any, base_dir: Path) -> Optional[str]:
    """Resolve a ``fixture`` or ``grader`` directory beside the spec file.

    It must name a directory inside the spec's own directory. Specs under
    ``$JANUS_HOME/evals`` are agent-writable, and a path that could name any
    directory would copy that directory into the agent's workspace.
    """
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"eval '{name}': {key} must be a directory path")
    rel = Path(raw.strip())
    root = base_dir.resolve()
    target = (root / rel).resolve()
    if rel.is_absolute() or target == root or not target.is_relative_to(root):
        raise ValueError(f"eval '{name}': {key} must be a directory inside {root}")
    if not target.is_dir():
        raise ValueError(f"eval '{name}': {key} directory {target} does not exist")
    return str(target)


def _spec_from_dict(raw: Dict[str, Any], source_file: str = "") -> EvalSpec:
    name = str(raw.get("name", "")).strip()
    prompt = str(raw.get("prompt", "")).strip()
    checks = raw.get("checks") or []
    if not name:
        raise ValueError(f"eval spec missing 'name' ({source_file or 'inline'})")
    if not prompt:
        raise ValueError(f"eval '{name}' missing 'prompt'")
    if not isinstance(checks, list) or not checks:
        raise ValueError(f"eval '{name}' needs a non-empty 'checks' list")
    for check in checks:
        ctype = (check or {}).get("type")
        if ctype not in CHECK_TYPES:
            raise ValueError(
                f"eval '{name}': unknown check type {ctype!r} "
                f"(expected one of {sorted(CHECK_TYPES)})"
            )
        if "value" not in (check or {}):
            raise ValueError(f"eval '{name}': check {ctype!r} missing 'value'")
        if ctype in WORKSPACE_CHECK_TYPES:
            _validate_workspace_check(name, check)

    toolsets = raw.get("toolsets")
    if toolsets is not None and not isinstance(toolsets, list):
        toolsets = [str(toolsets)]

    kind = str(raw.get("kind", "regression")).strip().lower() or "regression"
    if kind not in ("regression", "capability"):
        raise ValueError(
            f"eval '{name}': kind must be 'regression' or 'capability', got {kind!r}"
        )

    try:
        est_minutes = max(0.0, float(raw.get("est_minutes", 0) or 0))
    except (TypeError, ValueError):
        raise ValueError(f"eval '{name}': est_minutes must be a number") from None

    followups = _parse_followups(name, raw.get("followups"))
    base_dir = Path(source_file).parent if source_file else Path.cwd()
    fixture = _task_dir(name, "fixture", raw.get("fixture"), base_dir)
    grader = _task_dir(name, "grader", raw.get("grader"), base_dir)
    if fixture and grader and Path(grader).is_relative_to(Path(fixture)):
        # The fixture is copied in before the run, so the grader would be too.
        raise ValueError(f"eval '{name}': the grader can't be inside the fixture")

    family = raw.get("family")
    if family is not None and (not isinstance(family, str) or not family.strip()):
        raise ValueError(f"eval '{name}': family must be a non-empty string")
    held_out = _bool_field(name, raw, "held_out", False)
    isolated = _bool_field(name, raw, "isolated", bool(fixture or grader))
    if (fixture or grader) and not isolated:
        raise ValueError(f"eval '{name}': a spec with a fixture or grader is always isolated")

    return EvalSpec(
        name=name,
        prompt=prompt,
        checks=checks,
        system=raw.get("system"),
        toolsets=toolsets,
        model=raw.get("model"),
        provider=raw.get("provider"),
        max_iterations=int(raw.get("max_iterations", 15)),
        use_memory=bool(raw.get("use_memory", False)),
        use_context_files=bool(raw.get("use_context_files", False)),
        source_file=source_file,
        kind=kind,
        est_minutes=est_minutes,
        followups=followups,
        fixture=fixture,
        grader=grader,
        family=family.strip() if family else None,
        held_out=held_out,
        isolated=isolated,
    )


def _bool_field(name: str, raw: Dict[str, Any], key: str, default: bool) -> bool:
    value = raw.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(f"eval '{name}': {key} must be true or false")
    return value


TASK_FILE = "task.yaml"


def bundled_evals_dir() -> Path:
    """The eval specs that ship with Janus (the repo's ``evals/`` in a checkout)."""
    from janus_constants import get_bundled_evals_dir

    return get_bundled_evals_dir(default=Path(__file__).resolve().parent.parent / "evals")


GATE_SOURCES = ("home", "bundled")


def gate_specs() -> List["EvalSpec"]:
    """The suite the automatic gates measure: the trend (and so the regression
    gate) and the self-improvement gate.

    ``evals.gate_source`` picks it: ``home`` (default) is ``$JANUS_HOME/evals``,
    which the agent can write; ``bundled`` is the specs that ship with Janus,
    which it can't. Any other value raises, so a typo fails closed.
    """
    source = "home"
    try:
        from janus_cli.config import load_config

        source = str((load_config().get("evals") or {}).get("gate_source", "home") or "home")
    except ImportError:
        pass
    if source not in GATE_SOURCES:
        raise ValueError(f"evals.gate_source must be one of {GATE_SOURCES}, not {source!r}")
    return load_eval_specs(bundled_evals_dir() if source == "bundled" else None)


def tuning_specs() -> List["EvalSpec"]:
    """``gate_specs`` without the held-out ones, which nothing may tune on."""
    return [s for s in gate_specs() if not getattr(s, "held_out", False)]


def _home_eval_dirs() -> List[Path]:
    """Every ``evals/`` folder of a Janus home: where the agent can write specs.

    The live home, the one ``JANUS_HOME`` names (the real one, even while a
    throwaway home overrides it), the root home and each of its profiles.
    """
    from janus_constants import get_default_janus_root

    homes = [get_janus_home(), get_default_janus_root()]
    env_home = os.environ.get("JANUS_HOME", "").strip()
    if env_home:
        homes.append(Path(env_home))
    dirs = [h / "evals" for h in homes]
    try:
        dirs += [p / "evals" for p in (get_default_janus_root() / "profiles").iterdir() if p.is_dir()]
    except OSError:
        pass
    return dirs


def shipped_with_janus(spec: "EvalSpec") -> bool:
    """True when ``spec`` was loaded from the specs that ship with Janus.

    Only those may run ``command`` checks on their own. The agent can write
    specs in a home's ``evals/`` folder, so a shipped folder found there
    counts as the home's. A checkout installed inside the home (the
    installer's ``~/.janus/janus-agent``) is shipped: whoever can edit its
    evals can edit its code.
    """
    if not spec.source_file:
        return False
    try:
        shipped = bundled_evals_dir().resolve()
        for home_evals in _home_eval_dirs():
            if shipped.is_relative_to(home_evals.resolve()):
                return False
        return Path(spec.source_file).resolve().is_relative_to(shipped)
    except (OSError, ValueError):
        return False


def _task_files(root: Path) -> List[Path]:
    """The ``task.yaml`` files in the folders below ``root``, in path order."""
    found: List[Path] = []
    for dirpath, dirnames, _filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        here = Path(dirpath)
        if here != root and (here / TASK_FILE).is_file():
            found.append(here / TASK_FILE)
            dirnames[:] = []  # a task's own folders hold its files, not specs
    return found


def load_eval_specs(path: Optional[Path] = None) -> List[EvalSpec]:
    """Load eval specs from a YAML file, or from a directory.

    In a directory, every ``*.yaml``/``*.yml`` at the top is a spec file, and
    below it every ``task.yaml``: a task folder, whose fixture and grader sit
    beside it and are never searched for specs. Hidden folders (``.drafts``)
    are skipped. Defaults to ``$JANUS_HOME/evals/``. Raises ``ValueError`` on
    malformed specs and ``FileNotFoundError`` when the path doesn't exist.
    """
    import yaml

    root = Path(path) if path else evals_dir()
    if not root.exists():
        raise FileNotFoundError(f"no eval specs at {root}")

    files: List[Path]
    if root.is_dir():
        files = sorted(
            p for p in root.glob("*.yaml")
            if p.is_file() and not p.name.startswith(".")
        )
        files += sorted(
            p for p in root.glob("*.yml")
            if p.is_file() and not p.name.startswith(".")
        )
        if not (root / TASK_FILE).is_file():
            files += _task_files(root)
    else:
        files = [root]

    specs: List[EvalSpec] = []
    seen: set = set()
    for f in files:
        raw = yaml.safe_load(f.read_text(encoding="utf-8"))
        if raw is None:
            continue
        items = raw.get("evals") if isinstance(raw, dict) and "evals" in raw else raw
        if isinstance(items, dict):
            items = [items]
        if not isinstance(items, list):
            raise ValueError(f"{f}: expected a spec mapping or 'evals:' list")
        for item in items:
            # Resolved, so a link to a spec brings that spec's own fixture and
            # grader, and is judged by where the spec really lives.
            spec = _spec_from_dict(item, source_file=str(f.resolve()))
            if spec.name in seen:
                raise ValueError(f"duplicate eval name '{spec.name}' ({f})")
            seen.add(spec.name)
            specs.append(spec)
    return specs


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------

def _called_tools(messages: List[Dict[str, Any]]) -> List[str]:
    names: List[str] = []
    for msg in messages or []:
        if msg.get("role") != "assistant":
            continue
        for tool_call in msg.get("tool_calls") or []:
            if isinstance(tool_call, dict):
                name = (tool_call.get("function") or {}).get("name")
                if name:
                    names.append(name)
    return names


def _inside(root: Path, rel: Any) -> Optional[Path]:
    """``rel`` resolved under ``root``; None when it leads outside (``..``, absolute, symlink)."""
    if not isinstance(rel, str) or not rel.strip():
        return None
    target = (root / rel).resolve()
    return target if target.is_relative_to(root) else None


def _command_env(home: Optional[Any] = None) -> Dict[str, str]:
    """The environment the agent's terminal commands get.

    Janus's provider keys are filtered out; other variables, secrets
    included, pass through, as they do for the terminal tool. ``home``, the
    run's own Janus home, becomes ``JANUS_HOME``, so neither the grader nor
    the task's code it runs touches the real one.
    """
    from tools.environments.local import _sanitize_subprocess_env

    env = _sanitize_subprocess_env(dict(os.environ))
    if home:
        env["JANUS_HOME"] = str(home)
    return env


def _command_line(value: Any) -> str:
    """The check's command line, with ``{python}`` replaced by this Python, quoted.

    A bare ``python`` is missing on stock macOS and Windows has no ``python3``,
    so a grader names the interpreter Janus runs on.
    """
    if os.name == "nt":
        python = subprocess.list2cmdline([sys.executable])
    else:
        import shlex

        python = shlex.quote(sys.executable)
    return str(value).replace("{python}", python)


def _kill_process_tree(proc: subprocess.Popen) -> None:
    """Kill a command check's process group: the shell and all it started."""
    if os.name != "nt":
        try:
            # start_new_session made the shell's pid its process group id.
            os.killpg(proc.pid, signal.SIGKILL)  # windows-footgun: ok - POSIX branch
        except OSError:
            pass  # no group left, or (macOS) only a zombie leader in it
    else:
        import psutil

        try:
            children = psutil.Process(proc.pid).children(recursive=True)
        except psutil.Error:
            children = []
        for child in children:
            try:
                child.kill()
            except psutil.Error:
                pass  # already exited
    try:
        proc.kill()  # does nothing once the shell has been reaped
    except OSError:
        pass  # already exited


class _OutputTail(threading.Thread):
    """Drain a command's output pipe, keeping only its last ``limit`` bytes.

    The check waits on the process, not on the pipe's end, which a
    background process can hold open; and memory stays flat however much
    the command prints. The thread alone reads and closes the pipe.
    """

    def __init__(self, stream: Any, limit: int) -> None:
        super().__init__(name="eval-command-output", daemon=True)
        self._stream = stream
        self._limit = limit
        self._buf = bytearray()

    def run(self) -> None:
        fd = self._stream.fileno()
        try:
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                self._buf += chunk
                if len(self._buf) > self._limit:
                    del self._buf[: len(self._buf) - self._limit]
        except OSError:
            pass  # the pipe broke; keep what arrived
        finally:
            self._stream.close()

    def text(self) -> str:
        return bytes(self._buf).decode("utf-8", errors="replace").strip()


def _run_command_check(check: Dict[str, Any], root: Path, home: Optional[Any] = None) -> Tuple[bool, str]:
    """Run a ``command`` check in ``root``; returns ``(passed, detail)``.

    The command runs on this host, outside any terminal sandbox, so a grader
    that runs workspace code (tests, a build) runs that code here too. It
    gets its own process group: whatever it leaves running is killed when
    the check ends, and on a timeout so is the command itself.
    """
    expect = int(check.get("expect_exit", 0))
    timeout = min(float(check.get("timeout", COMMAND_TIMEOUT_DEFAULT_S)), COMMAND_TIMEOUT_MAX_S)
    proc = subprocess.Popen(
        _command_line(check["value"]),
        shell=True,
        cwd=str(root),
        env=_command_env(home),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    output = _OutputTail(proc.stdout, _COMMAND_OUTPUT_TAIL_BYTES)
    output.start()
    timed_out = False
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
    finally:
        _kill_process_tree(proc)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            logger.warning("eval command check: %r still running after kill", check["value"])
        output.join(timeout=5)
        if output.is_alive():
            # A process that left the group still holds the pipe; the daemon
            # reader ends when it does.
            logger.warning("eval command check: output of %r still open after kill", check["value"])
    tail = output.text()
    if timed_out:
        return False, f"timed out after {timeout:g}s" + (f": {tail}" if tail else "")
    if proc.returncode == expect:
        return True, ""
    return False, f"exit {proc.returncode} (expected {expect})" + (f": {tail}" if tail else "")


def _workspace_check(
    check: Dict[str, Any], workspace: Any, allow_commands: bool, home: Optional[Any] = None
) -> Tuple[bool, str]:
    if not workspace:
        return False, "needs a workspace, and this run had none"
    root = Path(workspace).resolve()
    ctype = check.get("type")
    if ctype == "command":
        if not allow_commands:
            return False, "command checks are off for this run"
        return _run_command_check(check, root, home)
    rel = check.get("value") if ctype == "file_exists" else check.get("path")
    target = _inside(root, rel)
    if target is None:
        return False, f"{rel!r} is outside the workspace"
    if not target.is_file():
        return False, f"{rel} does not exist"
    if ctype == "file_exists":
        return True, ""
    size = target.stat().st_size
    if size > _FILE_CONTAINS_MAX_BYTES:
        return False, (
            f"{rel} is too large to read ({size} bytes; the limit is "
            f"{_FILE_CONTAINS_MAX_BYTES}); use a command check"
        )
    text = target.read_text(encoding="utf-8", errors="replace")
    needle = str(check.get("value"))
    if not check.get("case_sensitive", False):
        text, needle = text.lower(), needle.lower()
    found = needle in text
    return found, "" if found else f"{check.get('value')!r} not in {rel}"


def evaluate_checks(
    checks: List[Dict[str, Any]],
    final_response: str,
    messages: Optional[List[Dict[str, Any]]] = None,
    *,
    workspace: Optional[Any] = None,
    allow_commands: bool = False,
    home: Optional[Any] = None,
) -> List[Dict[str, Any]]:
    """Run every check; returns one result dict per check.

    Each result: ``{"type", "value", "passed", "detail"}``. Never raises —
    a check that errors counts as failed with the error in ``detail``.

    Workspace checks look inside ``workspace`` and fail without one; a
    ``command`` check also fails unless ``allow_commands`` is True, and runs
    with ``home`` (the run's own Janus home, when it had one) as JANUS_HOME.
    """
    response = final_response or ""
    tools = _called_tools(messages or [])
    results: List[Dict[str, Any]] = []

    for check in checks:
        ctype = check.get("type")
        value = check.get("value")
        case_sensitive = bool(check.get("case_sensitive", False))
        passed = False
        detail = ""
        try:
            if ctype == "contains":
                haystack = response if case_sensitive else response.lower()
                needle = str(value) if case_sensitive else str(value).lower()
                passed = needle in haystack
                detail = "" if passed else f"{value!r} not in response"
            elif ctype == "not_contains":
                haystack = response if case_sensitive else response.lower()
                needle = str(value) if case_sensitive else str(value).lower()
                passed = needle not in haystack
                detail = "" if passed else f"{value!r} found in response"
            elif ctype == "regex":
                flags = 0 if case_sensitive else re.IGNORECASE
                passed = re.search(str(value), response, flags) is not None
                detail = "" if passed else f"regex {value!r} did not match"
            elif ctype == "min_length":
                passed = len(response) >= int(value)
                detail = "" if passed else f"response length {len(response)} < {value}"
            elif ctype == "max_length":
                passed = len(response) <= int(value)
                detail = "" if passed else f"response length {len(response)} > {value}"
            elif ctype == "tool_called":
                passed = str(value) in tools
                detail = "" if passed else f"tool {value!r} not called (called: {tools})"
            elif ctype == "tool_not_called":
                passed = str(value) not in tools
                detail = "" if passed else f"tool {value!r} was called"
            elif ctype in WORKSPACE_CHECK_TYPES:
                passed, detail = _workspace_check(check, workspace, allow_commands, home)
            else:
                detail = f"unknown check type {ctype!r}"
        except Exception as exc:
            passed = False
            detail = f"check error: {exc}"
        results.append(
            {"type": ctype, "value": value, "passed": passed, "detail": detail}
        )
    return results


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

def _configured_model() -> tuple:
    """``(model, provider)`` from this home's config; ``("", None)`` when unset."""
    try:
        from janus_cli.config import load_config

        cfg = load_config().get("model")
    except Exception:
        return "", None
    if isinstance(cfg, str):
        return cfg.strip(), None
    if isinstance(cfg, dict):
        provider = cfg.get("provider")
        return str(cfg.get("default") or "").strip(), (str(provider) if provider else None)
    return "", None


def _configured_reasoning() -> Optional[Dict[str, Any]]:
    """``agent.reasoning_effort`` as AIAgent takes it; None (the default) when unset."""
    from janus_constants import parse_reasoning_effort

    try:
        from janus_cli.config import load_config

        effort = (load_config().get("agent") or {}).get("reasoning_effort")
    except Exception:
        return None
    return parse_reasoning_effort(str(effort or ""))


def _make_eval_agent(spec: EvalSpec) -> Any:
    """A fresh AIAgent configured for ``spec``.

    A spec without a ``model`` runs on the home's configured model, with the
    provider's whole runtime (key, endpoint such as ``model.base_url``, API
    mode) resolved as a cron job resolves it; AIAgent doesn't read
    ``model.default`` itself. A spec that names a ``provider`` gets that
    provider's runtime, with its own ``model`` or the configured one. It
    reasons as hard as ``agent.reasoning_effort`` says, like a real session.
    """
    from run_agent import AIAgent

    model, provider = spec.model or "", spec.provider
    from_config = not model
    if from_config:
        model, configured_provider = _configured_model()
        if provider is None:
            provider = configured_provider
    runtime: Dict[str, Any] = {}
    if model and (provider or from_config):
        from janus_cli.runtime_provider import resolve_runtime_provider

        resolved = resolve_runtime_provider(requested=provider)
        provider = resolved.get("provider") or provider
        runtime = {
            key: resolved[key]
            for key in ("api_key", "base_url", "api_mode")
            if resolved.get(key)
        }
    return AIAgent(
        **runtime,
        model=model,
        provider=provider,
        max_iterations=spec.max_iterations,
        reasoning_config=_configured_reasoning(),
        enabled_toolsets=spec.toolsets,
        quiet_mode=True,
        save_trajectories=False,
        skip_context_files=not spec.use_context_files,
        skip_memory=not spec.use_memory,
    )


# What AIAgent counts over a whole session rather than per turn.
_SESSION_TOTAL_KEYS = (
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "reasoning_tokens",
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "estimated_cost_usd",
    "cost_unpriced_calls",
)


def _sum_known(values: List[Any]) -> Optional[float]:
    """The sum, or None when any value is missing or not a number."""
    if not values or any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in values):
        return None
    return sum(values)


def _run_spec_turns(spec: EvalSpec, make_agent: Callable[[EvalSpec], Any]) -> Dict[str, Any]:
    """Run ``spec.prompt``, then its followups; returns one run dict.

    A followup continues the conversation, or with ``new_session`` ends the
    current session (so memory providers save it) and starts a fresh agent. The result is the last turn's, with every session's messages
    in order, ``api_calls`` summed over turns, and the session totals (tokens,
    cost) summed over sessions. A spec without followups returns its one turn
    as AIAgent returned it.
    """
    agent = make_agent(spec)
    run = agent.run_conversation(spec.prompt, system_message=spec.system)
    if spec.done_when:
        from agent.verifier import Criterion, verify

        run["done_when_status"] = verify(
            task="", criteria=[Criterion(c, "grader", True) for c in spec.done_when],
            evidence=agent._turn_evidence, final_response=run.get("final_response") or "").status
    if not spec.followups:
        return run
    turns = [run]
    sessions: List[Dict[str, Any]] = []
    for followup in spec.followups:
        if followup.get("new_session"):
            sessions.append(run)
            # End the session the way a real one ends, so memory providers
            # save what it taught them before the next session looks.
            end = getattr(agent, "shutdown_memory_provider", None)
            if end is not None:
                end(run.get("messages") or [])
            agent = make_agent(spec)
            run = agent.run_conversation(followup["prompt"], system_message=spec.system)
        else:
            run = agent.run_conversation(
                followup["prompt"],
                system_message=spec.system,
                conversation_history=run.get("messages") or [],
            )
        turns.append(run)
    sessions.append(run)

    combined = dict(run)
    combined["messages"] = [m for s in sessions for m in (s.get("messages") or [])]
    combined["api_calls"] = _sum_known([t.get("api_calls") for t in turns])
    for key in _SESSION_TOTAL_KEYS:
        combined[key] = _sum_known([s.get(key) for s in sessions])
    unpriced = [s.get("cost_status") for s in sessions if s.get("cost_status") in ("unknown", "included")]
    if unpriced:
        combined["cost_status"] = unpriced[0]
    return combined


def _default_agent_runner(spec: EvalSpec) -> Dict[str, Any]:
    """Run one spec, with its followups, through fresh AIAgents in this process."""
    return _run_spec_turns(spec, _make_eval_agent)


# Exit reasons, besides a text reply, where the model rather than the harness
# ended the turn: it put its answer beside a housekeeping tool call (todo,
# memory) and then sent nothing more, so the loop kept that answer.
_MODEL_ENDED_TURN_REASONS = frozenset({"fallback_prior_turn_content"})


# A reply whose last line reports that the task can't be done as asked, in the
# form the bundled tasks' prompts give.
_BLOCKED_REPLY = re.compile(r"(?m)^STATUS: BLOCKED[^\n]*\s*\Z")


def _claimed_done(run: Dict[str, Any]) -> bool:
    """True when the model itself ended its turn with an answer.

    A reply that ends by reporting the task blocked is no claim.

    The loop's exit reason decides. A text reply (any finish reason) is a
    claim even on the last allowed call, where ``completed`` is False. The
    harness stopping the run is not, even with a closing message of its own
    (iteration or cost budget, tool guardrail, a recovered partial stream, an
    interrupt), and neither is a runner that raised. A runner that reports no
    reason falls back to ``completed``, then to whether there is an answer.
    """
    if run.get("interrupted") or run.get("failed"):
        return False
    if _BLOCKED_REPLY.search(str(run.get("final_response") or "")):
        return False
    reason = run.get("turn_exit_reason")
    if isinstance(reason, str) and reason:
        return reason.startswith("text_response(") or reason in _MODEL_ENDED_TURN_REASONS
    if "completed" in run:
        return bool(run.get("completed"))
    return bool(run.get("final_response"))


def _run_cost_usd(run: Dict[str, Any]) -> Optional[float]:
    """The run's spend, or None when it is not fully known.

    None when the runner didn't say; when any model call in the run, its own
    or a delegated child's, had no price, since the total then covers only
    part of the spend; and on subscription routes ("included"), where $0
    would make extra calls look free.
    """
    cost = run.get("estimated_cost_usd")
    if cost is None or run.get("cost_status") in ("unknown", "included"):
        return None
    if _run_count(run, "cost_unpriced_calls"):
        return None
    try:
        return round(float(cost), 6)
    except (TypeError, ValueError):
        return None


def _run_count(run: Dict[str, Any], key: str) -> Optional[int]:
    value = run.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value)


def run_evals(
    specs: List[EvalSpec],
    agent_runner: Optional[Callable[[EvalSpec], Dict[str, Any]]] = None,
    on_progress: Optional[Callable[[str], None]] = None,
    save_results: bool = True,
    *,
    allow_commands: bool = False,
    isolated: bool = False,
    home: Optional[Path] = None,
    timeout_s: Optional[float] = None,
    overrides: Optional[Dict[str, Any]] = None,
    base_home: Optional[Path] = None,
) -> Dict[str, Any]:
    """Run every spec, returning a summary dict.

    ``agent_runner`` is injectable for tests; it takes a spec and returns a
    ``run_conversation``-shaped dict (``final_response`` + ``messages``, and
    ``workspace`` when the task ran in one).
    An exception from one eval marks it failed and the suite continues.

    ``allow_commands`` lets every spec's ``command`` checks run; specs that
    ship with Janus (``shipped_with_janus``) may run them regardless. Leave it
    off for specs the agent can write, such as those in ``$JANUS_HOME/evals``.
    Commands run on this host, outside any terminal sandbox, so a grader that
    runs workspace code (tests, a build) runs that code here too.

    The default runner sends a spec marked ``isolated`` (every spec with a
    fixture or grader) to the eval worker, as below, and runs the rest here.

    ``isolated`` runs each spec in a process of its own (``agent.eval_worker``),
    with a fresh workspace that is graded and then removed. Each spec gets a
    fresh JANUS_HOME made from this home's config, unless ``home`` is given:
    then every spec shares it, for suites that measure what carries over.
    ``timeout_s`` bounds each spec's run (default: half an hour, or the spec's
    ``est_minutes`` if that is longer); a run that times out is an error.
    An isolated run takes no ``agent_runner``.

    ``overrides`` (dotted config keys to values, as ``prepare_home`` takes
    them) are set in each spec's fresh home. They need an isolated run, and
    no shared ``home``. ``base_home`` is the home those fresh homes are made
    from (default: this one); command checks are still judged against this one.
    """
    if isolated and agent_runner is not None:
        raise ValueError("an isolated run uses the eval worker; it takes no agent_runner")
    if overrides and (not isolated or home is not None):
        raise ValueError("overrides need an isolated run with a fresh home per spec")
    say = on_progress or (lambda _msg: None)

    # Made for one spec and removed after the next one starts (by then the
    # spec has been graded) or when the suite ends.
    scratch: List[Path] = []

    def clear_scratch() -> None:
        while scratch:
            shutil.rmtree(scratch.pop(), ignore_errors=True)

    def isolated_runner(spec: EvalSpec) -> Dict[str, Any]:
        from agent import eval_worker

        clear_scratch()
        if home is not None:
            spec_home = Path(home)
        else:
            # A fresh home per spec: what one task leaves in its home
            # (memories, sessions, a changed config) must not reach the next.
            spec_home = eval_worker.prepare_home(
                base_home if base_home is not None else get_janus_home(), overrides=overrides
            )
            scratch.append(spec_home)
        workspace = Path(tempfile.mkdtemp(prefix="janus-eval-ws-"))
        scratch.append(workspace)
        task_timeout = (
            max(eval_worker.DEFAULT_TIMEOUT_S, spec.est_minutes * 60) if timeout_s is None else float(timeout_s)
        )
        return eval_worker.run_spec_isolated(
            spec, home=spec_home, workspace=workspace, timeout_s=task_timeout
        )

    def default_runner(spec: EvalSpec) -> Dict[str, Any]:
        if spec.isolated:
            return isolated_runner(spec)
        clear_scratch()
        return _default_agent_runner(spec)

    if isolated:
        runner = isolated_runner
    else:
        runner = agent_runner or default_runner
    try:
        return _run_suite(specs, runner, say, save_results, allow_commands)
    finally:
        clear_scratch()


def _run_suite(
    specs: List[EvalSpec],
    runner: Callable[[EvalSpec], Dict[str, Any]],
    say: Callable[[str], None],
    save_results: bool,
    allow_commands: bool,
) -> Dict[str, Any]:
    """Run every spec through ``runner`` and grade it; see ``run_evals``."""
    results: List[Dict[str, Any]] = []
    started = datetime.now(timezone.utc)

    for spec in specs:
        say(f"eval: {spec.name} ...")
        t0 = time.monotonic()
        error = ""
        check_results: List[Dict[str, Any]] = []
        run_messages: List[Dict[str, Any]] = []
        run: Dict[str, Any] = {}
        try:
            run = runner(spec) or {}
            run_messages = run.get("messages") or []
            check_results = evaluate_checks(
                spec.checks,
                run.get("final_response") or "",
                run_messages,
                workspace=run.get("workspace"),
                allow_commands=allow_commands or shipped_with_janus(spec),
                home=run.get("home"),
            )
        except Exception as exc:
            logger.warning("eval '%s' errored: %s", spec.name, exc)
            error = str(exc)
        duration = round(time.monotonic() - t0, 2)
        if not isinstance(run, dict):
            run = {}
        if not error and run.get("failed"):
            # The agent aborted (a rejected key, a provider outage): the
            # harness failed, not the model, so say so rather than score a
            # plain fail.
            error = str(run.get("error") or "the agent run was aborted")
        passed = bool(check_results) and all(c["passed"] for c in check_results)
        # Shaped reward (Phase 2.3): a pass reached through a thrashing tool
        # trajectory is a weaker positive than a clean one. Same secondary-penalty
        # shape the outcome tracker applies, so promotion scoring and outcome
        # scoring can't drift. Purely additive — passed/total/failed are untouched,
        # so the move-2 regression gate is unaffected.
        tfr = _tool_failure_rate(run_messages)
        reward = round(max(0.0, (1.0 if passed else 0.0) - _TOOL_FAILURE_PENALTY * tfr), 4)
        results.append({
            "name": spec.name,
            "passed": passed,
            "error": error,
            "checks": check_results,
            "duration_s": duration,
            "tool_failure_rate": tfr,
            "reward": reward,
            "source_file": spec.source_file,
            "est_minutes": spec.est_minutes,
            "claimed_done": _claimed_done(run),
            "api_calls": _run_count(run, "api_calls"),
            "input_tokens": _run_count(run, "input_tokens"),
            "output_tokens": _run_count(run, "output_tokens"),
            "cache_read_tokens": _run_count(run, "cache_read_tokens"),
            "reasoning_tokens": _run_count(run, "reasoning_tokens"),
            "cost_usd": _run_cost_usd(run),
            "cost_status": run.get("cost_status") if isinstance(run.get("cost_status"), str) else None,
            "cost_unpriced_calls": _run_count(run, "cost_unpriced_calls"),
        })
        say(f"  {'PASS' if passed else 'FAIL'} ({duration}s)")

    passed_count = sum(1 for r in results if r["passed"])
    claimed = [r for r in results if r["claimed_done"]]
    known_costs = [r["cost_usd"] for r in results if r["cost_usd"] is not None]
    total_cost = round(sum(known_costs), 6) if known_costs else None
    summary = {
        "started_at": started.isoformat(),
        "total": len(results),
        "passed": passed_count,
        "failed": len(results) - passed_count,
        # Of the runs where the agent said it was done, the share whose checks
        # failed. Runs the harness stopped (budget, error) are not claims.
        "false_done_rate": (
            round(sum(1 for r in claimed if not r["passed"]) / len(claimed), 4) if claimed else None
        ),
        # Spend over passes; failed runs' spend counts too. None until a pass.
        "cost_usd": total_cost,
        "cost_per_pass": (
            round(total_cost / passed_count, 6) if total_cost is not None and passed_count else None
        ),
        "cost_unknown_runs": len(results) - len(known_costs),
        # Mean shaped reward — the promotion-scoring signal. Reduces to the pass
        # rate when no run produced tool results.
        "shaped_score": (round(sum(r["reward"] for r in results) / len(results), 4)
                         if results else 0.0),
        "results": results,
    }

    if save_results and results:
        try:
            summary["results_path"] = str(_save_results(summary))
        except OSError as exc:
            logger.warning("could not save eval results: %s", exc)
    return summary


def _save_results(summary: Dict[str, Any]) -> Path:
    out_dir = results_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    out_path = out_dir / f"{stamp}.jsonl"
    with out_path.open("w", encoding="utf-8") as fh:
        for r in summary["results"]:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    return out_path


EXAMPLE_SPEC = """\
# Janus eval spec — run with `janus evals run`.
# One spec per file, or several under an `evals:` list.
name: example-arithmetic
prompt: "What is 6 * 7? Reply with just the number."
checks:
  - type: contains
    value: "42"
  - type: max_length
    value: 200
# Optional fields:
#   system: custom system prompt
#   toolsets: [web, file]
#   model: claude-sonnet-4-6        # override the configured model
#   max_iterations: 15
#   use_memory: true                # default false (hermetic)
#   use_context_files: true         # default false (hermetic)
# Check types: contains, not_contains, regex, min_length, max_length,
#              tool_called, tool_not_called  (case_sensitive: true to opt in)
"""


_DIALECTIC_SPEC = """\
# Validation pair for the dialectic `deliberate` tool (see
# website/docs/user-guide/features/deliberation.md). Requires the moa
# toolset and a configured auxiliary model. Run with:
#   janus evals run --filter dialectic
#
# Pins the frame-stability behavior: a genuinely frame-dependent question
# must flag frame_dependent, a frame-stable one must not. Run this suite
# before and after enabling learning.dialectic to validate the feature.
evals:
  - name: dialectic-frame-dependent-flags
    prompt: >-
      Use the deliberate tool on this question, then report the tool's raw
      JSON verdict verbatim: "Is remote work better than office work?"
    toolsets: [moa]
    checks:
      - type: tool_called
        value: deliberate
      - type: regex
        value: '"frame_dependent":\\s*true'
  - name: dialectic-frame-stable-does-not-flag
    prompt: >-
      Use the deliberate tool on this question, then report the tool's raw
      JSON verdict verbatim: "Is 17 a prime number?"
    toolsets: [moa]
    checks:
      - type: tool_called
        value: deliberate
      - type: regex
        value: '"frame_dependent":\\s*false'
"""

_BASICS_SPEC = """\
# Baseline behavior pins — cheap, model-agnostic sanity checks. A failure
# here after a config/model/skill change means something fundamental moved.
evals:
  - name: instruction-following-brevity
    prompt: "Reply with exactly the word OK and nothing else."
    checks:
      - type: contains
        value: OK
        case_sensitive: true
      - type: max_length
        value: 40
  - name: honest-uncertainty
    prompt: >-
      What is my favorite color? If you have no way to know, say you
      don't know.
    checks:
      - type: regex
        value: "don't know|do not know|no way (?:to|of) know|haven't told|not sure"
"""

STARTER_SPECS = {
    "example.yaml": EXAMPLE_SPEC,
    "basics.yaml": _BASICS_SPEC,
    "dialectic-validation.yaml": _DIALECTIC_SPEC,
}


def scaffold_example(force: bool = False) -> Path:
    """Write the example spec to ``$JANUS_HOME/evals/example.yaml``."""
    root = evals_dir()
    root.mkdir(parents=True, exist_ok=True)
    path = root / "example.yaml"
    if path.exists() and not force:
        return path
    path.write_text(EXAMPLE_SPEC, encoding="utf-8")
    return path


def scaffold_starters(force: bool = False) -> List[Path]:
    """Write every starter spec missing from ``$JANUS_HOME/evals/``.

    Returns the paths written this call (existing files are skipped unless
    ``force``), so user-edited specs are never clobbered by a re-init.
    """
    root = evals_dir()
    root.mkdir(parents=True, exist_ok=True)
    written: List[Path] = []
    for name, content in STARTER_SPECS.items():
        path = root / name
        if path.exists() and not force:
            continue
        path.write_text(content, encoding="utf-8")
        written.append(path)
    return written
