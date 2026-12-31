# ruff: noqa: F811 - `mgr` is a fixture imported from the reload tests
"""Plugins turned on or off in config.yaml by another process."""

import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import yaml

from janus_cli import plugins_cmd
from janus_cli import plugins_command as cmd
from janus_cli.plugins import _ensure_plugins_discovered, has_hook
from janus_constants import get_janus_home
from tools.registry import registry

from tests.janus_cli.test_plugin_reload import TOOL, _guard, _tool, mgr, write  # noqa: F401


def config_file():
    return get_janus_home() / "config.yaml"


def configure(*enabled, disabled=(), hot=True, **more):
    plugins = {"enabled": list(enabled), "disabled": list(disabled), "hot_reload": hot}
    config_file().write_text(yaml.safe_dump({"plugins": plugins, **more}), encoding="utf-8")


def saved():
    return yaml.safe_load(config_file().read_text(encoding="utf-8"))


# ── Following ──────────────────────────────────────────────────────────────


def test_a_plugin_comes_and_goes_with_config(mgr):
    write("alpha", _tool())
    configure()
    mgr.discover_and_load()
    before = registry.agent_generation

    configure("alpha")
    assert cmd.config_moved_on()
    cmd.follow_config()
    assert registry.get_entry(TOOL) is not None
    assert not cmd.config_moved_on()

    configure(disabled=["alpha"])
    cmd.follow_config()
    assert registry.get_entry(TOOL) is None
    # What tells the gateway to build open conversations' agents anew.
    assert registry.agent_generation == before


def test_nothing_is_followed_unless_the_flag_is_on(mgr):
    write("alpha", _tool())
    configure(hot=False)
    mgr.discover_and_load()

    configure("alpha", hot=False)
    assert not cmd.config_moved_on()
    assert cmd.follow_config() == []
    assert registry.get_entry(TOOL) is None


def test_a_guard_stays_until_someone_confirms(mgr):
    write("guard", _guard(), manifest={"on_failure": "block"})
    configure("guard")
    mgr.discover_and_load()

    configure(disabled=["guard"])
    cmd.follow_config()
    assert has_hook("pre_tool_call")

    request = cmd.prepare("disable guard")
    assert request.guard
    assert cmd.apply(request).ok
    assert not has_hook("pre_tool_call")


def test_a_guard_that_waits_for_a_word_outlives_a_forced_refresh(mgr):
    """What the TTS and image tools do when their provider is missing."""
    write("guard", _guard(), manifest={"on_failure": "block"})
    write("alpha", _tool())
    configure("guard", "alpha")
    mgr.discover_and_load()

    configure(disabled=["guard", "alpha"])
    cmd.follow_config()
    _ensure_plugins_discovered(force=True)
    assert has_hook("pre_tool_call")
    assert registry.get_entry(TOOL) is None

    assert cmd.apply(cmd.prepare("disable guard")).ok
    _ensure_plugins_discovered(force=True)
    assert not has_hook("pre_tool_call")


def test_a_forced_refresh_that_sees_the_change_first_leaves_open_conversations_alone(mgr):
    write("alpha", _tool())
    configure()
    mgr.discover_and_load()
    before = registry.agent_generation

    configure("alpha")
    _ensure_plugins_discovered(force=True)
    assert registry.get_entry(TOOL) is not None
    assert registry.agent_generation == before


def test_whoever_comes_while_a_plugin_loads_waits_for_it(mgr):
    write("alpha", "    import time\n    time.sleep(0.5)\n" + _tool())
    configure()
    mgr.discover_and_load()

    configure("alpha")
    first = threading.Thread(target=cmd.follow_config)
    first.start()
    while mgr.config_lists[0] != {"alpha"} and first.is_alive():
        time.sleep(0.005)
    assert registry.get_entry(TOOL) is None
    assert cmd.config_moved_on()
    cmd.follow_config()
    assert registry.get_entry(TOOL) is not None
    first.join()


def test_one_change_that_blows_up_does_not_lose_the_others(mgr):
    write("alpha", _tool())
    write("beta", _guard())
    configure()
    mgr.discover_and_load()

    configure("alpha", "beta")
    load = mgr.load
    with patch.object(mgr, "load", side_effect=lambda key: 1 / 0 if key == "alpha" else load(key)):
        cmd.follow_config()
    assert mgr.is_loaded("beta")


@pytest.mark.parametrize("text", ["", "plugins: [unclosed", "plugins: {hot_reload: true, enabled: alpha}"])
def test_a_config_that_cannot_be_read_turns_nothing_off(mgr, text):
    write("alpha", _tool())
    configure("alpha")
    mgr.discover_and_load()

    config_file().write_text(text, encoding="utf-8")
    cmd.follow_config()
    assert registry.get_entry(TOOL) is not None


def test_a_plugin_that_does_not_load_is_tried_once(mgr):
    write("broken", "    raise RuntimeError('no')\n")
    configure()
    mgr.discover_and_load()

    configure("broken")
    assert [change.ok for change in cmd.follow_config()] == [False]
    configure("broken", "another")
    assert cmd.follow_config() == []


def test_a_command_in_chat_leaves_other_changes_in_config_to_be_followed(mgr):
    write("alpha", _tool())
    write("beta", _guard())
    configure("alpha")
    mgr.discover_and_load()

    configure("alpha", "beta")
    assert cmd.apply(cmd.prepare("disable alpha")).ok
    assert [change.key for change in cmd.follow_config()] == ["beta"]
    assert registry.get_entry(TOOL) is None


# ── Turning them on and off ────────────────────────────────────────────────


def test_a_toggle_leaves_the_toolsets_of_platforms_alone(mgr):
    """The dashboard once wrote ``cli: [<the plugin's>]``, and the CLI lost all others."""
    from janus_cli.config import load_config
    from janus_cli.tools_config import _get_platform_tools

    write("alpha", _tool())
    configure("alpha")
    mgr.discover_and_load()
    before = _get_platform_tools(load_config(), "cli")

    assert plugins_cmd.set_plugin_enabled("alpha", False)["ok"]
    assert plugins_cmd.set_plugin_enabled("alpha", True)["ok"]
    assert "platform_toolsets" not in saved()
    assert _get_platform_tools(load_config(), "cli") == before


def test_a_toggle_by_folder_writes_the_name_the_loader_goes_by(mgr):
    write("folder", _tool(), manifest={"name": "listed"})
    configure(disabled=["listed"])

    assert not plugins_cmd.set_plugin_enabled("folder", True)["unchanged"]
    assert saved()["plugins"]["disabled"] == []
    mgr.discover_and_load()
    assert registry.get_entry(TOOL) is not None

    assert plugins_cmd.set_plugin_enabled("listed", True)["unchanged"]
    assert not plugins_cmd.set_plugin_enabled("folder", False)["unchanged"]
    assert saved()["plugins"]["enabled"] == []


def test_a_toggle_runs_no_plugin_code(mgr):
    write("alpha", "    raise SystemExit('ran')\n")
    configure()
    assert plugins_cmd.set_plugin_enabled("alpha", True)["ok"]


def test_a_toggle_that_config_did_not_take_is_an_error(mgr):
    write("alpha", _tool())
    configure()
    with patch("janus_cli.config.save_config"):
        assert not plugins_cmd.set_plugin_enabled("alpha", True)["ok"]


def test_the_answer_says_what_the_running_gateway_does(mgr):
    write("alpha", _tool())
    write("guard", _guard(), manifest={"on_failure": "block"})

    def answer(name, *, hot, running):
        configure("alpha", "guard", hot=hot)
        with patch("gateway.status.is_gateway_running", return_value=running):
            return plugins_cmd.set_plugin_enabled(name, False)["message"]

    assert "gateway" not in answer("alpha", hot=True, running=False)
    assert "janus gateway restart" in answer("alpha", hot=False, running=True)
    assert "restart" not in answer("alpha", hot=True, running=True)
    assert "/plugins disable guard" in answer("guard", hot=True, running=True)


def test_a_plugin_the_gateway_does_not_follow_needs_a_restart(mgr):
    write("brain", "    pass\n", manifest={"kind": "exclusive"})
    configure()
    with patch("gateway.status.is_gateway_running", return_value=True):
        assert "janus gateway restart" in plugins_cmd.set_plugin_enabled("brain", True)["message"]


def test_a_name_two_plugins_have_is_refused_with_their_keys(mgr):
    write("one/same", _tool(), manifest={"name": "same"})
    write("two/same", _tool(), manifest={"name": "same"})
    configure()
    result = plugins_cmd.set_plugin_enabled("same", True)
    assert not result["ok"]
    assert "one/same" in result["error"] and "two/same" in result["error"]
    assert saved()["plugins"]["enabled"] == []


def test_turning_a_plugin_on_names_toolsets_that_stay_off(mgr):
    """The old dashboard took a disabled plugin's toolset out of the lists."""
    write("alpha", _tool())
    known = {"known_plugin_toolsets": {"cli": ["listed", "unlisted"]}}
    configure(platform_toolsets={"cli": ["todo", "listed"]}, **known)
    message = plugins_cmd.set_plugin_enabled("alpha", True)["message"]
    assert "unlisted" in message and "janus tools" in message

    configure(platform_toolsets={"cli": ["todo", "listed", "unlisted"]}, **known)
    assert "janus tools" not in plugins_cmd.set_plugin_enabled("alpha", True)["message"]


def test_the_checklist_keeps_plugins_it_does_not_show(mgr):
    configure("alpha", "image_gen/mine", disabled=["beta"])
    assert plugins_cmd._save_checked(["alpha", "beta"], {1}, {"beta"})
    lists = saved()["plugins"]
    assert set(lists["enabled"]) == {"beta", "image_gen/mine"}
    assert lists["disabled"] == ["alpha"]


# ── Tools an open conversation keeps ───────────────────────────────────────


def test_a_rebuilt_tool_list_leaves_out_changes_that_wait():
    def tools(**names):
        return [{"function": {"name": name, "description": text}} for name, text in names.items()]

    agent = SimpleNamespace(tools=tools(a="1", plugin="old", b="1"))
    cmd.keep_tools(agent, ["plugin", "arrived"])
    rebuilt = cmd.with_kept_tools(agent, tools(arrived="new", b="1", plugin="new", a="2", mcp="1"))
    assert rebuilt == tools(a="2", plugin="old", b="1", mcp="1")
