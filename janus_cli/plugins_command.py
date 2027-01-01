"""``/plugins enable|disable|reload <name> [--now]``, shared by CLI and gateway.

``prepare`` reads the command and says what the user has to confirm first,
``apply`` writes config and changes the running process.

Hooks, slash commands and providers change at once. Tools are part of what
the provider's prompt cache is keyed on, so an open conversation keeps the
list it has; a new one gets the current list. ``--now`` is for the caller:
``refresh_agent`` gives an open conversation the current list.
"""

from __future__ import annotations

import logging
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, List, Optional, Set, Tuple

USAGE = "Usage: /plugins enable|disable|reload <name> [--now]"
OFF = (
    "Changing plugins in a running Janus is off. Turn it on with "
    "`janus config set plugins.hot_reload true`, or use `janus plugins enable|disable <name>` and restart."
)

logger = logging.getLogger(__name__)
_apply_lock = threading.Lock()
# For ``follow_config`` from an event loop. Not the default pool: turns run
# there, and when they fill it, nothing else would get through.
follower = ThreadPoolExecutor(max_workers=1, thread_name_prefix="plugins-follow")


@dataclass
class PluginRequest:
    action: str = ""
    name: str = ""  # the plugin's key once it is found
    now: bool = False
    guard: bool = False  # turning it off removes a protection
    error: Optional[str] = None
    names: List[str] = field(default_factory=list)  # what config may call it

    @property
    def ask(self) -> bool:
        """Whether the user has to confirm first."""
        return self.now or self.guard


@dataclass
class PluginOutcome:
    ok: bool
    text: str
    tools: List[str] = field(default_factory=list)  # tools that came, went or were replaced


def hot_reload_enabled() -> bool:
    from janus_cli.config import cfg_get, load_config
    from utils import is_truthy_value

    try:
        return is_truthy_value(cfg_get(load_config(), "plugins", "hot_reload"), default=False)
    except Exception:
        return False


def prepare(args: str) -> PluginRequest:
    """Read the text after ``/plugins``; changes nothing."""
    from janus_cli.plugins import get_plugin_manager
    from janus_cli.plugins_cmd import _config_names

    words = args.split()
    now = "--now" in words
    rest = [w for w in words if w != "--now"]
    if len(rest) != 2 or rest[0] not in ("enable", "disable", "reload") or rest[1].startswith("-"):
        return PluginRequest(error=USAGE)
    action, name = rest
    manager = get_plugin_manager()
    manifest, error = manager.find(name)
    if manifest is None:
        return PluginRequest(action, name, now, error=f"❌ {error}")
    key = manifest.key or manifest.name
    return PluginRequest(
        action, key, now,
        guard=action == "disable" and manager.is_guard(key),
        names=_config_names(manifest),
    )


def apply(request: PluginRequest) -> PluginOutcome:
    """Do what *request* asks. Runs plugin code, so not on an event loop."""
    from janus_cli.plugins import get_plugin_manager
    from janus_cli.plugins_cmd import _switch_in_config
    from tools.registry import registry

    if request.error:
        return PluginOutcome(False, request.error)
    manager, key = get_plugin_manager(), request.name
    with _apply_lock:
        manager.discover_and_load()
        before = manager.registrations(key)
        if request.action != "reload":
            on = request.action == "enable"
            if not _switch_in_config(request.names, on):
                return PluginOutcome(False, "❌ config.yaml could not be changed, so nothing was done.")
            # Only this plugin: another one may have been turned in config too.
            names = set(request.names)
            enabled, disabled = ((lst or set()) - names for lst in manager.config_lists)
            (enabled if on else disabled).add(request.names[0])
            manager.config_lists = (enabled, disabled)
        if request.action == "disable" and not before and not manager.is_loaded(key):
            return PluginOutcome(True, f"✅ Plugin `{key}` is off. It was not running.")
        if request.action == "enable" and manager.is_loaded(key):
            return PluginOutcome(True, f"✅ Plugin `{key}` is on, and already running.")
        with registry.holding():
            change = getattr(manager, {"enable": "load", "disable": "unload"}.get(request.action, "reload"))(key)
        after = manager.registrations(key)

    if not change.ok:
        lines = [f"❌ Plugin `{key}`: {change.error}"]
        if request.action == "enable":
            lines.append(f"It stays on in config.yaml; `/plugins disable {key}` turns it off again.")
        elif request.action == "reload" and manager.is_loaded(key):
            lines.append("The version from before keeps running.")
        lines.extend(_leftovers(change))
        return PluginOutcome(False, "\n".join(lines))

    tools = sorted({name for kind, name in [*before, *after] if kind == "tool"})
    done = {"enable": "is on", "disable": "is off", "reload": "was loaded again"}[request.action]
    lines = [f"✅ Plugin `{key}` {done}."]
    parts = _count(before if request.action == "disable" else after)
    if parts:
        lines.append(f"{'Removed' if request.action == 'disable' else 'Active'} now: {parts}.")
    if tools and not request.now:
        names = ", ".join(f"`{t}`" for t in tools)
        if request.action == "disable":
            lines.append(f"Open conversations still list {names}, but calls to a removed tool are refused.")
        else:
            lines.append(f"Open conversations keep the tool list they have ({names} may be missing or outdated there).")
        lines.append(
            "New ones (/new) start with the current tools of their toolsets. "
            f"`/plugins {request.action} {key} --now` updates open ones too."
        )
    lines.extend(_leftovers(change))
    return PluginOutcome(True, "\n".join(lines), tools)


def _lists_in_config() -> Optional[Tuple[Set[str], Set[str]]]:
    """``plugins.enabled`` and ``plugins.disabled``, or None if they cannot be told.

    A config.yaml that is missing, empty or broken reads as all defaults,
    which would turn every plugin off.
    """
    from janus_cli.config import cfg_get, load_config_readonly, read_raw_config

    if not read_raw_config():
        return None
    config = load_config_readonly()
    lists = [cfg_get(config, "plugins", key, default=[]) or [] for key in ("enabled", "disabled")]
    if not all(isinstance(names, list) for names in lists):
        return None
    enabled, disabled = ({str(name) for name in names} for names in lists)
    return enabled, disabled


def config_moved_on() -> bool:
    """Whether ``follow_config`` has something to look at. Cheap."""
    from janus_cli.plugins import get_plugin_manager

    try:
        if not hot_reload_enabled():
            return False
        if _apply_lock.locked():
            return True  # A change is being made: wait for its end.
        lists = _lists_in_config()
        enabled, disabled = get_plugin_manager().config_lists
        return lists is not None and lists != (enabled or set(), disabled)
    except Exception:
        logger.debug("Could not compare the plugin lists with config.yaml", exc_info=True)
        return False


def follow_config() -> List[Any]:
    """Load and unload what ``plugins.enabled`` / ``disabled`` say since the last look.

    For changes made by another process: ``janus plugins enable`` in a
    terminal, the dashboard, an editor. Open conversations keep their tool
    list, as with ``/plugins``. A guard stays on: nobody was asked here.
    Runs plugin code, so not on an event loop.
    """
    from janus_cli.plugins import get_plugin_manager
    from tools.registry import registry

    if not config_moved_on():
        return []
    manager, changes = get_plugin_manager(), []
    with _apply_lock:
        lists = _lists_in_config()
        if lists is None:
            return []
        off, on = manager.turned_in_config(*lists)
        manager.config_lists = lists
        for key in [*off, *on]:
            if key in off and manager.is_guard(key):
                logger.warning(
                    "Plugin '%s' was turned off in config.yaml but stays on: it is a guard. "
                    "Confirm with `/plugins disable %s`, or restart Janus.", key, key,
                )
                continue
            try:
                with registry.holding():
                    changes.append((manager.unload if key in off else manager.load)(key))
            except Exception:
                logger.warning("Plugin '%s', changed in config.yaml: failed", key, exc_info=True)
    for change in changes:
        for line in [change.error] if change.error else _leftovers(change):
            logger.warning("Plugin '%s', changed in config.yaml: %s", change.key, line)
    return changes


def _count(registrations: List[Any]) -> str:
    kinds = Counter(kind.replace("_", " ") for kind, _ in registrations)
    return ", ".join(f"{n} {kind}{'s' if n > 1 else ''}" for kind, n in sorted(kinds.items()))


def _leftovers(change: Any) -> List[str]:
    lines = []
    if change.restart_needed:
        lines.append(f"⚠️ Needs a restart of Janus: {', '.join(change.restart_needed)}.")
    if change.still_running:
        lines.append(f"⚠️ Threads of the plugin still run until a restart: {', '.join(change.still_running)}.")
    lines.extend(f"⚠️ {problem}" for problem in change.problems)
    return lines


def current_toolsets(toolsets: Optional[List[str]], platform: str) -> Optional[List[str]]:
    """*toolsets* of an open conversation, with the plugin changes since.

    A list that came from config takes over what config gives now. One the
    user picked (``janus -t web``) stays: a toolset without tools does no
    harm, and is back when its plugin is.
    """
    from janus_cli.config import load_config
    from janus_cli.tools_config import _get_platform_tools
    from tools.registry import registry

    if toolsets is None:
        return None
    held = registry.held_since(0)
    configured = _get_platform_tools(load_config(), platform)
    if set(toolsets) - held == configured - held:
        return sorted(configured)
    return toolsets


def refresh_agent(agent: Any, platform: Optional[str] = None) -> bool:
    """Give *agent* the tools a new conversation would get; False if it had them.

    Costs its prompt cache. Tools of the memory provider and the context
    engine are not in the registry; the agent added them itself and keeps them.
    *platform* is the one its toolsets come from, if not its own.
    """
    from model_tools import get_tool_definitions

    agent.enabled_toolsets = current_toolsets(
        agent.enabled_toolsets, platform or getattr(agent, "platform", None) or "cli")
    own = set(getattr(agent, "_context_engine_tool_names", None) or ())
    memory = getattr(agent, "_memory_manager", None)
    if memory is not None:
        own |= set(memory.get_all_tool_names())
    tools = get_tool_definitions(
        enabled_toolsets=agent.enabled_toolsets,
        disabled_toolsets=getattr(agent, "disabled_toolsets", None),
        quiet_mode=True,
    )
    names = {t["function"]["name"] for t in tools}
    tools += [t for t in agent.tools or [] if t["function"]["name"] in own - names]
    changed = tools != agent.tools
    agent._kept_tools = set()
    agent.tools = tools
    agent.valid_tool_names = {t["function"]["name"] for t in tools}
    return changed


def keep_tools(agent: Any, names: List[str]) -> None:
    """Have *agent* keep what it has of these changed tools until ``refresh_agent``."""
    agent._kept_tools = set(getattr(agent, "_kept_tools", None) or ()) | set(names)


def with_kept_tools(agent: Any, tools: List[dict]) -> List[dict]:
    """*tools*, a new list for *agent*, without the changes ``keep_tools`` holds back."""
    kept = getattr(agent, "_kept_tools", None)
    if not kept:
        return tools
    new = {t["function"]["name"]: t for t in tools if t["function"]["name"] not in kept}
    result = []
    for tool in agent.tools or []:
        name = tool["function"]["name"]
        if name in kept:
            result.append(tool)
        elif name in new:
            result.append(new.pop(name))
    return result + list(new.values())


def confirm_text(request: PluginRequest) -> str:
    """Why *request* asks first, without the choices."""
    lines = []
    if request.guard:
        lines.append(
            f"Plugin `{request.name}` is a guard (`on_failure: block`): it can stop tool calls. "
            "Turning it off removes that protection for every conversation."
        )
    if request.now:
        lines.append(
            "`--now` changes the tool list of open conversations. That invalidates the provider prompt "
            "cache: the next message in each re-sends full input tokens."
        )
    return "\n\n".join(lines)


def history_note(request: PluginRequest) -> dict:
    """What the model is told at the end of a conversation whose tools changed."""
    done = {"enable": "turned on", "disable": "turned off", "reload": "loaded again"}[request.action]
    return {
        "role": "user",
        "content": (
            f"[IMPORTANT: The plugin '{request.name}' was {done}. "
            "The tool list for this conversation has been updated accordingly.]"
        ),
    }
