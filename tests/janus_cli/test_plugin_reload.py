"""``discover_and_load(force=True)``: a reload leaves what a fresh start would.

The plugins here are real directories under the isolated Janus home, and
the assertions are on the real registries.
"""

import json
import threading

import pytest
import yaml

from agent import image_gen_registry, shell_hooks
from janus_cli import plugins as plugins_mod
from janus_cli.dashboard_auth import registry as auth_registry
from janus_constants import get_janus_home
from tools.registry import registry

TOOL = "reload_probe_tool"


def _tool(result="ok", toolset="reload_probe", name=TOOL, extra=""):
    return (
        f"    ctx.register_tool(name={name!r}, toolset={toolset!r},\n"
        f"        schema={{'name': {name!r}, 'description': 'p', 'parameters': {{'type': 'object', 'properties': {{}}}}}},\n"
        f"        handler=lambda args, **kw: {json.dumps(result)!r}{extra})\n"
    )


def _guard(name="pre_tool_call", message="guarded"):
    return f"    ctx.register_hook({name!r}, lambda **kw: {{'action': 'block', 'message': {message!r}}})\n"


def write(key, body, head="", manifest=None):
    folder = get_janus_home() / "plugins" / key
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "plugin.yaml").write_text(yaml.safe_dump({"name": key, **(manifest or {})}), encoding="utf-8")
    (folder / "__init__.py").write_text(f"{head}\ndef register(ctx):\n{body}", encoding="utf-8")


def configure(*enabled, disabled=()):
    (get_janus_home() / "config.yaml").write_text(
        yaml.safe_dump({
            "plugins": {"enabled": list(enabled), "disabled": list(disabled)},
        }),
        encoding="utf-8",
    )


@pytest.fixture
def mgr(monkeypatch, tmp_path):
    """The process-wide manager, with only the user's plugins to find."""
    empty = tmp_path / "bundled"
    empty.mkdir()
    monkeypatch.setattr(plugins_mod, "get_bundled_plugins_dir", lambda: empty)
    manager = plugins_mod.PluginManager()
    monkeypatch.setattr(manager, "_scan_entry_points", lambda: [])
    monkeypatch.setattr(plugins_mod, "_plugin_manager", manager)
    yield manager
    for owner in list(manager._ledgers):
        manager.dispose_registrations(owner)
    registry.deregister(TOOL)


def reload(mgr):
    mgr.discover_and_load(force=True)


# ── A disabled plugin is gone ──────────────────────────────────────────────


def test_tool_of_a_disabled_plugin_is_gone(mgr):
    from model_tools import get_tool_definitions

    def offered():
        return [t["function"]["name"] for t in get_tool_definitions(quiet_mode=True)]

    write("alpha", _tool())
    configure("alpha")
    mgr.discover_and_load()
    assert TOOL in offered()

    configure(disabled=["alpha"])
    reload(mgr)

    assert registry.get_entry(TOOL) is None
    assert TOOL not in offered()
    assert TOOL not in mgr._plugin_tool_names
    assert "Unknown tool" in registry.dispatch(TOOL, {})


def test_everything_else_of_a_disabled_plugin_is_gone(mgr):
    from gateway.platform_registry import platform_registry

    write("alpha", (
        "    ctx.register_image_gen_provider(P())\n"
        "    ctx.register_platform(name='reload_probe', label='P', adapter_factory=lambda c: None, check_fn=lambda: True)\n"
        "    ctx.register_command('reload-probe', lambda raw: 'a')\n"
        + _guard()
        + "    ctx.register_middleware('tool_request', lambda **kw: None)\n"
    ), head=(
        "from agent.image_gen_provider import ImageGenProvider\n"
        "class P(ImageGenProvider):\n"
        "    name = 'reload-probe'\n"
        "    def generate(self, *a, **k): return {}\n"
    ))
    configure("alpha")
    mgr.discover_and_load()
    assert mgr._plugins["alpha"].enabled, mgr._plugins["alpha"].error
    assert image_gen_registry.get_provider("reload-probe") and platform_registry.get("reload_probe")

    configure(disabled=["alpha"])
    reload(mgr)

    assert image_gen_registry.get_provider("reload-probe") is None
    assert platform_registry.get("reload_probe") is None
    assert "reload-probe" not in mgr._plugin_commands
    assert not mgr.has_hook("pre_tool_call") and not mgr.has_middleware("tool_request")
    assert mgr.registrations("alpha") == []
    assert mgr._plugins["alpha"].enabled is False


def test_plugin_deleted_from_disk_is_gone(mgr):
    import shutil

    write("alpha", _tool())
    configure("alpha")
    mgr.discover_and_load()
    shutil.rmtree(get_janus_home() / "plugins" / "alpha")

    reload(mgr)

    assert registry.get_entry(TOOL) is None
    assert "alpha" not in mgr._plugins


def test_plugin_that_no_longer_loads_leaves_no_old_code(mgr):
    write("alpha", _tool() + _guard())
    configure("alpha")
    mgr.discover_and_load()
    write("alpha", "    raise RuntimeError('broken')\n")

    reload(mgr)

    assert "broken" in mgr._plugins["alpha"].error
    assert registry.get_entry(TOOL) is None
    assert mgr.invoke_hook("pre_tool_call") == []


def test_guard_that_no_longer_loads_still_blocks(mgr):
    policy = {"provides_hooks": ["pre_tool_call"], "on_failure": "block"}
    write("alpha", _guard(), manifest=policy)
    configure("alpha")
    mgr.discover_and_load()
    write("alpha", "    raise RuntimeError('broken')\n", manifest=policy)

    reload(mgr)

    (veto,) = mgr.invoke_hook("pre_tool_call")
    assert veto["action"] == "block" and "broken" in veto["message"]


# ── What stays, stays ──────────────────────────────────────────────────────


def test_shell_hooks_survive_and_still_come_after_plugins(mgr, monkeypatch):
    monkeypatch.setattr(shell_hooks, "_registered", set())
    monkeypatch.setattr(shell_hooks, "_make_callback", lambda spec: lambda **kw: "shell")
    write("alpha", "    ctx.register_hook('pre_tool_call', lambda **kw: 'plugin')\n")
    configure("alpha")
    mgr.discover_and_load()
    shell_hooks.register_from_config(
        {"hooks": {"pre_tool_call": [{"command": "/bin/true"}]}}, accept_hooks=True,
    )
    assert mgr.invoke_hook("pre_tool_call") == ["plugin", "shell"]

    reload(mgr)
    reload(mgr)

    assert mgr.invoke_hook("pre_tool_call") == ["plugin", "shell"]


def test_enabled_plugin_runs_its_new_code_once(mgr):
    write("alpha", _tool("old") + "    ctx.register_hook('post_tool_call', lambda **kw: 'old')\n")
    configure("alpha")
    mgr.discover_and_load()
    write("alpha", _tool("new-code") + "    ctx.register_hook('post_tool_call', lambda **kw: 'new-code')\n")

    reload(mgr)

    assert registry.dispatch(TOOL, {}) == '"new-code"'
    assert mgr.invoke_hook("post_tool_call") == ["new-code"]
    assert mgr._plugins["alpha"].tools_registered == [TOOL]
    assert mgr.registrations("alpha") == [("tool", TOOL), ("hook", "post_tool_call")]


def test_tool_dropped_from_an_enabled_plugin_is_gone(mgr):
    write("alpha", _tool() + _guard())
    configure("alpha")
    mgr.discover_and_load()
    write("alpha", _guard())

    reload(mgr)

    assert registry.get_entry(TOOL) is None
    assert mgr._plugins["alpha"].tools_registered == []


def test_built_in_behind_an_override_returns_when_the_plugin_goes(mgr):
    registry.register(
        name=TOOL, toolset="reload_core", schema={"name": TOOL, "description": "core", "parameters": {}},
        handler=lambda args, **kw: "core",
    )
    original = registry.get_entry(TOOL)
    write("alpha", _tool("plugin", extra=", override=True"))
    configure("alpha")
    mgr.discover_and_load()
    reload(mgr)
    assert registry.dispatch(TOOL, {}) == '"plugin"'

    configure(disabled=["alpha"])
    reload(mgr)

    assert registry.get_entry(TOOL) is original


# ── A name can change hands ────────────────────────────────────────────────


def test_another_plugin_can_take_over_a_disabled_plugins_tool(mgr):
    write("zeta", _tool("zeta", toolset="reload_z"))
    write("alpha", _tool("alpha", toolset="reload_a"))
    configure("zeta")
    mgr.discover_and_load()

    configure("alpha", disabled=["zeta"])
    reload(mgr)

    assert registry.dispatch(TOOL, {}) == '"alpha"'


def test_tool_can_move_to_another_toolset_or_plugin(mgr):
    write("alpha", "    pass\n")
    write("beta", _tool("beta", toolset="reload_b"))
    configure("alpha", "beta")
    mgr.discover_and_load()

    write("beta", _tool("beta-moved", toolset="reload_b2"))
    reload(mgr)
    assert registry.dispatch(TOOL, {}) == '"beta-moved"'

    # alpha loads first, while beta's old tool is still in the registry.
    write("alpha", _tool("alpha", toolset="reload_a"))
    write("beta", "    pass\n")
    reload(mgr)
    assert registry.dispatch(TOOL, {}) == '"alpha"'
    assert mgr.registrations("beta") == []


def test_context_engine_is_replaced_and_then_removed(mgr):
    head = (
        "from agent.context_engine import ContextEngine\n"
        "class E(ContextEngine):\n"
        "    name = 'reload-probe'\n"
        "E.__abstractmethods__ = frozenset()\n"
    )
    write("alpha", "    ctx.register_context_engine(E())\n", head=head)
    configure("alpha")
    mgr.discover_and_load()
    first = mgr._context_engine

    reload(mgr)
    assert mgr._context_engine is not None and mgr._context_engine is not first

    configure(disabled=["alpha"])
    reload(mgr)
    assert mgr._context_engine is None


def test_invalid_context_engine_after_an_edit_does_not_keep_the_old_one(mgr):
    head = (
        "from agent.context_engine import ContextEngine\n"
        "class E(ContextEngine):\n"
        "    name = 'reload-probe'\n"
        "E.__abstractmethods__ = frozenset()\n"
    )
    write("alpha", "    ctx.register_context_engine(E())\n", head=head)
    configure("alpha")
    mgr.discover_and_load()
    write("alpha", "    ctx.register_context_engine(object())\n")

    reload(mgr)

    assert mgr._context_engine is None


def test_auxiliary_task_can_move_to_another_plugin(mgr):
    task = "    ctx.register_auxiliary_task('reload_probe', display_name='P', description='p')\n"
    write("alpha", "    pass\n")
    write("beta", task)
    configure("alpha", "beta")
    mgr.discover_and_load()

    write("alpha", task)
    write("beta", "    pass\n")
    reload(mgr)

    assert mgr._plugins["alpha"].error is None
    assert mgr._aux_tasks["reload_probe"]["plugin"] == "alpha"


@pytest.mark.parametrize("shared", [False, True], ids=["new-object", "same-object"])
def test_dashboard_auth_provider_survives_a_reload(mgr, monkeypatch, shared):
    """This registry refuses a name that is taken, also from its own plugin."""
    from janus_cli import dashboard_auth

    class Provider(dashboard_auth.DashboardAuthProvider):
        name, display_name = "reload-probe", "Probe"

    Provider.__abstractmethods__ = frozenset()
    singleton = Provider()
    monkeypatch.setattr(dashboard_auth, "probe_factory", lambda: singleton if shared else Provider(), raising=False)
    write("alpha", "    from janus_cli import dashboard_auth as d\n    ctx.register_dashboard_auth_provider(d.probe_factory())\n")
    configure("alpha")
    mgr.discover_and_load()
    first = auth_registry.get_provider("reload-probe")
    assert first is not None

    reload(mgr)
    assert (auth_registry.get_provider("reload-probe") is first) is shared
    assert mgr.registrations("alpha") == [("dashboard_auth_provider", "reload-probe")]

    configure(disabled=["alpha"])
    reload(mgr)
    assert auth_registry.get_provider("reload-probe") is None


# ── While it runs ──────────────────────────────────────────────────────────


def test_guard_and_tool_have_no_gap_during_a_reload(mgr, monkeypatch):
    """Another plugin's ``register()`` looks around in the middle of it."""
    seen = []

    def look():
        seen.append((
            [r["message"] for r in mgr.invoke_hook("pre_tool_call")],
            registry.get_entry(TOOL) is not None,
        ))

    monkeypatch.setattr(plugins_mod, "reload_probe_look", look, raising=False)
    spy = "    from janus_cli import plugins\n    plugins.reload_probe_look()\n"
    write("a-spy", spy)
    write("guard", _tool() + _guard())
    write("z-spy", spy)
    configure("a-spy", "guard", "z-spy")
    mgr.discover_and_load()
    seen.clear()

    reload(mgr)

    assert seen == [(["guarded"], True), (["guarded"], True)]


def test_aborted_reload_keeps_the_guards_it_did_not_get_to(mgr):
    write("guard", _guard())
    configure("guard", "a-stop")
    mgr.discover_and_load()
    write("a-stop", "    raise KeyboardInterrupt\n")

    with pytest.raises(KeyboardInterrupt):
        reload(mgr)
    assert [r["message"] for r in mgr.invoke_hook("pre_tool_call")] == ["guarded"]

    write("a-stop", "    pass\n")
    reload(mgr)
    assert [r["message"] for r in mgr.invoke_hook("pre_tool_call")] == ["guarded"]


def test_plugin_interrupted_while_registering_does_not_run_twice(mgr):
    def middleware(tag):
        return f"    ctx.register_middleware('tool_request', lambda **kw: {tag!r})\n"

    def running():
        return (
            [r["message"] for r in mgr.invoke_hook("pre_tool_call")],
            [cb() for cb in mgr._middleware.get("tool_request", [])],
        )

    write("alpha", _guard(message="old") + middleware("old"))
    configure("alpha")
    mgr.discover_and_load()

    write("alpha", _guard(message="new") + middleware("new") + "    raise KeyboardInterrupt\n")
    with pytest.raises(KeyboardInterrupt):
        reload(mgr)
    assert running() == (["old"], ["old"])

    write("alpha", _guard(message="newer") + middleware("newer"))
    reload(mgr)
    assert running() == (["newer"], ["newer"])
    assert len(mgr.registrations("alpha")) == 2


def test_two_reloads_do_not_overlap(mgr, monkeypatch):
    active, most = [], []
    release = threading.Event()

    def inside():
        active.append(1)
        most.append(len(active))
        release.wait(0.2)
        active.pop()

    monkeypatch.setattr(plugins_mod, "reload_probe_inside", inside, raising=False)
    write("alpha", "    from janus_cli import plugins\n    plugins.reload_probe_inside()\n" + _guard())
    configure("alpha")
    threads = [threading.Thread(target=reload, args=(mgr,)) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)

    assert most == [1, 1, 1]
    assert len(mgr._hooks["pre_tool_call"]) == 1


def test_reload_asked_for_from_inside_a_reload_is_ignored(mgr):
    write("alpha", "    from janus_cli.plugins import discover_plugins\n    discover_plugins(force=True)\n" + _guard())
    configure("alpha")

    reload(mgr)

    assert mgr._plugins["alpha"].enabled, mgr._plugins["alpha"].error
    assert len(mgr._hooks["pre_tool_call"]) == 1
