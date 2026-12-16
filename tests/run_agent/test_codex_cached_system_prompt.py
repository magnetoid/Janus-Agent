"""``prompt_caching.codex_system_prompt``: the ChatGPT login never reports the
``instructions`` field as cached, so the system prompt can go in the first
input message instead."""

import pytest
import yaml

from agent.codex_responses_adapter import _preflight_codex_api_kwargs
from janus_constants import get_janus_home
from run_agent import AIAgent

PROMPT = "You are a careful helper.\nNever delete files."
CODEX = {"provider": "openai-codex", "base_url": "https://chatgpt.com/backend-api/codex"}
OTHER = {"provider": "custom", "base_url": "https://example.invalid/v1"}


def request(setting, messages, *, endpoint=CODEX):
    """The request a real agent sends for *messages* with this setting."""
    config = {} if setting is None else {"prompt_caching": {"codex_system_prompt": setting}}
    (get_janus_home() / "config.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
    agent = AIAgent(
        api_key="test", model="gpt-test", api_mode="codex_responses", quiet_mode=True,
        skip_memory=True, skip_context_files=True, enabled_toolsets=[], session_id="s1", **endpoint,
    )
    return _preflight_codex_api_kwargs(agent._build_api_kwargs(messages))


FIRST = [{"role": "system", "content": PROMPT}, {"role": "user", "content": "hi"}]


@pytest.mark.parametrize("setting", [None, False, "false"])
def test_off_keeps_the_prompt_in_instructions(setting):
    sent = request(setting, FIRST)

    assert sent["instructions"] == PROMPT
    assert [item["role"] for item in sent["input"]] == ["user"]


def test_on_sends_the_prompt_as_the_first_message():
    sent = request(True, FIRST)

    assert sent["input"][0] == {"role": "developer", "content": PROMPT}
    assert [item["role"] for item in sent["input"]] == ["developer", "user"]
    # The backend needs the field, but the prompt must not be sent twice.
    assert sent["instructions"].strip()
    assert PROMPT not in sent["instructions"]


def test_next_turn_only_adds_to_the_request():
    later = FIRST + [{"role": "assistant", "content": "hello"}, {"role": "user", "content": "more"}]
    first, second = request(True, FIRST), request(True, later)

    assert second["instructions"] == first["instructions"]
    assert second["input"][: len(first["input"])] == first["input"]


def test_other_endpoints_are_unchanged():
    assert request(True, FIRST, endpoint=OTHER) == request(False, FIRST, endpoint=OTHER)


def test_on_without_a_system_prompt_adds_no_message():
    without = FIRST[1:]

    assert request(True, without) == request(False, without)
