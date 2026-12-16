"""``agent.reasoning_auto_raise``: think one step harder after trouble.

The configured reasoning effort stays the normal level. A failed completion
check raises it for the rest of the turn, a repeated-error note from the tool
guardrails for the next step only. The level is worked out per request, so
``/reasoning`` and a provider fallback in the middle of a turn just apply.

Only on the ChatGPT login: changing the effort there was measured to keep the
prompt cache. Elsewhere it may not (Anthropic drops cached messages when the
thinking settings change), so the level holds.
"""

import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

TURN = "turn"
STEP = "step"

# Never past "high": not every model accepts "xhigh". "minimal" skips a step
# because the ChatGPT login treats it as "low".
_NEXT = {"minimal": "medium", "low": "medium", "medium": "high"}


def raise_effort(agent: Any, scope: str, reason: str) -> None:
    """Think harder for the rest of the turn, or until the next tool calls run."""
    if not getattr(agent, "_reasoning_auto_raise", False) or agent._reasoning_raised == TURN:
        return
    agent._reasoning_raised = scope
    logger.info("Reasoning effort raised for the %s: %s", scope, reason)


def end_step(agent: Any) -> None:
    """The model has answered with tool calls; a raise for one step is used up."""
    if getattr(agent, "_reasoning_raised", None) == STEP:
        agent._reasoning_raised = None


def current_reasoning(agent: Any, *, keeps_cache: bool) -> Optional[dict]:
    """The reasoning config for the next request."""
    config = agent.reasoning_config
    if not keeps_cache or not getattr(agent, "_reasoning_raised", None):
        return config
    if config and config.get("enabled") is False:
        return config
    effort = (config or {}).get("effort") or "medium"  # what the transport sends when unset
    return {**(config or {}), "enabled": True, "effort": _NEXT.get(effort, effort)}
