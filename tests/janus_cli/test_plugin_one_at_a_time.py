# ruff: noqa: F811 - `mgr` is a fixture imported from the reload tests
"""``PluginManager.unload/load/reload``: one plugin changes, the others do not.

Same setup as ``test_plugin_reload``: real plugin directories under the
isolated Janus home, assertions on the real registries.
"""

import inspect
import json
import sys
import threading

import pytest

from janus_cli import plugins as plugins_mod
from janus_constants import get_janus_home
from tools.registry import registry

from tests.janus_cli.test_plugin_reload import TOOL, _guard, _tool, configure, mgr, write  # noqa: F401


def messages(mgr):
    return [r["message"] for r in mgr.invoke_hook("pre_tool_call")]


@pytest.fixture
def events(monkeypatch):
    """A list the plugins write to as ``plugins.probe_events``."""
    log = []
    monkeypatch.setattr(plugins_mod, "probe_events", log, raising=False)
    return log


def says(text):
    return f"    __import__('janus_cli.plugins').plugins.probe_events.append({text!r})\n"


# ── Unload ─────────────────────────────────────────────────────────────────


def test_unload_removes_one_plugin_and_leaves_the_other_alone(mgr, events):
    write("alpha", _tool() + _guard(message="alpha"))
    write("beta", says("beta registers") + _guard(message="beta"))
    configure("alpha", "beta")
    mgr.discover_and_load()

    change = mgr.unload("alpha")

    assert change.ok and not change.restart_needed
    assert registry.get_entry(TOOL) is None
    assert messages(mgr) == ["beta"]
    assert mgr.registrations("alpha") == []
    assert not mgr._plugins["alpha"].enabled
    assert events == ["beta registers"]


def test_unload_of_what_is_not_loaded_says_so(mgr):
    write("alpha", "    pass\n")
    configure()
    mgr.discover_and_load()

    for name in ("alpha", "nowhere"):
        change = mgr.unload(name)
        assert not change.ok and name in change.error


def test_unload_hands_an_overridden_tool_back(mgr):
    write("alpha", _tool("alpha"))
    write("beta", _tool("beta", toolset="other", extra=", override=True"))
    configure("alpha", "beta")
    mgr.discover_and_load()
    assert registry.dispatch(TOOL, {}) == '"beta"'

    assert mgr.unload("beta").ok

    assert registry.dispatch(TOOL, {}) == '"alpha"'


def test_unload_removes_the_block_of_a_guard_that_did_not_load(mgr):
    policy = {"provides_hooks": ["pre_tool_call"], "on_failure": "block"}
    write("alpha", "    raise RuntimeError('broken')\n", manifest=policy)
    configure("alpha")
    mgr.discover_and_load()
    assert len(messages(mgr)) == 1

    assert mgr.unload("alpha").ok

    assert messages(mgr) == []


# ── Load ───────────────────────────────────────────────────────────────────


def test_load_brings_in_a_plugin_that_was_just_turned_on(mgr, events):
    write("alpha", _tool())
    write("beta", says("beta registers"))
    configure("beta")
    mgr.discover_and_load()

    configure("alpha", "beta")
    change = mgr.load("alpha")

    assert change.ok, change.error
    assert registry.get_entry(TOOL) is not None
    assert events == ["beta registers"]
    assert not mgr.load("alpha").ok  # already loaded


def test_load_and_reload_refuse_a_plugin_that_config_turns_off(mgr):
    write("alpha", _tool("old"))
    configure("alpha")
    mgr.discover_and_load()
    configure(disabled=["alpha"])

    assert "disabled" in mgr.reload("alpha").error
    assert registry.get_entry(TOOL) is not None  # turning it off is unload's job
    assert mgr.unload("alpha").ok
    assert "disabled" in mgr.load("alpha").error
    assert registry.get_entry(TOOL) is None


def test_load_that_fails_leaves_nothing_but_its_block(mgr):
    policy = {"provides_hooks": ["pre_tool_call"], "on_failure": "block"}
    write("alpha", _tool() + "    raise RuntimeError('broken')\n", manifest=policy)
    configure()
    mgr.discover_and_load()
    configure("alpha")

    change = mgr.load("alpha")

    assert not change.ok and "broken" in change.error
    assert "broken" in mgr._plugins["alpha"].error
    assert registry.get_entry(TOOL) is None
    assert mgr.registrations("alpha") == [("hook", "pre_tool_call")]
    assert "broken" in messages(mgr)[0]


def test_a_name_shared_by_two_plugins_needs_the_key(mgr):
    for category in ("one", "two"):
        write(f"{category}/same", "    pass\n", manifest={"name": "same"})
    configure("one/same", "two/same")
    mgr.discover_and_load()

    change = mgr.unload("same")
    assert not change.ok and "one/same" in change.error and "two/same" in change.error
    assert mgr.unload("one/same").ok
    assert mgr._plugins["two/same"].enabled


# ── Reload ─────────────────────────────────────────────────────────────────


def test_reload_picks_up_an_edited_submodule_at_once(mgr):
    """The edit has the size and the second of the original: a cached .pyc would match it."""
    write("alpha", _tool(extra="").replace(repr('"ok"'), "answer()"), head="from .sub import answer\n")
    sub = get_janus_home() / "plugins" / "alpha" / "sub.py"
    sub.write_text("def answer(): return '1'\n", encoding="utf-8")
    configure("alpha")
    mgr.discover_and_load()
    assert registry.dispatch(TOOL, {}) == "1"

    sub.write_text("def answer(): return '2'\n", encoding="utf-8")
    assert mgr.reload("alpha").ok

    assert registry.dispatch(TOOL, {}) == "2"


def test_reload_leaves_no_old_name_and_does_not_touch_others(mgr, events):
    write("alpha", _tool(name="reload_probe_before"))
    write("beta", says("beta registers") + _guard(message="beta"))
    configure("alpha", "beta")
    mgr.discover_and_load()
    write("alpha", _tool())

    assert mgr.reload("alpha").ok

    assert registry.get_entry("reload_probe_before") is None
    assert mgr.registrations("alpha") == [("tool", TOOL)]
    assert mgr._plugins["alpha"].tools_registered == [TOOL]
    assert messages(mgr) == ["beta"] and events == ["beta registers"]


@pytest.mark.parametrize("ending", ["    raise RuntimeError('broken')\n", "    raise KeyboardInterrupt\n"])
def test_failed_reload_keeps_the_old_version_whole(mgr, ending):
    old_engine = (
        "from agent.context_engine import ContextEngine\n"
        "class E(ContextEngine):\n"
        "    name = 'reload-probe'\n"
        "E.__abstractmethods__ = frozenset()\n"
        "from . import sub\n"
    )

    def body(tag, toolset):
        return (
            _tool(tag, toolset=toolset) + _guard(message=tag)
            + f"    ctx.register_middleware('tool_request', lambda **kw: {tag!r})\n"
            + f"    ctx.register_command('reload-probe', lambda raw: {tag!r})\n"
            + f"    ctx.register_auxiliary_task('reload_probe', display_name={tag!r}, description='p')\n"
            + "    ctx.register_context_engine(E())\n"
        )

    write("alpha", body("old", "reload_a"), head=old_engine)
    (get_janus_home() / "plugins" / "alpha" / "sub.py").write_text("x = 1\n", encoding="utf-8")
    configure("alpha")
    mgr.discover_and_load()
    assert mgr._plugins["alpha"].enabled, mgr._plugins["alpha"].error

    def state():
        return (
            registry.get_entry(TOOL), messages(mgr), list(mgr._middleware["tool_request"]),
            mgr._plugin_commands["reload-probe"], mgr._aux_tasks["reload_probe"], mgr._context_engine,
            mgr._plugins["alpha"], mgr.registrations("alpha"),
            {n: m for n, m in sys.modules.items() if n.startswith("janus_plugins.alpha")},
        )

    before = state()
    write("alpha", body("new", "reload_b") + _tool(name="reload_probe_extra") + ending, head=old_engine)

    if "Keyboard" in ending:
        with pytest.raises(KeyboardInterrupt):
            mgr.reload("alpha")
    else:
        change = mgr.reload("alpha")
        assert not change.ok and "broken" in change.error

    assert state() == before
    assert registry.get_entry("reload_probe_extra") is None
    # And the next one that works goes through.
    write("alpha", _tool("fixed"))
    assert mgr.reload("alpha").ok
    assert registry.dispatch(TOOL, {}) == '"fixed"'
    assert mgr.registrations("alpha") == [("tool", TOOL)]
    assert mgr._context_engine is None and "reload-probe" not in mgr._plugin_commands


def test_failed_reload_keeps_an_object_both_versions_register(mgr, monkeypatch):
    from janus_cli import dashboard_auth
    from janus_cli.dashboard_auth import registry as auth_registry

    class Provider(dashboard_auth.DashboardAuthProvider):
        name, display_name = "reload-probe", "Probe"

    Provider.__abstractmethods__ = frozenset()
    monkeypatch.setattr(dashboard_auth, "probe_provider", Provider(), raising=False)
    body = "    from janus_cli import dashboard_auth as d\n    ctx.register_dashboard_auth_provider(d.probe_provider)\n"
    write("alpha", body)
    configure("alpha")
    mgr.discover_and_load()
    write("alpha", body + "    raise RuntimeError('broken')\n")

    assert not mgr.reload("alpha").ok
    assert auth_registry.get_provider("reload-probe") is dashboard_auth.probe_provider
    assert mgr.registrations("alpha") == [("dashboard_auth_provider", "reload-probe")]
    assert mgr.unload("alpha").ok
    assert auth_registry.get_provider("reload-probe") is None


def test_reload_keeps_the_place_among_other_plugins(mgr, monkeypatch):
    for key in ("a", "b", "c"):
        write(key, _guard(message=key))
    configure("a", "b", "c")
    mgr.discover_and_load()
    shell_hook = lambda **kw: {"message": "shell"}  # noqa: E731
    mgr._hooks["pre_tool_call"].append(shell_hook)

    write("b", _guard(message="b2"))
    assert mgr.reload("b").ok
    assert messages(mgr) == ["a", "b2", "c", "shell"]

    mgr.unload("b")
    assert mgr.load("b").ok
    assert messages(mgr) == ["a", "c", "b2", "shell"]


def test_reload_does_not_take_a_tool_back_from_the_plugin_overriding_it(mgr):
    write("alpha", _tool("alpha"))
    write("beta", _tool("beta", extra=", override=True"))
    configure("alpha", "beta")
    mgr.discover_and_load()
    write("alpha", _tool("alpha2"))

    assert mgr.reload("alpha").ok
    assert registry.dispatch(TOOL, {}) == '"beta"'

    assert mgr.unload("beta").ok
    assert registry.dispatch(TOOL, {}) == '"alpha2"'


def test_reload_keeps_a_tool_overridden_from_another_toolset(mgr):
    write("alpha", _tool("alpha", toolset="reload_a"))
    write("beta", _tool("beta", toolset="reload_b", extra=", override=True"))
    configure("alpha", "beta")
    mgr.discover_and_load()
    write("alpha", _tool("alpha2", toolset="reload_a"))

    assert mgr.reload("alpha").ok
    assert registry.dispatch(TOOL, {}) == '"beta"'
    assert mgr.registrations("alpha") == [("tool", TOOL)]

    assert mgr.unload("beta").ok
    assert registry.dispatch(TOOL, {}) == '"alpha2"'


def test_overridden_plugin_still_may_not_shadow_a_built_in_on_reload(mgr):
    """Under both plugins sits a core tool; without ``override`` it stays."""
    registry.register(
        name=TOOL, toolset="reload_core", schema={"name": TOOL, "description": "core", "parameters": {}},
        handler=lambda args, **kw: "core",
    )
    write("alpha", _tool("alpha", toolset="reload_a", extra=", override=True"))
    write("beta", _tool("beta", toolset="reload_b", extra=", override=True"))
    configure("alpha", "beta")
    mgr.discover_and_load()
    write("alpha", _tool("alpha2", toolset="reload_a"))

    assert mgr.reload("alpha").ok
    assert registry.dispatch(TOOL, {}) == '"beta"'
    assert mgr.unload("beta").ok
    assert registry.dispatch(TOOL, {}) == "core"


def test_reload_that_drops_override_gives_the_built_in_back(mgr):
    registry.register(
        name=TOOL, toolset="reload_core", schema={"name": TOOL, "description": "core", "parameters": {}},
        handler=lambda args, **kw: "core",
    )
    write("alpha", _tool("plugin", extra=", override=True"))
    configure("alpha")
    mgr.discover_and_load()
    write("alpha", _tool("plugin"))

    assert mgr.reload("alpha").ok

    assert registry.dispatch(TOOL, {}) == "core"


def test_toolset_check_follows_the_new_version(mgr):
    write("alpha", _tool(extra=", check_fn=lambda: False"))
    configure("alpha")
    mgr.discover_and_load()
    assert registry.is_toolset_available("reload_probe") is False
    write("alpha", _tool(extra=", check_fn=lambda: True"))

    assert mgr.reload("alpha").ok

    assert registry.is_toolset_available("reload_probe") is True


def test_guard_has_no_gap_while_its_plugin_reloads(mgr, monkeypatch):
    seen = []
    monkeypatch.setattr(plugins_mod, "probe_look", lambda: seen.append(messages(mgr)), raising=False)
    look = "    from janus_cli import plugins\n    plugins.probe_look()\n"
    write("guard", _guard(message="old"))
    configure("guard")
    mgr.discover_and_load()
    write("guard", look + _guard(message="new") + look, head="def teardown(ctx):\n" + look)

    assert mgr.reload("guard").ok
    assert seen == [["old"], ["old"]]
    assert messages(mgr) == ["new"]


def test_a_plugins_tool_never_outlives_its_guard(mgr, monkeypatch):
    write("alpha", _tool() + _guard(message="alpha"))
    configure("alpha")
    mgr.discover_and_load()
    guarded = []
    remove = registry.remove_entry
    monkeypatch.setattr(
        registry, "remove_entry", lambda *a, **kw: (guarded.append(messages(mgr)), remove(*a, **kw))[1],
    )

    assert mgr.unload("alpha").ok

    assert guarded == [["alpha"]]
    assert messages(mgr) == []


def test_reload_asked_for_by_the_plugin_itself_is_refused(mgr, monkeypatch):
    got = []
    monkeypatch.setattr(plugins_mod, "probe_reload", lambda: got.append(mgr.reload("alpha")), raising=False)
    write("alpha", "    from janus_cli import plugins\n    plugins.probe_reload()\n")
    configure("alpha")
    mgr.discover_and_load()

    assert mgr.reload("alpha").ok
    assert [c.ok for c in got] == [False, False]


# ── teardown(ctx) and the context after ────────────────────────────────────

WORKER = (
    "import threading\n"
    "stop = threading.Event()\n"
    "def work():\n"
    "    stop.wait(30)\n"
)
STOPS = "def teardown(ctx):\n    __import__('janus_cli.plugins').plugins.probe_events.append(ctx)\n    stop.set()\n"
START = "    threading.Thread(target=work, name='probe-worker', daemon=True).start()\n"


def workers():
    return [t for t in threading.enumerate() if t.name == "probe-worker"]


@pytest.mark.parametrize("act", ["reload", "discover_and_load"])
def test_teardown_stops_the_old_version_and_not_the_new_one(mgr, events, act):
    write("alpha", START, head=WORKER + STOPS)
    configure("alpha")
    mgr.discover_and_load()
    (first,) = workers()

    if act == "reload":
        change = mgr.reload("alpha")
        assert change.ok and not change.still_running
    else:
        mgr.discover_and_load(force=True)

    first.join(5)
    (second,) = workers()
    assert second is not first and len(events) == 1

    change = mgr.unload("alpha")
    assert change.ok and not change.still_running
    second.join(5)
    assert workers() == [] and len(events) == 2


def test_threads_left_behind_are_reported(mgr):
    write("alpha", START, head=WORKER)
    configure("alpha")
    mgr.discover_and_load()
    module = mgr._plugins["alpha"].module

    change = mgr.unload("alpha")

    assert change.ok and change.still_running == ["probe-worker"]
    module.stop.set()


def test_thread_started_by_a_load_that_failed_is_reported(mgr, events):
    share = "    __import__('janus_cli.plugins').plugins.probe_events.append(stop)\n"
    write("alpha", START + share + "    raise RuntimeError('broken')\n", head=WORKER)
    configure()
    mgr.discover_and_load()
    configure("alpha")

    change = mgr.load("alpha")

    events[0].set()
    assert not change.ok and change.still_running == ["probe-worker"]


def test_teardown_that_raises_does_not_stop_the_unload(mgr):
    write("alpha", _tool(), head="def teardown(ctx): raise RuntimeError('stuck')\n")
    configure("alpha")
    mgr.discover_and_load()

    change = mgr.unload("alpha")

    assert change.ok and "stuck" in change.problems[0]
    assert registry.get_entry(TOOL) is None


def test_failed_reload_does_not_tear_the_old_version_down(mgr, events):
    write("alpha", _tool(), head="def teardown(ctx):\n" + says("down"))
    configure("alpha")
    mgr.discover_and_load()
    write("alpha", "    raise RuntimeError('broken')\n")

    mgr.reload("alpha")

    assert events == []


def test_context_of_an_unloaded_plugin_is_closed(mgr):
    class Cli:
        class _pending_input:
            put = staticmethod(lambda msg: pytest.fail("message injected"))

    write("alpha", "    pass\n")
    configure("alpha")
    mgr.discover_and_load()
    mgr._cli_ref = Cli
    ctx = mgr._plugins["alpha"].context
    llm = ctx.llm

    mgr.unload("alpha")

    assert ctx.inject_message("hello") is False
    assert "unloaded" in json.loads(ctx.dispatch_tool("read_file", {"path": "x"}))["error"]
    with pytest.raises(RuntimeError, match="unloaded"):
        ctx.llm
    with pytest.raises(RuntimeError, match="unloaded"):
        llm.complete([{"role": "user", "content": "x"}])


REGISTER = [n for n in dir(plugins_mod.PluginContext) if n.startswith("register_")]


@pytest.mark.parametrize("method", REGISTER)
def test_an_unloaded_plugin_cannot_register_again(mgr, method):
    write("alpha", "    pass\n")
    configure("alpha")
    mgr.discover_and_load()
    ctx = mgr._plugins["alpha"].context
    mgr.unload("alpha")

    args = [None] * sum(
        p.default is p.empty and p.kind is p.POSITIONAL_OR_KEYWORD
        for p in inspect.signature(getattr(ctx, method)).parameters.values()
    )
    with pytest.raises(RuntimeError, match="unloaded"):
        getattr(ctx, method)(*args)
    assert mgr.registrations("alpha") == []


@pytest.mark.parametrize("act", ["unload", "reload"])
def test_teardown_cannot_register_again(mgr, act):
    late = "def teardown(ctx): ctx.register_hook('pre_tool_call', lambda **kw: {'action': 'block', 'message': 'late'})\n"
    write("alpha", "    pass\n", head=late)
    configure("alpha")
    mgr.discover_and_load()

    change = getattr(mgr, act)("alpha")

    assert change.ok and "unloaded" in change.problems[0]
    assert messages(mgr) == []


def test_a_version_that_did_not_load_cannot_register_later(mgr, events):
    keep = "    __import__('janus_cli.plugins').plugins.probe_events.append(ctx)\n"
    write("alpha", keep)
    configure("alpha")
    mgr.discover_and_load()
    write("alpha", keep + "    raise RuntimeError('broken')\n")

    assert not mgr.reload("alpha").ok

    old, broken = events
    with pytest.raises(RuntimeError):
        broken.register_hook("pre_tool_call", lambda **kw: None)
    old.register_hook("pre_tool_call", lambda **kw: {"action": "block", "message": "old"})
    assert messages(mgr) == ["old"]


@pytest.mark.parametrize("why", ["off", "broken", "still on"])
def test_reload_of_everything_closes_only_what_is_gone(mgr, why):
    write("alpha", "    pass\n")
    configure("alpha")
    mgr.discover_and_load()
    ctx = mgr._plugins["alpha"].context
    if why == "off":
        configure(disabled=["alpha"])
    if why == "broken":
        write("alpha", "    raise RuntimeError('broken')\n")

    mgr.discover_and_load(force=True)

    assert ("unloaded" in ctx.dispatch_tool("reload_probe_none", {})) is (why != "still on")


# ── What cannot be done live ───────────────────────────────────────────────


def test_a_plugin_platform_needs_a_restart(mgr):
    write("alpha", "    ctx.register_platform(name='reload_probe', label='P', adapter_factory=lambda c: None, check_fn=lambda: True)\n")
    configure("alpha")
    mgr.discover_and_load()

    assert mgr.reload("alpha").restart_needed == ["platform 'reload_probe'"]
    assert mgr.unload("alpha").restart_needed == ["platform 'reload_probe'"]


@pytest.mark.parametrize("kind", ["exclusive", "model-provider"])
def test_plugins_with_their_own_loader_are_refused(mgr, kind):
    write("alpha", "    pass\n", manifest={"kind": kind})
    configure("alpha")
    mgr.discover_and_load()

    for act in (mgr.unload, mgr.load, mgr.reload):
        change = act("alpha")
        assert not change.ok and "restart" in change.error
