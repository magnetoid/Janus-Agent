"""The turn's evidence ledger: what the tools actually did.

Bookkeeping only, with no model call. The tool executor records every call
that ran; the ledger then says what contradicts "it's done" (``findings``),
whether anything was done at all (``did_work``), and shows the record to a
verifier (``digest``). It reads the raw tool results, because the copies
stored in the conversation are truncated and lose their exit codes.

What it can't see: files changed by shell commands or scripts, and the tools a
script calls inside ``execute_code``. It misses those rather than guessing.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import posixpath
import re
from collections import deque
from dataclasses import dataclass
from typing import Any, Deque, Dict, Iterable, List, Optional, Set, Tuple

from agent.check_commands import CheckRun, check_runs, may_run_check, mentions_check, only_looks
from agent.tool_guardrails import MUTATING_TOOL_NAMES
from agent.tool_result_classification import FILE_MUTATING_TOOL_NAMES, file_mutation_result_landed

logger = logging.getLogger(__name__)

MAX_ENTRIES = 200
_MAX_SUMMARY = 500
_MAX_OUTPUT = 1000
_MAX_SCRIPT = 20_000
# Times, durations and addresses.
_EACH_TIME_RE = re.compile(
    r"(?:\d{4}-\d\d-\d\d[T ])?\b\d\d:\d\d:\d\d(?:[.,]\d+)?(?:Z|[+-]\d\d:?\d\d)?"
    r"|\b\d+(?:\.\d+)? ?(?:ms|s|secs?|seconds?|mins?|minutes?)\b|\b0x[0-9a-fA-F]+\b"
)
# Of an oversized text, the part redacted before it is cut to its final size,
# so that a secret isn't cut in half first and missed.
_REDACT_WINDOW = 16_000

# Tools in MUTATING_TOOL_NAMES that leave the user's work as it was.
_NOT_WORK = frozenset({"todo", "memory", "browser_scroll", "browser_navigate", "process"})
_NEVER_RAN = frozenset({"blocked", "pending_approval", "disabled", "error"})
_DOC_SUFFIXES = (".md", ".rst", ".txt")
_TEMP_DIRS = ("/tmp/", "/private/tmp/", "/var/folders/")
_NO_SUCH_FILE_RE = re.compile(r"failed to read file|no such file|file not found", re.I)
_READING_MCP_TOOL_RE = re.compile(r"_(get|list|search|read|fetch|query|find|describe)(_|$)")
# Arguments that hold what is typed somewhere, passwords included.
_TYPED_ARGS = {"browser_type": "text", "process": "data"}
_SHELL_WRITE_RE = re.compile(
    r"\b(?:sed|perl)\b[^|;]{0,300}?\s-\w{0,5}i|>{1,2}\s*(?!/dev/null)[^&\s>]|\b(?:tee|mv|cp|rm|patch|touch|truncate)\b"
    r"|\bgit\s+(?:apply|checkout|restore|mv|rm|am)\b|\.write\w*\(|write_file|open\("
)


@dataclass(frozen=True)
class Finding:
    """Something that contradicts the work being done."""

    kind: str  # "failed_edit", "failing_check" or "stale_check"
    message: str


@dataclass(frozen=True)
class Entry:
    """One tool call, as the digest shows it."""

    tool: str
    summary: str
    outcome: str
    output: str = ""


@dataclass(frozen=True)
class _Check:
    seq: int
    outcome: str
    command: str
    exit_code: Optional[int]


def _as_dict(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, str):
        return {}
    try:
        # Only the first value: hooks may append text to a tool's JSON.
        data, _ = json.JSONDecoder().raw_decode(raw.lstrip())
    except (ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _exit_code(data: Dict[str, Any]) -> Optional[int]:
    code = data.get("exit_code")
    return code if isinstance(code, int) and not isinstance(code, bool) else None


def _redact(text: str) -> str:
    from agent.redact import redact_sensitive_text

    return redact_sensitive_text(text, force=True)


def _head(text: str, limit: int = _MAX_SUMMARY) -> str:
    return _redact(text[:_REDACT_WINDOW])[:limit]


def _tail(text: str, limit: int = _MAX_OUTPUT) -> str:
    return _redact(text[-_REDACT_WINDOW:].strip())[-limit:]


# Quotes, escapes and heredocs, in which spaces are part of the text.
_SPACING_MATTERS_RE = re.compile(r"""['"\\]|<<""")


def _plain(command: Any) -> str:
    """A command as two runs of it are compared: the same text, spacing aside where it surely means nothing."""
    text = str(command or "")
    if _SPACING_MATTERS_RE.search(text):
        return text
    return re.sub(r"[ \t]+", " ", text).strip()


# A shell that moves stays there for the calls that follow.
_CD_RE = re.compile(r"(?:^|&&|;|\n)[ \t]*(?:cd|pushd)[ \t]+(\"[^\"]+\"|'[^']+'|[^\s;&|]+)")
# A check that also changes files.
_REWRITES_RE = re.compile(r"(?:^|\s)--?(?:fix|write|in-place)\b")


def _is_elsewhere(directory: Any) -> bool:
    """Whether a directory is not the one the turn's commands start in, as far as can be told."""
    from agent.runtime_cwd import _session_cwd_override

    path = os.path.expanduser(str(directory))
    # Not resolve_agent_cwd(): in a container or over SSH the directory isn't on this machine.
    start = _session_cwd_override() or os.environ.get("TERMINAL_CWD") or os.getcwd()
    return os.path.realpath(os.path.join(start, path)) != os.path.realpath(start)


def _one_line(text: str, limit: int = 200) -> str:
    from agent.untrusted_content import sanitize_untrusted

    return sanitize_untrusted(" ".join(text.split()))[:limit]


def _result_text(tool_name: str, data: Dict[str, Any], raw_result: Any) -> str:
    """What a call showed, less what differs each time anyway: the same command may get further."""
    if tool_name in FILE_MUTATING_TOOL_NAMES:
        return ""  # the same edit leaves the same file
    text = data.get("output")
    if not isinstance(text, str):
        text = str(raw_result)
    return _EACH_TIME_RE.sub("", text[-_MAX_SCRIPT:])


class TurnEvidence:
    """What one turn's tool calls did. Used from the agent's thread only."""

    def __init__(self) -> None:
        self._entries: Deque[Entry] = deque(maxlen=MAX_ENTRIES)
        self._seq = 0
        self._work: Set[str] = set()  # one hash per distinct piece of work
        self._failed_edits: Set[str] = set()  # paths
        self._edits: Dict[str, int] = {}  # path -> when it last landed
        self._checks: Dict[str, _Check] = {}  # kind -> its latest run
        self._background: Dict[str, _Check] = {}  # process id -> the command it runs
        self._elsewhere = False  # the shell has left the directory it started in
        self._background_elsewhere: Set[str] = set()
        self._runs: Dict[str, Tuple[int, Optional[int]]] = {}  # command -> when it last ran, its exit code
        self._ran_in: Dict[str, str] = {}  # command -> the directory the shell was in, when known
        self._changes: Dict[str, int] = {}  # the command that may have changed something ("": another tool) -> when

    @property
    def entries(self) -> List[Entry]:
        return list(self._entries)

    def record(self, tool_name: str, args: Any, raw_result: Any, *, is_error: bool, shell_cwd: str = "") -> None:
        """Record a call that ran, with the tool's own unmodified result.

        ``shell_cwd`` is where the call left the terminal's shell, when known.
        """
        args = args if isinstance(args, dict) else {}
        data = _as_dict(raw_result)
        self._seq += 1
        if tool_name in FILE_MUTATING_TOOL_NAMES:
            self._record_edit(tool_name, args, data)
        elif tool_name == "terminal":
            self._record_terminal(args, data, shell_cwd)
        elif tool_name == "process":
            self._record_process(args, data)
        elif tool_name == "delegate_task" or (
            tool_name == "execute_code" and mentions_check(str(args.get("code"))[:_MAX_SCRIPT])
        ):
            self._lose_track_of_checks()
        if tool_name in ("terminal", "execute_code"):
            self._clear_edits_made_by(str(args.get("command") or args.get("code") or "")[:_MAX_SCRIPT])
        exit_code = _exit_code(data)
        if exit_code is not None:
            outcome = f"exit {exit_code}"
        else:
            outcome = "failed" if is_error else "ok"
        if self._is_work(tool_name, args):
            self._work.add(self._work_hash(tool_name, args, outcome, _result_text(tool_name, data, raw_result)))
            self._record_change(_plain(args.get("command")) if tool_name == "terminal" else "")
        self._entries.append(self._entry(tool_name, args, data, raw_result, is_error, outcome))

    # -- what happened -----------------------------------------------------

    def _record_edit(self, tool_name: str, args: Dict[str, Any], data: Dict[str, Any]) -> None:
        from agent.tool_dispatch_helpers import _extract_file_mutation_targets

        landed = file_mutation_result_landed(tool_name, json.dumps(data, default=str))
        failed = bool(data.get("error")) or data.get("success") is False
        if not landed and (not failed or _NO_SUCH_FILE_RE.search(str(data.get("error")))):
            return  # unclear, or a wrong guess at where the file is
        for target in _extract_file_mutation_targets(tool_name, args):
            path = posixpath.normpath(target.replace("\\", "/"))
            if not landed:
                self._failed_edits.add(path)
                continue
            self._edits[path] = self._seq
            # By name: a path may be written one way in one call and another
            # way in the next, and a finding that won't go away is worse than
            # a missed one.
            name = posixpath.basename(path)
            self._failed_edits = {p for p in self._failed_edits if posixpath.basename(p) != name}

    def _clear_edits_made_by(self, script: str) -> None:
        """A failed edit that a shell command or script then made another way."""
        if self._failed_edits and _SHELL_WRITE_RE.search(script):
            self._failed_edits = {p for p in self._failed_edits if posixpath.basename(p) not in script}

    def _record_terminal(self, args: Dict[str, Any], data: Dict[str, Any], shell_cwd: str = "") -> None:
        command = args.get("command")
        if not isinstance(command, str):
            return
        exit_code = _exit_code(data)
        if exit_code == -1 and data.get("status") in _NEVER_RAN:
            return
        workdir = args.get("workdir")
        elsewhere = _is_elsewhere(workdir) if workdir else self._elsewhere
        session_id = data.get("session_id")
        if args.get("background") or session_id:
            exit_code = None  # of the launch, not of the command
            if session_id:
                self._background[str(session_id)] = _Check(self._seq, "unknown", command, None)
                if elsewhere:
                    self._background_elsewhere.add(str(session_id))
        if not elsewhere:
            self._record_run(self._seq, command, exit_code)
            self._ran_in[_plain(command)] = "" if workdir else shell_cwd
        for moved in _CD_RE.finditer(command[:_MAX_SCRIPT]):
            self._elsewhere = _is_elsewhere(moved.group(1).strip("'\""))
        self._record_checks(self._seq, command, exit_code)

    def _record_process(self, args: Dict[str, Any], data: Dict[str, Any]) -> None:
        started = self._background.get(str(args.get("session_id")))
        if started is None or data.get("status") not in ("exited", "already_exited"):
            return
        exit_code = _exit_code(data)
        if exit_code is not None:
            del self._background[str(args.get("session_id"))]
            if str(args.get("session_id")) not in self._background_elsewhere:
                self._record_run(started.seq, started.command, exit_code)
            self._record_checks(started.seq, started.command, exit_code)

    def _record_run(self, seq: int, command: str, exit_code: Optional[int]) -> None:
        command = _plain(command)
        if self._runs.get(command, (0, None))[0] > seq:
            return
        self._runs.pop(command, None)
        self._runs[command] = (seq, exit_code)
        if len(self._runs) > MAX_ENTRIES:
            oldest = next(iter(self._runs))
            del self._runs[oldest]
            self._ran_in.pop(oldest, None)

    def _record_change(self, command: str) -> None:
        self._changes.pop(command, None)
        self._changes[command] = self._seq
        if len(self._changes) > MAX_ENTRIES:
            # Forget which command it was, not that something changed.
            oldest = next(iter(self._changes))
            seq = self._changes.pop(oldest)
            self._changes[""] = max(seq, self._changes.get("", 0))

    def _record_checks(self, seq: int, command: str, exit_code: Optional[int]) -> None:
        if exit_code is not None and (exit_code < 0 or exit_code == 130):
            exit_code = None  # killed or interrupted: says nothing about the code
        runs: List[CheckRun] = check_runs(command, exit_code)
        if not runs and may_run_check(command):
            self._lose_track_of_checks()
        for run in runs:
            previous = self._checks.get(run.kind)
            if previous is None or previous.seq <= seq:
                self._checks[run.kind] = _Check(seq, run.outcome, _head(command, 200), exit_code)

    def _lose_track_of_checks(self) -> None:
        """Something may have run the checks again, with a result not seen here."""
        for kind, check in self._checks.items():
            self._checks[kind] = _Check(self._seq, "unknown", check.command, None)

    # -- what it means -----------------------------------------------------

    def findings(self) -> List[Finding]:
        """What contradicts the work being done; empty when nothing does.

        Ask ``did_work`` first: in a turn that only ran the tests, a failure is
        the answer, not a contradiction. No text a tool returned is in here.
        """
        found = [
            Finding("failed_edit", f"The edit to {_one_line(path)} failed and was not made later")
            for path in sorted(self._failed_edits)
        ]
        failing = [c for c in self._checks.values() if c.outcome == "fail"]
        for check in failing:
            found.append(Finding("failing_check", f"`{_one_line(check.command)}` failed with exit code {check.exit_code}"))
        latest = max(self._checks.values(), key=lambda c: c.seq, default=None)
        if latest is not None and latest.outcome == "pass" and not failing:
            changed = [
                path for path, seq in self._edits.items()
                if seq > latest.seq
                and not path.lower().endswith(_DOC_SUFFIXES)
                and not path.startswith(_TEMP_DIRS)
            ]
            if changed:
                more = f" and {len(changed) - 5} more" if len(changed) > 5 else ""
                found.append(Finding(
                    "stale_check",
                    f"Changed after `{_one_line(latest.command)}` last passed: "
                    f"{', '.join(_one_line(p) for p in changed[:5])}{more}",
                ))
        return found

    def passed(self, command: str, *, along_with: Iterable[str] = ()) -> bool:
        """Whether ``command`` exited 0 and nothing may have changed since.

        Only the very same command counts. The ``along_with`` commands are
        taken to change nothing, except those that plainly do (``--fix``).
        """
        seq, exit_code = self._runs.get(_plain(command), (0, None))
        checks = {c for c in map(_plain, along_with) if not _REWRITES_RE.search(c)}
        return exit_code == 0 and all(
            changed <= seq for by, changed in self._changes.items() if by not in checks
        )

    def exit_codes(self, directory: str) -> Dict[str, int]:
        """The commands run in the session's ``directory``, with how each last ended.

        Not those of a shell that an earlier turn left somewhere else.
        """
        return {
            command: code for command, (_, code) in self._runs.items()
            if code is not None
            and os.path.realpath(self._ran_in.get(command) or directory) == os.path.realpath(directory)
        }

    def did_work(self) -> bool:
        """Whether any call may have changed something, or tried to."""
        return bool(self._work)

    @staticmethod
    def _is_work(tool_name: str, args: Dict[str, Any]) -> bool:
        if tool_name.startswith("mcp_"):
            return not _READING_MCP_TOOL_RE.search(tool_name)
        if tool_name not in MUTATING_TOOL_NAMES or tool_name in _NOT_WORK:
            return False
        command = str(args.get("command") or "")
        return tool_name != "terminal" or not only_looks(command) or bool(_REWRITES_RE.search(command))

    @staticmethod
    def _work_hash(tool_name: str, args: Dict[str, Any], outcome: str, result: str) -> str:
        what = args.get("command") if tool_name == "terminal" else args
        text = json.dumps([tool_name, what, outcome, result], sort_keys=True, default=str)
        return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]

    def fingerprint(self) -> str:
        """The same for two turns that did the same work with the same results.

        Empty when no work was done, which says nothing about being stuck.
        """
        if not self._work:
            return ""
        text = json.dumps([sorted(self._work), sorted(f.kind for f in self.findings())])
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]

    # -- for a verifier to read --------------------------------------------

    @staticmethod
    def _entry(
        tool_name: str, args: Dict[str, Any], data: Dict[str, Any], raw_result: Any, is_error: bool, outcome: str
    ) -> Entry:
        from agent.tool_dispatch_helpers import _extract_error_preview, _extract_file_mutation_targets

        try:
            if tool_name == "terminal":
                summary = str(args.get("command") or "")
            elif tool_name in FILE_MUTATING_TOOL_NAMES:
                summary = ", ".join(_extract_file_mutation_targets(tool_name, args))
            else:
                # Not as JSON, whose escapes hide secrets from redaction.
                typed = _TYPED_ARGS.get(tool_name)
                summary = ", ".join(f"{key}={value}" for key, value in args.items() if key != typed)
            output = data.get("output") if tool_name in ("terminal", "execute_code", "process") else None
            if not isinstance(output, str):
                output = _extract_error_preview(raw_result) if is_error else ""
            return Entry(tool_name, _head(summary), outcome, _tail(output))
        except Exception as exc:
            logger.debug("evidence: could not describe a %s call: %s", tool_name, exc)
            return Entry(tool_name, "", outcome)

    def digest(self, max_chars: int = 6000) -> str:
        """The calls as fenced text, oldest first; the newest are kept to fit."""
        from agent.untrusted_content import fence_untrusted, sanitize_untrusted

        budget = max_chars - len(fence_untrusted("x", "tool results"))
        lines: List[str] = []
        for entry in reversed(self._entries):
            line = f"- {entry.tool}: {entry.summary} -> {entry.outcome}"
            if entry.output:
                line += "\n    " + entry.output.replace("\n", "\n    ")
            line = sanitize_untrusted(line)
            if len(line) + 1 > budget:
                break
            budget -= len(line) + 1
            lines.append(line)
        return fence_untrusted("\n".join(reversed(lines)), "tool results")
