"""Isolation: a process whose agents only think.

Portal mode (``gateway/portal``) serves many people from one process. There an
agent may run no tool of its own, load nothing personal, keep nothing on disk
and call no plugin. The switch is for the whole process, set once at start, so
that no code path can forget to ask for it.

Tools come from ``agent.tool_gate`` alone: an object with
``call(agent, name, arguments) -> str`` and ``attach(agent)``.
"""

from __future__ import annotations

import copy
import json
from typing import Any, Optional

REFUSAL = "This tool is not available here."

# Sections of config.yaml that say which model to use and how to reach it.
# Every other section keeps its default, whatever the file says.
_MODEL_SETTINGS = frozenset({
    "_config_version", "auxiliary", "bedrock", "compression", "credential_pool_strategies",
    "custom_providers", "fallback", "fallback_model", "fallback_providers", "logging", "model",
    "model_catalog", "network", "openrouter", "portal", "prompt_caching", "providers", "secrets",
    "timezone",
})
_AGENT_SETTINGS = frozenset({"api_max_retries", "max_turns", "reasoning_effort"})
# Defaults that are on, and that would remember one person's words.
_FORCED: dict[str, Any] = {
    "agreements": {"enabled": False},
    "curator": {"enabled": False},
    "learning": {"reflexion": False, "lessons": {"recall_injection": False}},
    "memory": {"memory_enabled": False, "user_profile_enabled": False},
    "page_memory": {"enabled": False},
    "sleep": {"enabled": False},
}

_system_prompt: Optional[str] = None


def active() -> bool:
    return _system_prompt is not None


def enable(system_prompt: str) -> None:
    """Isolate this process. ``system_prompt`` replaces the whole normal one."""
    global _system_prompt
    if not system_prompt.strip():
        raise ValueError("isolation needs a system prompt")
    _system_prompt = system_prompt
    _forget_config()


def disable() -> None:
    """For tests. A serving process never leaves isolation."""
    global _system_prompt
    _system_prompt = None
    _forget_config()


def _forget_config() -> None:
    from janus_cli.config import _CONFIG_LOCK, _LOAD_CONFIG_CACHE
    with _CONFIG_LOCK:
        _LOAD_CONFIG_CACHE.clear()


def system_prompt(extra: Optional[str] = None) -> str:
    return "\n\n".join(part for part in (_system_prompt, extra) if part)


def refusal() -> str:
    """What a tool call that went around the gate gets, in the tools' own format."""
    return json.dumps({"error": REFUSAL})


def only_model_settings(user_config: dict[str, Any]) -> dict[str, Any]:
    kept = {key: value for key, value in user_config.items() if key in _MODEL_SETTINGS}
    agent = user_config.get("agent")
    if isinstance(agent, dict):
        kept["agent"] = {key: value for key, value in agent.items() if key in _AGENT_SETTINGS}
    return {**kept, **copy.deepcopy(_FORCED)}


def execute_tool_calls(agent: Any, assistant_message: Any, messages: list) -> None:
    """Answer every tool call of one reply, in order, through the agent's gate."""
    gate = getattr(agent, "tool_gate", None)
    for call in assistant_message.tool_calls:
        name = call.function.name
        content = REFUSAL if gate is None else gate.call(agent, name, call.function.arguments)
        messages.append({"role": "tool", "name": name, "tool_name": name,
                         "content": content, "tool_call_id": call.id})
