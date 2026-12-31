"""
Janus Plugin System
====================

Discovers, loads, and manages plugins from four sources:

1. **Bundled plugins** – ``<repo>/plugins/<name>/`` (shipped with janus-agent;
   ``memory/`` and ``context_engine/`` subdirs are excluded — they have their
   own discovery paths)
2. **User plugins**   – ``~/.janus/plugins/<name>/``
3. **Project plugins** – ``./.janus/plugins/<name>/`` (opt-in via
   ``JANUS_ENABLE_PROJECT_PLUGINS``)
4. **Pip plugins**     – packages that expose the ``janus_agent.plugins``
   entry-point group.

Later sources override earlier ones on name collision, so a user or project
plugin with the same name as a bundled plugin replaces it.

Each directory plugin must contain a ``plugin.yaml`` manifest **and** an
``__init__.py`` with a ``register(ctx)`` function.

Lifecycle hooks
---------------
Plugins may register callbacks for any of the hooks in ``VALID_HOOKS``.
The agent core calls ``invoke_hook(name, **kwargs)`` at the appropriate
points.

Tool registration
-----------------
``PluginContext.register_tool()`` delegates to ``tools.registry.register()``
so plugin-defined tools appear alongside the built-in tools.
"""

from __future__ import annotations

import asyncio
import importlib.metadata
import importlib.util
import inspect
import logging
import os
import sys
import contextlib
import functools
import threading
import time
import types
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple, Union

from agent import isolation
from janus_constants import display_janus_home, get_janus_home
from utils import env_var_enabled
from janus_cli.config import cfg_get
from janus_cli.middleware import OBSERVER_SCHEMA_VERSION, VALID_MIDDLEWARE


def get_bundled_plugins_dir() -> Path:
    """Locate the bundled ``plugins/`` directory.

    Honours ``JANUS_BUNDLED_PLUGINS`` (set by the Nix wrapper / packaged
    installs) so read-only store paths are consulted first.  Falls back to
    the in-repo path used during development.
    """
    env_override = os.getenv("JANUS_BUNDLED_PLUGINS")
    if env_override:
        return Path(env_override)
    return Path(__file__).resolve().parent.parent / "plugins"

try:
    import yaml
except ImportError:  # pragma: no cover – yaml is optional at import time
    yaml = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Plugin developer debug logging
# ---------------------------------------------------------------------------
#
# Set ``JANUS_PLUGINS_DEBUG=1`` to surface verbose plugin-discovery logs to
# stderr in addition to ~/.janus/logs/agent.log. Aimed at plugin authors
# trying to figure out why their plugin isn't showing up: which directories
# were scanned, which manifests parsed, which plugins were skipped (and why),
# what each ``register(ctx)`` call registered, and full tracebacks on load
# failure.
#
# The env var is read once at import time; tests that need to flip it
# mid-process can call ``_install_plugin_debug_handler(force=True)``.

_PLUGINS_DEBUG = os.getenv("JANUS_PLUGINS_DEBUG", "").strip().lower() in {
    "1", "true", "yes", "on",
}
_DEBUG_HANDLER_INSTALLED = False


def _install_plugin_debug_handler(force: bool = False) -> None:
    """When JANUS_PLUGINS_DEBUG is on, tee plugin logs to stderr at DEBUG.

    Idempotent: only attaches the handler once per process unless ``force``
    is passed. Does not touch the root logger or other Janus loggers.
    """
    global _DEBUG_HANDLER_INSTALLED, _PLUGINS_DEBUG
    if force:
        _PLUGINS_DEBUG = os.getenv("JANUS_PLUGINS_DEBUG", "").strip().lower() in {
            "1", "true", "yes", "on",
        }
    if not _PLUGINS_DEBUG or _DEBUG_HANDLER_INSTALLED:
        return
    handler = logging.StreamHandler(sys.stderr)
    handler.setLevel(logging.DEBUG)
    handler.setFormatter(logging.Formatter("[plugins] %(levelname)s %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    # Don't double-emit through the root logger when the central logging
    # config also writes to stderr. agent.log still captures everything.
    logger.propagate = True
    _DEBUG_HANDLER_INSTALLED = True
    logger.debug(
        "JANUS_PLUGINS_DEBUG=1 — verbose plugin discovery logging enabled"
    )


_install_plugin_debug_handler()

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

VALID_HOOKS: Set[str] = {
    "pre_tool_call",
    "post_tool_call",
    "transform_terminal_output",
    "transform_tool_result",
    # Transform LLM output before it's returned to the user.
    # Plugins return a string to replace the response text, or None/empty to leave unchanged.
    # First non-None string wins. Useful for vocabulary/personality transformation.
    "transform_llm_output",
    "pre_llm_call",
    "post_llm_call",
    "pre_api_request",
    "post_api_request",
    "api_request_error",
    "on_session_start",
    "on_session_end",
    "on_session_finalize",
    "on_session_reset",
    # Fired after context compression. Observers only. Kwargs: session_id,
    # old_session_id, messages_before, messages_after, compression_count,
    # messages (the compacted transcript).
    "post_compress",
    "subagent_start",
    "subagent_stop",
    # Gateway pre-dispatch hook. Fired once per incoming MessageEvent
    # after the internal-event guard but BEFORE auth/pairing and agent
    # dispatch. Plugins may return a dict to influence flow:
    #   {"action": "skip",    "reason": "..."}  -> drop message (no reply)
    #   {"action": "rewrite", "text": "..."}    -> replace event.text, continue
    #   {"action": "allow"}  /  None             -> normal dispatch
    # Kwargs: event: MessageEvent, gateway: GatewayRunner, session_store.
    "pre_gateway_dispatch",
    # Approval lifecycle hooks. Fired by tools/approval.py when a dangerous
    # command needs user approval -- fires BOTH for CLI-interactive prompts
    # and for gateway/ACP approvals (Telegram, Discord, Slack, TUI, etc.).
    # Observers only: return values are ignored. Plugins cannot veto or
    # pre-answer an approval from these hooks (use pre_tool_call to block
    # a tool before it reaches approval).
    #
    # Kwargs for pre_approval_request:
    #   command: str, description: str, pattern_key: str, pattern_keys: list[str],
    #   session_key: str, surface: "cli" | "gateway"
    # Kwargs for post_approval_response: same as above plus
    #   choice: "once" | "session" | "always" | "deny" | "timeout"
    "pre_approval_request",
    "post_approval_response",
}

# ``on_failure`` policies. ``warn`` (default) logs a failing hook and skips
# it; ``block`` makes a failing decision hook veto what it guards. Only the
# hooks below have something to veto; observers always behave like ``warn``.
HOOK_FAILURE_POLICIES = ("warn", "block")
BLOCKING_HOOKS: Set[str] = {"pre_tool_call", "pre_gateway_dispatch"}

ENTRY_POINTS_GROUP = "janus_agent.plugins"

_NS_PARENT = "janus_plugins"


def parse_failure_policy(raw: Any, where: str) -> Dict[str, str]:
    """Normalise an ``on_failure`` value into ``{hook_name | "*": policy}``.

    Accepts a policy string (applies to every hook) or a mapping of hook name
    to policy. Invalid entries are dropped with a warning, so they fall back
    to ``warn``.
    """
    if raw is None:
        return {}
    items = raw.items() if isinstance(raw, dict) else [("*", raw)]
    policies: Dict[str, str] = {}
    for hook, value in items:
        policy = value.strip().lower() if isinstance(value, str) else value
        if policy in HOOK_FAILURE_POLICIES:
            policies[str(hook)] = policy
        else:
            logger.warning(
                "%s: on_failure %r is not one of %s; using 'warn'",
                where, value, "|".join(HOOK_FAILURE_POLICIES),
            )
    return policies


def fail_closed_result(hook_name: str, source: str, reason: str) -> Optional[Dict[str, Any]]:
    """The veto a failed ``on_failure: block`` hook stands in for, if any."""
    notice = f"{source} failed ({reason}) and is set to on_failure: block"
    if hook_name == "pre_tool_call":
        return {"action": "block", "message": f"Tool call blocked: {notice}."}
    if hook_name == "pre_gateway_dispatch":
        return {"action": "skip", "reason": f"message dropped: {notice}"}
    return None


def _fail_closed(hook_name: str, callback: Callable, source: str) -> Callable:
    """Wrap *callback* so an exception becomes the hook's veto."""

    def _guarded(**kwargs: Any) -> Any:
        try:
            return callback(**kwargs)
        except Exception as exc:
            logger.warning("Hook '%s' from %s raised: %s; blocking (on_failure: block)", hook_name, source, exc)
            return fail_closed_result(hook_name, source, f"{type(exc).__name__}: {exc}")

    _guarded.__name__ = getattr(callback, "__name__", "hook")
    _guarded.__qualname__ = getattr(callback, "__qualname__", _guarded.__name__)
    return _guarded


def _env_enabled(name: str) -> bool:
    """Return True when an env var is set to a truthy opt-in value."""
    return env_var_enabled(name)


def _get_disabled_plugins() -> set:
    """Read the disabled plugins list from config.yaml.

    Kept for backward compat and explicit deny-list semantics. A plugin
    name in this set will never load, even if it appears in
    ``plugins.enabled``.
    """
    try:
        from janus_cli.config import load_config
        config = load_config()
        disabled = cfg_get(config, "plugins", "disabled", default=[])
        return set(disabled) if isinstance(disabled, list) else set()
    except Exception:
        return set()


def _get_enabled_plugins() -> Optional[set]:
    """Read the enabled-plugins allow-list from config.yaml.

    Plugins are opt-in by default — only plugins whose name appears in
    this set are loaded. Returns:

    * ``None`` — the key is missing or malformed. Callers should treat
      this as "nothing enabled yet" (the opt-in default); the first
      ``migrate_config`` run populates the key with a grandfathered set
      of currently-installed user plugins so existing setups don't
      break on upgrade.
    * ``set()`` — an empty list was explicitly set; nothing loads.
    * ``set(...)`` — the concrete allow-list.
    """
    try:
        from janus_cli.config import load_config
        config = load_config()
        plugins_cfg = config.get("plugins")
        if not isinstance(plugins_cfg, dict):
            return None
        if "enabled" not in plugins_cfg:
            return None
        enabled = plugins_cfg.get("enabled")
        if not isinstance(enabled, list):
            return None
        return set(enabled)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

_VALID_PLUGIN_KINDS: Set[str] = {"standalone", "backend", "exclusive", "platform", "model-provider"}


@dataclass
class PluginManifest:
    """Parsed representation of a plugin.yaml manifest."""

    name: str
    version: str = ""
    description: str = ""
    author: str = ""
    requires_env: List[Union[str, Dict[str, Any]]] = field(default_factory=list)
    provides_tools: List[str] = field(default_factory=list)
    provides_hooks: List[str] = field(default_factory=list)
    source: str = ""        # "user", "project", or "entrypoint"
    path: Optional[str] = None
    # Plugin kind — see plugins.py module docstring for semantics.
    # ``standalone`` (default): hooks/tools of its own; opt-in via
    #                           ``plugins.enabled``.
    # ``backend``: pluggable backend for an existing core tool (e.g.
    #              image_gen). Built-in (bundled) backends auto-load;
    #              user-installed still gated by ``plugins.enabled``.
    # ``exclusive``: category with exactly one active provider (memory).
    #              Selection via ``<category>.provider`` config key; the
    #              category's own discovery system handles loading and the
    #              general scanner skips these.
    # ``platform``: gateway messaging platform adapter (e.g. IRC). Bundled
    #              platform plugins auto-load so every shipped platform is
    #              available out of the box; user-installed platform plugins
    #              in ~/.janus/plugins/ still gated by ``plugins.enabled``
    #              (untrusted code).
    kind: str = "standalone"
    # Registry key — path-derived, used by ``plugins.enabled``/``disabled``
    # lookups and by ``janus plugins list``. For a flat plugin at
    # ``plugins/disk-cleanup/`` the key is ``disk-cleanup``; for a nested
    # category plugin at ``plugins/image_gen/openai/`` the key is
    # ``image_gen/openai``. When empty, falls back to ``name``.
    key: str = ""
    # ``on_failure`` from the manifest, as ``{hook_name | "*": policy}``.
    on_failure: Dict[str, str] = field(default_factory=dict)

    def failure_policy(self, hook_name: str) -> str:
        return self.on_failure.get(hook_name, self.on_failure.get("*", "warn"))


@dataclass
class LoadedPlugin:
    """Runtime state for a single loaded plugin."""

    manifest: PluginManifest
    module: Optional[types.ModuleType] = None
    tools_registered: List[str] = field(default_factory=list)
    hooks_registered: List[str] = field(default_factory=list)
    middleware_registered: List[str] = field(default_factory=list)
    commands_registered: List[str] = field(default_factory=list)
    enabled: bool = False
    error: Optional[str] = None
    context: Optional["PluginContext"] = None


@dataclass
class PluginChange:
    """What ``PluginManager.unload/load/reload`` did to one plugin."""

    key: str
    ok: bool = False
    error: Optional[str] = None  # why nothing changed
    # Registrations the running process keeps using until it restarts.
    restart_needed: List[str] = field(default_factory=list)
    # Threads of the plugin that did not stop.
    still_running: List[str] = field(default_factory=list)
    # Steps that failed on the way out; the rest was done.
    problems: List[str] = field(default_factory=list)


_NO_LOCK = contextlib.nullcontext()

# Ledger kinds that a reload swaps in one go at its end (see ``PluginManager._load_all``).
_CALLBACK_KINDS = ("hook", "middleware")

# Read once by a running process: a connected chat platform, the ``janus``
# argument parser, the context engine of a live agent.
_RESTART_KINDS = ("platform", "cli_command", "context_engine")

_OWN_LOADER = "plugins of this kind have their own loader; restart Janus to change it"


def _callback_undo(table: Dict[str, List[Callable]], key: str, callback: Callable) -> Callable[[], None]:
    """The step that takes one *callback* back out of ``table[key]``.

    It swaps in a new list rather than editing the old one, so a dispatch
    already iterating the list is unaffected.
    """

    def _undo() -> None:
        current = table.get(key, [])
        for index, existing in enumerate(current):
            if existing is callback:
                table[key] = current[:index] + current[index + 1:]
                return

    return _undo


@dataclass
class Registration:
    """One thing a plugin registered, and how to take it back out."""

    kind: str
    name: str
    undo: Callable[[], None]
    entry: Any = None  # the object in the registry or table
    load: int = 0      # ``PluginManager._load_number`` when it was registered


# ---------------------------------------------------------------------------
# PluginContext  – handed to each plugin's ``register()`` function
# ---------------------------------------------------------------------------

def _registers(method: Callable) -> Callable:
    """Refuse a ``register_*`` call from a plugin that is out of service."""

    @functools.wraps(method)
    def _checked(self: "PluginContext", *args: Any, **kwargs: Any) -> Any:
        if self._closed or self._retired:
            raise RuntimeError(f"Plugin '{self.manifest.name}' was unloaded; it cannot register anything")
        return method(self, *args, **kwargs)

    return _checked


class PluginContext:
    """Facade given to plugins so they can register tools and hooks."""

    def __init__(self, manifest: PluginManifest, manager: "PluginManager"):
        self.manifest = manifest
        self._manager = manager
        # Ledger owner. The key, not the name: ``image_gen/openai`` and
        # ``tts/openai`` share a name.
        self._owner = manifest.key or manifest.name
        # Lazy-built host-owned LLM facade — see ctx.llm property below.
        self._llm: Any = None
        # Set when the plugin is unloaded: a thread it left behind can no
        # longer act through this context.
        self._closed = False
        # Set a step earlier, before its registrations are taken out, so
        # that nothing it adds in between is missed.
        self._retired = False

    def _refusal(self) -> Optional[str]:
        return f"Plugin '{self.manifest.name}' was unloaded" if self._closed else None

    def _llm_policy(self, plugin_id: str) -> Any:
        # Asked on every call, so a facade the plugin kept is refused too.
        if refusal := self._refusal():
            raise RuntimeError(refusal)
        from agent.plugin_llm import _resolve_trust_policy
        return _resolve_trust_policy(plugin_id)

    def _record(self, kind: str, name: str, undo: Callable[[], None], entry: Any = None) -> None:
        # A stand-in manager (tests, embedders) may keep no ledger.
        record = getattr(self._manager, "record_registration", None)
        if record is not None:
            record(self._owner, kind, name, undo, entry)

    def _is_leftover(self, entry: Any) -> bool:
        """Whether *entry* is one a running reload has yet to retire.

        For names a registry gives out only once: what is left from before
        the reload must not turn away the plugin that asks for it now. The
        new entry goes on top; the old one stays under it until the load has
        succeeded, so a failed reload can hand the name back.
        """
        find = getattr(self._manager, "find_leftover", None)
        return find is not None and find(entry) is not None

    def _is_over_mine(self, kind: str, slot: str, entry: Any) -> bool:
        """Whether *entry* is another plugin's, put over what this one had before its reload."""
        check = getattr(self._manager, "is_over_leftover", None)
        return check is not None and check(self._owner, kind, slot, entry)

    def _add_callback(self, kind: str, table: Dict[str, List[Callable]], name: str, callback: Callable) -> None:
        with getattr(self._manager, "_ledger_lock", _NO_LOCK):
            staged = getattr(self._manager, "_staged", None)
            target = table if staged is None else staged[kind]
            target.setdefault(name, []).append(callback)
            self._record(kind, name, _callback_undo(table, name, callback), callback)

    def _claim(
        self,
        kind: str,
        name: str,
        *,
        previous: Any,
        entry: Any,
        swap: Callable[[Any, Any], bool],
        slot: Optional[str] = None,
        released: Optional[Callable[[], None]] = None,
    ) -> None:
        claim = getattr(self._manager, "claim_slot", None)
        if claim is not None:
            claim(self._owner, kind, name, previous=previous, entry=entry, swap=swap,
                  slot=slot, released=released)

    def _set_entry(self, kind: str, table: Dict[str, Any], name: str, entry: Any) -> None:
        """``table[name] = entry``, recorded so the undo hands the name back."""

        def _swap(expected: Any, replacement: Any) -> bool:
            if table.get(name) is not expected:
                return False
            if replacement is None:
                del table[name]
            else:
                table[name] = replacement
            return True

        previous = table.get(name)
        table[name] = entry
        self._claim(kind, name, previous=previous, entry=entry, swap=_swap)

    def _register_provider(
        self, kind: str, registry_module: Any, register: Callable, provider: Any, *, folds_case: bool = False,
    ) -> None:
        """Register *provider* and record it, if the registry took it.

        A registry may refuse one (a built-in name) or raise; either way
        nothing is recorded. Found by identity, because the registries do
        not all normalise a name the same way; *folds_case* says this one
        stores names stripped and lower-cased.
        """
        before = registry_module.list_providers()
        register(provider)
        after = registry_module.list_providers()
        if not any(p is provider for p in after):
            return
        displaced = next((p for p in before if not any(p is q for q in after)), None)
        self._claim(
            kind, str(provider.name),
            slot=str(provider.name).strip().lower() if folds_case else str(provider.name),
            previous=displaced, entry=provider,
            swap=registry_module.replace_provider,
        )

    # -- host-owned LLM access ----------------------------------------------

    @property
    def llm(self) -> Any:
        """Return the plugin's :class:`agent.plugin_llm.PluginLlm` facade.

        Lets trusted plugins run host-owned chat or structured completions
        against the user's active model and auth without bringing their
        own provider keys. Override capability (model, agent id, auth
        profile) is fail-closed by default and gated through
        ``plugins.entries.<plugin_id>.llm.*`` config keys.

        See :mod:`agent.plugin_llm` for the full surface."""
        if refusal := self._refusal():
            raise RuntimeError(refusal)
        if self._llm is None:
            from agent.plugin_llm import PluginLlm
            plugin_id = self.manifest.key or self.manifest.name
            self._llm = PluginLlm(plugin_id=plugin_id, policy_loader=self._llm_policy)
        return self._llm

    # -- tool registration --------------------------------------------------

    @_registers
    def register_tool(
        self,
        name: str,
        toolset: str,
        schema: dict,
        handler: Callable,
        check_fn: Callable | None = None,
        requires_env: list | None = None,
        is_async: bool = False,
        description: str = "",
        emoji: str = "",
        override: bool = False,
    ) -> None:
        """Register a tool in the global registry **and** track it as plugin-provided.

        Pass ``override=True`` to replace an existing built-in tool with the
        same name (e.g. swap the default ``browser_navigate`` for a custom
        CDP-backed implementation). Without it, attempting to register a name
        already claimed by a different toolset is rejected.
        """
        from tools.registry import registry

        manager = self._manager
        previous = registry.get_entry(name)
        if previous is not None and not override and (
            self._is_leftover(previous) or self._is_over_mine("tool", name, previous)
        ):
            # Decide by what is there once the leftovers are gone. A plugin
            # that overrides this one's tool keeps it: see claim_slot.
            stays = manager.under_leftovers("tool", name, previous)
            if stays is not None and stays.toolset != toolset:
                logger.error(
                    "Tool registration REJECTED: '%s' (toolset '%s') would shadow existing tool "
                    "from toolset '%s'. Pass override=True if the replacement is intentional.",
                    name, toolset, stays.toolset,
                )
                return
            override = True
        registry.register(
            name=name,
            toolset=toolset,
            schema=schema,
            handler=handler,
            check_fn=check_fn,
            requires_env=requires_env,
            is_async=is_async,
            description=description,
            emoji=emoji,
            override=override,
        )
        manager._plugin_tool_names.add(name)
        entry = registry.get_entry(name)
        if entry is not None and entry is not previous:
            self._claim(
                "tool", name, previous=previous, entry=entry,
                swap=lambda expected, replacement: registry.remove_entry(expected, restore=replacement),
                released=lambda: manager._plugin_tool_names.discard(name),
            )
        logger.debug(
            "Plugin %s registered tool: %s%s",
            self.manifest.name, name, " (override)" if override else "",
        )

    # -- message injection --------------------------------------------------

    def inject_message(self, content: str, role: str = "user") -> bool:
        """Inject a message into the active conversation.

        If the agent is idle (waiting for user input), this starts a new turn.
        If the agent is running, this interrupts and injects the message.

        This enables plugins (e.g. remote control viewers, messaging bridges)
        to send messages into the conversation from external sources.

        Returns True if the message was queued successfully.
        """
        if refusal := self._refusal():
            logger.warning("inject_message: %s", refusal)
            return False
        cli = self._manager._cli_ref
        if cli is None:
            logger.warning("inject_message: no CLI reference (not available in gateway mode)")
            return False

        msg = content if role == "user" else f"[{role}] {content}"

        if getattr(cli, "_agent_running", False):
            # Agent is mid-turn — interrupt with the message
            cli._interrupt_queue.put(msg)
        else:
            # Agent is idle — queue as next input
            cli._pending_input.put(msg)
        return True

    # -- CLI command registration --------------------------------------------

    @_registers
    def register_cli_command(
        self,
        name: str,
        help: str,
        setup_fn: Callable,
        handler_fn: Callable | None = None,
        description: str = "",
    ) -> None:
        """Register a CLI subcommand (e.g. ``janus honcho ...``).

        The *setup_fn* receives an argparse subparser and should add any
        arguments/sub-subparsers.  If *handler_fn* is provided it is set
        as the default dispatch function via ``set_defaults(func=...)``."""
        self._set_entry("cli_command", self._manager._cli_commands, name, {
            "name": name,
            "help": help,
            "description": description,
            "setup_fn": setup_fn,
            "handler_fn": handler_fn,
            "plugin": self.manifest.name,
        })
        logger.debug("Plugin %s registered CLI command: %s", self.manifest.name, name)

    # -- slash command registration -------------------------------------------

    @_registers
    def register_command(
        self,
        name: str,
        handler: Callable,
        description: str = "",
        args_hint: str = "",
    ) -> None:
        """Register a slash command (e.g. ``/lcm``) available in CLI and gateway sessions.

        The handler signature is ``fn(raw_args: str) -> str | None``.
        It may also be an async callable — the gateway dispatch handles both.

        Unlike ``register_cli_command()`` (which creates ``janus <subcommand>``
        terminal commands), this registers in-session slash commands that users
        invoke during a conversation.

        ``args_hint`` is an optional short string (e.g. ``"<file>"`` or
        ``"dias:7 formato:json"``) used by gateway adapters to surface the
        command with an argument field — for example Discord's native slash
        command picker. Plugin commands without ``args_hint`` register as
        parameterless in Discord and still accept trailing text when invoked
        as free-form chat.

        Names conflicting with built-in commands are rejected with a warning.
        """
        clean = name.lower().strip().lstrip("/").replace(" ", "-")
        if not clean:
            logger.warning(
                "Plugin '%s' tried to register a command with an empty name.",
                self.manifest.name,
            )
            return

        # Reject if it conflicts with a built-in command
        try:
            from janus_cli.commands import resolve_command
            if resolve_command(clean) is not None:
                logger.warning(
                    "Plugin '%s' tried to register command '/%s' which conflicts "
                    "with a built-in command. Skipping.",
                    self.manifest.name, clean,
                )
                return
        except Exception:
            pass  # If commands module isn't available, skip the check

        self._set_entry("command", self._manager._plugin_commands, clean, {
            "handler": handler,
            "description": description or "Plugin command",
            "plugin": self.manifest.name,
            "args_hint": (args_hint or "").strip(),
        })
        logger.debug("Plugin %s registered command: /%s", self.manifest.name, clean)

    # -- tool dispatch -------------------------------------------------------

    def dispatch_tool(self, tool_name: str, args: dict, **kwargs) -> str:
        """Dispatch a tool call through the registry, with parent agent context.

        This is the public interface for plugin slash commands that need to call
        tools like ``delegate_task`` without reaching into framework internals.
        The parent agent (if available) is resolved automatically — plugins never
        need to access the agent directly.

        Args:
            tool_name: Registry name of the tool (e.g. ``"delegate_task"``).
            args: Tool arguments dict (same as what the model would pass).
            **kwargs: Extra keyword args forwarded to the registry dispatch.

        Returns:
            JSON string from the tool handler (same format as model tool calls).
        """
        from tools.registry import registry, tool_error

        if refusal := self._refusal():
            return tool_error(refusal)

        # Wire up parent agent context when available (CLI mode).
        # In gateway mode _cli_ref is None — tools degrade gracefully
        # (workspace hints fall back to TERMINAL_CWD, no spinner).
        if "parent_agent" not in kwargs:
            cli = self._manager._cli_ref
            agent = getattr(cli, "agent", None) if cli else None
            if agent is not None:
                kwargs["parent_agent"] = agent

        return registry.dispatch(tool_name, args, **kwargs)

    # -- context engine registration -----------------------------------------

    @_registers
    def register_context_engine(self, engine) -> None:
        """Register a context engine to replace the built-in ContextCompressor.

        Only one context engine plugin is allowed. If a second plugin tries
        to register one, it is rejected with a warning.

        The engine must be an instance of ``agent.context_engine.ContextEngine``.
        """
        # Defer the import to avoid circular deps at module level
        from agent.context_engine import ContextEngine
        if not isinstance(engine, ContextEngine):
            logger.warning(
                "Plugin '%s' tried to register a context engine that does not "
                "inherit from ContextEngine. Ignoring.",
                self.manifest.name,
            )
            return
        previous = self._manager._context_engine
        if previous is not None and not self._is_leftover(previous):
            logger.warning(
                "Plugin '%s' tried to register a context engine, but one is "
                "already registered. Only one context engine plugin is allowed.",
                self.manifest.name,
            )
            return
        manager = self._manager
        manager._context_engine = engine

        def _swap(expected: Any, replacement: Any) -> bool:
            if manager._context_engine is not expected:
                return False
            manager._context_engine = replacement
            return True

        self._claim(
            "context_engine", str(getattr(engine, "name", "")), slot="",
            previous=previous, entry=engine, swap=_swap,
        )
        logger.info(
            "Plugin '%s' registered context engine: %s",
            self.manifest.name, engine.name,
        )

    # -- image gen provider registration ------------------------------------

    @_registers
    def register_image_gen_provider(self, provider) -> None:
        """Register an image generation backend.

        ``provider`` must be an instance of
        :class:`agent.image_gen_provider.ImageGenProvider`. The
        ``provider.name`` attribute is what ``image_gen.provider`` in
        ``config.yaml`` matches against when routing ``image_generate``
        tool calls.
        """
        from agent.image_gen_provider import ImageGenProvider
        from agent.image_gen_registry import register_provider

        if not isinstance(provider, ImageGenProvider):
            logger.warning(
                "Plugin '%s' tried to register an image_gen provider that does "
                "not inherit from ImageGenProvider. Ignoring.",
                self.manifest.name,
            )
            return
        import agent.image_gen_registry as _registry_module
        self._register_provider("image_gen_provider", _registry_module, register_provider, provider)
        logger.info(
            "Plugin '%s' registered image_gen provider: %s",
            self.manifest.name, provider.name,
        )

    # -- dashboard auth provider registration --------------------------------

    @_registers
    def register_dashboard_auth_provider(self, provider) -> None:
        """Register a dashboard authentication provider.

        ``provider`` must be an instance of
        :class:`janus_cli.dashboard_auth.DashboardAuthProvider`. Used by
        the dashboard OAuth auth gate, which engages when the dashboard
        binds to a non-loopback host without ``--insecure``.

        Misbehaving providers (wrong type, duplicate name) are logged at
        WARNING and silently ignored — never raised — so a broken plugin
        cannot crash the host. Same convention as
        ``register_image_gen_provider``.
        """
        from janus_cli.dashboard_auth import (
            DashboardAuthProvider, assert_protocol_compliance, register_provider,
        )

        if not isinstance(provider, DashboardAuthProvider):
            logger.warning(
                "Plugin '%s' tried to register a dashboard-auth provider "
                "that does not inherit from DashboardAuthProvider. Ignoring.",
                self.manifest.name,
            )
            return
        from janus_cli.dashboard_auth import registry as _auth_registry

        def _register(new: DashboardAuthProvider) -> None:
            # This registry refuses a name that is taken. One left from before
            # a reload is replaced in place, so a sign-in never finds no provider.
            held = _auth_registry.get_provider(new.name)
            if held is not None and self._is_leftover(held):
                assert_protocol_compliance(type(new))
                _auth_registry.replace_provider(held, new)
            else:
                register_provider(new)

        try:
            self._register_provider("dashboard_auth_provider", _auth_registry, _register, provider)
        except (TypeError, ValueError) as e:
            logger.warning(
                "Plugin '%s' failed to register dashboard-auth provider "
                "%r: %s",
                self.manifest.name, getattr(provider, "name", "?"), e,
            )
            return
        logger.info(
            "Plugin '%s' registered dashboard-auth provider: %s (%s)",
            self.manifest.name, provider.name, provider.display_name,
        )

    # -- video gen provider registration -------------------------------------

    @_registers
    def register_video_gen_provider(self, provider) -> None:
        """Register a video generation backend.

        ``provider`` must be an instance of
        :class:`agent.video_gen_provider.VideoGenProvider`. The
        ``provider.name`` attribute is what ``video_gen.provider`` in
        ``config.yaml`` matches against when routing ``video_generate``
        tool calls.
        """
        from agent.video_gen_provider import VideoGenProvider
        from agent.video_gen_registry import register_provider as _register_video_provider

        if not isinstance(provider, VideoGenProvider):
            logger.warning(
                "Plugin '%s' tried to register a video_gen provider that does "
                "not inherit from VideoGenProvider. Ignoring.",
                self.manifest.name,
            )
            return
        import agent.video_gen_registry as _registry_module
        self._register_provider("video_gen_provider", _registry_module, _register_video_provider, provider)
        logger.info(
            "Plugin '%s' registered video_gen provider: %s",
            self.manifest.name, provider.name,
        )

    # -- web search/extract provider registration ----------------------------

    @_registers
    def register_web_search_provider(self, provider) -> None:
        """Register a web search/extract backend.

        ``provider`` must be an instance of
        :class:`agent.web_search_provider.WebSearchProvider`. The
        ``provider.name`` attribute is what ``web.search_backend`` /
        ``web.extract_backend`` / ``web.backend`` in ``config.yaml``
        matches against when routing ``web_search`` / ``web_extract``
        tool calls.
        """
        from agent.web_search_provider import WebSearchProvider
        from agent.web_search_registry import register_provider as _register_web_provider

        if not isinstance(provider, WebSearchProvider):
            logger.warning(
                "Plugin '%s' tried to register a web provider that does "
                "not inherit from WebSearchProvider. Ignoring.",
                self.manifest.name,
            )
            return
        import agent.web_search_registry as _registry_module
        self._register_provider("web_search_provider", _registry_module, _register_web_provider, provider)
        logger.info(
            "Plugin '%s' registered web provider: %s",
            self.manifest.name, provider.name,
        )

    # -- browser provider registration ---------------------------------------

    @_registers
    def register_browser_provider(self, provider) -> None:
        """Register a cloud browser backend.

        ``provider`` must be an instance of
        :class:`agent.browser_provider.BrowserProvider`. The
        ``provider.name`` attribute is what ``browser.cloud_provider`` in
        ``config.yaml`` matches against when routing cloud-mode
        ``browser_*`` tool calls.

        Mirrors :meth:`register_web_search_provider` exactly — same
        registration shape, same gating, same logging. The browser
        subsystem's dispatcher (:func:`tools.browser_tool._get_cloud_provider`)
        consults the registry built up by these calls.
        """
        from agent.browser_provider import BrowserProvider
        from agent.browser_registry import register_provider as _register_browser_provider

        if not isinstance(provider, BrowserProvider):
            logger.warning(
                "Plugin '%s' tried to register a browser provider that does "
                "not inherit from BrowserProvider. Ignoring.",
                self.manifest.name,
            )
            return
        import agent.browser_registry as _registry_module
        self._register_provider("browser_provider", _registry_module, _register_browser_provider, provider)
        logger.info(
            "Plugin '%s' registered browser provider: %s",
            self.manifest.name, provider.name,
        )

    # -- TTS provider registration -------------------------------------------

    @_registers
    def register_tts_provider(self, provider) -> None:
        """Register a text-to-speech backend.

        ``provider`` must be an instance of
        :class:`agent.tts_provider.TTSProvider`. The ``provider.name``
        attribute is what ``tts.provider`` in ``config.yaml`` matches
        against when routing ``text_to_speech`` tool calls — **but
        only when**:

        1. ``provider.name`` is NOT a built-in TTS provider name
           (``edge``, ``openai``, ``elevenlabs``, …). Built-ins always
           win — the registry rejects shadowing names with a warning.
        2. There is NO ``tts.providers.<name>: type: command`` entry
           with the same name. Command-providers (PR #17843) win on
           name collision because config is more local than plugin
           install.

        Coexists with the command-provider registry rather than
        replacing it — see issue #30398 for the full design rationale.
        """
        from agent.tts_provider import TTSProvider
        from agent.tts_registry import register_provider as _register_tts_provider

        if not isinstance(provider, TTSProvider):
            logger.warning(
                "Plugin '%s' tried to register a TTS provider that does "
                "not inherit from TTSProvider. Ignoring.",
                self.manifest.name,
            )
            return
        import agent.tts_registry as _registry_module
        self._register_provider("tts_provider", _registry_module, _register_tts_provider, provider, folds_case=True)
        logger.info(
            "Plugin '%s' registered TTS provider: %s",
            self.manifest.name, provider.name,
        )

    # -- transcription (STT) provider registration ---------------------------

    @_registers
    def register_transcription_provider(self, provider) -> None:
        """Register a speech-to-text backend.

        ``provider`` must be an instance of
        :class:`agent.transcription_provider.TranscriptionProvider`.
        The ``provider.name`` attribute is what ``stt.provider`` in
        ``config.yaml`` matches against when routing
        :func:`tools.transcription_tools.transcribe_audio` calls —
        **but only when**:

        1. ``provider.name`` is NOT a built-in STT provider name
           (``local``, ``local_command``, ``groq``, ``openai``,
           ``mistral``, ``xai``). Built-ins always win — the registry
           rejects shadowing names with a warning.
        2. There is NO ``stt.providers.<name>: type: command`` entry
           with the same name. Command-providers win on name
           collision because config is more local than plugin install
           — same precedence rule as TTS.

        Coexists with the in-tree dispatcher and the STT
        command-provider registry rather than replacing them. The 6
        built-in STT backends keep their native implementations in
        ``tools/transcription_tools.py``; this hook is for *new* Python
        engines (OpenRouter, SenseAudio, Gemini-STT, custom proprietary
        backends).
        """
        from agent.transcription_provider import TranscriptionProvider
        from agent.transcription_registry import register_provider as _register_stt_provider

        if not isinstance(provider, TranscriptionProvider):
            logger.warning(
                "Plugin '%s' tried to register a transcription provider that "
                "does not inherit from TranscriptionProvider. Ignoring.",
                self.manifest.name,
            )
            return
        import agent.transcription_registry as _registry_module
        self._register_provider("transcription_provider", _registry_module, _register_stt_provider, provider, folds_case=True)
        logger.info(
            "Plugin '%s' registered transcription provider: %s",
            self.manifest.name, provider.name,
        )

    # -- platform adapter registration ---------------------------------------

    @_registers
    def register_platform(
        self,
        name: str,
        label: str,
        adapter_factory: Callable,
        check_fn: Callable,
        validate_config: Callable | None = None,
        required_env: list | None = None,
        install_hint: str = "",
        **entry_kwargs: Any,
    ) -> None:
        """Register a gateway platform adapter.

        The adapter_factory receives a ``PlatformConfig`` and returns a
        ``BasePlatformAdapter`` subclass instance.  The gateway calls
        ``check_fn()`` before instantiation to verify dependencies.

        Extra keyword arguments are forwarded to ``PlatformEntry`` (e.g.
        ``setup_fn``, ``emoji``, ``allowed_users_env``, ``platform_hint``).
        Unknown keys raise TypeError from the dataclass constructor.

        Example::

            ctx.register_platform(
                name="irc",
                label="IRC",
                adapter_factory=lambda cfg: IRCAdapter(cfg),
                check_fn=lambda: True,
                emoji="💬",
                setup_fn=irc_interactive_setup,
            )
        """
        from gateway.platform_registry import platform_registry, PlatformEntry

        entry_kwargs.setdefault("plugin_name", self.manifest.name)
        entry = PlatformEntry(
            name=name,
            label=label,
            adapter_factory=adapter_factory,
            check_fn=check_fn,
            validate_config=validate_config,
            required_env=required_env or [],
            install_hint=install_hint,
            source="plugin",
            **entry_kwargs,
        )
        manager = self._manager
        previous = platform_registry.get(name)
        platform_registry.register(entry)
        manager._plugin_platform_names.add(name)

        def _swap(expected: Any, replacement: Any) -> bool:
            if platform_registry.get(name) is not expected:
                return False
            platform_registry.unregister(name)
            if replacement is not None:
                platform_registry.register(replacement)
            return True

        self._claim(
            "platform", name, previous=previous, entry=entry, swap=_swap,
            released=lambda: manager._plugin_platform_names.discard(name),
        )
        logger.debug(
            "Plugin %s registered platform: %s",
            self.manifest.name,
            name,
        )

    # -- hook registration --------------------------------------------------

    # -- auxiliary task registration ---------------------------------------

    @_registers
    def register_auxiliary_task(
        self,
        key: str,
        *,
        display_name: str,
        description: str,
        defaults: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Register a plugin-defined auxiliary LLM task.

        Auxiliary tasks are LLM-backed side jobs (vision analysis, web extraction,
        compression, smart-approval, etc.) that route through ``auxiliary_client.py``.
        Each task has its own ``auxiliary.<key>`` config block where users can
        pin a provider/model independent of the main chat model.

        Plugins use this to declare their own auxiliary tasks without touching
        core files. After registration, the task:

          - Appears in the ``janus model → Configure auxiliary models`` picker
          - Has its provider/model/base_url/api_key bridged from config.yaml to
            ``AUXILIARY_<KEY_UPPER>_*`` env vars at gateway startup
          - Gets default routing fields (provider="auto", model="", etc.) merged
            into loaded configs so ``cfg.get("auxiliary", {}).get(key)`` works

        Args:
            key: stable task key (snake_case). Used in config ``auxiliary.<key>``
                and env vars ``AUXILIARY_<KEY_UPPER>_*``. Must not shadow a
                built-in task key (vision, compression, web_extract, approval,
                mcp, title_generation, skills_hub, curator).
            display_name: human-readable name shown in the picker.
            description: short one-line description shown next to the name.
            defaults: optional dict of default routing fields. Recognized keys:
                ``provider`` (default "auto"), ``model`` (default ""),
                ``base_url`` (default ""), ``api_key`` (default ""),
                ``timeout`` (default 60), ``extra_body`` (default {}),
                plus any task-specific extras (e.g. ``download_timeout``).
                Unknown keys are preserved verbatim — the plugin owns the
                schema for its own task.

        Raises:
            ValueError: if *key* is empty, contains invalid characters, or
                shadows a built-in auxiliary task key.

        Example:
            ctx.register_auxiliary_task(
                key="memory_retain_filter",
                display_name="Memory retain filter",
                description="hindsight pre-retain dedup/extract",
                defaults={"provider": "auto", "timeout": 30},
            )
        """
        # Validate key shape
        if not key or not isinstance(key, str):
            raise ValueError(
                f"Plugin '{self.manifest.name}' tried to register auxiliary task "
                f"with invalid key {key!r}"
            )
        if not all(c.isalnum() or c == "_" for c in key):
            raise ValueError(
                f"Plugin '{self.manifest.name}' auxiliary task key {key!r} "
                f"must contain only alphanumeric characters and underscores"
            )

        # Lazy import to avoid circular: janus_cli.main imports plugins indirectly
        from janus_cli.main import _AUX_TASKS as _BUILTIN_AUX_TASKS

        builtin_keys = {k for k, _name, _desc in _BUILTIN_AUX_TASKS}
        if key in builtin_keys:
            raise ValueError(
                f"Plugin '{self.manifest.name}' cannot register auxiliary task "
                f"{key!r} — that key is reserved for a built-in task. "
                f"Pick a plugin-namespaced key (e.g. '{self.manifest.name}_{key}')."
            )

        # Reject duplicate registrations across plugins
        existing = self._manager._aux_tasks.get(key)
        if existing is not None and existing.get("plugin") != self.manifest.name and not self._is_leftover(existing):
            raise ValueError(
                f"Plugin '{self.manifest.name}' cannot register auxiliary task "
                f"{key!r} — already registered by plugin "
                f"'{existing.get('plugin')}'"
            )

        # Normalize defaults — plugin owns the schema, but we ensure routing
        # fields exist with sensible types so consumers don't crash.
        merged_defaults: Dict[str, Any] = {
            "provider": "auto",
            "model": "",
            "base_url": "",
            "api_key": "",
            "timeout": 60,
            "extra_body": {},
        }
        if defaults:
            for k, v in defaults.items():
                merged_defaults[k] = v

        self._set_entry("auxiliary_task", self._manager._aux_tasks, key, {
            "key": key,
            "display_name": display_name,
            "description": description,
            "defaults": merged_defaults,
            "plugin": self.manifest.name,
        })
        logger.debug(
            "Plugin %s registered auxiliary task: %s (%s)",
            self.manifest.name,
            key,
            display_name,
        )

    @_registers
    def register_hook(self, hook_name: str, callback: Callable) -> None:
        """Register a lifecycle hook callback.

        Unknown hook names produce a warning but are still stored so
        forward-compatible plugins don't break.
        """
        if hook_name not in VALID_HOOKS:
            logger.warning(
                "Plugin '%s' registered unknown hook '%s' "
                "(valid: %s)",
                self.manifest.name,
                hook_name,
                ", ".join(sorted(VALID_HOOKS)),
            )
        if self.manifest.failure_policy(hook_name) == "block":
            if hook_name in BLOCKING_HOOKS:
                callback = _fail_closed(hook_name, callback, f"plugin '{self.manifest.name}' {hook_name} hook")
            else:
                logger.warning(
                    "Plugin '%s': on_failure: block has no effect on observer hook '%s'",
                    self.manifest.name, hook_name,
                )
        self._add_callback("hook", self._manager._hooks, hook_name, callback)
        logger.debug("Plugin %s registered hook: %s", self.manifest.name, hook_name)

    # -- middleware registration -------------------------------------------

    @_registers
    def register_middleware(self, kind: str, callback: Callable) -> None:
        """Register a behavior-changing middleware callback.

        Middleware is separate from observer hooks: request middleware may
        rewrite the effective payload, and execution middleware may wrap the
        real callback. Unknown kinds are stored for forward compatibility but
        warned so plugin authors can catch typos.
        """
        if kind not in VALID_MIDDLEWARE:
            logger.warning(
                "Plugin '%s' registered unknown middleware '%s' "
                "(valid: %s)",
                self.manifest.name,
                kind,
                ", ".join(sorted(VALID_MIDDLEWARE)),
            )
        self._add_callback("middleware", self._manager._middleware, kind, callback)
        logger.debug("Plugin %s registered middleware: %s", self.manifest.name, kind)

    # -- skill registration -------------------------------------------------

    @_registers
    def register_skill(
        self,
        name: str,
        path: Path,
        description: str = "",
    ) -> None:
        """Register a read-only skill provided by this plugin.

        The skill becomes resolvable as ``'<plugin_name>:<name>'`` via
        ``skill_view()``.  It does **not** enter the flat
        ``~/.janus/skills/`` tree and is **not** listed in the system
        prompt's ``<available_skills>`` index — plugin skills are
        opt-in explicit loads only.

        Raises:
            ValueError: if *name* contains ``':'`` or invalid characters.
            FileNotFoundError: if *path* does not exist.
        """
        from agent.skill_utils import _NAMESPACE_RE

        if ":" in name:
            raise ValueError(
                f"Skill name '{name}' must not contain ':' "
                f"(the namespace is derived from the plugin name "
                f"'{self.manifest.name}' automatically)."
            )
        if not name or not _NAMESPACE_RE.match(name):
            raise ValueError(
                f"Invalid skill name '{name}'. Must match [a-zA-Z0-9_-]+."
            )
        if not path.exists():
            raise FileNotFoundError(f"SKILL.md not found at {path}")

        qualified = f"{self.manifest.name}:{name}"
        self._set_entry("skill", self._manager._plugin_skills, qualified, {
            "path": path,
            "plugin": self.manifest.name,
            "bare_name": name,
            "description": description,
        })
        logger.debug(
            "Plugin %s registered skill: %s",
            self.manifest.name, qualified,
        )


# ---------------------------------------------------------------------------
# PluginManager
# ---------------------------------------------------------------------------

class PluginManager:
    """Central manager that discovers, loads, and invokes plugins."""

    def __init__(self) -> None:
        self._plugins: Dict[str, LoadedPlugin] = {}
        self._hooks: Dict[str, List[Callable]] = {}
        self._middleware: Dict[str, List[Callable]] = {}
        self._plugin_tool_names: Set[str] = set()
        self._plugin_platform_names: Set[str] = set()
        self._cli_commands: Dict[str, dict] = {}
        self._context_engine = None  # Set by a plugin via register_context_engine()
        self._plugin_commands: Dict[str, dict] = {}  # Slash commands registered by plugins
        self._discovered: bool = False
        self._cli_ref = None  # Set by CLI after plugin discovery
        # Plugin skill registry: qualified name → metadata dict.
        self._plugin_skills: Dict[str, Dict[str, Any]] = {}
        # Plugin-registered auxiliary tasks: key → {key, display_name,
        # description, defaults, plugin}. See PluginContext.register_auxiliary_task.
        self._aux_tasks: Dict[str, Dict[str, Any]] = {}
        # Ownership ledger: plugin key → what it registered, oldest first.
        self._ledgers: Dict[str, List[Registration]] = {}
        self._ledger_lock = threading.RLock()
        # Names several plugins may claim (a tool, a command, a provider):
        # (kind, name) → what was there before any plugin, and the plugin
        # entries stacked on it since, newest last.
        self._slots: Dict[Tuple[str, str], Dict[str, Any]] = {}
        # One discovery at a time; a reload may be asked for from any tool call.
        # ``plugins.enabled`` and ``plugins.disabled`` as last acted on.
        self.config_lists: Tuple[Optional[Set[str]], Set[str]] = (None, set())
        self._load_lock = threading.RLock()
        self._loading = False
        # The plugin being changed when it is only one; None: all of them.
        self._only: Optional[str] = None
        # Goes up with every reload. A record with a lower number than this is
        # from before, and goes unless its plugin registers it again.
        self._load_number = 0
        # Hooks and middleware registered by the reload in progress, by kind.
        self._staged: Optional[Dict[str, Dict[str, List[Callable]]]] = None
        # Records this load kept because the plugin registered the same object
        # again, with the load number each had before.
        self._renewed: List[Tuple[Registration, int]] = []

    # -----------------------------------------------------------------------
    # Ownership ledger
    # -----------------------------------------------------------------------

    def record_registration(
        self, owner: str, kind: str, name: str, undo: Callable[[], None], entry: Any = None,
    ) -> None:
        """Note that *owner* registered *name*, with the step that undoes it."""
        with self._ledger_lock:
            self._ledgers.setdefault(owner, []).append(Registration(kind, name, undo, entry, self._load_number))

    def registrations(self, owner: str) -> List[Tuple[str, str]]:
        """``(kind, name)`` of everything *owner* has registered, oldest first."""
        with self._ledger_lock:
            return [(r.kind, r.name) for r in self._ledgers.get(owner, [])]

    def dispose_registrations(self, owner: str) -> List[str]:
        """Undo everything *owner* registered, newest first.

        A step that raises is reported and the rest still run. Each undo
        removes an entry only while it is still the one *owner* put there.
        """
        with self._ledger_lock:
            return self._undo_records(owner, self._ledgers.pop(owner, []))

    @staticmethod
    def _undo_records(owner: str, records: List[Registration]) -> List[str]:
        errors: List[str] = []
        for record in reversed(records):
            try:
                record.undo()
            except Exception as exc:
                errors.append(f"{record.kind} '{record.name}': {type(exc).__name__}: {exc}")
                logger.warning(
                    "Plugin '%s': could not undo %s '%s': %s", owner, record.kind, record.name, exc,
                )
        return errors

    def _take_leftovers(self, owner: str, *, callbacks: bool) -> List[Registration]:
        """Take *owner*'s records from before this reload off the ledger.

        *callbacks* picks hooks and middleware, or everything but those.
        """
        with self._ledger_lock:
            taken: List[Registration] = []
            kept: List[Registration] = []
            for record in self._ledgers.get(owner, []):
                old = self._is_old(owner, record) and (record.kind in _CALLBACK_KINDS) is callbacks
                (taken if old else kept).append(record)
            if kept:
                self._ledgers[owner] = kept
            else:
                self._ledgers.pop(owner, None)
            return taken

    def _is_old(self, owner: str, record: Registration) -> bool:
        """Whether a running reload is to retire *record*."""
        return (
            self._loading
            and record.load < self._load_number
            and (self._only is None or owner == self._only)
        )

    def find_leftover(self, entry: Any) -> Optional[Tuple[str, Registration]]:
        """``(owner, record)`` of *entry* if a running reload has yet to retire it."""
        with self._ledger_lock:
            for owner, records in self._ledgers.items():
                for record in records:
                    if record.entry is entry and self._is_old(owner, record):
                        return owner, record
        return None

    def is_over_leftover(self, owner: str, kind: str, slot: str, entry: Any) -> bool:
        """Whether *owner*, reloading alone, has a claim to retire under *entry*."""
        with self._ledger_lock:
            state = self._slots.get((kind, slot))
            if state is None or self._only != owner or state["stack"][-1]["entry"] is not entry:
                return False
            return any(self._is_old(c["owner"], c["record"]) for c in state["stack"][:-1])

    def under_leftovers(self, kind: str, slot: str, entry: Any) -> Any:
        """What *entry*'s name has beneath the leftovers, once they are retired.

        *entry* is a leftover itself, or lies over one: then what counts is
        below the place the reloading plugin has in the stack.
        """
        with self._ledger_lock:
            state = self._slots.get((kind, slot))
            if state is None:
                return None
            stack = state["stack"]
            top = next((i for i, c in enumerate(stack) if c["entry"] is entry), -1)
            if top >= 0 and not self._is_old(stack[top]["owner"], stack[top]["record"]):
                top = max((i for i, c in enumerate(stack[:top]) if c["owner"] == self._only), default=-1)
            for claim in reversed(stack[:top + 1]):
                if not self._is_old(claim["owner"], claim["record"]):
                    return claim["entry"]
            return state["base"]

    def claim_slot(
        self,
        owner: str,
        kind: str,
        name: str,
        *,
        previous: Any,
        entry: Any,
        swap: Callable[[Any, Any], bool],
        slot: Optional[str] = None,
        released: Optional[Callable[[], None]] = None,
    ) -> None:
        """Record that *owner* put *entry* under a name others may also claim.

        *previous* is what held the name just before. ``swap(expected,
        replacement)`` must replace *expected* with *replacement* (``None``
        removes it) only if *expected* is still what is registered, and say
        whether it did. On undo the name goes back to the newest remaining
        claim, or to what was there before any plugin; ``released()`` runs
        when no plugin holds it any more.
        """
        key = (kind, slot if slot is not None else name)
        with self._ledger_lock:
            state = self._slots.get(key)
            stack = state["stack"] if state else []
            same = next((c for c in stack if c["entry"] is entry), None)
            if same is not None:
                # The same object registered again (a reload handing over a
                # module-level singleton): the existing claim stands.
                if same["owner"] == owner:
                    self._renewed.append((same["record"], same["record"].load))
                    same["record"].load = self._load_number
                return
            position = None
            held = next((i for i, c in enumerate(stack) if c["entry"] is previous), None)
            if state is None or held is None:
                # Not one of our claims: something outside the ledger holds
                # the name. That is what undo goes back to.
                state = {"base": previous, "stack": []}
                self._slots[key] = state
            else:
                # Claims above *previous* were overwritten behind the ledger.
                del state["stack"][held + 1:]
                newest = state["stack"][-1]
                mine = [i for i, c in enumerate(state["stack"]) if c["owner"] == owner]
                if self._only == owner and mine and newest["owner"] != owner:
                    # Another plugin had put its own entry over this plugin's.
                    # Reloading this one alone must not take the name back.
                    position = mine[-1] + 1
                    swap(entry, newest["entry"])
                elif newest["owner"] == owner and not self._is_old(owner, newest["record"]):
                    # The same plugin registering again: the new claim takes
                    # the old one's place rather than stacking.
                    stale = state["stack"].pop()
                    records = self._ledgers.get(owner, [])
                    records[:] = [r for r in records if r is not stale["record"]]

            def _undo() -> None:
                current = self._slots.get(key)
                claims = current["stack"] if current else []
                position = next((i for i, c in enumerate(claims) if c["entry"] is entry), None)
                if position is None:
                    # No longer tracked: take ours out if it is still there.
                    if swap(entry, None) and released is not None:
                        released()
                    return
                was_newest = position == len(claims) - 1
                del claims[position]
                if not claims:
                    del self._slots[key]
                if was_newest:
                    swap(entry, claims[-1]["entry"] if claims else current["base"])
                if not claims and released is not None:
                    released()

            record = Registration(kind, name, _undo, entry, self._load_number)
            state["stack"].insert(
                len(state["stack"]) if position is None else position,
                {"owner": owner, "entry": entry, "record": record},
            )
            self._ledgers.setdefault(owner, []).append(record)

    # -----------------------------------------------------------------------
    # Public
    # -----------------------------------------------------------------------

    def discover_and_load(self, force: bool = False) -> None:
        """Scan all plugin sources and load each plugin found.

        When ``force`` is true, load again so config changes or newly-added
        bundled backends become visible in long-lived sessions without
        requiring a full agent restart. What a plugin registered before and
        does not register again is removed; see :meth:`_load_all`.
        """
        if isolation.active():
            return
        if not force:
            with self._ledger_lock:
                if self._discovered:
                    return
                self._discovered = True
        with self._load_lock:
            if self._loading:
                return  # asked for by a plugin that is being loaded
            self._discovered = True
            self._loading = True
            try:
                self._load_all(self._find_manifests(), again=force)
            finally:
                self._loading = False

    def _find_manifests(self) -> Dict[str, PluginManifest]:
        """Scan every plugin source; the manifest that wins each key."""
        manifests: List[PluginManifest] = []

        # 1. Bundled plugins (<repo>/plugins/<name>/)
        #
        # Repo-shipped plugins live next to janus_cli/. Two layouts are
        # supported (see ``_scan_directory`` for details):
        #
        #   - flat: ``plugins/disk-cleanup/plugin.yaml`` (standalone)
        #   - category: ``plugins/image_gen/openai/plugin.yaml`` (backend)
        #
        # ``memory/``, ``context_engine/``, and ``model-providers/`` are
        # skipped at the top level — they have their own discovery systems
        # (plugins/memory/__init__.py, providers/__init__.py). ``platforms/``
        # is a category holding platform adapters (scanned one level deeper
        # below).
        repo_plugins = get_bundled_plugins_dir()
        logger.debug("Scanning bundled plugins: %s", repo_plugins)
        bundled = self._scan_directory(
            repo_plugins,
            source="bundled",
            skip_names={"memory", "context_engine", "platforms", "model-providers"},
        )
        logger.debug("  bundled (top-level): %d manifest(s)", len(bundled))
        manifests.extend(bundled)
        bundled_platforms = self._scan_directory(
            repo_plugins / "platforms", source="bundled"
        )
        logger.debug("  bundled/platforms: %d manifest(s)", len(bundled_platforms))
        manifests.extend(bundled_platforms)

        # 2. User plugins (~/.janus/plugins/)
        user_dir = get_janus_home() / "plugins"
        logger.debug("Scanning user plugins: %s", user_dir)
        user_manifests = self._scan_directory(user_dir, source="user")
        logger.debug("  user: %d manifest(s)", len(user_manifests))
        manifests.extend(user_manifests)

        # 3. Project plugins (./.janus/plugins/)
        if _env_enabled("JANUS_ENABLE_PROJECT_PLUGINS"):
            project_dir = Path.cwd() / ".janus" / "plugins"
            logger.debug("Scanning project plugins: %s", project_dir)
            project_manifests = self._scan_directory(project_dir, source="project")
            logger.debug("  project: %d manifest(s)", len(project_manifests))
            manifests.extend(project_manifests)
        else:
            logger.debug(
                "Project plugins disabled (set JANUS_ENABLE_PROJECT_PLUGINS=1 to enable)"
            )

        # 4. Pip / entry-point plugins
        ep_manifests = self._scan_entry_points()
        logger.debug("  entrypoints: %d manifest(s)", len(ep_manifests))
        manifests.extend(ep_manifests)

        # Load each manifest (skip user-disabled plugins).
        # Later sources override earlier ones on key collision — user
        # plugins take precedence over bundled, project plugins take
        # precedence over user. Dedup here so we only load the final
        # winner. Keys are path-derived (``image_gen/openai``,
        # ``disk-cleanup``) so ``tts/openai`` and ``image_gen/openai``
        # don't collide even when both manifests say ``name: openai``.
        winners: Dict[str, PluginManifest] = {}
        for manifest in manifests:
            winners[manifest.key or manifest.name] = manifest
        return winners

    @staticmethod
    def _why_off(
        lookup_key: str, manifest: PluginManifest, disabled: Set[str], enabled: Optional[Set[str]],
    ) -> Optional[str]:
        """Why config or its kind keeps *manifest* from loading; None if it is on."""
        # Explicit disable always wins (matches on key or on legacy
        # bare name for back-compat with existing user configs).
        if lookup_key in disabled or manifest.name in disabled:
            return "disabled via config"

        # Exclusive plugins (memory providers) have their own
        # discovery/activation path. The general loader records the
        # manifest for introspection but does not load the module.
        if manifest.kind == "exclusive":
            return "exclusive plugin — activate via <category>.provider config"

        # Built-in backends auto-load — they ship with janus and must
        # just work. Selection among them (e.g. which image_gen backend
        # services calls) is driven by ``<category>.provider`` config,
        # enforced by the tool wrapper.
        #
        # Bundled platform plugins (gateway adapters like IRC) auto-load
        # for the same reason: every platform Janus ships must be
        # available out of the box without the user having to opt in.
        #
        # Model providers are not loaded here at all (see ``_load_all``).
        if manifest.kind == "model-provider" or (
            manifest.source == "bundled" and manifest.kind in {"backend", "platform"}
        ):
            return None

        # Everything else (standalone, user-installed backends,
        # entry-point plugins) is opt-in via plugins.enabled.
        # Accept both the path-derived key and the legacy bare name
        # so existing configs keep working.
        if enabled is not None and (lookup_key in enabled or manifest.name in enabled):
            return None
        return "not enabled in config (run `janus plugins enable {}` to activate)".format(lookup_key)

    def _load_all(self, winners: Dict[str, PluginManifest], *, again: bool) -> None:
        """Load the plugins that are on; *again* retires what is left from before.

        On a reload, a plugin that is still on registers its new version
        first and loses the old one after, so a tool call or a new
        conversation in between finds one or the other. Hooks and middleware
        are swapped together at the end: until then the old ones answer, and
        none run twice.
        """
        before = dict(self._plugins)
        disabled = _get_disabled_plugins()
        enabled = _get_enabled_plugins()  # None = opt-in default (nothing enabled)
        self.config_lists = (enabled, disabled)
        to_load: List[PluginManifest] = []
        for lookup_key, manifest in winners.items():
            off = self._why_off(lookup_key, manifest, disabled, enabled)
            if off is not None and again and self._waits_for_a_word(lookup_key):
                off = None
            if off is not None:
                self._plugins[lookup_key] = LoadedPlugin(manifest=manifest, enabled=False, error=off)
                logger.debug("Skipping '%s' (%s)", lookup_key, off)
                continue

            # Model provider plugins are loaded by providers/__init__.py
            # (its own lazy discovery keyed off first get_provider_profile()
            # call). We record the manifest here for introspection but do
            # not import the module — a second import would create two
            # ProviderProfile instances and break the "last writer wins"
            # override semantics between bundled and user plugins.
            if manifest.kind == "model-provider":
                loaded = LoadedPlugin(manifest=manifest, enabled=True)
                self._plugins[lookup_key] = loaded
                logger.debug(
                    "Skipping '%s' (model-provider, handled by providers/ discovery)",
                    lookup_key,
                )
                continue

            to_load.append(manifest)

        retired: List[Registration] = []
        replaced: List[LoadedPlugin] = []

        def _retire(owner: str) -> None:
            if again and (old := before.get(owner)) is not None and old.enabled and not any(old is r for r in replaced):
                replaced.append(old)
            retired.extend(self._take_leftovers(owner, callbacks=True))
            with self._ledger_lock:
                self._undo_records(owner, self._take_leftovers(owner, callbacks=False))

        with self._ledger_lock:
            gone: List[str] = []
            if again:
                self._start_load()
                loading = {m.key or m.name for m in to_load}
                gone = [
                    owner for owner in dict.fromkeys([*self._ledgers, *before]) if owner not in loading
                ]
        try:
            # First, so a plugin that is on now can take over their names.
            for owner in gone:
                if (old := before.get(owner)) is not None and old.context is not None:
                    old.context._retired = True
                _retire(owner)
            for manifest in to_load:
                old = before.get(manifest.key or manifest.name)
                if again and old is not None and old.enabled and self._teardown_of(old):
                    # Its teardown must find the old version's state, not
                    # stop what the new one has just started.
                    if manifest.source == "entrypoint":
                        self._tear_down(old)
                        replaced.append(old)
                    else:
                        self._set_modules_aside(manifest)
                self._load_plugin(manifest)
                _retire(manifest.key or manifest.name)
            for lookup_key in [k for k in self._plugins if k not in winners]:
                del self._plugins[lookup_key]
        finally:
            self._swap_callbacks(retired)
            for old in replaced:
                owner = old.manifest.key or old.manifest.name
                if old.manifest.source != "entrypoint" or owner in gone:
                    self._tear_down(old)
                now = self._plugins.get(owner)
                if old.context is not None and (owner in gone or now is None or not now.enabled):
                    old.context._closed = True

        if winners:
            logger.info(
                "Plugin discovery complete: %d found, %d enabled",
                len(self._plugins),
                sum(1 for p in self._plugins.values() if p.enabled),
            )

    def _waits_for_a_word(self, key: str) -> bool:
        """Whether *key* runs only because it is a guard nobody took out yet.

        With ``plugins.hot_reload`` on, turning a guard off in config.yaml is
        not enough: see ``plugins_command.follow_config``.
        """
        from janus_cli.plugins_command import hot_reload_enabled

        loaded = self._plugins.get(key)
        return (
            loaded is not None and loaded.enabled
            and "block" in loaded.manifest.on_failure.values()
            and hot_reload_enabled()
        )

    def _start_load(self) -> None:
        with self._ledger_lock:
            self._load_number += 1
            self._staged = {kind: {} for kind in _CALLBACK_KINDS}
            self._renewed = []

    def _swap_callbacks(self, retired: List[Registration]) -> None:
        """Put the staged hooks and middleware in service, the *retired* out.

        Each list is replaced in one step. Callbacks no plugin owns (shell
        hooks from config) stay, after the plugins' own. A plugin whose load
        was interrupted keeps its old callbacks, and only those. When one
        plugin reloads alone, its callbacks keep their place among the others.
        """
        with self._ledger_lock:
            staged, self._staged = self._staged or {}, None
            self._discard_half_loaded(staged)
            for kind, table in (("hook", self._hooks), ("middleware", self._middleware)):
                fresh = staged.get(kind, {})
                for name in [*table, *(n for n in fresh if n not in table)]:
                    current = list(table.get(name, []))
                    place = None
                    for record in retired:
                        if record.kind == kind and record.name == name:
                            at = next((i for i, cb in enumerate(current) if cb is record.entry), None)
                            if at is not None:
                                del current[at]
                                place = at if place is None else min(place, at)
                    if self._only is None:
                        place = 0
                    elif place is None:
                        owned = {id(r.entry) for records in self._ledgers.values() for r in records}
                        place = 1 + max((i for i, cb in enumerate(current) if id(cb) in owned), default=-1)
                    current[place:place] = fresh.get(name, [])
                    if current:
                        table[name] = current
                    else:
                        table.pop(name, None)

    def _discard_half_loaded(self, staged: Dict[str, Dict[str, List[Callable]]]) -> None:
        """Drop the *staged* callbacks of plugins whose old ones were not retired.

        That is a plugin interrupted before its load ended. With both in
        service every hook of it would run twice.
        """
        for owner, records in self._ledgers.items():
            callbacks = [r for r in records if r.kind in _CALLBACK_KINDS]
            if any(self._is_old(owner, r) for r in callbacks):
                fresh = [r for r in callbacks if r.load == self._load_number]
                self._unstage(staged, fresh)
                self._ledgers[owner] = [r for r in records if not any(r is f for f in fresh)]

    @staticmethod
    def _unstage(staged: Dict[str, Dict[str, List[Callable]]], records: List[Registration]) -> None:
        for record in records:
            entries = staged.get(record.kind, {}).get(record.name, [])
            at = next((i for i in reversed(range(len(entries))) if entries[i] is record.entry), None)
            if at is not None:
                del entries[at]

    # -----------------------------------------------------------------------
    # One plugin at a time
    # -----------------------------------------------------------------------

    def unload(self, name: str) -> PluginChange:
        """Take out everything plugin *name* (key or bare name) registered.

        A tool call or hook already running finishes on the old code. Config
        is not changed: a later reload of everything goes by it. Turning off
        a guard (``on_failure: block``) is for the caller to confirm.
        """
        self.discover_and_load()
        with self._load_lock:
            return self._change_one(name, {k: p.manifest for k, p in self._plugins.items()}, self._unload_one)

    def load(self, name: str) -> PluginChange:
        """Load plugin *name*, which config must have turned on."""
        return self._load_named(name, again=False)

    def reload(self, name: str) -> PluginChange:
        """Load plugin *name* again from disk, or for the first time.

        The new version registers before the old one is retired. If it does
        not load, the old one stays as it was.
        """
        return self._load_named(name, again=True)

    def _load_named(self, name: str, *, again: bool) -> PluginChange:
        self.discover_and_load()
        with self._load_lock:
            # Scanned anew: the plugin may have been installed or edited since.
            return self._change_one(name, self._find_manifests(), lambda m: self._load_one(m, again=again))

    @staticmethod
    def _pick(name: str, manifests: Dict[str, PluginManifest]) -> Tuple[Optional[PluginManifest], Optional[str]]:
        """The plugin with key or bare name *name*, or why there is none to change."""
        keys = [name] if name in manifests else sorted(k for k, m in manifests.items() if m.name == name)
        if len(keys) != 1:
            return None, f"several plugins are called '{name}': {', '.join(keys)}" if keys else f"no plugin '{name}'"
        manifest = manifests[keys[0]]
        return (None, _OWN_LOADER) if manifest.kind in {"exclusive", "model-provider"} else (manifest, None)

    def find(self, name: str) -> Tuple[Optional[PluginManifest], Optional[str]]:
        """The plugin ``load``, ``unload`` or ``reload`` would act on, or why none."""
        self.discover_and_load()
        with self._load_lock:
            return self._pick(name, {**{k: p.manifest for k, p in self._plugins.items()}, **self._find_manifests()})

    def on_disk(self, name: str) -> List[PluginManifest]:
        """The plugins with key or bare name *name*. Only reads manifests."""
        manifests = self._find_manifests()
        return [manifests[name]] if name in manifests else [m for m in manifests.values() if m.name == name]

    def turned_in_config(self, enabled: Set[str], disabled: Set[str]) -> Tuple[List[str], List[str]]:
        """Plugins these lists turn off, and on, compared with ``config_lists``.

        Only what changed: one that is on but did not load is not tried again,
        and one changed by ``load`` or ``unload`` is left as it is.
        """
        self.discover_and_load()
        with self._load_lock:
            enabled_before, disabled_before = self.config_lists
            manifests = {**{k: p.manifest for k, p in self._plugins.items()}, **self._find_manifests()}
            off, on = [], []
            for key, manifest in manifests.items():
                if manifest.kind in {"exclusive", "model-provider"}:
                    continue
                before = self._why_off(key, manifest, disabled_before, enabled_before) is None
                now = self._why_off(key, manifest, disabled, enabled) is None
                if now and not before and not self.is_loaded(key):
                    on.append(key)
                elif before and not now and self.is_loaded(key):
                    off.append(key)
            return off, on

    def is_loaded(self, key: str) -> bool:
        loaded = self._plugins.get(key)
        return loaded is not None and loaded.enabled

    def is_guard(self, key: str) -> bool:
        """Whether plugin *key*, as loaded or as it is on disk, blocks when it fails."""
        loaded, (found, _) = self._plugins.get(key), self.find(key)
        manifests = [m for m in (loaded.manifest if loaded else None, found) if m is not None]
        return any("block" in m.on_failure.values() for m in manifests)

    def _change_one(
        self, name: str, manifests: Dict[str, PluginManifest], change: Callable[[PluginManifest], PluginChange],
    ) -> PluginChange:
        """Run *change* on the plugin called *name*; the load lock is held."""
        if isolation.active():
            return PluginChange(name, error="plugins are off in this run")
        if self._loading:
            return PluginChange(name, error="asked for by a plugin that is being loaded or unloaded")
        manifest, error = self._pick(name, manifests)
        if manifest is None:
            return PluginChange(name, error=error)
        self._loading, self._only = True, manifest.key or manifest.name
        try:
            return change(manifest)
        finally:
            self._loading, self._only = False, None

    def _unload_one(self, manifest: PluginManifest) -> PluginChange:
        key = manifest.key or manifest.name
        old = self._plugins[key]
        if not old.enabled and not self._ledgers.get(key):
            return PluginChange(key, error=f"plugin '{key}' is not loaded")
        threads = self._threads_of(key)
        if old.context is not None:
            old.context._retired = True
        with self._ledger_lock:
            self._start_load()
            change = self._retire_one(key)
        self._plugins[key] = LoadedPlugin(manifest=manifest, error="unloaded")
        self._close(old, change, threads)
        logger.info("Plugin '%s' unloaded", key)
        return change

    def _load_one(self, manifest: PluginManifest, *, again: bool) -> PluginChange:
        key = manifest.key or manifest.name
        old = self._plugins.get(key)
        running = old if old is not None and old.enabled else None
        if running is not None and not again:
            return PluginChange(key, error=f"plugin '{key}' is already loaded")
        off = self._why_off(key, manifest, _get_disabled_plugins(), _get_enabled_plugins())
        if off is not None:
            return PluginChange(key, error=off)
        if running is not None and manifest.source == "entrypoint":
            return PluginChange(key, error="installed with pip; restart Janus to load it again")

        threads = self._threads_of(key)
        modules = self._set_modules_aside(manifest)
        # What it registered from here on would count as the new version's.
        if running is not None and running.context is not None:
            running.context._retired = True
        self._start_load()
        change: Optional[PluginChange] = None
        try:
            self._load_plugin(manifest)
            loaded = self._plugins[key]
            if loaded.enabled:
                with self._ledger_lock:
                    new = [r for r in self._ledgers.get(key, []) if r.load == self._load_number]
                    change = self._retire_one(key)
                    self._note_restart(change, new)
        finally:
            if change is None:
                failed = self._plugins.get(key)
                self._roll_back(key, modules)
                if failed is not None and failed is not old and failed.context is not None:
                    failed.context._closed = True
                if running is not None:
                    self._plugins[key] = running
                    if running.context is not None:
                        running.context._retired = False
                elif failed is not None and failed.error and not self._ledgers.get(key):
                    self._register_load_failure_blocks(manifest, failed.error)
                self._swap_callbacks([])
        if change is None:
            started = [t.name for t in self._threads_of(key) if t not in threads]
            error = failed.error if failed is not None else None
            logger.warning(
                "Plugin '%s' did not load%s: %s", key,
                "; the version from before stays" if running is not None else "", error,
            )
            return PluginChange(key, error=error or "did not load", still_running=started)
        if running is not None:
            self._close(running, change, threads)
        logger.info("Plugin '%s' %s", key, "reloaded" if running is not None else "loaded")
        return change

    def _retire_one(self, key: str) -> PluginChange:
        """Swap in what *key* staged, and take out all it had from before."""
        change = PluginChange(key, ok=True)
        # Tools before hooks: no tool may be there without its own guard.
        others = self._take_leftovers(key, callbacks=False)
        change.problems.extend(self._undo_records(key, others))
        self._swap_callbacks(self._take_leftovers(key, callbacks=True))
        self._note_restart(change, others)
        return change

    @staticmethod
    def _note_restart(change: PluginChange, records: List[Registration]) -> None:
        notes = [f"{r.kind.replace('_', ' ')} '{r.name}'" for r in records if r.kind in _RESTART_KINDS]
        change.restart_needed = list(dict.fromkeys([*change.restart_needed, *notes]))

    def _roll_back(self, key: str, modules: Dict[str, types.ModuleType]) -> None:
        """Undo the load in progress of *key*; what it had before stays."""
        with self._ledger_lock:
            for record, load in self._renewed:
                record.load = load
            records = self._ledgers.pop(key, [])
            new = [r for r in records if r.load == self._load_number]
            if len(new) < len(records):
                self._ledgers[key] = [r for r in records if r.load != self._load_number]
            self._unstage(self._staged or {}, [r for r in new if r.kind in _CALLBACK_KINDS])
            self._undo_records(key, [r for r in new if r.kind not in _CALLBACK_KINDS])
        if modules:
            for name in self._module_names(key):
                sys.modules.pop(name, None)
            sys.modules.update(modules)

    def _close(self, old: LoadedPlugin, change: PluginChange, threads: List[threading.Thread]) -> None:
        """Stop *old*, now out of service, and note which *threads* go on."""
        error = self._tear_down(old)
        if error:
            change.problems.append(error)
        if old.context is not None:
            old.context._closed = True
        deadline = time.monotonic() + 1.0
        for thread in threads:
            if thread is not threading.current_thread() and self._teardown_of(old):
                thread.join(max(0.0, deadline - time.monotonic()))
        change.still_running = [t.name for t in threads if t.is_alive()]

    @staticmethod
    def _teardown_of(loaded: LoadedPlugin) -> Optional[Callable]:
        teardown = getattr(loaded.module, "teardown", None)
        return teardown if callable(teardown) else None

    def _tear_down(self, old: LoadedPlugin) -> Optional[str]:
        """Call the plugin's optional ``teardown(ctx)``; the error, if any."""
        teardown = self._teardown_of(old)
        if teardown is None:
            return None
        try:
            teardown(old.context)
        except Exception as exc:
            logger.warning("Plugin '%s': teardown failed: %s", old.manifest.name, exc, exc_info=_PLUGINS_DEBUG)
            return f"teardown: {type(exc).__name__}: {exc}"
        return None

    # -- modules and threads of one plugin ----------------------------------

    @staticmethod
    def _module_name(key: str) -> str:
        return f"{_NS_PARENT}.{key.replace('/', '__').replace('-', '_')}"

    def _module_names(self, key: str) -> List[str]:
        base = self._module_name(key)
        return [name for name in list(sys.modules) if name == base or name.startswith(base + ".")]

    def _set_modules_aside(self, manifest: PluginManifest) -> Dict[str, types.ModuleType]:
        """Forget the plugin's modules, so the next import reads the files.

        Python takes a cached ``.pyc`` for current when the source has the
        same size and the same second, which an edit right after a load can
        have. For the user's own files the cache goes too.
        """
        aside = {}
        for name in self._module_names(manifest.key or manifest.name):
            module = sys.modules.pop(name, None)
            if module is None:
                continue
            aside[name] = module
            cached = getattr(module, "__cached__", None)
            if cached and manifest.source in {"user", "project"}:
                with contextlib.suppress(OSError):
                    os.unlink(cached)
        importlib.invalidate_caches()
        return aside

    def _threads_of(self, key: str) -> List[threading.Thread]:
        """Running threads whose class or target is the plugin's own code."""
        base = self._module_name(key)

        def _is_ours(code: Any) -> bool:
            module = str(getattr(code, "__module__", None) or "")
            return module == base or module.startswith(base + ".")

        found = []
        for thread in threading.enumerate():
            target = getattr(thread, "_target", None) or getattr(thread, "function", None)
            if _is_ours(type(thread)) or _is_ours(target):
                found.append(thread)
        return found

   # -----------------------------------------------------------------------
    # Directory scanning
    # -----------------------------------------------------------------------

    def _scan_directory(
        self,
        path: Path,
        source: str,
        skip_names: Optional[Set[str]] = None,
    ) -> List[PluginManifest]:
        """Read ``plugin.yaml`` manifests from subdirectories of *path*.

        Supports two layouts, mixed freely:

        * **Flat** — ``<root>/<plugin-name>/plugin.yaml``. Key is
          ``<plugin-name>`` (e.g. ``disk-cleanup``).
        * **Category** — ``<root>/<category>/<plugin-name>/plugin.yaml``,
          where the ``<category>`` directory itself has no ``plugin.yaml``.
          Key is ``<category>/<plugin-name>`` (e.g. ``image_gen/openai``).
          Depth is capped at two segments.

        *skip_names* is an optional allow-list of names to ignore at the
        top level (kept for back-compat; the current call sites no longer
        pass it now that categories are first-class).
        """
        return self._scan_directory_level(
            path, source, skip_names=skip_names, prefix="", depth=0
        )

    def _scan_directory_level(
        self,
        path: Path,
        source: str,
        *,
        skip_names: Optional[Set[str]],
        prefix: str,
        depth: int,
    ) -> List[PluginManifest]:
        """Recursive implementation of :meth:`_scan_directory`.

        ``prefix`` is the category path already accumulated ("" at root,
        "image_gen" one level in). ``depth`` is the recursion depth; we
        cap at 2 so ``<root>/a/b/c/`` is ignored.
        """
        manifests: List[PluginManifest] = []
        if not path.is_dir():
            return manifests

        for child in sorted(path.iterdir()):
            if not child.is_dir():
                continue
            if depth == 0 and skip_names and child.name in skip_names:
                continue
            manifest_file = child / "plugin.yaml"
            if not manifest_file.exists():
                manifest_file = child / "plugin.yml"

            if manifest_file.exists():
                manifest = self._parse_manifest(
                    manifest_file, child, source, prefix
                )
                if manifest is not None:
                    manifests.append(manifest)
                continue

            # No manifest at this level. If we're still within the depth
            # cap, treat this directory as a category namespace and recurse
            # one level in looking for children with manifests.
            if depth >= 1:
                logger.debug("Skipping %s (no plugin.yaml, depth cap reached)", child)
                continue

            sub_prefix = f"{prefix}/{child.name}" if prefix else child.name
            manifests.extend(
                self._scan_directory_level(
                    child,
                    source,
                    skip_names=None,
                    prefix=sub_prefix,
                    depth=depth + 1,
                )
            )

        return manifests

    def _parse_manifest(
        self,
        manifest_file: Path,
        plugin_dir: Path,
        source: str,
        prefix: str,
    ) -> Optional[PluginManifest]:
        """Parse a single ``plugin.yaml`` into a :class:`PluginManifest`.

        Returns ``None`` on parse failure (logs a warning).
        """
        try:
            if yaml is None:
                logger.warning("PyYAML not installed – cannot load %s", manifest_file)
                return None
            data = yaml.safe_load(manifest_file.read_text(encoding="utf-8")) or {}

            name = data.get("name", plugin_dir.name)
            key = f"{prefix}/{plugin_dir.name}" if prefix else name

            raw_kind = data.get("kind", "standalone")
            if not isinstance(raw_kind, str):
                raw_kind = "standalone"
            kind = raw_kind.strip().lower()
            if kind not in _VALID_PLUGIN_KINDS:
                logger.warning(
                    "Plugin %s: unknown kind '%s' (valid: %s); treating as 'standalone'",
                    key, raw_kind, ", ".join(sorted(_VALID_PLUGIN_KINDS)),
                )
                kind = "standalone"

            # Auto-coerce user-installed memory providers to kind="exclusive"
            # so they're routed to plugins/memory discovery instead of being
            # loaded by the general PluginManager (which has no
            # register_memory_provider on PluginContext). Mirrors the
            # heuristic in plugins/memory/__init__.py:_is_memory_provider_dir.
            # Bundled memory providers are already skipped via skip_names.
            if kind == "standalone" and "kind" not in data:
                init_file = plugin_dir / "__init__.py"
                if init_file.exists():
                    try:
                        source_text = init_file.read_text(errors="replace")[:8192]
                        if (
                            "register_memory_provider" in source_text
                            or "MemoryProvider" in source_text
                        ):
                            kind = "exclusive"
                            logger.debug(
                                "Plugin %s: detected memory provider, "
                                "treating as kind='exclusive'",
                                key,
                            )
                        elif (
                            "register_provider" in source_text
                            and "ProviderProfile" in source_text
                        ):
                            # Model provider plugin (calls register_provider()
                            # from ``providers`` with a ProviderProfile). Route
                            # to providers/__init__.py discovery.
                            kind = "model-provider"
                            logger.debug(
                                "Plugin %s: detected model provider, "
                                "treating as kind='model-provider'",
                                key,
                            )
                    except Exception:
                        pass

            logger.debug(
                "Parsed manifest: key=%s name=%s kind=%s source=%s path=%s",
                key, name, kind, source, plugin_dir,
            )
            return PluginManifest(
                name=name,
                version=str(data.get("version", "")),
                description=data.get("description", ""),
                author=data.get("author", ""),
                requires_env=data.get("requires_env", []),
                provides_tools=data.get("provides_tools", []),
                provides_hooks=data.get("provides_hooks", []),
                source=source,
                path=str(plugin_dir),
                kind=kind,
                key=key,
                on_failure=parse_failure_policy(data.get("on_failure"), f"Plugin {key}"),
            )
        except Exception as exc:
            logger.warning(
                "Failed to parse %s: %s", manifest_file, exc, exc_info=_PLUGINS_DEBUG,
            )
            return None

    # -----------------------------------------------------------------------
    # Entry-point scanning
    # -----------------------------------------------------------------------

    def _scan_entry_points(self) -> List[PluginManifest]:
        """Check ``importlib.metadata`` for pip-installed plugins."""
        manifests: List[PluginManifest] = []
        try:
            eps = importlib.metadata.entry_points()
            # Python 3.12+ returns a SelectableGroups; earlier returns dict
            if hasattr(eps, "select"):
                group_eps = eps.select(group=ENTRY_POINTS_GROUP)
            elif isinstance(eps, dict):
                group_eps = eps.get(ENTRY_POINTS_GROUP, [])
            else:
                group_eps = [ep for ep in eps if ep.group == ENTRY_POINTS_GROUP]

            for ep in group_eps:
                manifest = PluginManifest(
                    name=ep.name,
                    source="entrypoint",
                    path=ep.value,
                    key=ep.name,
                )
                manifests.append(manifest)
        except Exception as exc:
            logger.debug("Entry-point scan failed: %s", exc)

        return manifests

    # -----------------------------------------------------------------------
    # Loading
    # -----------------------------------------------------------------------

    def _load_plugin(self, manifest: PluginManifest) -> None:
        """Import a plugin module and call its ``register(ctx)`` function."""
        loaded = LoadedPlugin(manifest=manifest)
        logger.debug(
            "Loading plugin '%s' (source=%s, kind=%s, path=%s)",
            manifest.key or manifest.name, manifest.source, manifest.kind, manifest.path,
        )

        try:
            # User/project directory plugins are integrity-pinned: a digest
            # recorded on first load is re-verified on every later load so
            # code that changed on disk without the user's knowledge gets
            # surfaced (warn mode) or refused (block mode). Bundled plugins
            # ship with the repo and pip plugins are integrity-managed by
            # pip, so neither is pinned.
            if manifest.source in {"user", "project"} and manifest.path:
                from janus_cli.plugin_integrity import check_before_load

                allowed, _integrity_msg = check_before_load(
                    manifest.key or manifest.name, Path(manifest.path)
                )
                if not allowed:
                    loaded.error = _integrity_msg or "blocked by integrity check"
                    self._plugins[manifest.key or manifest.name] = loaded
                    self._register_load_failure_blocks(manifest, loaded.error)
                    return

            if manifest.source in {"user", "project", "bundled"}:
                module = self._load_directory_module(manifest)
            else:
                module = self._load_entrypoint_module(manifest)

            loaded.module = module

            # Call register()
            register_fn = getattr(module, "register", None)
            if register_fn is None:
                loaded.error = "no register() function"
                logger.warning("Plugin '%s' has no register() function", manifest.name)
                self._register_load_failure_blocks(manifest, loaded.error)
            else:
                ctx = PluginContext(manifest, self)
                loaded.context = ctx
                owner = manifest.key or manifest.name

                def _of_this_load() -> List[Registration]:
                    with self._ledger_lock:
                        return [r for r in self._ledgers.get(owner, []) if r.load == self._load_number]

                earlier = _of_this_load()
                register_fn(ctx)
                recorded = [r for r in _of_this_load() if not any(r is e for e in earlier)]

                def _names(kind: str) -> List[str]:
                    return list(dict.fromkeys(r.name for r in recorded if r.kind == kind))

                loaded.tools_registered = _names("tool")
                loaded.hooks_registered = _names("hook")
                loaded.middleware_registered = _names("middleware")
                loaded.commands_registered = _names("command")
                loaded.enabled = True
                logger.debug(
                    "  registered: %d tool(s), %d hook(s), %d middleware, %d slash command(s), %d CLI command(s)",
                    len(loaded.tools_registered),
                    len(loaded.hooks_registered),
                    len(loaded.middleware_registered),
                    len(loaded.commands_registered),
                    len(_names("cli_command")),
                )

        except Exception as exc:
            loaded.error = str(exc)
            logger.warning(
                "Failed to load plugin '%s': %s",
                manifest.name, exc, exc_info=_PLUGINS_DEBUG,
            )
            self._register_load_failure_blocks(manifest, loaded.error)

        self._plugins[manifest.key or manifest.name] = loaded

    def _register_load_failure_blocks(self, manifest: PluginManifest, error: str) -> None:
        """Keep an ``on_failure: block`` plugin's vetoes when it cannot load.

        Covers the decision hooks the manifest names, in ``provides_hooks``
        or its ``on_failure`` mapping, so a broken guard fails closed rather
        than silently not running.
        """
        provided = manifest.provides_hooks if isinstance(manifest.provides_hooks, list) else []
        named = {str(h) for h in provided} | set(manifest.on_failure)
        for hook_name in sorted(BLOCKING_HOOKS & named):
            if manifest.failure_policy(hook_name) != "block":
                continue
            veto = fail_closed_result(hook_name, f"plugin '{manifest.name}'", f"did not load: {error}")

            def _blocked(*, _veto: Optional[Dict[str, Any]] = veto, **_kwargs: Any) -> Optional[Dict[str, Any]]:
                return dict(_veto) if _veto else None

            _blocked.__name__ = f"blocked[{manifest.name}:{hook_name}]"
            PluginContext(manifest, self)._add_callback("hook", self._hooks, hook_name, _blocked)
            logger.warning("Plugin '%s' failed to load; %s is blocked (on_failure: block)", manifest.name, hook_name)

    def _load_directory_module(self, manifest: PluginManifest) -> types.ModuleType:
        """Import a directory-based plugin as ``janus_plugins.<slug>``.

        The module slug is derived from ``manifest.key`` so category-namespaced
        plugins (``image_gen/openai``) import as
        ``janus_plugins.image_gen__openai`` without colliding with any
        future ``tts/openai``.
        """
        plugin_dir = Path(manifest.path)  # type: ignore[arg-type]
        init_file = plugin_dir / "__init__.py"
        if not init_file.exists():
            raise FileNotFoundError(f"No __init__.py in {plugin_dir}")

        # Ensure the namespace parent package exists
        if _NS_PARENT not in sys.modules:
            ns_pkg = types.ModuleType(_NS_PARENT)
            ns_pkg.__path__ = []  # type: ignore[attr-defined]
            ns_pkg.__package__ = _NS_PARENT
            sys.modules[_NS_PARENT] = ns_pkg

        key = manifest.key or manifest.name
        module_name = self._module_name(key)
        spec = importlib.util.spec_from_file_location(
            module_name,
            init_file,
            submodule_search_locations=[str(plugin_dir)],
        )
        if spec is None or spec.loader is None:
            raise ImportError(f"Cannot create module spec for {init_file}")

        module = importlib.util.module_from_spec(spec)
        module.__package__ = module_name
        module.__path__ = [str(plugin_dir)]  # type: ignore[attr-defined]
        sys.modules[module_name] = module
        spec.loader.exec_module(module)
        return module

    def _load_entrypoint_module(self, manifest: PluginManifest) -> types.ModuleType:
        """Load a pip-installed plugin via its entry-point reference."""
        eps = importlib.metadata.entry_points()
        if hasattr(eps, "select"):
            group_eps = eps.select(group=ENTRY_POINTS_GROUP)
        elif isinstance(eps, dict):
            group_eps = eps.get(ENTRY_POINTS_GROUP, [])
        else:
            group_eps = [ep for ep in eps if ep.group == ENTRY_POINTS_GROUP]

        for ep in group_eps:
            if ep.name == manifest.name:
                return ep.load()

        raise ImportError(
            f"Entry point '{manifest.name}' not found in group '{ENTRY_POINTS_GROUP}'"
        )

    # -----------------------------------------------------------------------
    # Hook invocation
    # -----------------------------------------------------------------------

    def invoke_hook(self, hook_name: str, **kwargs: Any) -> List[Any]:
        """Call all registered callbacks for *hook_name*.

        Each callback is wrapped in its own try/except so a misbehaving
        plugin cannot break the core agent loop.

        Returns a list of non-``None`` return values from callbacks.

        For ``pre_llm_call``, callbacks may return a dict describing
        context to inject into the current turn's user message::

            {"context": "recalled text..."}
            "recalled text..."          # plain string, equivalent

        Context is ALWAYS injected into the user message, never the
        system prompt.  This preserves the prompt cache prefix — the
        system prompt stays identical across turns so cached tokens
        are reused.  All injected context is ephemeral — never
        persisted to session DB.
        """
        kwargs.setdefault("telemetry_schema_version", OBSERVER_SCHEMA_VERSION)
        callbacks = self._hooks.get(hook_name, [])
        results: List[Any] = []
        for cb in callbacks:
            try:
                ret = cb(**kwargs)
                if ret is not None:
                    results.append(ret)
            except Exception as exc:
                logger.warning(
                    "Hook '%s' callback %s raised: %s",
                    hook_name,
                    getattr(cb, "__name__", repr(cb)),
                    exc,
                )
        return results

    def has_hook(self, hook_name: str) -> bool:
        """Return True when at least one callback is registered for a hook."""
        return bool(self._hooks.get(hook_name))

    def has_middleware(self, kind: str) -> bool:
        """Return True when at least one callback is registered for middleware."""
        return bool(self._middleware.get(kind))

    def invoke_middleware(self, kind: str, **kwargs: Any) -> List[Any]:
        """Call registered middleware callbacks for *kind*.

        Each callback is isolated so one plugin cannot break the base runtime
        path. Middleware that wants to change behavior must return the shape
        documented by the caller-specific contract.
        """
        callbacks = self._middleware.get(kind, [])
        results: List[Any] = []
        for cb in callbacks:
            try:
                ret = cb(**kwargs)
                if ret is not None:
                    results.append(ret)
            except Exception as exc:
                logger.warning(
                    "Middleware '%s' callback %s raised: %s",
                    kind,
                    getattr(cb, "__name__", repr(cb)),
                    exc,
                )
        return results

    # -----------------------------------------------------------------------
    # Introspection
    # -----------------------------------------------------------------------

    def list_plugins(self) -> List[Dict[str, Any]]:
        """Return a list of info dicts for all discovered plugins."""
        result: List[Dict[str, Any]] = []
        for key, loaded in sorted(self._plugins.items()):
            result.append(
                {
                    "name": loaded.manifest.name,
                    "key": loaded.manifest.key or loaded.manifest.name,
                    "kind": loaded.manifest.kind,
                    "version": loaded.manifest.version,
                    "description": loaded.manifest.description,
                    "source": loaded.manifest.source,
                    "enabled": loaded.enabled,
                    "tools": len(loaded.tools_registered),
                    "hooks": len(loaded.hooks_registered),
                    "middleware": len(loaded.middleware_registered),
                    "commands": len(loaded.commands_registered),
                    "error": loaded.error,
                }
            )
        return result

    # -----------------------------------------------------------------------
    # Plugin skill lookups
    # -----------------------------------------------------------------------

    def find_plugin_skill(self, qualified_name: str) -> Optional[Path]:
        """Return the ``Path`` to a plugin skill's SKILL.md, or ``None``."""
        entry = self._plugin_skills.get(qualified_name)
        return entry["path"] if entry else None

    def list_plugin_skills(self, plugin_name: str) -> List[str]:
        """Return sorted bare names of all skills registered by *plugin_name*."""
        prefix = f"{plugin_name}:"
        return sorted(
            e["bare_name"]
            for qn, e in self._plugin_skills.items()
            if qn.startswith(prefix)
        )

    def remove_plugin_skill(self, qualified_name: str) -> None:
        """Remove a stale registry entry (silently ignores missing keys)."""
        self._plugin_skills.pop(qualified_name, None)


# ---------------------------------------------------------------------------
# Module-level singleton & convenience functions
# ---------------------------------------------------------------------------

_plugin_manager: Optional[PluginManager] = None


def get_plugin_manager() -> PluginManager:
    """Return (and lazily create) the global PluginManager singleton."""
    global _plugin_manager
    if _plugin_manager is None:
        _plugin_manager = PluginManager()
    return _plugin_manager


def discover_plugins(force: bool = False) -> None:
    """Discover and load all plugins.

    Default behavior is idempotent. Pass ``force=True`` to rescan plugin
    manifests and reload state in the current process.
    """
    get_plugin_manager().discover_and_load(force=force)


def invoke_hook(hook_name: str, **kwargs: Any) -> List[Any]:
    """Invoke a lifecycle hook on all loaded plugins.

    Returns a list of non-``None`` return values from plugin callbacks.
    Also fans a subset of hooks out to HMAC-signed outbound webhooks
    (no-op unless ``webhooks.outbound.enabled`` or ``JANUS_OUTBOUND_WEBHOOK_URL``).
    """
    if isolation.active():
        return []
    results = get_plugin_manager().invoke_hook(hook_name, **kwargs)
    try:
        from agent.outbound_webhooks import emit_hook

        emit_hook(hook_name, **kwargs)
    except Exception:
        logger.debug("outbound webhook emit_hook failed", exc_info=True)
    return results


def invoke_middleware(kind: str, **kwargs: Any) -> List[Any]:
    """Invoke registered middleware callbacks.

    Returns a list of non-``None`` return values from middleware callbacks.
    """
    if isolation.active():
        return []
    return get_plugin_manager().invoke_middleware(kind, **kwargs)


def has_middleware(kind: str) -> bool:
    """Return True when middleware callbacks are registered for ``kind``."""
    if isolation.active():
        return False
    manager = get_plugin_manager()
    method = getattr(manager, "has_middleware", None)
    if callable(method):
        return bool(method(kind))
    return bool(getattr(manager, "_middleware", {}).get(kind))


def has_hook(hook_name: str) -> bool:
    """Return True when a hook has registered callbacks."""
    if isolation.active():
        return False
    return get_plugin_manager().has_hook(hook_name)


_thread_tool_whitelist = threading.local()


def set_thread_tool_whitelist(
    allowed: Optional[Set[str]],
    deny_msg_fmt: str = "Tool '{tool_name}' denied: not in this thread's tool whitelist",
) -> None:
    _thread_tool_whitelist.allowed = allowed
    _thread_tool_whitelist.fmt = deny_msg_fmt


def clear_thread_tool_whitelist() -> None:
    _thread_tool_whitelist.allowed = None


def get_pre_tool_call_block_message(
    tool_name: str,
    args: Optional[Dict[str, Any]],
    task_id: str = "",
    session_id: str = "",
    tool_call_id: str = "",
    turn_id: str = "",
    api_request_id: str = "",
    middleware_trace: Optional[List[Dict[str, Any]]] = None,
) -> Optional[str]:
    """Check ``pre_tool_call`` hooks for a blocking directive.

    Plugins that need to enforce policy (rate limiting, security
    restrictions, approval workflows) can return::

        {"action": "block", "message": "Reason the tool was blocked"}

    from their ``pre_tool_call`` callback.  The first valid block
    directive wins.  Invalid or irrelevant hook return values are
    silently ignored so existing observer-only hooks are unaffected.
    """
    allowed = getattr(_thread_tool_whitelist, "allowed", None)
    if allowed is not None and tool_name not in allowed:
        fmt = getattr(_thread_tool_whitelist, "fmt", "Tool '{tool_name}' denied")
        return fmt.format(tool_name=tool_name)

    hook_results = invoke_hook(
        "pre_tool_call",
        tool_name=tool_name,
        args=args if isinstance(args, dict) else {},
        task_id=task_id,
        session_id=session_id,
        tool_call_id=tool_call_id,
        turn_id=turn_id,
        api_request_id=api_request_id,
        middleware_trace=list(middleware_trace or []),
    )

    for result in hook_results:
        if not isinstance(result, dict):
            continue
        if result.get("action") != "block":
            continue
        message = result.get("message")
        if isinstance(message, str) and message:
            return message

    return None


def _ensure_plugins_discovered(force: bool = False) -> PluginManager:
    """Return the global manager after ensuring plugin discovery has run.

    Pass ``force=True`` to rescan in the current process.
    """
    from janus_cli.plugins_command import hot_reload_enabled
    from tools.registry import registry

    manager = get_plugin_manager()
    # A tool asks for this in the middle of a turn. It may be the first to see
    # a change in config.yaml, which open conversations do not follow.
    with registry.holding() if force and hot_reload_enabled() else contextlib.nullcontext():
        manager.discover_and_load(force=force)
    return manager


def get_plugin_context_engine():
    """Return the plugin-registered context engine, or None."""
    return _ensure_plugins_discovered()._context_engine


def get_plugin_command_handler(name: str) -> Optional[Callable]:
    """Return the handler for a plugin-registered slash command, or ``None``."""
    entry = _ensure_plugins_discovered()._plugin_commands.get(name)
    return entry["handler"] if entry else None


_PLUGIN_COMMAND_AWAIT_TIMEOUT_SECS = 30.0


def resolve_plugin_command_result(result: Any) -> Any:
    """Resolve a plugin command return value, awaiting async handlers when needed.

    Sync CLI/TUI dispatch sites call plugin handlers from plain functions.
    If a handler is async, await it directly when no loop is running; if
    we're already inside an active loop, run it in a helper thread with its
    own loop so the caller still gets a concrete result synchronously. The
    threaded path is bounded by a 30s timeout so a hung async handler cannot
    wedge the terminal indefinitely.
    """
    if not inspect.isawaitable(result):
        return result

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(result)

    outcome: Dict[str, Any] = {}
    failure: Dict[str, BaseException] = {}
    done = threading.Event()

    def _runner() -> None:
        try:
            outcome["value"] = asyncio.run(result)
        except BaseException as exc:  # pragma: no cover - re-raised below
            failure["exc"] = exc
        finally:
            done.set()

    thread = threading.Thread(
        target=_runner,
        name="janus-plugin-command-await",
        daemon=True,
    )
    thread.start()
    if not done.wait(timeout=_PLUGIN_COMMAND_AWAIT_TIMEOUT_SECS):
        raise TimeoutError(
            "Plugin command async handler did not complete within "
            f"{_PLUGIN_COMMAND_AWAIT_TIMEOUT_SECS:.0f}s"
        )
    if "exc" in failure:
        raise failure["exc"]
    return outcome.get("value")


def get_plugin_commands() -> Dict[str, dict]:
    """Return the full plugin commands dict (name → {handler, description, plugin}).

    Triggers idempotent plugin discovery so callers can use plugin commands
    before any explicit discover_plugins() call.
    """
    return _ensure_plugins_discovered()._plugin_commands


def get_plugin_auxiliary_tasks() -> List[Dict[str, Any]]:
    """Return all plugin-registered auxiliary tasks as a stable-ordered list.

    Each entry is the registration dict from
    :meth:`PluginContext.register_auxiliary_task`:
    ``{key, display_name, description, defaults, plugin}``.

    Triggers idempotent plugin discovery so callers can read the registry
    before any explicit ``discover_plugins()`` call. Sorted by ``key`` for
    deterministic ordering in pickers and tests.
    """
    manager = _ensure_plugins_discovered()
    return [manager._aux_tasks[k] for k in sorted(manager._aux_tasks)]


def format_plugin_list() -> str:
    """The plugins and what each has registered, as ``/plugins`` shows them."""
    plugins = _ensure_plugins_discovered().list_plugins()
    if not plugins:
        return (
            "No plugins installed.\n"
            f"Drop plugin directories into {display_janus_home()}/plugins/ to get started."
        )
    lines = [f"Plugins ({len(plugins)}):"]
    for p in plugins:
        version = f" v{p['version']}" if p["version"] else ""
        parts = [f"{p[kind]} {kind}" for kind in ("tools", "hooks", "commands") if p.get(kind)]
        detail = f" ({', '.join(parts)})" if parts else ""
        error = f" — {p['error']}" if p["error"] else ""
        lines.append(f"  {'✓' if p['enabled'] else '✗'} {p['name']}{version}{detail}{error}")
    return "\n".join(lines)


def get_plugin_toolsets() -> List[tuple]:
    """Return plugin toolsets as ``(key, label, description)`` tuples.

    Used by the ``janus tools`` TUI so plugin-provided toolsets appear
    alongside the built-in ones and can be toggled on/off per platform.
    """
    manager = get_plugin_manager()
    if not manager._plugin_tool_names:
        return []

    try:
        from tools.registry import registry
    except Exception:
        return []

    # Group plugin tool names by their toolset
    toolset_tools: Dict[str, List[str]] = {}
    toolset_plugin: Dict[str, LoadedPlugin] = {}
    for tool_name in manager._plugin_tool_names:
        entry = registry.get_entry(tool_name)
        if not entry:
            continue
        ts = entry.toolset
        toolset_tools.setdefault(ts, []).append(entry.name)

    # Map toolsets back to the plugin that registered them
    for _name, loaded in manager._plugins.items():
        for tool_name in loaded.tools_registered:
            entry = registry.get_entry(tool_name)
            if entry and entry.toolset in toolset_tools:
                toolset_plugin.setdefault(entry.toolset, loaded)

    result = []
    for ts_key in sorted(toolset_tools):
        plugin = toolset_plugin.get(ts_key)
        label = f"🔌 {ts_key.replace('_', ' ').title()}"
        if plugin and plugin.manifest.description:
            desc = plugin.manifest.description
        else:
            desc = ", ".join(sorted(toolset_tools[ts_key]))
        result.append((ts_key, label, desc))

    return result
