"""Every registration a plugin makes is recorded with a way to undo it.

The ledger is what lets one plugin be removed without touching the
others. These tests register through the real ``PluginContext`` and
assert on the real registries.
"""

import importlib

import pytest

from janus_cli.plugins import PluginContext, PluginManager, PluginManifest
from tools.registry import registry


def _ctx(mgr: PluginManager, key: str, **manifest_kwargs) -> PluginContext:
    return PluginContext(PluginManifest(name=key.split("/")[-1], key=key, **manifest_kwargs), mgr)


def _concrete(base: type, **attrs):
    """An instance of abstract *base* with its abstract members stubbed."""
    cls = type(f"Probe{base.__name__}", (base,), dict(attrs))
    cls.__abstractmethods__ = frozenset()
    return cls()


def _tool(ctx: PluginContext, name: str, toolset: str, result: str = "ok", **kwargs) -> None:
    ctx.register_tool(
        name=name,
        toolset=toolset,
        schema={"name": name, "description": "probe", "parameters": {"type": "object", "properties": {}}},
        handler=lambda args, **kw: result,
        **kwargs,
    )


@pytest.fixture
def mgr():
    return PluginManager()


@pytest.fixture
def tool_names():
    """Tool names a test may leave in the global registry."""
    names = ["ledger_probe_tool", "ledger_probe_builtin"]
    yield names
    for name in names:
        registry.deregister(name)


# ── Tools ──────────────────────────────────────────────────────────────────


def test_tool_is_recorded_and_undone(mgr, tool_names):
    _tool(_ctx(mgr, "alpha"), "ledger_probe_tool", "ledger_probe")

    assert ("tool", "ledger_probe_tool") in mgr.registrations("alpha")

    assert mgr.dispose_registrations("alpha") == []
    assert registry.get_entry("ledger_probe_tool") is None
    assert "ledger_probe_tool" not in mgr._plugin_tool_names
    assert mgr.registrations("alpha") == []


def test_undoing_an_override_puts_the_replaced_tool_back(mgr, tool_names):
    registry.register(
        name="ledger_probe_builtin",
        toolset="ledger_core",
        schema={"name": "ledger_probe_builtin", "description": "core", "parameters": {}},
        handler=lambda args, **kw: "core",
    )
    original = registry.get_entry("ledger_probe_builtin")

    _tool(_ctx(mgr, "alpha"), "ledger_probe_builtin", "ledger_plugin", override=True)
    assert registry.get_entry("ledger_probe_builtin") is not original

    mgr.dispose_registrations("alpha")
    assert registry.get_entry("ledger_probe_builtin") is original


def test_undo_leaves_a_tool_someone_else_registered_since(mgr, tool_names):
    _tool(_ctx(mgr, "alpha"), "ledger_probe_tool", "ledger_probe")
    _tool(_ctx(mgr, "beta"), "ledger_probe_tool", "ledger_probe", result="beta")
    newer = registry.get_entry("ledger_probe_tool")

    mgr.dispose_registrations("alpha")

    assert registry.get_entry("ledger_probe_tool") is newer
    assert "ledger_probe_tool" in mgr._plugin_tool_names


def test_rejected_tool_registration_is_not_recorded(mgr, tool_names):
    registry.register(
        name="ledger_probe_builtin",
        toolset="ledger_core",
        schema={"name": "ledger_probe_builtin", "description": "core", "parameters": {}},
        handler=lambda args, **kw: "core",
    )
    original = registry.get_entry("ledger_probe_builtin")

    _tool(_ctx(mgr, "alpha"), "ledger_probe_builtin", "ledger_plugin")  # no override

    assert ("tool", "ledger_probe_builtin") not in mgr.registrations("alpha")
    mgr.dispose_registrations("alpha")
    assert registry.get_entry("ledger_probe_builtin") is original


def _builtin(name: str) -> object:
    registry.register(
        name=name, toolset="ledger_core",
        schema={"name": name, "description": "core", "parameters": {}},
        handler=lambda args, **kw: "core",
    )
    return registry.get_entry(name)


@pytest.mark.parametrize("first_out", ["alpha", "beta"])
def test_two_overrides_of_one_tool_unwind_to_the_built_in(mgr, tool_names, first_out):
    original = _builtin("ledger_probe_builtin")
    _tool(_ctx(mgr, "alpha"), "ledger_probe_builtin", "ledger_a", override=True)
    alphas = registry.get_entry("ledger_probe_builtin")
    _tool(_ctx(mgr, "beta"), "ledger_probe_builtin", "ledger_b", override=True)
    betas = registry.get_entry("ledger_probe_builtin")

    mgr.dispose_registrations(first_out)
    # The plugin still loaded keeps (or gets back) the tool.
    assert registry.get_entry("ledger_probe_builtin") is (alphas if first_out == "beta" else betas)
    assert "ledger_probe_builtin" in mgr._plugin_tool_names

    mgr.dispose_registrations("alpha" if first_out == "beta" else "beta")
    assert registry.get_entry("ledger_probe_builtin") is original
    assert "ledger_probe_builtin" not in mgr._plugin_tool_names


def test_a_rejected_registration_does_not_cost_the_built_in_later(mgr, tool_names):
    original = _builtin("ledger_probe_builtin")
    _tool(_ctx(mgr, "alpha"), "ledger_probe_builtin", "ledger_a")  # rejected
    _tool(_ctx(mgr, "beta"), "ledger_probe_builtin", "ledger_b", override=True)

    mgr.dispose_registrations("beta")

    assert registry.get_entry("ledger_probe_builtin") is original


def test_tool_registered_again_after_a_forced_reload_is_fully_undone(mgr, tool_names):
    ctx = _ctx(mgr, "alpha")
    _tool(ctx, "ledger_probe_tool", "ledger_probe")
    mgr.discover_and_load(force=True)
    _tool(ctx, "ledger_probe_tool", "ledger_probe")

    mgr.dispose_registrations("alpha")

    assert registry.get_entry("ledger_probe_tool") is None


def test_undo_does_not_leave_the_plugins_check_on_a_shared_toolset(mgr, tool_names):
    _builtin("ledger_probe_builtin")
    _tool(_ctx(mgr, "alpha"), "ledger_probe_tool", "ledger_core", check_fn=lambda: False)
    assert registry._toolset_checks.get("ledger_core") is not None

    mgr.dispose_registrations("alpha")

    assert registry._toolset_checks.get("ledger_core") is None


# ── Hooks and middleware ───────────────────────────────────────────────────


def test_two_plugins_on_one_hook_are_undone_separately(mgr):
    def a(**kw):
        return "a"

    def b(**kw):
        return "b"

    _ctx(mgr, "alpha").register_hook("pre_tool_call", a)
    _ctx(mgr, "beta").register_hook("pre_tool_call", b)
    assert ("hook", "pre_tool_call") in mgr.registrations("alpha")
    assert ("hook", "pre_tool_call") in mgr.registrations("beta")

    mgr.dispose_registrations("alpha")

    assert mgr._hooks["pre_tool_call"] == [b]
    assert mgr.invoke_hook("pre_tool_call") == ["b"]


def test_undo_removes_the_fail_closed_wrapper(mgr):
    def guard(**kw):
        raise RuntimeError("boom")

    ctx = _ctx(mgr, "guard", on_failure={"pre_tool_call": "block"})
    ctx.register_hook("pre_tool_call", guard)
    assert mgr.invoke_hook("pre_tool_call")[0]["action"] == "block"

    mgr.dispose_registrations("guard")

    assert mgr.invoke_hook("pre_tool_call") == []


def test_same_callback_registered_twice_loses_one_entry_per_undo(mgr):
    def cb(**kw):
        return "x"

    _ctx(mgr, "alpha").register_hook("post_tool_call", cb)
    _ctx(mgr, "beta").register_hook("post_tool_call", cb)

    mgr.dispose_registrations("alpha")

    assert mgr._hooks["post_tool_call"] == [cb]


def test_undo_replaces_the_hook_list_instead_of_editing_it(mgr):
    """A dispatch that already holds the list keeps seeing every callback."""
    def a(**kw):
        return "a"

    def b(**kw):
        return "b"

    _ctx(mgr, "alpha").register_hook("pre_tool_call", a)
    _ctx(mgr, "beta").register_hook("pre_tool_call", b)
    held = mgr._hooks["pre_tool_call"]

    mgr.dispose_registrations("alpha")

    assert held == [a, b]


def test_middleware_is_recorded_and_undone(mgr):
    def a(**kw):
        return None

    def b(**kw):
        return None

    _ctx(mgr, "alpha").register_middleware("tool_request", a)
    _ctx(mgr, "beta").register_middleware("tool_request", b)
    assert ("middleware", "tool_request") in mgr.registrations("alpha")

    mgr.dispose_registrations("alpha")

    assert mgr._middleware["tool_request"] == [b]


def test_load_failure_block_belongs_to_the_plugin_that_failed(mgr):
    manifest = PluginManifest(
        name="guard", key="security/guard",
        provides_hooks=["pre_tool_call"], on_failure={"pre_tool_call": "block"},
    )
    mgr._register_load_failure_blocks(manifest, "import error")
    assert mgr.invoke_hook("pre_tool_call")[0]["action"] == "block"
    assert ("hook", "pre_tool_call") in mgr.registrations("security/guard")

    mgr.dispose_registrations("security/guard")

    assert mgr.invoke_hook("pre_tool_call") == []


# ── Manager-held registrations ─────────────────────────────────────────────


def test_slash_command_is_recorded_and_undone(mgr):
    _ctx(mgr, "alpha").register_command("ledger-probe", lambda raw: "a")
    assert ("command", "ledger-probe") in mgr.registrations("alpha")

    mgr.dispose_registrations("alpha")

    assert "ledger-probe" not in mgr._plugin_commands


def test_undo_leaves_a_slash_command_another_plugin_took_over(mgr):
    _ctx(mgr, "alpha").register_command("ledger-probe", lambda raw: "a")
    _ctx(mgr, "beta").register_command("ledger-probe", lambda raw: "b")

    mgr.dispose_registrations("alpha")
    assert mgr._plugin_commands["ledger-probe"]["handler"]("") == "b"

    mgr.dispose_registrations("beta")
    assert "ledger-probe" not in mgr._plugin_commands


def test_undo_gives_a_slash_command_back_to_the_plugin_it_was_taken_from(mgr):
    _ctx(mgr, "alpha").register_command("ledger-probe", lambda raw: "a")
    _ctx(mgr, "beta").register_command("ledger-probe", lambda raw: "b")

    mgr.dispose_registrations("beta")

    assert mgr._plugin_commands["ledger-probe"]["handler"]("") == "a"


def test_a_table_cleared_behind_the_ledger_is_not_refilled_by_undo(mgr):
    """A forced reload empties the tables; old entries must not come back."""
    _ctx(mgr, "alpha").register_command("ledger-probe", lambda raw: "a")
    mgr._plugin_commands.clear()
    _ctx(mgr, "beta").register_command("ledger-probe", lambda raw: "b")

    mgr.dispose_registrations("beta")

    assert "ledger-probe" not in mgr._plugin_commands


def test_cli_command_is_recorded_and_undone(mgr):
    _ctx(mgr, "alpha").register_cli_command("ledger-probe", "help", lambda sub: None)
    assert ("cli_command", "ledger-probe") in mgr.registrations("alpha")

    mgr.dispose_registrations("alpha")

    assert "ledger-probe" not in mgr._cli_commands


def test_auxiliary_task_is_recorded_and_undone(mgr):
    _ctx(mgr, "alpha").register_auxiliary_task(
        "ledger_probe_task", display_name="Probe", description="probe",
    )
    assert ("auxiliary_task", "ledger_probe_task") in mgr.registrations("alpha")

    mgr.dispose_registrations("alpha")

    assert "ledger_probe_task" not in mgr._aux_tasks


def test_skill_is_recorded_and_undone(mgr, tmp_path):
    skill = tmp_path / "SKILL.md"
    skill.write_text("# probe\n", encoding="utf-8")
    _ctx(mgr, "alpha").register_skill("probe", skill)
    assert ("skill", "alpha:probe") in mgr.registrations("alpha")

    mgr.dispose_registrations("alpha")

    assert mgr.find_plugin_skill("alpha:probe") is None


def test_context_engine_is_recorded_and_undone(mgr):
    from agent.context_engine import ContextEngine

    engine = _concrete(ContextEngine, name="ledger-probe")
    _ctx(mgr, "alpha").register_context_engine(engine)
    assert ("context_engine", "ledger-probe") in mgr.registrations("alpha")

    mgr.dispose_registrations("alpha")

    assert mgr._context_engine is None


def test_a_refused_second_context_engine_is_not_recorded(mgr):
    from agent.context_engine import ContextEngine

    first = _concrete(ContextEngine, name="first")
    _ctx(mgr, "alpha").register_context_engine(first)
    _ctx(mgr, "beta").register_context_engine(_concrete(ContextEngine, name="second"))
    assert mgr.registrations("beta") == []

    mgr.dispose_registrations("beta")

    assert mgr._context_engine is first


# ── Provider registries ────────────────────────────────────────────────────

_PROVIDER_KINDS = [
    ("register_image_gen_provider", "agent.image_gen_registry", "agent.image_gen_provider", "ImageGenProvider"),
    ("register_video_gen_provider", "agent.video_gen_registry", "agent.video_gen_provider", "VideoGenProvider"),
    ("register_web_search_provider", "agent.web_search_registry", "agent.web_search_provider", "WebSearchProvider"),
    ("register_browser_provider", "agent.browser_registry", "agent.browser_provider", "BrowserProvider"),
    ("register_tts_provider", "agent.tts_registry", "agent.tts_provider", "TTSProvider"),
    ("register_transcription_provider", "agent.transcription_registry", "agent.transcription_provider", "TranscriptionProvider"),
]


@pytest.fixture(params=_PROVIDER_KINDS, ids=[k[0] for k in _PROVIDER_KINDS])
def provider_kind(request):
    method, registry_mod, base_mod, base_name = request.param
    reg = importlib.import_module(registry_mod)
    base = getattr(importlib.import_module(base_mod), base_name)
    yield method, reg, base
    reg._reset_for_tests()


def test_provider_is_recorded_and_undone(mgr, provider_kind):
    method, reg, base = provider_kind
    # Padded and mixed-case: the registries do not all normalise a name
    # the same way, and the undo must not depend on which one this is.
    provider = _concrete(base, name=" Ledger-Probe ")

    getattr(_ctx(mgr, "alpha"), method)(provider)
    assert any(p is provider for p in reg.list_providers())
    assert [name for _kind, name in mgr.registrations("alpha")] == [" Ledger-Probe "]

    mgr.dispose_registrations("alpha")

    assert not any(p is provider for p in reg.list_providers())


def test_undo_leaves_a_provider_another_plugin_took_over(mgr, provider_kind):
    method, reg, base = provider_kind
    first = _concrete(base, name="ledger-probe")
    second = _concrete(base, name="ledger-probe")
    getattr(_ctx(mgr, "alpha"), method)(first)
    getattr(_ctx(mgr, "beta"), method)(second)

    mgr.dispose_registrations("alpha")
    assert reg.get_provider("ledger-probe") is second

    mgr.dispose_registrations("beta")
    assert reg.get_provider("ledger-probe") is None


def test_undo_gives_a_provider_name_back_to_the_plugin_it_was_taken_from(mgr, provider_kind):
    method, reg, base = provider_kind
    first = _concrete(base, name="ledger-probe")
    getattr(_ctx(mgr, "alpha"), method)(first)
    getattr(_ctx(mgr, "beta"), method)(_concrete(base, name="ledger-probe"))

    mgr.dispose_registrations("beta")

    assert reg.get_provider("ledger-probe") is first


@pytest.mark.parametrize("method, registry_mod, base_mod, base_name, builtin", [
    ("register_tts_provider", "agent.tts_registry", "agent.tts_provider", "TTSProvider", "edge"),
    ("register_transcription_provider", "agent.transcription_registry",
     "agent.transcription_provider", "TranscriptionProvider", "groq"),
])
def test_a_provider_the_registry_refused_is_not_recorded(mgr, method, registry_mod, base_mod, base_name, builtin):
    base = getattr(importlib.import_module(base_mod), base_name)

    getattr(_ctx(mgr, "alpha"), method)(_concrete(base, name=builtin))

    assert mgr.registrations("alpha") == []


def test_dashboard_auth_provider_can_be_registered_again_after_undo(mgr):
    from janus_cli.dashboard_auth import DashboardAuthProvider
    from janus_cli.dashboard_auth import registry as auth_registry

    provider = _concrete(DashboardAuthProvider, name="ledger-probe", display_name="Probe")
    try:
        _ctx(mgr, "alpha").register_dashboard_auth_provider(provider)
        assert auth_registry.get_provider("ledger-probe") is provider
        assert ("dashboard_auth_provider", "ledger-probe") in mgr.registrations("alpha")

        mgr.dispose_registrations("alpha")
        assert auth_registry.get_provider("ledger-probe") is None

        _ctx(mgr, "alpha").register_dashboard_auth_provider(provider)
        assert auth_registry.get_provider("ledger-probe") is provider

        # A duplicate is refused by the registry: not the second plugin's.
        _ctx(mgr, "beta").register_dashboard_auth_provider(
            _concrete(DashboardAuthProvider, name="ledger-probe", display_name="Other"),
        )
        assert mgr.registrations("beta") == []
        mgr.dispose_registrations("beta")
        assert auth_registry.get_provider("ledger-probe") is provider
    finally:
        auth_registry.clear_providers()


# ── Platforms ──────────────────────────────────────────────────────────────


def test_platform_is_recorded_and_undone(mgr):
    from gateway.platform_registry import platform_registry

    try:
        _ctx(mgr, "alpha").register_platform(
            name="ledger_probe", label="Probe", adapter_factory=lambda cfg: None, check_fn=lambda: True,
        )
        assert ("platform", "ledger_probe") in mgr.registrations("alpha")
        assert platform_registry.is_registered("ledger_probe")

        mgr.dispose_registrations("alpha")

        assert not platform_registry.is_registered("ledger_probe")
        assert "ledger_probe" not in mgr._plugin_platform_names
    finally:
        platform_registry.unregister("ledger_probe")


def test_undoing_a_platform_puts_the_replaced_entry_back(mgr):
    from gateway.platform_registry import PlatformEntry, platform_registry

    builtin = PlatformEntry(
        name="ledger_probe", label="Core", adapter_factory=lambda cfg: None, check_fn=lambda: True,
        source="builtin",
    )
    platform_registry.register(builtin)
    try:
        _ctx(mgr, "alpha").register_platform(
            name="ledger_probe", label="Plugin", adapter_factory=lambda cfg: None, check_fn=lambda: True,
        )
        assert platform_registry.get("ledger_probe") is not builtin

        alphas = platform_registry.get("ledger_probe")
        _ctx(mgr, "beta").register_platform(
            name="ledger_probe", label="Plugin 2", adapter_factory=lambda cfg: None, check_fn=lambda: True,
        )

        mgr.dispose_registrations("beta")
        assert platform_registry.get("ledger_probe") is alphas
        assert "ledger_probe" in mgr._plugin_platform_names

        mgr.dispose_registrations("alpha")
        assert platform_registry.get("ledger_probe") is builtin
        assert "ledger_probe" not in mgr._plugin_platform_names
    finally:
        platform_registry.unregister("ledger_probe")


# ── The ledger itself ──────────────────────────────────────────────────────


def test_undo_runs_newest_first_and_survives_a_failing_step(mgr):
    order = []
    mgr.record_registration("alpha", "probe", "first", lambda: order.append("first"))

    def _broken():
        raise RuntimeError("cannot undo")

    mgr.record_registration("alpha", "probe", "broken", _broken)
    mgr.record_registration("alpha", "probe", "last", lambda: order.append("last"))

    errors = mgr.dispose_registrations("alpha")

    assert order == ["last", "first"]
    assert len(errors) == 1 and "broken" in errors[0] and "cannot undo" in errors[0]
    assert mgr.registrations("alpha") == []


def test_ledger_is_keyed_by_plugin_key_not_name(mgr):
    """``image_gen/openai`` and ``tts/openai`` share a name, not a ledger."""
    _ctx(mgr, "image_gen/openai").register_command("ledger-probe-a", lambda raw: "a")
    _ctx(mgr, "tts/openai").register_command("ledger-probe-b", lambda raw: "b")

    mgr.dispose_registrations("image_gen/openai")

    assert "ledger-probe-a" not in mgr._plugin_commands
    assert "ledger-probe-b" in mgr._plugin_commands


def test_disposing_an_unknown_plugin_is_a_no_op(mgr):
    assert mgr.dispose_registrations("never-loaded") == []


def test_loaded_plugin_lists_every_hook_it_registered(mgr, tmp_path, tool_names):
    """Two plugins on one hook: both report it (the old diff missed the second)."""
    # Same name, different keys: the lists must follow the key.
    for key in ("one/probe", "two/probe"):
        plugin_dir = tmp_path / key.replace("/", "_")
        plugin_dir.mkdir()
        tool = "ledger_probe_tool" if key == "one/probe" else "ledger_probe_builtin"
        (plugin_dir / "__init__.py").write_text(
            "def register(ctx):\n"
            "    ctx.register_hook('pre_tool_call', lambda **kw: None)\n"
            "    ctx.register_middleware('tool_request', lambda **kw: None)\n"
            f"    ctx.register_tool(name='{tool}', toolset='ledger_probe',\n"
            f"        schema={{'name': '{tool}', 'description': 'p', 'parameters': {{}}}},\n"
            "        handler=lambda args, **kw: 'ok')\n",
            encoding="utf-8",
        )
        mgr._load_plugin(PluginManifest(name="probe", key=key, source="bundled", path=str(plugin_dir)))

    for key, tool in (("one/probe", "ledger_probe_tool"), ("two/probe", "ledger_probe_builtin")):
        assert mgr._plugins[key].hooks_registered == ["pre_tool_call"]
        assert mgr._plugins[key].middleware_registered == ["tool_request"]
        assert mgr._plugins[key].tools_registered == [tool]


def test_names_differing_only_in_case_are_each_undone(mgr, provider_kind):
    """Some registries treat ``Probe`` and ``probe`` as one name, some as two."""
    method, reg, base = provider_kind
    first = _concrete(base, name="Ledger-Probe")
    second = _concrete(base, name="ledger-probe")
    getattr(_ctx(mgr, "alpha"), method)(first)
    getattr(_ctx(mgr, "beta"), method)(second)

    mgr.dispose_registrations("alpha")
    assert not any(p is first for p in reg.list_providers())
    assert any(p is second for p in reg.list_providers())

    mgr.dispose_registrations("beta")
    assert not any(p is second for p in reg.list_providers())


# ── Forced reloads (they already happen in production) ─────────────────────


def test_forced_reloads_do_not_pile_up_records(mgr, tool_names):
    ctx = _ctx(mgr, "alpha")
    for _ in range(3):
        _tool(ctx, "ledger_probe_tool", "ledger_probe")
        ctx.register_hook("pre_tool_call", lambda **kw: None)
        ctx.register_command("ledger-probe", lambda raw: "a")
        mgr.discover_and_load(force=True)

    # The reload emptied hooks and commands; the tool is still registered.
    assert mgr.registrations("alpha") == [("tool", "ledger_probe_tool")]

    mgr.dispose_registrations("alpha")
    assert registry.get_entry("ledger_probe_tool") is None


def test_a_plugin_registering_one_tool_twice_holds_one_claim(mgr, tool_names):
    original = _builtin("ledger_probe_builtin")
    ctx = _ctx(mgr, "alpha")
    _tool(ctx, "ledger_probe_builtin", "ledger_a", override=True)
    _tool(ctx, "ledger_probe_builtin", "ledger_a", override=True)
    assert mgr.registrations("alpha") == [("tool", "ledger_probe_builtin")]

    mgr.dispose_registrations("alpha")

    assert registry.get_entry("ledger_probe_builtin") is original


def test_loaded_plugin_lists_only_what_this_load_registered(mgr, tmp_path, monkeypatch):
    plugin_dir = tmp_path / "flaky"
    plugin_dir.mkdir()
    (plugin_dir / "__init__.py").write_text(
        "import os\n"
        "def register(ctx):\n"
        "    ctx.register_hook('pre_tool_call', lambda **kw: None)\n"
        "    if os.environ.get('LEDGER_PROBE_ON'):\n"
        "        ctx.register_hook('post_tool_call', lambda **kw: None)\n",
        encoding="utf-8",
    )
    manifest = PluginManifest(name="flaky", key="flaky", source="bundled", path=str(plugin_dir))
    monkeypatch.setenv("LEDGER_PROBE_ON", "1")
    mgr._load_plugin(manifest)
    assert sorted(mgr._plugins["flaky"].hooks_registered) == ["post_tool_call", "pre_tool_call"]

    monkeypatch.delenv("LEDGER_PROBE_ON")
    mgr.discover_and_load(force=True)
    mgr._load_plugin(manifest)

    assert mgr._plugins["flaky"].hooks_registered == ["pre_tool_call"]
    assert len(mgr._hooks["pre_tool_call"]) == 1


def test_a_tool_replaced_from_outside_is_no_longer_counted_as_a_plugin_tool(mgr, tool_names):
    _builtin("ledger_probe_builtin")
    _tool(_ctx(mgr, "alpha"), "ledger_probe_builtin", "ledger_a", override=True)
    registry.deregister("ledger_probe_builtin")
    owners = _builtin("ledger_probe_builtin")

    mgr.dispose_registrations("alpha")

    assert registry.get_entry("ledger_probe_builtin") is owners
    assert "ledger_probe_builtin" not in mgr._plugin_tool_names


def test_three_plugins_on_names_differing_in_case_leave_nothing_behind(mgr, provider_kind):
    method, reg, base = provider_kind
    providers = [_concrete(base, name=n) for n in ("ledger-probe", "Ledger-Probe", "ledger-probe")]
    for owner, provider in zip(("alpha", "beta", "gamma"), providers):
        getattr(_ctx(mgr, owner), method)(provider)

    for owner in ("alpha", "gamma", "beta"):
        mgr.dispose_registrations(owner)

    assert not any(p is q for p in reg.list_providers() for q in providers)


def test_registering_the_same_provider_object_twice_keeps_its_claim(mgr, provider_kind):
    """A reload may hand the registry a module-level singleton again."""
    method, reg, base = provider_kind
    first = _concrete(base, name="ledger-probe")
    second = _concrete(base, name="ledger-probe")
    getattr(_ctx(mgr, "alpha"), method)(first)
    getattr(_ctx(mgr, "beta"), method)(second)
    getattr(_ctx(mgr, "beta"), method)(second)
    assert len(mgr.registrations("beta")) == 1

    mgr.dispose_registrations("beta")

    assert reg.get_provider("ledger-probe") is first
