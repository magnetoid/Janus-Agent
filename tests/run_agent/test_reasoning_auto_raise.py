"""``agent.reasoning_auto_raise``: think one step harder after a failed check or
a repeated error. Real turns with a scripted model; what counts is the effort in
each request sent."""

import itertools
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import yaml

from agent.completion_gate import CompletionGate
from janus_constants import get_janus_home, parse_reasoning_effort
from run_agent import AIAgent

CHATGPT = {"provider": "openai-codex", "base_url": "https://chatgpt.com/backend-api/codex"}
OTHER = {"provider": "custom", "base_url": "https://example.invalid/v1"}

_ids = itertools.count()


def _reply(item):
    usage = SimpleNamespace(input_tokens=5, output_tokens=3, total_tokens=8)
    return SimpleNamespace(output=[item], usage=usage, status="completed", model="m")


def say(text):
    return _reply(SimpleNamespace(type="message", content=[SimpleNamespace(type="output_text", text=text)]))


def call(name, **args):
    n = next(_ids)
    return _reply(SimpleNamespace(
        type="function_call", id=f"fc_{n}", call_id=f"call_{n}", name=name, arguments=json.dumps(args),
    ))


def edit():
    return call("write_file", path="a.py", content="x")


def shell(command):
    return call("terminal", command=command)


@pytest.fixture
def efforts():
    """The effort of every request in turns made of scripted replies."""

    def go(*turns, codes=(), gate="off", setting=True, level="low", endpoint=CHATGPT, before=None):
        agent_config = {} if setting is None else {"reasoning_auto_raise": setting}
        (get_janus_home() / "config.yaml").write_text(yaml.safe_dump({"agent": agent_config}), encoding="utf-8")
        tools = [
            {"type": "function", "function": {
                "name": name, "description": name, "parameters": {"type": "object", "properties": {}}}}
            for name in ("write_file", "terminal")
        ]
        codes = iter(codes)

        def run_tool(name, args, *a, **kw):
            if name == "terminal":
                return json.dumps({"output": "", "exit_code": next(codes), "error": None})
            return json.dumps({"bytes_written": 1})

        with (
            patch("run_agent.get_tool_definitions", return_value=tools),
            patch("run_agent.check_toolset_requirements", return_value={}),
        ):
            agent = AIAgent(
                api_key="test", model="gpt-test", api_mode="codex_responses", quiet_mode=True, skip_memory=True,
                skip_context_files=True, reasoning_config=parse_reasoning_effort(level), **endpoint,
            )
        agent.tool_delay = 0
        agent.compression_enabled = False
        sent = []

        def answer(api_kwargs, replies):
            sent.append((api_kwargs.get("reasoning") or {}).get("effort"))
            if before:
                before(agent, len(sent))
            reply = next(replies)
            if isinstance(reply, Exception):
                raise reply
            return reply

        history = None
        for turn in turns:
            replies = iter(turn)
            with (
                patch.object(agent, "_interruptible_api_call", side_effect=lambda kw: answer(kw, replies)),
                patch.object(agent, "_interruptible_streaming_api_call",
                             side_effect=lambda kw, **_: answer(kw, replies)),
                patch.object(agent, "_cleanup_task_resources"),
                patch.object(CompletionGate, "from_config", side_effect=lambda: CompletionGate({"mode": gate})),
                patch("run_agent.handle_function_call", side_effect=run_tool),
                patch("run_agent.jittered_backoff", return_value=0.0),
            ):
                history = agent.run_conversation("Fix the bug", conversation_history=history)["messages"]
        return sent

    return go


def failed_check():
    """Claims to be done after a failed test run, is sent back, and fixes it."""
    return [edit(), shell("pytest"), say("Done."), edit(), shell("pytest"), say("Fixed.")]


def repeated_error():
    """The second identical failure gets the "change strategy" note."""
    return [shell("make x"), shell("make x"), shell("ls"), say("Done.")]


@pytest.mark.parametrize("setting", [None, False, "false"])
def test_off_never_changes_the_level(efforts, setting):
    assert set(efforts(failed_check(), codes=[1, 0], gate="enforce", setting=setting)) == {"low"}
    assert set(efforts(repeated_error(), codes=[1, 1, 0], setting=setting)) == {"low"}


def test_a_failed_check_raises_the_rest_of_the_turn(efforts):
    sent = efforts(failed_check(), [say("Hello.")], codes=[1, 0], gate="enforce")

    assert sent == ["low", "low", "low", "medium", "medium", "medium", "low"]


def test_a_repeated_error_raises_only_the_next_step(efforts):
    assert efforts(repeated_error(), codes=[1, 1, 0]) == ["low", "low", "medium", "low"]


def test_the_raise_does_not_outlive_a_turn(efforts):
    """The turn ends on the raised step, with no tool call after it."""
    sent = efforts([shell("make x"), shell("make x"), say("Stuck.")], [say("Hello.")], codes=[1, 1])

    assert sent == ["low", "low", "medium", "low"]


def test_a_retried_request_keeps_the_raised_level(efforts):
    sent = efforts(
        [shell("make x"), shell("make x"), ConnectionError("reset"), shell("ls"), say("Done.")], codes=[1, 1, 0],
    )

    assert sent == ["low", "low", "medium", "medium", "low"]


def test_turns_without_trouble_stay_at_the_level(efforts):
    assert efforts([shell("make x"), shell("make y"), say("Done.")], codes=[1, 0]) == ["low"] * 3


@pytest.mark.parametrize(
    "level, raised",
    [("minimal", "medium"), ("low", "medium"), ("medium", "high"), ("", "high"), ("high", "high"), ("xhigh", "xhigh")],
)
def test_one_step_up_and_never_past_high(efforts, level, raised):
    assert efforts(repeated_error(), codes=[1, 1, 0], level=level)[2] == raised


def test_reasoning_turned_off_stays_off(efforts):
    assert set(efforts(repeated_error(), codes=[1, 1, 0], level="none")) == {None}


def test_the_level_holds_where_the_cache_was_not_checked(efforts):
    assert set(efforts(repeated_error(), codes=[1, 1, 0], endpoint=OTHER)) == {"low"}


def test_a_level_chosen_mid_turn_is_the_new_start(efforts):
    def pick_medium(agent, request):
        if request == 2:
            agent.reasoning_config = parse_reasoning_effort("medium")

    assert efforts(repeated_error(), codes=[1, 1, 0], before=pick_medium) == ["low", "low", "high", "medium"]
