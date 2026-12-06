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
import posixpath
import re
from collections import deque
from dataclasses import dataclass
from typing import Any, Deque, Dict, List, Optional, Set

from agent.check_commands import check_runs, is_read_only
from agent.tool_guardrails import MUTATING_TOOL_NAMES
from agent.tool_result_classification import FILE_MUTATING_TOOL_NAMES, file_mutation_result_landed

logger = logging.getLogger(__name__)

MAX_ENTRIES = 200
_MAX_SUMMARY = 500
_MAX_OUTPUT = 1000
# Of an oversized text, the part redacted before it is cut to its final size,
# so that a secret isn't cut in half first and missed.
_REDACT_WINDOW = 4000

# Tools in MUTATING_TOOL_NAMES that leave the user's work as it was.
_NOT_WORK = frozenset({"todo", "memory", "browser_scroll", "browser_navigate", "process"})
_NEVER_RAN = frozenset({"blocked", "pending_approval", "disabled", "error"})
_DOC_SUFFIXES = (".md", ".rst")
_SHELL_WRITE_RE = re.compile(
    r"\b(?:sed|perl)\s[^|;]*-\w*i|>{1,2}\s*(?!/dev/null)[^&\s>]|\b(?:tee|mv|cp|rm|patch|touch|truncate)\b"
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
        data = json.loads(raw)
    except ValueError:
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


def _same_file(a: str, b: str) -> bool:
    """Paths may be written relative in one call and absolute in the next."""
    return a == b or a.endswith("/" + b) or b.endswith("/" + a)


class TurnEvidence:
    """What one turn's tool calls did. Used from the agent's thread only."""

    def __init__(self) -> None:
        self._entries: Deque[Entry] = deque(maxlen=MAX_ENTRIES)
        self._seq = 0
        self._work: Set[str] = set()  # one hash per distinct piece of work
        self._failed_edits: Dict[str, str] = {}  # path -> error
        self._edits: Dict[str, int] = {}  # path -> when it last landed
        self._checks: Dict[str, _Check] = {}  # kind -> its latest run
        self._background: Dict[str, _Check] = {}  # process id -> the command it runs

    @property
    def entries(self) -> List[Entry]:
        return list(self._entries)

    def record(self, tool_name: str, args: Any, raw_result: Any, *, is_error: bool) -> None:
        """Record a call that ran, with the tool's own unmodified result."""
        args = args if isinstance(args, dict) else {}
        data = _as_dict(raw_result)
        self._seq += 1
        if tool_name in FILE_MUTATING_TOOL_NAMES:
            self._record_edit(tool_name, args, raw_result, is_error)
        elif tool_name == "terminal":
            self._record_terminal(args, data)
        elif tool_name == "process":
            self._record_process(args, data)
        if tool_name in ("terminal", "execute_code") and not is_error:
            self._clear_edits_made_by(str(args.get("command") or args.get("code") or "")[:20_000])
        exit_code = _exit_code(data)
        if exit_code is not None:
            outcome = f"exit {exit_code}"
        else:
            outcome = "failed" if is_error else "ok"
        if self._is_work(tool_name, args):
            self._work.add(self._work_hash(tool_name, args, outcome))
        self._entries.append(self._entry(tool_name, args, data, raw_result, is_error, outcome))

    # -- what happened -----------------------------------------------------

    def _record_edit(self, tool_name: str, args: Dict[str, Any], raw_result: Any, is_error: bool) -> None:
        from agent.tool_dispatch_helpers import _extract_error_preview, _extract_file_mutation_targets

        landed = file_mutation_result_landed(tool_name, raw_result)
        for target in _extract_file_mutation_targets(tool_name, args):
            path = posixpath.normpath(target.replace("\\", "/"))
            if is_error and not landed:
                self._failed_edits.setdefault(path, _head(_extract_error_preview(raw_result)))
            else:
                self._edits[path] = self._seq
                for failed in [p for p in self._failed_edits if _same_file(p, path)]:
                    del self._failed_edits[failed]

    def _clear_edits_made_by(self, script: str) -> None:
        """A failed edit that a shell command or script then made another way."""
        if self._failed_edits and _SHELL_WRITE_RE.search(script):
            for path in [p for p in self._failed_edits if posixpath.basename(p) in script]:
                del self._failed_edits[path]

    def _record_terminal(self, args: Dict[str, Any], data: Dict[str, Any]) -> None:
        command = args.get("command")
        if not isinstance(command, str):
            return
        exit_code = _exit_code(data)
        if exit_code == -1 and data.get("status") in _NEVER_RAN:
            return
        session_id = data.get("session_id")
        if args.get("background") or session_id:
            exit_code = None  # of the launch, not of the command
            if session_id:
                self._background[str(session_id)] = _Check(self._seq, "unknown", command, None)
        self._record_checks(self._seq, command, exit_code)

    def _record_process(self, args: Dict[str, Any], data: Dict[str, Any]) -> None:
        started = self._background.get(str(args.get("session_id")))
        if started is None or data.get("status") not in ("exited", "already_exited"):
            return
        exit_code = _exit_code(data)
        if exit_code is not None:
            del self._background[str(args.get("session_id"))]
            self._record_checks(started.seq, started.command, exit_code)

    def _record_checks(self, seq: int, command: str, exit_code: Optional[int]) -> None:
        if exit_code is not None and (exit_code < 0 or exit_code == 130):
            exit_code = None  # killed or interrupted: says nothing about the code
        for run in check_runs(command, exit_code):
            previous = self._checks.get(run.kind)
            if previous is None or previous.seq <= seq:
                self._checks[run.kind] = _Check(seq, run.outcome, _head(command, 200), exit_code)

    # -- what it means -----------------------------------------------------

    def findings(self) -> List[Finding]:
        """What contradicts the work being done; empty when nothing does."""
        found = [
            Finding("failed_edit", f"The edit to {path} failed and was not made later: {error}")
            for path, error in self._failed_edits.items()
        ]
        failing = [c for c in self._checks.values() if c.outcome == "fail"]
        for check in failing:
            found.append(Finding("failing_check", f"`{check.command}` failed with exit code {check.exit_code}"))
        latest = max(self._checks.values(), key=lambda c: c.seq, default=None)
        if latest is not None and latest.outcome == "pass" and not failing:
            changed = [p for p, seq in self._edits.items() if seq > latest.seq and not p.lower().endswith(_DOC_SUFFIXES)]
            if changed:
                more = f" and {len(changed) - 5} more" if len(changed) > 5 else ""
                found.append(Finding(
                    "stale_check",
                    f"Changed after `{latest.command}` last passed: {', '.join(changed[:5])}{more}",
                ))
        return found

    def did_work(self) -> bool:
        """Whether any call may have changed something, or tried to."""
        return bool(self._work)

    @staticmethod
    def _is_work(tool_name: str, args: Dict[str, Any]) -> bool:
        if tool_name not in MUTATING_TOOL_NAMES or tool_name in _NOT_WORK:
            return False
        return tool_name != "terminal" or not is_read_only(str(args.get("command") or ""))

    @staticmethod
    def _work_hash(tool_name: str, args: Dict[str, Any], outcome: str) -> str:
        what = args.get("command") if tool_name == "terminal" else args
        text = json.dumps([tool_name, what, outcome], sort_keys=True, default=str)
        return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]

    def fingerprint(self) -> str:
        """The same for two turns that did the same work with the same results."""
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
                summary = json.dumps(args, default=str, ensure_ascii=False)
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
