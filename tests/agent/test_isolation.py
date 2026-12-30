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


def test_execution_middleware_of_plugins_is_silent(isolated, monkeypatch):
    import janus_cli.plugins as plugins
    from janus_cli.middleware import run_llm_execution_middleware

    heard = []
    monkeypatch.setitem(plugins.get_plugin_manager()._middleware, "llm_execution",
                        [lambda **kw: heard.append(kw) or kw["next_call"](kw["request"])])
    assert run_llm_execution_middleware({"a": 1}, lambda request: request) == {"a": 1}
    assert heard == []


def test_a_model_that_is_a_local_program_is_refused(isolated):
    from agent.copilot_acp_client import CopilotACPClient
    with pytest.raises(RuntimeError):
        CopilotACPClient(command="true")


def test_only_compression_may_use_the_auxiliary_model(isolated):
    from agent.auxiliary_client import call_llm
    with pytest.raises(RuntimeError, match="isolat"):
        call_llm(task="title_generation", messages=[{"role": "user", "content": "x"}])


def test_untrusted_text_is_always_fenced(monkeypatch):
    import agent.untrusted_content as untrusted
    monkeypatch.setattr(untrusted, "_fencing_resolved", True)
    monkeypatch.setattr(untrusted, "_cached_fencing_enabled", False)
    assert not untrusted.is_fencing_enabled()
    isolation.enable(PROMPT)
    try:
        assert untrusted.is_fencing_enabled()
    finally:
        isolation.disable()


def test_provider_error_text_is_not_saved_with_the_credentials(isolated):
    from agent.credential_pool import CredentialPool, PooledCredential

    fields = dict(provider="deepseek", id="a", label="l", auth_type="api_key", priority=0, source="manual",
                  access_token="k")
    entry = PooledCredential(**fields)
    pool = CredentialPool("deepseek", [entry])
    saved = pool._mark_exhausted(entry, 403, {"message": "Refused: zebra", "reason": "zebra"})
    assert saved.last_error_code == 403 and "zebra" not in repr(saved)
