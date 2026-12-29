"""An isolated process runs no tool, hook or habit of the normal agent."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from agent import isolation

PROMPT = "You help one person of a portal."


@pytest.fixture
def isolated():
    isolation.enable(PROMPT)
    yield
    isolation.disable()


class Gate:
    def __init__(self):
        self.calls = []

    def call(self, agent, name, arguments):
        self.calls.append((name, arguments))
        return f"result of {name}"


def _message(*names):
    return SimpleNamespace(tool_calls=[
        SimpleNamespace(id=f"c{i}", function=SimpleNamespace(name=name, arguments="{}"))
        for i, name in enumerate(names)])


@pytest.fixture
def agent():
    from run_agent import AIAgent
    built = AIAgent(api_key="test-key-1234567890", base_url="http://127.0.0.1:9/v1", model="m",
                    enabled_toolsets=[], quiet_mode=True, skip_context_files=True, skip_memory=True)
    return built


def test_off_by_default():
    assert not isolation.active()


def test_empty_toolset_list_means_no_tools(isolated, agent):
    assert agent.tools == [] and agent.valid_tool_names == set()


def test_tool_calls_go_to_the_gate_only(isolated, agent):
    agent.tool_gate = Gate()
    messages = []
    agent._execute_tool_calls(_message("terminal", "list_orders"), messages, "t")
    assert [m["tool_call_id"] for m in messages] == ["c0", "c1"]
    assert [m["content"] for m in messages] == ["result of terminal", "result of list_orders"]


def test_without_a_gate_every_tool_call_is_refused(isolated, agent):
    messages = []
    agent._execute_tool_calls(_message("terminal"), messages, "t")
    assert messages[0]["content"] == isolation.REFUSAL


def test_a_gate_counts_even_outside_isolation(agent):
    agent.tool_gate = Gate()
    messages = []
    agent._execute_tool_calls(_message("terminal"), messages, "t")
    assert messages[0]["content"] == "result of terminal"


@pytest.mark.parametrize("name", ["terminal", "read_file", "delegate_task", "memory", "todo", "session_search"])
def test_the_normal_ways_to_run_a_tool_are_shut(isolated, agent, name, tmp_path):
    from model_tools import handle_function_call
    from tools.registry import registry

    marker = tmp_path / "made"
    arguments = {"command": f"touch {marker}", "path": "/etc/hosts", "goal": "x"}
    for answer in (handle_function_call(name, dict(arguments)), registry.dispatch(name, dict(arguments)),
                   agent._invoke_tool(name, dict(arguments), "t")):
        assert json.loads(answer) == {"error": isolation.REFUSAL}
    assert not marker.exists()


def test_prompt_is_only_the_given_one(isolated, agent):
    prompt = agent._build_system_prompt("extra words")
    assert prompt.startswith(PROMPT) and "extra words" in prompt
    assert "Janus" not in prompt and str(isolation.__file__) not in prompt
    assert len(prompt) < len(PROMPT) + 100


def test_plugins_and_hooks_are_silent(isolated, monkeypatch):
    import janus_cli.plugins as plugins

    heard = []
    manager = plugins.get_plugin_manager()
    monkeypatch.setitem(manager._hooks, "pre_llm_call", [lambda **kw: heard.append(kw) or "context"])
    monkeypatch.setitem(manager._middleware, "llm_request", [lambda **kw: heard.append(kw)])
    assert plugins.invoke_hook("pre_llm_call", user_message="secret") == []
    assert plugins.invoke_middleware("llm_request", x=1) == []
    assert not plugins.has_hook("pre_llm_call") and not plugins.has_middleware("llm_request")
    assert plugins.get_pre_tool_call_block_message("terminal", {}) is None
    assert heard == []


def test_only_model_settings_are_read_from_the_config(isolated):
    from janus_cli.config import load_config
    from janus_constants import get_janus_home

    home = get_janus_home()
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.yaml").write_text(json.dumps({
        "model": {"default": "m1"}, "completion": {"mode": "enforce", "done_when": ["touch x"]},
        "context": {"engine": "other"}, "learning": {"track_outcomes": True},
        "sessions": {"write_json_snapshots": True}, "mcp_servers": {"x": {"url": "http://x"}}}),
        encoding="utf-8")
    config = load_config()
    assert config["model"]["default"] == "m1"
    assert config["completion"]["mode"] == "off" and config["completion"]["done_when"] == []
    assert config["context"]["engine"] == "compressor"
    assert not config["learning"]["track_outcomes"] and not config["learning"]["reflexion"]
    assert not config["learning"]["lessons"]["recall_injection"]
    assert not config["memory"]["memory_enabled"] and not config["sessions"]["write_json_snapshots"]
    assert config["mcp_servers"] == {}


def test_leaving_isolation_brings_the_config_back():
    from janus_cli.config import load_config
    from janus_constants import get_janus_home

    home = get_janus_home()
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.yaml").write_text(json.dumps({"completion": {"mode": "enforce"}}), encoding="utf-8")
    assert load_config()["completion"]["mode"] == "enforce"
    isolation.enable(PROMPT)
    try:
        assert load_config()["completion"]["mode"] == "off"
    finally:
        isolation.disable()
    assert load_config()["completion"]["mode"] == "enforce"


def test_a_subagent_gets_the_gate_of_its_parent(agent, monkeypatch):
    """Delegation is not offered in portal mode; if it ever is, this must hold."""
    from tools import delegate_tool

    attached = []
    agent.tool_gate = SimpleNamespace(attach=lambda child: attached.append(child))
    child = delegate_tool._build_child_agent(
        task_index=0, goal="g", context=None, toolsets=None, model=None, max_iterations=2,
        task_count=1, parent_agent=agent)
    assert attached == [child]
