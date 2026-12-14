"""Check the work before a turn ends (``completion.mode``, off by default).

When the model says it is done, the verifier looks at what the turn's tools
did. In ``enforce`` mode, work that fails the check goes back to the model
once, as a message appended to the conversation; nothing already in it
changes, so the prompt cache holds. In ``advise`` mode the user is told.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

PREFIX = "[System: completion check]"
_MAX_ROUNDS = 5
# A turn that ends on one of these waits for the user; it doesn't say "done".
_ASKING_TOOLS = ("propose_plan", "clarify")


def is_check_message(message: Any) -> bool:
    """Whether a conversation message is the gate's, not something the user typed."""
    return (
        isinstance(message, dict)
        and message.get("role") == "user"
        and isinstance(message.get("content"), str)
        and message["content"].startswith(PREFIX)
    )


def drop_unanswered(messages: List[Any]) -> None:
    """Remove a check at the end of ``messages`` that the model never got to answer."""
    while messages and is_check_message(messages[-1]):
        messages.pop()


def user_criteria() -> List[Any]:
    """The commands that must pass before work counts as done.

    ``completion.done_when``; without it, and with ``completion.done_when_from_env``
    on, the directory's own test command, which is the user's only once confirmed.
    """
    try:
        from agent.verifier import Criterion, clean_commands
        from janus_cli.config import load_config

        config = load_config().get("completion") or {}
        commands = clean_commands(config.get("done_when"))
        if commands or config.get("done_when_from_env") is not True:
            return [Criterion(command, "user", True) for command in commands]
        from agent.environment_card import criterion

        found = criterion()  # the test command that worked in this directory before
        if found is None:
            return []
        command, confirmed = found
        return [Criterion(command, "user" if confirmed else "agent", True)]
    except Exception as exc:
        logger.warning("completion gate: the criteria could not be read: %s", exc)
        return []


class CompletionGate:
    """One turn's gate."""

    def __init__(self, config: Any = None) -> None:
        config = config if isinstance(config, dict) else {}
        mode = config.get("mode")  # a bare ``off`` in YAML is False
        self.mode = mode if mode in ("advise", "enforce") else "off"
        try:
            self._rounds_left = min(max(int(config.get("max_verify_rounds", 1)), 0), _MAX_ROUNDS)
        except (TypeError, ValueError):
            self._rounds_left = 1
        self._judge = config.get("judge") is True
        self._rounds = 0
        self._verdict: Any = None
        self._sent_back: Any = None
        self._sent_back_gaps: List[str] = []

    @classmethod
    def from_config(cls) -> "CompletionGate":
        try:
            from janus_cli.config import load_config

            return cls(load_config().get("completion"))
        except Exception as exc:
            logger.warning("completion gate: the config could not be read: %s", exc)
            return cls()

    def review(self, agent: Any, task: Any, reply: str, *, can_continue: bool) -> Optional[str]:
        """The message to send the model back with, or None to let the turn end. Never raises."""
        if self.mode == "off":
            return None
        try:
            return self._review(agent, task, reply, can_continue)
        except Exception as exc:
            logger.warning("completion gate: the work could not be checked: %s", exc)
            return None

    def _review(self, agent: Any, task: Any, reply: str, can_continue: bool) -> Optional[str]:
        from agent.verifier import FAIL, verify

        self._verdict = None
        evidence = getattr(agent, "_turn_evidence", None)
        criteria = getattr(agent, "_completion_criteria", None) or []
        if evidence is None or not evidence.did_work():
            return None
        if evidence.entries[-1].tool in _ASKING_TOOLS:
            return None
        if getattr(agent, "_delegate_depth", 0) and not criteria:
            return None
        self._verdict = verdict = verify(
            task=task if isinstance(task, str) else "",
            criteria=criteria,
            evidence=evidence,
            final_response=reply,
            judge=self._judge,
            session_id=agent.session_id or "",
        )
        agent.session_estimated_cost_usd += verdict.cost_usd
        if verdict.status != FAIL:
            return None
        if self.mode != "enforce" or self._rounds_left <= 0 or not can_continue:
            agent._emit_status(f"⚠️ The work may not be done: {'; '.join(verdict.gaps)}")
            return None
        self._rounds_left -= 1
        self._rounds += 1
        self._sent_back_gaps += verdict.gaps
        agent._emit_status("🔎 Checking the work before finishing")
        gaps = "\n".join(f"- {gap}" for gap in verdict.gaps)
        return (
            f"{PREFIX} The work isn't done yet:\n{gaps}\n"
            "Fix this and reply again. If one of these is expected, or you can't fix it, say so plainly instead."
        )

    def send_back(self, reply: Dict[str, Any], text: str) -> None:
        """The model's reply (its message, and the text shown) is going back to it."""
        self._sent_back = (reply, text)

    def unanswered(self, messages: List[Any]) -> Optional[str]:
        """The reply that was sent back, if the model did nothing after that.

        The check is then removed from ``messages``, and that reply stands.
        """
        if self._sent_back is None:
            return None
        drop_unanswered(messages)
        reply, text = self._sent_back
        return text if messages and messages[-1] is reply else None

    def result(self) -> Optional[Dict[str, Any]]:
        """What the gate found, for the turn's result; None when it checked nothing."""
        if self._verdict is None:
            return None
        v = self._verdict
        found = {
            "status": v.status, "gaps": list(v.gaps), "source": v.source,
            "criteria_source": v.criteria_source, "rounds": self._rounds,
        }
        if self._sent_back_gaps:
            found["sent_back_gaps"] = list(self._sent_back_gaps)  # what failed before this verdict
        return found
