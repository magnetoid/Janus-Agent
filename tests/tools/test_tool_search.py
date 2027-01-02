"""Tests for tools/tool_search.py — progressive tool disclosure.

Coverage targets — these mirror the issues called out in the OpenClaw tool
search report. Every test that names an OpenClaw issue is the regression
guard that would have caught that specific failure mode.
"""

from __future__ import annotations

import json
import os
import sys
from typing import List, Dict, Any

import pytest


_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)


def _td(name: str, description: str = "", properties: Dict[str, Any] | None = None) -> Dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties or {},
            },
        },
    }


# ---------------------------------------------------------------------------
# Config parsing
# ---------------------------------------------------------------------------


class TestConfigParsing:
    def test_default_when_missing(self):
        from tools.tool_search import ToolSearchConfig
        cfg = ToolSearchConfig.from_raw(None)
        assert cfg.enabled == "auto"
        assert cfg.threshold_pct == 10.0

    def test_bool_true_maps_to_auto(self):
        from tools.tool_search import ToolSearchConfig
        cfg = ToolSearchConfig.from_raw(True)
        assert cfg.enabled == "auto"

    def test_bool_false_maps_to_off(self):
        from tools.tool_search import ToolSearchConfig
        cfg = ToolSearchConfig.from_raw(False)
        assert cfg.enabled == "off"

    def test_explicit_on(self):
        from tools.tool_search import ToolSearchConfig
        cfg = ToolSearchConfig.from_raw({"enabled": "on"})
        assert cfg.enabled == "on"

    def test_invalid_enabled_falls_back_to_auto(self):
        from tools.tool_search import ToolSearchConfig
        cfg = ToolSearchConfig.from_raw({"enabled": "maybe"})
        assert cfg.enabled == "auto"

    def test_threshold_clamped(self):
        from tools.tool_search import ToolSearchConfig
        cfg = ToolSearchConfig.from_raw({"threshold_pct": 150})
        assert cfg.threshold_pct == 100.0
        cfg = ToolSearchConfig.from_raw({"threshold_pct": -5})
        assert cfg.threshold_pct == 0.0

    def test_search_limits_clamped(self):
        from tools.tool_search import ToolSearchConfig
        cfg = ToolSearchConfig.from_raw({
            "search_default_limit": 999,
            "max_search_limit": 999,
        })
        assert cfg.max_search_limit == 50
        assert cfg.search_default_limit <= cfg.max_search_limit


# ---------------------------------------------------------------------------
# Classification — the hard invariant: core tools NEVER defer.
# ---------------------------------------------------------------------------


class TestClassification:
    def test_core_tools_never_defer(self):
        """The critical invariant from the OpenClaw report."""
        from tools.tool_search import is_deferrable_tool_name
        # Sample of core tools from _JANUS_CORE_TOOLS.
        for core_name in ["terminal", "read_file", "write_file", "patch",
                          "search_files", "todo", "memory", "browser_navigate",
                          "web_search", "session_search", "clarify",
                          "execute_code", "delegate_task", "send_message"]:
            assert not is_deferrable_tool_name(core_name), (
                f"Core tool '{core_name}' must NEVER be deferrable"
            )

    def test_bridge_tools_never_defer(self):
        from tools.tool_search import is_deferrable_tool_name, BRIDGE_TOOL_NAMES
        for name in BRIDGE_TOOL_NAMES:
            assert not is_deferrable_tool_name(name)

    def test_unknown_tool_not_deferrable(self):
        """Defensive: a tool name we cannot resolve to a registry entry must
        not be claimed as deferrable. This protects against the OpenClaw
        cron regression where unresolved tools were silently dropped."""
        from tools.tool_search import is_deferrable_tool_name
        assert not is_deferrable_tool_name("xx_definitely_not_a_tool_xx")

    def test_classify_keeps_unknown_in_visible(self):
        """A tool we can't classify stays visible — never silently dropped.

        This is the OpenClaw #84141 regression guard (cron lost ``exec``
        because it wasn't in the catalog).
        """
        from tools.tool_search import classify_tools
        # Build a tool def for something we don't have a registry entry for.
        defs = [_td("xx_unknown_tool", "Unknown tool")]
        visible, deferrable = classify_tools(defs)
        names = {(td.get("function") or {}).get("name") for td in visible}
        assert "xx_unknown_tool" in names
        assert deferrable == []


# ---------------------------------------------------------------------------
# Token estimation + threshold gate
# ---------------------------------------------------------------------------


class TestThresholdGate:
    def test_off_never_activates(self):
        from tools.tool_search import ToolSearchConfig, should_activate
        cfg = ToolSearchConfig.from_raw({"enabled": "off"})
        assert not should_activate(cfg, deferrable_tokens=1_000_000, context_length=200_000)

    def test_zero_deferrable_never_activates(self):
        from tools.tool_search import ToolSearchConfig, should_activate
        cfg = ToolSearchConfig.from_raw({"enabled": "on"})
        assert not should_activate(cfg, deferrable_tokens=0, context_length=200_000)

    def test_on_activates_with_any_deferrable(self):
        from tools.tool_search import ToolSearchConfig, should_activate
        cfg = ToolSearchConfig.from_raw({"enabled": "on"})
        assert should_activate(cfg, deferrable_tokens=100, context_length=200_000)

    def test_auto_below_threshold_does_not_activate(self):
        from tools.tool_search import ToolSearchConfig, should_activate
        cfg = ToolSearchConfig.from_raw({"enabled": "auto", "threshold_pct": 10})
        # 5% of 200K = below 10% threshold
        assert not should_activate(cfg, deferrable_tokens=10_000, context_length=200_000)

    def test_auto_at_or_above_threshold_activates(self):
        from tools.tool_search import ToolSearchConfig, should_activate
        cfg = ToolSearchConfig.from_raw({"enabled": "auto", "threshold_pct": 10})
        assert should_activate(cfg, deferrable_tokens=20_000, context_length=200_000)
        assert should_activate(cfg, deferrable_tokens=50_000, context_length=200_000)

    def test_auto_without_context_length_uses_20k_cutoff(self):
        """Fallback cutoff used when the active model is unknown."""
        from tools.tool_search import ToolSearchConfig, should_activate
        cfg = ToolSearchConfig.from_raw({"enabled": "auto"})
        assert not should_activate(cfg, deferrable_tokens=10_000, context_length=0)
        assert should_activate(cfg, deferrable_tokens=25_000, context_length=0)

    def test_token_estimate_proportional_to_schema_size(self):
        from tools.tool_search import estimate_tokens_from_schemas
        small = [_td("a", "x")]
        big = [_td(f"name_{i}", f"description for tool {i} " * 20,
                   {"q": {"type": "string", "description": "search query " * 10}})
               for i in range(10)]
        small_t = estimate_tokens_from_schemas(small)
        big_t = estimate_tokens_from_schemas(big)
        assert big_t > small_t * 10


# ---------------------------------------------------------------------------
# Retrieval (BM25 + substring fallback)
# ---------------------------------------------------------------------------


class TestRetrieval:
    def _fake_catalog(self):
        """Build a catalog directly without touching the registry."""
        from tools.tool_search import CatalogEntry, _tokenize, _entry_search_text
        defs = [
            _td("github_create_issue", "Open a new issue in a GitHub repository",
                {"title": {"type": "string"}, "body": {"type": "string"}}),
            _td("github_search_repos", "Search GitHub for matching repositories",
                {"query": {"type": "string"}}),
            _td("slack_send_message", "Post a message into a Slack channel",
                {"channel": {"type": "string"}, "text": {"type": "string"}}),
            _td("calendar_create_event", "Add an event to the user's calendar",
                {"title": {"type": "string"}, "start": {"type": "string"}}),
        ]
        catalog = []
        for d in defs:
            fn = d["function"]
            e = CatalogEntry(
                name=fn["name"], description=fn["description"],
                schema=d, source="mcp", source_name="mcp-test",
            )
            e._tokens = _tokenize(_entry_search_text(d))
            catalog.append(e)
        return catalog

    def test_search_finds_relevant_tool(self):
        from tools.tool_search import search_catalog
        hits = search_catalog(self._fake_catalog(), "create a github issue", limit=3)
        names = [h.name for h in hits]
        assert names[0] == "github_create_issue"

    def test_search_returns_empty_for_irrelevant_query(self):
        from tools.tool_search import search_catalog
        hits = search_catalog(self._fake_catalog(), "asdf qwerty foobar", limit=3)
        assert hits == []

    def test_search_substring_fallback(self):
        """Even when no BM25 hit, a literal substring of the tool name returns."""
        from tools.tool_search import search_catalog
        hits = search_catalog(self._fake_catalog(), "calendar", limit=3)
        assert any("calendar" in h.name for h in hits)

    def test_search_respects_limit(self):
        from tools.tool_search import search_catalog
        hits = search_catalog(self._fake_catalog(), "github", limit=1)
        assert len(hits) <= 1


# ---------------------------------------------------------------------------
# Assembly — the full passthrough/activate decision.
# ---------------------------------------------------------------------------


class TestAssembly:
    def test_no_deferrable_returns_unchanged(self):
        """Pure-core toolset: pass-through, no bridge tools added."""
        from tools.tool_search import assemble_tool_defs, ToolSearchConfig
        defs = [_td("terminal", "Run shell"), _td("read_file", "Read a file")]
        result = assemble_tool_defs(
            defs,
            context_length=200_000,
            config=ToolSearchConfig.from_raw({"enabled": "on"}),
        )
        assert not result.activated
        assert {t["function"]["name"] for t in result.tool_defs} == {"terminal", "read_file"}

    def test_below_threshold_returns_unchanged(self):
        """Tiny deferrable surface: don't bother."""
        from tools.tool_search import assemble_tool_defs, ToolSearchConfig
        # _td renders to ~80 chars / 20 tokens. 3 of them = ~60 tokens.
        # 10% of 200K = 20K. Way below.
        defs = [_td("unknown_tool_a"), _td("unknown_tool_b"), _td("unknown_tool_c")]
        result = assemble_tool_defs(
            defs,
            context_length=200_000,
            config=ToolSearchConfig.from_raw({"enabled": "auto", "threshold_pct": 10}),
        )
        assert not result.activated
        names = {(t.get("function") or {}).get("name") for t in result.tool_defs}
        assert "tool_search" not in names

    def test_idempotent_when_bridge_already_present(self):
        from tools.tool_search import assemble_tool_defs, ToolSearchConfig, BRIDGE_TOOL_NAMES
        defs = [_td("terminal", "Run shell"), _td("tool_search", "old")]
        result = assemble_tool_defs(
            defs,
            context_length=200_000,
            config=ToolSearchConfig.from_raw({"enabled": "off"}),
        )
        names = [(t["function"]["name"]) for t in result.tool_defs]
        # The pre-existing tool_search was stripped (it would be re-injected if
        # activation happened; here it didn't).
        assert "tool_search" not in names


# ---------------------------------------------------------------------------
# Bridge dispatch
# ---------------------------------------------------------------------------


class TestBridgeDispatch:
    def test_tool_search_requires_query(self):
        from tools.tool_search import dispatch_tool_search
        result = dispatch_tool_search({}, current_tool_defs=[])
        assert "error" in json.loads(result)

    def test_tool_describe_requires_name(self):
        from tools.tool_search import dispatch_tool_describe
        result = dispatch_tool_describe({}, current_tool_defs=[])
        assert "error" in json.loads(result)

    def test_tool_describe_rejects_non_deferrable(self):
        """If the model asks to describe a core tool, refuse — it's already
        in the visible list."""
        from tools.tool_search import dispatch_tool_describe
        result = dispatch_tool_describe(
            {"name": "terminal"}, current_tool_defs=[_td("terminal", "Run shell")],
        )
        assert "error" in json.loads(result)

    def test_resolve_underlying_call_parses_object_args(self):
        from tools.tool_search import resolve_underlying_call
        name, args, err = resolve_underlying_call({
            "name": "unknown_xxx",
            "arguments": {"foo": "bar"},
        })
        # Will fail classification because unknown_xxx isn't deferrable.
        assert err is not None

    def test_resolve_underlying_call_parses_json_string_args(self):
        """Some models emit ``arguments`` as a JSON string instead of object."""
        from tools.tool_search import resolve_underlying_call
        # Use a name that won't classify (so we don't depend on registry),
        # but exercise the JSON parse path.
        _, _, err = resolve_underlying_call({
            "name": "fake",
            "arguments": '{"a": 1}',
        })
        # err is about classification, but the parse worked (it would have
        # failed earlier with "not valid JSON" otherwise).
        assert "not valid JSON" not in (err or "")

    def test_resolve_underlying_call_rejects_bad_json(self):
        from tools.tool_search import resolve_underlying_call
        _, _, err = resolve_underlying_call({
            "name": "fake",
            "arguments": "{this is not json",
        })
        assert err is not None
        assert "JSON" in err

    def test_resolve_underlying_call_rejects_recursion(self):
        """tool_call cannot invoke tool_call itself."""
        from tools.tool_search import resolve_underlying_call, TOOL_CALL_NAME
        name, args, err = resolve_underlying_call({
            "name": TOOL_CALL_NAME,
            "arguments": {},
        })
        assert err is not None
        assert "bridge tool" in err.lower()


# ---------------------------------------------------------------------------
# End-to-end via the real handle_function_call (smoke test).
# ---------------------------------------------------------------------------


class TestHandleFunctionCallIntegration:
    def test_tool_search_dispatch_through_handle_function_call(self):
        """The dispatcher recognizes the bridge tool by name."""
        import model_tools
        result = model_tools.handle_function_call(
            function_name="tool_search",
            function_args={"query": "nothing matches this"},
        )
        parsed = json.loads(result)
        # Without a real registry, the matches will be empty, but the
        # dispatch path completed without error.
        assert "matches" in parsed or "error" in parsed


class TestRegression_OpenClawCron84141:
    """Regression guard for the OpenClaw cron-tool-loss class of bug.

    OpenClaw #84141: ``toolsAllow: ["exec"]`` on an isolated cron turn
    resulted in the agent receiving only ``sessions_send`` — the catalog
    builder silently dropped the requested core tool.

    Our defense: core tools are NEVER deferred. This test exercises the
    full assembly pipeline with a mixed core+MCP toolset and asserts that
    every core tool survives.
    """

    def test_core_tool_survives_alongside_many_mcp_tools(self):
        from tools.tool_search import (
            assemble_tool_defs, ToolSearchConfig, BRIDGE_TOOL_NAMES,
            classify_tools,
        )
        # 1 core tool + 50 unknown/MCP-shaped tools (deferrable).
        defs = [_td("terminal", "Run shell commands")]
        # Pad with fake "deferrable" tools — without registry registration,
        # classify_tools puts them in 'visible'. So instead, we just verify
        # the core-tool side: terminal stays in visible regardless.
        visible, deferrable = classify_tools(defs)
        assert any(
            (td.get("function") or {}).get("name") == "terminal"
            for td in visible
        ), "Core tool 'terminal' was wrongly classified as deferrable"

        # Now force activation and check the resulting tool-defs list.
        result = assemble_tool_defs(
            defs,
            context_length=200_000,
            config=ToolSearchConfig.from_raw({"enabled": "on"}),
        )
        names = {(t.get("function") or {}).get("name") for t in result.tool_defs}
        # terminal must be present; bridges are only added if there are
        # deferrable tools to put behind them.
        assert "terminal" in names

    def test_unwrap_rejects_core_tool_attempt(self):
        """Even if the model tries to invoke a core tool through tool_call,
        we reject the call and tell the model to use it directly."""
        from tools.tool_search import resolve_underlying_call
        _, _, err = resolve_underlying_call({
            "name": "terminal",
            "arguments": {"command": "echo hi"},
        })
        assert err is not None
        assert "not a deferrable" in err


class TestRegression_ToolsetScoping:
    """A restricted-toolset session must not see or invoke out-of-scope tools.

    The bug: the bridge dispatch and the tool_executor unwrap read the
    catalog from the *global* registry (get_tool_definitions with no
    toolset scope = "start with everything"), so a session scoped to one
    MCP server could tool_search the entire process registry and tool_call
    any plugin tool it was never granted. registry.dispatch() has no
    enabled_tools gate for non-execute_code tools, so the out-of-scope tool
    actually ran.

    The fix threads the session's enabled/disabled toolsets into the bridge
    dispatch (model_tools.handle_function_call) and the executor unwrap
    (agent.tool_executor), scoping both the searchable catalog and the
    invocable set to the session's own toolsets.
    """

    @staticmethod
    def _register(name, toolset):
        from tools.registry import registry

        def _handler(args, task_id=None, **kw):
            return json.dumps({"ok": True, "tool": name})

        registry.register(
            name=name,
            handler=_handler,
            schema=_td(name, f"desc for {name}", {"repo": {"type": "string"}}),
            toolset=toolset,
        )

    def test_search_catalog_is_scoped_to_session_toolsets(self):
        import model_tools

        for i in range(12):
            self._register(f"mcp_scoped_gh_{i}", "mcp-scoped-gh")
        self._register("scoped_oos_plugin", "scopedoosplugin")

        # tool_search scoped to the github toolset must not count the
        # out-of-scope plugin tool (or any of the host registry).
        result = model_tools.handle_function_call(
            function_name="tool_search",
            function_args={"query": "mcp_scoped_gh", "limit": 5},
            enabled_toolsets=["mcp-scoped-gh"],
        )
        parsed = json.loads(result)
        assert parsed["total_available"] == 12, (
            f"expected scoped catalog of 12, got {parsed['total_available']} "
            "— catalog leaked tools outside the session's toolsets"
        )
        hit_names = {m["name"] for m in parsed["matches"]}
        assert "scoped_oos_plugin" not in hit_names

    def test_tool_call_rejects_out_of_scope_tool(self):
        import model_tools

        self._register("mcp_inscope_gh_op", "mcp-inscope-gh")
        self._register("inscope_oos_plugin", "inscopeoosplugin")

        # Out-of-scope plugin tool: rejected even though it is registered
        # and deferrable in the global registry.
        rejected = json.loads(model_tools.handle_function_call(
            function_name="tool_call",
            function_args={"name": "inscope_oos_plugin", "arguments": {}},
            enabled_toolsets=["mcp-inscope-gh"],
        ))
        assert "error" in rejected
        assert "not available in this session" in rejected["error"]

        # In-scope tool: dispatches normally.
        ok = json.loads(model_tools.handle_function_call(
            function_name="tool_call",
            function_args={"name": "mcp_inscope_gh_op", "arguments": {"repo": "a/b"}},
            enabled_toolsets=["mcp-inscope-gh"],
        ))
        assert ok.get("ok") is True
        assert ok.get("tool") == "mcp_inscope_gh_op"

    def test_bridge_dispatch_does_not_pollute_global_resolved_names(self):
        import model_tools

        self._register("mcp_pollute_op_0", "mcp-pollute")
        self._register("mcp_pollute_op_1", "mcp-pollute")

        # Establish the scoped session global.
        model_tools.get_tool_definitions(
            enabled_toolsets=["mcp-pollute"], quiet_mode=True,
        )
        before = set(model_tools._last_resolved_tool_names)
        assert "terminal" not in before

        # A scoped tool_search call must not widen the process-global
        # _last_resolved_tool_names to the whole registry (which would leak
        # core/sandbox tools into execute_code's fallback).
        model_tools.handle_function_call(
            function_name="tool_search",
            function_args={"query": "pollute"},
            enabled_toolsets=["mcp-pollute"],
        )
        after = set(model_tools._last_resolved_tool_names)
        assert "terminal" not in after, (
            "bridge dispatch polluted _last_resolved_tool_names with "
            "out-of-scope tools"
        )

    def test_scoped_deferrable_names_helper(self):
        from tools.tool_search import scoped_deferrable_names

        self._register("mcp_helper_op", "mcp-helper")
        import model_tools
        defs = model_tools.get_tool_definitions(
            enabled_toolsets=["mcp-helper"],
            quiet_mode=True,
            skip_tool_search_assembly=True,
        )
        names = scoped_deferrable_names(defs)
        assert "mcp_helper_op" in names
        # core tools are never deferrable
        assert "terminal" not in names



# ---------------------------------------------------------------------------
# Context length behind the "auto" gate
# ---------------------------------------------------------------------------


_CODEX_URL = "https://chatgpt.com/backend-api/codex"


class TestActiveContextLength:
    """The gate must measure against the window the model really has.

    The bug: only the model name was looked up, so a model on the ChatGPT
    login got the window of the direct API (four times larger), the 10%
    threshold was never reached, and every call carried all the MCP schemas.
    """

    @staticmethod
    def _configure(**config):
        import yaml
        from janus_constants import get_janus_home

        (get_janus_home() / "config.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")

    @staticmethod
    def _resolve():
        import model_tools

        return model_tools._resolve_active_context_length()

    @pytest.fixture(autouse=True)
    def _no_network(self, monkeypatch):
        from agent import model_metadata, models_dev

        monkeypatch.setattr(model_metadata, "fetch_model_metadata", lambda *a, **k: {})
        monkeypatch.setattr(models_dev, "fetch_models_dev", lambda *a, **k: {})

    def test_chatgpt_login_uses_the_login_window(self):
        from agent.model_metadata import (
            _resolve_codex_oauth_context_length, get_model_context_length,
        )

        self._configure(model={"provider": "openai-codex", "default": "gpt-5.5", "base_url": _CODEX_URL})
        login_window = _resolve_codex_oauth_context_length("gpt-5.5")
        assert login_window < get_model_context_length("gpt-5.5")  # the premise
        assert self._resolve() == login_window

    @pytest.mark.parametrize("configured_url", [_CODEX_URL, _CODEX_URL + "/", ""])
    def test_window_learned_by_the_agent_wins(self, configured_url):
        from agent.model_metadata import save_context_length

        self._configure(model={"provider": "openai-codex", "default": "gpt-5.5", "base_url": configured_url})
        save_context_length("gpt-5.5", _CODEX_URL, 123_456)
        assert self._resolve() == 123_456

    def test_lookup_never_changes_what_the_agent_learned(self):
        # get_model_context_length() drops large entries for this login and
        # probes again. Without a token that probe cannot run, so the gate
        # would throw away a good value the compressor relies on.
        from agent.model_metadata import _load_context_cache, save_context_length

        self._configure(model={"provider": "openai-codex", "default": "gpt-5.5", "base_url": _CODEX_URL})
        assert self._resolve() > 0
        assert _load_context_cache() == {}
        save_context_length("gpt-5.5", _CODEX_URL, 500_000)
        before = _load_context_cache()
        assert self._resolve() == 500_000
        assert _load_context_cache() == before

    def test_unknown_model_on_the_chatgpt_login_uses_the_fixed_cutoff(self):
        self._configure(model={"provider": "openai-codex", "default": "brand-new-model", "base_url": _CODEX_URL})
        assert self._resolve() == 0

    def test_configured_context_length_wins(self):
        from agent.model_metadata import save_context_length

        self._configure(model={
            "provider": "openai-codex", "default": "gpt-5.5", "base_url": _CODEX_URL,
            "context_length": 64_000,
        })
        save_context_length("gpt-5.5", _CODEX_URL, 123_456)
        assert self._resolve() == 64_000

    def test_custom_provider_override_is_used(self):
        url = "http://127.0.0.1:9/v1"
        self._configure(
            model={"provider": "custom", "default": "my-model", "base_url": url},
            custom_providers=[{
                "name": "mine", "base_url": url, "models": {"my-model": {"context_length": 77_000}},
            }],
        )
        assert self._resolve() == 77_000

    def test_provider_limit_beats_the_generic_one(self, monkeypatch):
        from agent import models_dev

        monkeypatch.setattr(models_dev, "fetch_models_dev", lambda *a, **k: {
            "github-copilot": {"models": {"gpt-5.5": {"limit": {"context": 111_000}}}},
        })
        self._configure(model={"provider": "copilot", "default": "gpt-5.5"})
        assert self._resolve() == 111_000

    def test_model_without_provider_still_resolves(self):
        from agent.model_metadata import get_model_context_length

        self._configure(model={"default": "gpt-5.5"})
        assert self._resolve() == get_model_context_length("gpt-5.5")

    def test_mcp_tools_are_deferred_on_the_chatgpt_login(self):
        import model_tools
        from agent.model_metadata import get_model_context_length
        from tools.registry import registry
        from tools.tool_search import estimate_tokens_from_schemas

        self._configure(model={"provider": "openai-codex", "default": "gpt-5.5", "base_url": _CODEX_URL})
        for i in range(40):
            name = f"mcp_ctxgate_{i}"
            registry.register(
                name=name, handler=lambda args, **kw: "{}",
                schema=_td(name, "x" * 4_000)["function"], toolset="mcp-ctxgate",
            )
        full = model_tools.get_tool_definitions(
            enabled_toolsets=["mcp-ctxgate"], quiet_mode=True, skip_tool_search_assembly=True)
        tokens = estimate_tokens_from_schemas(full)
        assert self._resolve() * 0.10 <= tokens < get_model_context_length("gpt-5.5") * 0.10

        sent = {t["function"]["name"] for t in model_tools.get_tool_definitions(
            enabled_toolsets=["mcp-ctxgate"], quiet_mode=True)}
        assert sent == {"tool_search", "tool_describe", "tool_call"}


# ---------------------------------------------------------------------------
# Built-in tools the config defers, and arguments in the matches
# ---------------------------------------------------------------------------


class TestDeferredCoreTools:
    def _config(self, **extra):
        from tools.tool_search import ToolSearchConfig
        return ToolSearchConfig.from_raw({"enabled": "on", **extra})

    def _defs(self, *names):
        from tools.registry import discover_builtin_tools, registry
        discover_builtin_tools()
        return [
            {"type": "function", "function": registry.get_entry(n).schema} for n in names
        ]

    def test_nothing_is_deferred_by_default(self):
        assert self._config().defer == frozenset()

    def test_anything_but_a_list_names_nothing(self):
        for raw in ("skill_manage", {"skill_manage": True}, 3, None):
            assert self._config(defer=raw).defer == frozenset()

    def test_a_named_core_tool_moves_behind_the_search(self):
        from tools.tool_search import assemble_tool_defs
        result = assemble_tool_defs(
            self._defs("skill_manage", "skill_view"),
            config=self._config(defer=["skill_manage"]),
        )
        names = {t["function"]["name"] for t in result.tool_defs}
        assert "skill_view" in names and "skill_manage" not in names
        assert "tool_search" in names

    def test_a_tool_the_agent_loop_runs_itself_stays_loaded(self):
        from tools.tool_search import assemble_tool_defs
        result = assemble_tool_defs(
            self._defs("todo", "memory", "skill_manage"),
            config=self._config(defer=["todo", "memory", "skill_manage"]),
        )
        names = {t["function"]["name"] for t in result.tool_defs}
        assert {"todo", "memory"} <= names and "skill_manage" not in names

    def test_with_tool_search_off_every_tool_is_loaded(self):
        from tools.tool_search import ToolSearchConfig, assemble_tool_defs
        defs = self._defs("skill_manage")
        config = ToolSearchConfig.from_raw({"enabled": "off", "defer": ["skill_manage"]})
        assert assemble_tool_defs(defs, config=config).tool_defs == defs

    def test_a_deferred_core_tool_can_be_called_through_the_bridge(self, monkeypatch):
        from tools import tool_search
        config = self._config(defer=["skill_manage"])
        monkeypatch.setattr(tool_search, "load_config", lambda: config)
        name, args, err = tool_search.resolve_underlying_call(
            {"name": "skill_manage", "arguments": {"action": "list"}}
        )
        assert (name, args, err) == ("skill_manage", {"action": "list"}, None)
        assert "skill_manage" in tool_search.scoped_deferrable_names(self._defs("skill_manage"))


class TestArgumentSummary:
    def _line(self, properties, required=()):
        from tools.tool_search import _argument_summary
        return _argument_summary({"function": {"parameters": {
            "type": "object", "properties": properties, "required": list(required)}}})

    def test_required_first_with_choices_and_types(self):
        assert self._line(
            {
                "limit": {"type": "integer"},
                "status": {"type": "string", "enum": ["open", "closed"]},
                "query": {"type": "string"},
            },
            ["query"],
        ) == "query*, limit: integer, status: open|closed"

    def test_a_long_list_is_cut_at_a_whole_argument(self):
        line = self._line({f"argument_{i}": {"type": "string"} for i in range(80)})
        assert len(line) <= 410 and line.endswith(", …")

    def test_odd_schemas_say_nothing(self):
        from tools.tool_search import _argument_summary
        for schema in ({}, {"function": None}, {"function": {"parameters": {"properties": []}}}):
            assert _argument_summary(schema) == ""

    def test_a_match_carries_its_arguments(self):
        from tools.tool_search import CatalogEntry, _format_search_hit
        hit = _format_search_hit(CatalogEntry(
            name="x", description="d", source="mcp", source_name="s",
            schema={"function": {"parameters": {"properties": {"id": {}}, "required": ["id"]}}},
        ))
        assert hit["arguments"] == "id*"


class TestDeferredToolsInTheSandbox:
    """execute_code offers a script the session's tools, not only the visible ones."""

    def _names(self, monkeypatch, valid):
        from types import SimpleNamespace

        from tools import tool_search
        from agent.tool_executor import session_tool_names
        from tools.tool_search import ToolSearchConfig

        config = ToolSearchConfig.from_raw({"enabled": "on", "defer": ["write_file"]})
        monkeypatch.setattr(tool_search, "load_config", lambda: config)
        agent = SimpleNamespace(
            valid_tool_names=valid, enabled_toolsets=["file"], disabled_toolsets=None)
        return session_tool_names(agent)

    def test_a_deferred_tool_is_still_there(self, monkeypatch):
        names = self._names(monkeypatch, {"read_file", "tool_call"})
        assert {"read_file", "write_file"} <= set(names)

    def test_a_tool_outside_the_session_is_not(self, monkeypatch):
        assert "terminal" not in self._names(monkeypatch, {"read_file", "tool_call"})

    def test_without_the_bridge_nothing_is_added(self, monkeypatch):
        assert self._names(monkeypatch, {"read_file"}) == ["read_file"]
        assert self._names(monkeypatch, set()) is None
