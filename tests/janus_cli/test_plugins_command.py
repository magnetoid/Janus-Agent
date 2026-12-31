# ruff: noqa: F811 - `mgr` is a fixture imported from the reload tests
"""``/plugins enable|disable|reload``: what the CLI and the gateway share."""

from types import SimpleNamespace

import pytest
import yaml

from janus_cli import plugins_command as cmd
from janus_constants import get_janus_home
from model_tools import get_tool_definitions
from tools.registry import registry

from tests.janus_cli.test_plugin_reload import TOOL, _guard, _tool, configure, mgr, write  # noqa: F401


def saved():
    plugins = yaml.safe_load((get_janus_home() / "config.yaml").read_text(encoding="utf-8"))["plugins"]
    return set(plugins.get("enabled") or []), set(plugins.get("disabled") or [])


def run(text):
    return cmd.apply(cmd.prepare(text))


def agent(**extra):
    """An open conversation's agent, with the tools it would start with now."""
    from janus_cli.config import load_config
    from janus_cli.tools_config import _get_platform_tools

    toolsets = sorted(_get_platform_tools(load_config(), "cli"))
    tools = get_tool_definitions(enabled_toolsets=toolsets, quiet_mode=True)
    return SimpleNamespace(
        platform="cli", enabled_toolsets=toolsets, disabled_toolsets=None, tools=tools,
        valid_tool_names={t["function"]["name"] for t in tools}, **extra,
    )


# ── Asking ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("text", ["enable", "enable a b", "disable --now", "explode a", "enable a --later"])
def test_a_wrong_command_gets_the_usage(mgr, text):
    configure()
    request = cmd.prepare(text)
    assert cmd.USAGE in request.error


def test_a_name_nobody_has_changes_nothing(mgr):
    configure()
    request = cmd.prepare("enable nowhere")
    assert "nowhere" in request.error
    assert saved() == (set(), set())


def test_only_what_costs_or_exposes_something_is_asked_about(mgr):
    write("plain", _tool())
    write("guard", _guard(), manifest={"on_failure": "block"})
    configure("plain", "guard")
    mgr.discover_and_load()

    assert not cmd.prepare("disable plain").ask
    assert not cmd.prepare("reload guard").ask
    guard = cmd.prepare("disable guard")
    assert guard.ask and guard.guard
    now = cmd.prepare("disable plain --now")
    assert now.ask and not now.guard


def test_a_guard_is_asked_about_even_when_its_file_says_otherwise_by_now(mgr):
    write("guard", _guard(), manifest={"on_failure": "block"})
    configure("guard")
    mgr.discover_and_load()
    write("guard", _guard())

    assert cmd.prepare("disable guard").guard


# ── Doing ──────────────────────────────────────────────────────────────────


def test_disable_and_enable_change_config_and_the_running_process(mgr):
    write("alpha", _tool())
    configure("alpha")
    mgr.discover_and_load()

    off = run("disable alpha")
    assert off.ok and registry.get_entry(TOOL) is None
    assert saved() == (set(), {"alpha"})

    on = run("enable alpha")
    assert on.ok and registry.get_entry(TOOL) is not None
    assert saved() == ({"alpha"}, set())


def test_a_plugin_is_found_in_config_by_its_name_as_well_as_its_key(mgr):
    write("group/folder", _tool(), manifest={"name": "bare"})
    configure("bare")
    mgr.discover_and_load()

    assert run("disable bare").ok
    enabled, disabled = saved()
    assert not enabled and disabled

    assert run("enable group/folder").ok
    enabled, disabled = saved()
    assert enabled and not disabled


def test_other_plugins_config_entries_stay(mgr):
    write("alpha", _tool())
    configure("alpha", "other", disabled=("third",))
    mgr.discover_and_load()

    run("disable alpha")

    assert saved() == ({"other"}, {"third", "alpha"})


def test_only_the_plugin_lists_are_written(mgr):
    write("alpha", _tool())
    configure("alpha")
    mgr.discover_and_load()

    run("disable alpha")

    config = yaml.safe_load((get_janus_home() / "config.yaml").read_text(encoding="utf-8"))
    assert not {"compression", "memory", "model"} & set(config)


def test_disabling_what_never_loaded_still_turns_it_off(mgr):
    write("alpha", "    raise RuntimeError('boom')\n")
    configure("alpha")
    mgr.discover_and_load()

    assert run("disable alpha").ok
    assert saved() == (set(), {"alpha"})


def test_a_plugin_that_does_not_load_is_reported_with_the_reason(mgr):
    write("alpha", "    raise RuntimeError('boom')\n")
    configure()

    outcome = run("enable alpha")

    assert not outcome.ok
    assert "boom" in outcome.text


def test_nothing_is_done_when_config_cannot_be_written(mgr, monkeypatch):
    write("alpha", _tool())
    configure("alpha")
    mgr.discover_and_load()
    monkeypatch.setattr("janus_cli.config.save_config", lambda config: None)

    outcome = run("disable alpha")

    assert not outcome.ok
    assert registry.get_entry(TOOL) is not None


def test_reload_leaves_config_alone(mgr):
    write("alpha", _tool("old"))
    configure("alpha")
    mgr.discover_and_load()
    before = (get_janus_home() / "config.yaml").read_bytes()
    write("alpha", _tool("new version"))

    assert run("reload alpha").ok
    assert "new version" in registry.dispatch(TOOL, {})
    assert (get_janus_home() / "config.yaml").read_bytes() == before


def test_what_needs_a_restart_is_said(mgr):
    body = "    ctx.register_cli_command('probe', 'p', lambda p: None, lambda a: None)\n"
    write("alpha", body)
    configure()

    outcome = run("enable alpha")

    assert outcome.ok and "restart" in outcome.text.lower()


# ── Open conversations ─────────────────────────────────────────────────────


def test_an_open_conversation_keeps_its_tools_until_refreshed(mgr):
    write("alpha", _tool())
    configure("alpha")
    mgr.discover_and_load()
    open_agent = agent()
    before = [dict(t) for t in open_agent.tools]
    assert TOOL in open_agent.valid_tool_names

    outcome = run("disable alpha")
    assert outcome.tools == [TOOL]
    assert open_agent.tools == before

    cmd.refresh_agent(open_agent)
    assert TOOL not in open_agent.valid_tool_names


def test_refresh_brings_in_the_toolset_of_a_new_plugin(mgr):
    write("alpha", _tool())
    configure()
    open_agent = agent()

    run("enable alpha")
    cmd.refresh_agent(open_agent)

    assert TOOL in open_agent.valid_tool_names
    assert TOOL in {t["function"]["name"] for t in open_agent.tools}


def test_refresh_does_not_widen_toolsets_the_user_picked(mgr):
    write("alpha", _tool())
    configure()
    open_agent = agent()
    open_agent.enabled_toolsets = ["web"]

    run("enable alpha")
    cmd.refresh_agent(open_agent)

    assert open_agent.enabled_toolsets == ["web"]
    assert TOOL not in open_agent.valid_tool_names


def test_toolsets_the_user_picked_survive_off_and_on(mgr):
    write("alpha", _tool())
    configure("alpha")
    mgr.discover_and_load()
    open_agent = agent()
    open_agent.enabled_toolsets = ["file", "reload_probe"]

    run("disable alpha")
    assert cmd.refresh_agent(open_agent) and TOOL not in open_agent.valid_tool_names
    run("enable alpha")
    assert cmd.refresh_agent(open_agent) and TOOL in open_agent.valid_tool_names


def test_a_built_in_toolset_stays_when_the_plugin_that_overrode_it_goes(mgr):
    write("alpha", _tool(toolset="web", name="web_search", extra=", override=True"))
    configure("alpha")
    mgr.discover_and_load()

    run("disable alpha")

    assert cmd.current_toolsets(["web", "file"], "cli") == ["web", "file"]


def test_refresh_says_whether_anything_changed(mgr):
    write("alpha", _tool())
    configure("alpha")
    mgr.discover_and_load()
    open_agent = agent()

    assert not cmd.refresh_agent(open_agent)
    run("disable alpha")
    assert cmd.refresh_agent(open_agent)


def test_refresh_keeps_the_tools_the_agent_added_itself(mgr):
    write("alpha", _tool())
    configure("alpha")
    memory = SimpleNamespace(get_all_tool_names=lambda: {"memory_probe"})
    open_agent = agent(_memory_manager=memory, _context_engine_tool_names={"engine_probe"})
    for name in ("memory_probe", "engine_probe"):
        open_agent.tools.append({"type": "function", "function": {"name": name}})

    run("disable alpha")
    cmd.refresh_agent(open_agent)

    assert {"memory_probe", "engine_probe"} <= open_agent.valid_tool_names
    assert TOOL not in open_agent.valid_tool_names


def test_the_answer_offers_now_only_when_tools_changed(mgr):
    write("tooled", _tool())
    write("hooked", _guard())
    configure("tooled", "hooked")
    mgr.discover_and_load()

    assert "--now" in run("disable tooled").text
    assert "--now" not in run("disable hooked").text
