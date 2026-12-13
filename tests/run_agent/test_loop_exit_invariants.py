"""Safety net for the agent loop: drive the real ``run_conversation`` out
through each exit it can reach with a scripted model, and check the rules
every exit must keep.

The rules:
  * the transcript is well formed: no two user messages in a row, every
    tool call answered by exactly one tool result, no tool result without
    a call;
  * what is sent to the model only grows: each request starts with the
    whole of the one before it (the prompt cache depends on this);
  * the result says why the turn ended (``turn_exit_reason``), for which
    session (``session_id``) and how the work was checked (``verification``).

These tests pin behaviour before the loop is split into smaller pieces;
they assert the rules, not the exact transcript.
"""
import copy
import json
import time
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from run_agent import AIAgent

TOOLS = ("terminal", "web_search")


def _tool_def(name):
    return {"type": "function", "function": {"name": name, "description": name,
                                             "parameters": {"type": "object", "properties": {}}}}


def _reply(content, finish_reason="stop", tool_calls=None):
    msg = SimpleNamespace(content=content, tool_calls=tool_calls, reasoning_content=None, reasoning=None)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason=finish_reason)],
                           model="m", usage=None)


def say(text):
    return _reply(text)


_ids = iter(range(1, 10_000))


def call(name="terminal", **args):
    tc = SimpleNamespace(id=f"call_{next(_ids)}", type="function",
                         function=SimpleNamespace(name=name, arguments=json.dumps(args)))
    return _reply("", "tool_calls", [tc])


def calls(*pairs):
    """One reply with several tool calls: ``calls(("terminal", {...}), ...)``."""
    tcs = [SimpleNamespace(id=f"call_{next(_ids)}", type="function",
                           function=SimpleNamespace(name=n, arguments=json.dumps(a)))
           for n, a in pairs]
    return _reply("", "tool_calls", tcs)


OK = json.dumps({"output": "ok", "exit_code": 0, "error": None})


@pytest.fixture
def turn():
    """Run one turn of the real loop against a scripted model.

    ``replies`` are returned in order; a callable is called with the agent
    first, an exception is raised. ``tool`` answers every tool call.
    """

    def go(*replies, tool=lambda agent, name, args: OK, max_iterations=10, config=None,
           prepare=None, patches=()):
        with (
            patch("run_agent.get_tool_definitions", return_value=[_tool_def(n) for n in TOOLS]),
            patch("run_agent.check_toolset_requirements", return_value={}),
            patch("janus_cli.config.load_config", return_value=config or {}),
            patch("run_agent.OpenAI"),
        ):
            agent = AIAgent(api_key="test-key-1234567890", base_url="https://openrouter.ai/api/v1",
                            quiet_mode=True, skip_context_files=True, skip_memory=True,
                            max_iterations=max_iterations)
        agent.client = MagicMock()
        agent._cached_system_prompt = "You are helpful."
        agent._use_prompt_caching = False
        agent.tool_delay = 0
        agent.compression_enabled = False
        agent.save_trajectories = False
        agent._fallback_chain = []

        sent = []
        script = iter(replies)

        def create(**kw):
            sent.append(copy.deepcopy(kw["messages"]))
            reply = next(script)
            if callable(reply):
                reply = reply(agent)
            if isinstance(reply, BaseException):
                raise reply
            return reply

        agent.client.chat.completions.create.side_effect = create
        if prepare:
            prepare(agent)

        def handle(name, args, *a, **kw):
            return tool(agent, name, args)

        with ExitStack() as stack:
            stack.enter_context(patch.object(agent, "_save_trajectory"))
            stack.enter_context(patch.object(agent, "_cleanup_task_resources"))
            stack.enter_context(patch("run_agent.handle_function_call", side_effect=handle))
            for extra in patches:
                stack.enter_context(extra)
            result = agent.run_conversation("Do the task")
        return SimpleNamespace(result=result, sent=sent, agent=agent)

    return go


# ---------------------------------------------------------------------------
# The rules
# ---------------------------------------------------------------------------

def assert_well_formed(messages):
    roles = [m["role"] for m in messages]
    assert roles and roles[0] in ("system", "user"), roles
    for a, b in zip(roles, roles[1:]):
        assert not (a == "user" and b == "user"), f"two user messages in a row: {roles}"

    open_calls = []
    for m in messages:
        if m["role"] == "tool":
            assert m.get("tool_call_id") in open_calls, f"tool result without a call: {m.get('tool_call_id')}"
            open_calls.remove(m["tool_call_id"])
            continue
        assert not open_calls, f"tool calls left unanswered before a {m['role']} message: {open_calls}"
        if m["role"] == "assistant":
            ids = [tc["id"] for tc in (m.get("tool_calls") or [])]
            assert len(ids) == len(set(ids)), f"duplicate tool call ids: {ids}"
            open_calls = ids
    assert not open_calls, f"tool calls left unanswered at the end: {open_calls}"


def assert_append_only(sent):
    for i, (before, after) in enumerate(zip(sent, sent[1:]), start=1):
        assert after[:len(before)] == before, f"request {i + 1} changed what request {i} sent"


def assert_reports_why_and_where(result):
    assert result.get("turn_exit_reason"), result.keys()
    assert result.get("session_id"), result.keys()
    assert isinstance(result.get("verification"), dict), result.keys()


def assert_rules(t):
    assert_well_formed(t.result["messages"])
    for request in t.sent:
        assert_well_formed(request)
    assert_append_only(t.sent)
    assert_reports_why_and_where(t.result)


# ---------------------------------------------------------------------------
# One test per exit
# ---------------------------------------------------------------------------

def test_text_reply(turn):
    t = turn(say("Done."))
    assert t.result["turn_exit_reason"].startswith("text_response")
    assert t.result["final_response"] == "Done."
    assert_rules(t)


def test_tool_calls_then_text_reply(turn):
    t = turn(call(command="ls"), calls(("terminal", {"command": "a"}), ("web_search", {"query": "b"})),
             say("Done."))
    assert t.result["turn_exit_reason"].startswith("text_response")
    assert sum(1 for m in t.result["messages"] if m["role"] == "tool") == 3
    assert_rules(t)


def test_iteration_limit(turn):
    t = turn(*[call(command=f"step {i}") for i in range(10)], max_iterations=3)
    assert t.result["turn_exit_reason"].startswith("max_iterations_reached")
    assert t.result["api_calls"] == 3
    assert_well_formed(t.result["messages"])
    loop_requests = t.sent[:3]
    for request in loop_requests:
        assert_well_formed(request)
    assert_append_only(loop_requests)
    assert_reports_why_and_where(t.result)


@pytest.mark.xfail(strict=True, reason=(
    "the summary request after the step limit (handle_max_iterations) does not normalise "
    "tool-call arguments the way the loop does (conversation_loop: compact, sorted JSON), "
    "so it re-sends earlier calls in different bytes and misses the prompt cache"))
def test_summary_after_iteration_limit_keeps_the_prefix(turn):
    t = turn(*[call(command=f"step {i}") for i in range(10)], max_iterations=3)
    assert len(t.sent) > 3
    assert_append_only(t.sent)


def test_shared_iteration_budget_runs_out(turn):
    """Another agent sharing the budget spends the last of it mid-turn."""
    from agent.iteration_budget import IterationBudget

    real = IterationBudget.consume
    used = []

    def consume(self, *a, **kw):
        used.append(1)
        return real(self, *a, **kw) if len(used) < 2 else False

    t = turn(*[call(command=f"step {i}") for i in range(5)],
             patches=(patch.object(IterationBudget, "consume", autospec=True, side_effect=consume),))
    assert t.result["turn_exit_reason"] == "budget_exhausted"
    assert_rules(t)


def test_cost_cap_reached(turn):
    checks = iter([False, True, True, True])
    t = turn(*[call(command=f"step {i}") for i in range(5)],
             patches=(patch("agent.cost_ledger.over_session_budget", side_effect=lambda *a, **k: next(checks)),))
    assert t.result["turn_exit_reason"] == "cost_budget_exhausted"
    assert t.result["api_calls"] == 1
    assert_rules(t)


def test_user_interrupts_during_a_tool(turn):
    def tool(agent, name, args):
        agent.interrupt("stop")
        return OK

    t = turn(call(command="long"), say("never sent"), tool=tool)
    assert t.result["turn_exit_reason"] == "interrupted_by_user"
    assert t.result["interrupted"] is True
    assert len(t.sent) == 1
    assert_rules(t)


def test_user_interrupts_a_batch_of_tool_calls(turn):
    def tool(agent, name, args):
        agent.interrupt("stop")
        return OK

    t = turn(calls(("terminal", {"command": "a"}), ("terminal", {"command": "b"}),
                   ("web_search", {"query": "c"})), say("never sent"), tool=tool)
    assert t.result["turn_exit_reason"] == "interrupted_by_user"
    assert_rules(t)


def test_guardrail_stops_a_repeated_failing_call(turn):
    config = {"tool_loop_guardrails": {"warnings_enabled": True, "hard_stop_enabled": True,
                                       "hard_stop_after": {"exact_failure": 2, "same_tool_failure": 8,
                                                           "idempotent_no_progress": 5}}}
    t = turn(*[call("web_search", query="same") for _ in range(9)], config=config,
             tool=lambda agent, name, args: json.dumps({"error": "boom"}))
    assert t.result["turn_exit_reason"] == "guardrail_halt"
    assert t.result["guardrail"]["tool_name"] == "web_search"
    assert_rules(t)


def test_model_keeps_answering_empty(turn):
    t = turn(call(command="ls"), *[say("") for _ in range(8)])
    assert t.result["turn_exit_reason"] == "empty_response_exhausted"
    assert_rules(t)


# ---------------------------------------------------------------------------
# Exits that return early from inside the API call
# ---------------------------------------------------------------------------

class _BadRequest(Exception):
    status_code = 400

    def __init__(self):
        super().__init__("Error code: 400 - invalid_request_error: messages are malformed")
        self.body = {"error": {"type": "invalid_request_error", "message": "messages are malformed"}}


def test_refused_request(turn):
    """An early return inside the loop still gets a reason from finalize_turn."""
    t = turn(call(command="ls"), _BadRequest())
    assert t.result["failed"] is True
    assert t.result["turn_exit_reason"] == "error"
    assert_rules(t)


def test_provider_keeps_failing(turn):
    t = turn(call(command="ls"), *[RuntimeError("upstream timed out") for _ in range(5)],
             patches=(patch("agent.conversation_loop.jittered_backoff", return_value=0),))
    assert t.result["failed"] is True
    assert t.result["turn_exit_reason"] == "error"
    assert_rules(t)


def test_interrupt_during_the_model_call(turn):
    def slow(agent):
        agent.interrupt("stop")
        time.sleep(1)  # still running when the loop looks for an interrupt
        return say("too late")

    t = turn(call(command="ls"), slow)
    assert t.result["interrupted"] is True
    assert t.result["turn_exit_reason"] == "interrupted_during_api_call"
    assert_rules(t)


def test_interrupt_while_waiting_to_retry(turn):
    agents = []

    def wait(*args, **kwargs):  # the failed call is over, the wait begins
        agents[0].interrupt("stop")
        return 5

    t = turn(call(command="ls"), *[RuntimeError("upstream timed out") for _ in range(4)],
             prepare=agents.append,
             patches=(patch("agent.conversation_loop.jittered_backoff", side_effect=wait),))
    assert t.result["interrupted"] is True
    assert t.result["turn_exit_reason"] == "interrupted_by_user"
    assert len(t.sent) == 2  # not retried
    assert_rules(t)


# ---------------------------------------------------------------------------
# Replies the loop has to repair before it can go on
# ---------------------------------------------------------------------------

def _encode_error(codec, text, reason):
    return UnicodeEncodeError(codec, text, 0, 1, reason)


def test_ascii_only_system_gets_an_ascii_request(turn):
    accented = json.dumps({"output": "café", "exit_code": 0, "error": None}, ensure_ascii=False)
    t = turn(call(command="ls"), _encode_error("ascii", "é", "ordinal not in range(128)"),
             say("Done."), tool=lambda *a: accented)
    assert t.result["final_response"] == "Done."
    before, after = (json.dumps(request, ensure_ascii=False) for request in t.sent[1:])
    assert "café" in before
    assert after.isascii() and "caf" in after
    assert_well_formed(t.sent[-1])


def test_surrogate_error_is_retried(turn):
    t = turn(call(command="ls"), _encode_error("utf-8", "\ud800", "surrogates not allowed"), say("Done."))
    assert t.result["final_response"] == "Done."
    assert len(t.sent) == 3
    assert_rules(t)


def test_other_encode_error_is_not_retried_as_text_damage(turn):
    t = turn(call(command="ls"), *[_encode_error("latin-1", "€", "ordinal not in range(256)")] * 6,
             patches=(patch("agent.conversation_loop.jittered_backoff", return_value=0),))
    assert t.result["failed"] is True
    assert getattr(t.agent, "_unicode_sanitization_passes", 0) == 0
    assert_rules(t)


def test_broken_tool_arguments_are_answered_after_three_tries(turn):
    def broken():
        reply = calls(("terminal", {}), ("web_search", {"query": "b"}))
        reply.choices[0].message.tool_calls[0].function.arguments = '{"command": ls}'
        return reply

    ran = []
    t = turn(broken(), broken(), broken(), say("Done."),
             tool=lambda agent, name, args: ran.append(name) or OK)
    assert t.result["final_response"] == "Done."
    assert not ran, "nothing in a reply with broken arguments may run"
    answers = [m["content"] for m in t.result["messages"] if m["role"] == "tool"]
    assert len(answers) == 2 and "Invalid JSON" in answers[0]
    assert t.sent[0] == t.sent[1] == t.sent[2], "a retry sends the same request"
    assert_rules(t)


# ---------------------------------------------------------------------------
# Requests the provider refuses and the loop repairs
# ---------------------------------------------------------------------------

class _Refused(Exception):
    def __init__(self, message, status=400):
        super().__init__(f"Error code: {status} - {message}")
        self.status_code = status
        self.body = {"error": {"message": message}}


def _as_anthropic(agent):
    """Make the failing call look like one to Anthropic; the client stays scripted."""
    agent.api_mode, agent._is_anthropic_oauth = "anthropic_messages", True
    agent._anthropic_api_key, agent._anthropic_client = "key", MagicMock()


def _repairing(agent, method):
    """Replace a repair with one that works and puts the scripted client back."""
    def repair(*args, **kwargs):
        agent.api_mode = "chat_completions"
        return True

    mock = MagicMock(side_effect=repair)
    setattr(agent, method, mock)
    return mock


@pytest.mark.parametrize("message, status, method, anthropic", [
    ("image exceeds 5 MB maximum", 400, "_try_shrink_image_parts_in_messages", False),
    ("tool message content must be a string", 400, "_try_strip_image_parts_from_tool_messages", False),
    ("The long context beta is not yet available for this subscription.", 400, "_rebuild_anthropic_client", True),
    ("invalid x-api-key", 401, "_try_refresh_anthropic_client_credentials", True),
])
def test_refused_request_is_repaired_once(turn, message, status, method, anthropic):
    repairs = []

    def refuse(agent):
        if anthropic:
            _as_anthropic(agent)
        return _Refused(message, status)

    def again(agent):  # the repair did not help
        agent.api_mode = "chat_completions"
        return _Refused(message, status)

    def prepare(agent):
        repairs.append(_repairing(agent, method))

    no_wait = patch("agent.conversation_loop.jittered_backoff", return_value=0)
    t = turn(call(command="ls"), refuse, say("Done."), prepare=prepare)
    assert t.result["final_response"] == "Done."
    assert repairs[0].call_count == 1
    assert_rules(t)

    t = turn(call(command="ls"), refuse, *[again] * 8, prepare=prepare, patches=(no_wait,))
    assert t.result["failed"] is True
    assert repairs[1].call_count == 1
    assert_rules(t)


def test_refused_images_are_dropped_for_the_session(turn):
    def prepare(agent):
        agent._vision_supported = True

    picture = {"_multimodal": True, "text_summary": "a chart", "content": [
        {"type": "text", "text": "a chart"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]}
    t = turn(call(command="screenshot"), _Refused("image_url is not supported"), say("Done."),
             tool=lambda *a: picture, prepare=prepare)
    assert t.result["final_response"] == "Done."
    assert t.agent._vision_supported is False
    assert "image_url" not in json.dumps(t.sent[-1])
    assert_well_formed(t.sent[-1])


def test_refused_thinking_signature_drops_the_stored_thinking(turn):
    spoiled = []

    def spoil(agent):
        for m in agent._session_messages:
            if m["role"] == "assistant":
                m["reasoning_details"] = [{"type": "thinking", "signature": "old"}]
                spoiled.append(m)
        return _Refused("invalid signature in thinking block")

    t = turn(call(command="ls"), spoil, say("Done."))
    assert t.result["final_response"] == "Done."
    assert spoiled and not any("reasoning_details" in m for m in spoiled)
    assert_rules(t)


def test_refused_tool_schema_loses_its_patterns(turn):
    def prepare(agent):
        agent.tools[0]["function"]["parameters"]["properties"]["day"] = {
            "type": "string", "pattern": r"\d{4}"}

    t = turn(call(command="ls"), _Refused("error parsing grammar"), say("Done."), prepare=prepare)
    assert t.result["final_response"] == "Done."
    assert "pattern" not in json.dumps(t.agent.tools)
    assert_rules(t)


# ---------------------------------------------------------------------------
# Requests the provider finds too large
# ---------------------------------------------------------------------------

TIER = _Refused("Extra usage is required for long context requests", 429)
PAYLOAD = _Refused("Request entity too large", 413)
CONTEXT = _Refused("This model's maximum context length is exceeded: prompt is too long")
OUTPUT_CAP = _Refused("max_tokens: 32768 > context_window: 200000 - input_tokens: 190000"
                      " = available_tokens: 10000")
STEPS = [call(command=f"step {i}") for i in range(4)]


def _compressing(compress, window=200_000):
    """Turn compaction on, with ``compress`` as the compressor."""
    def prepare(agent):
        agent.compression_enabled = True
        agent.context_compressor.context_length = window
        agent._compress_context = MagicMock(side_effect=lambda msgs, *a, **kw: (compress(msgs), "You are helpful."))

    return {"prepare": prepare, "patches": (
        patch("agent.conversation_loop.time.sleep"),
        patch("agent.context_compressor.ContextCompressor.should_compress", return_value=False))}


def _drop_last_step(messages):
    return messages[:-2]


def _cannot(messages):
    return list(messages)


def test_long_context_tier_goes_on_with_a_smaller_window(turn):
    t = turn(STEPS[0], TIER, say("Done."), **_compressing(_drop_last_step, window=1_000_000))
    assert t.result["final_response"] == "Done."
    assert t.agent.context_compressor.context_length == 200_000
    assert t.agent._compress_context.call_count == 1
    assert len(t.sent[-1]) < len(t.sent[-2])
    assert_well_formed(t.sent[-1])


def test_long_context_tier_is_an_ordinary_failure_when_nothing_shrinks(turn):
    t = turn(STEPS[0], TIER, say("Done."), **_compressing(_cannot))
    assert t.result["final_response"] == "Done."  # by the plain retry
    assert t.agent._compress_context.call_count == 1
    assert_rules(t)


def test_output_cap_too_large_is_lowered_without_compressing(turn):
    t = turn(STEPS[0], OUTPUT_CAP, say("Done."), **_compressing(_drop_last_step))
    assert t.result["final_response"] == "Done."
    last = t.agent.client.chat.completions.create.call_args.kwargs
    cap = last.get("max_tokens") or last.get("max_completion_tokens")
    assert 0 < cap < 10_000
    assert t.agent._compress_context.call_count == 0
    assert t.agent.context_compressor.context_length == 200_000
    assert_rules(t)


@pytest.mark.parametrize("error, compress, compressions, requests", [
    (PAYLOAD, _drop_last_step, 3, 8),
    (CONTEXT, _drop_last_step, 3, 8),
    (PAYLOAD, _cannot, 1, 5),
    (CONTEXT, _cannot, 1, 5),
    (OUTPUT_CAP, _cannot, 0, 8),
])
def test_gives_up_when_the_request_stays_too_large(turn, error, compress, compressions, requests):
    t = turn(*STEPS, *[error] * 8, **_compressing(compress))
    assert t.result["failed"] is True and t.result["completed"] is False
    assert t.result["compression_exhausted"] is True
    assert t.agent._compress_context.call_count == compressions
    assert len(t.sent) == requests
    assert_well_formed(t.result["messages"])
    assert_reports_why_and_where(t.result)


@pytest.mark.parametrize("base_url, hinted", [
    ("https://models.inference.ai.azure.com/v1", True),
    ("https://proxy.test/models.inference.ai.azure.com/v1", False),
])
def test_github_models_hint_is_for_that_host_only(turn, base_url, hinted):
    def refuse(agent):
        agent.base_url, agent._vprint = base_url, MagicMock()
        return PAYLOAD

    t = turn(refuse, **_compressing(_cannot))
    shown = " ".join(str(c.args[0]) for c in t.agent._vprint.call_args_list)
    assert ("GitHub Models free tier" in shown) is hinted


# ---------------------------------------------------------------------------
# Replies the loop cannot use
# ---------------------------------------------------------------------------

def test_interrupt_while_waiting_after_an_invalid_reply(turn):
    agents = []

    def wait(*args, **kwargs):  # the reply is rejected, the wait begins
        agents[0].interrupt("stop")
        return 5

    invalid = SimpleNamespace(choices=None, model="m", usage=None)
    t = turn(call(command="ls"), invalid, say("not asked for"), prepare=agents.append,
             patches=(patch("agent.conversation_loop.jittered_backoff", side_effect=wait),))
    assert t.result["interrupted"] is True and t.result["completed"] is False
    assert "during retry" in t.result["final_response"]
    assert len(t.sent) == 2  # not asked again
    assert_rules(t)


def test_unknown_tool_is_refused_and_ends_the_turn_the_third_time(turn):
    ran = []
    t = turn(*[call("no_such_thing_at_all", n=i) for i in range(3)], say("not asked for"),
             tool=lambda agent, name, args: ran.append(name) or OK)
    assert t.result["partial"] is True and t.result["completed"] is False
    assert "no_such_thing_at_all" in t.result["error"]
    assert len(t.sent) == 3 and ran == []
    assert "no_such_thing_at_all" in t.sent[1][-1]["content"]  # the model is told
    assert_rules(t)


def test_text_given_with_housekeeping_is_the_answer_when_nothing_follows(turn):
    housekeeping = call("skill_manage", action="list")
    housekeeping.choices[0].message.content = "You're welcome!"
    t = turn(housekeeping, say(""), say("not asked for"),
             prepare=lambda agent: agent.valid_tool_names.add("skill_manage"))
    assert t.result["final_response"] == "You're welcome!"
    assert t.result["turn_exit_reason"].startswith("fallback_prior_turn_content")
    assert t.result["failed"] is False
    assert len(t.sent) == 2
    assert_rules(t)


# ---------------------------------------------------------------------------
# What carries over from turn to turn
# ---------------------------------------------------------------------------

def test_review_counters_carry_over(turn):
    """A turn counts toward the memory and skill reviews; it never starts them over."""
    def prepare(agent):
        agent.valid_tool_names |= {"memory", "skill_manage"}
        agent._memory_store = MagicMock()
        agent._memory_nudge_interval = agent._skill_nudge_interval = 100
        agent._turns_since_memory, agent._iters_since_skill = 3, 5

    t = turn(call(command="ls"), say("Done."), prepare=prepare)
    assert t.agent._turns_since_memory == 4
    assert t.agent._iters_since_skill == 7  # two model calls


def test_memory_provider_hears_of_the_turn_before_it_is_asked(turn):
    """Providers such as Honcho decide by the turn number whether to refresh."""
    asked = []
    memory = MagicMock()
    memory.on_turn_start.side_effect = lambda number, message: asked.append(("start", number, message))
    memory.prefetch_all.side_effect = lambda query: asked.append(("prefetch", query)) or "likes tea"

    def prepare(agent):
        agent._memory_manager = memory
        agent._user_turn_count = 6

    t = turn(say("Done."), prepare=prepare)
    assert asked == [("start", 7, "Do the task"), ("prefetch", "Do the task")]
    assert "likes tea" in t.sent[0][-1]["content"]
    assert "likes tea" not in json.dumps(t.result["messages"])  # sent, not stored


def test_notice_and_plugin_text_reach_the_user(turn):
    """After the loop: an unsaved file edit is reported, then plugins see the reply."""
    seen = {}

    def hook(name, **kw):
        seen[name] = kw
        return ["shouted: " + kw["response_text"]] if name == "transform_llm_output" else []

    def fail_an_edit(agent):
        agent._turn_failed_file_mutations["/x/a.py"] = {"tool": "patch", "error_preview": "no match"}
        return say("All edited.")

    t = turn(fail_an_edit, prepare=lambda agent: setattr(agent, "_file_mutation_verifier_enabled", lambda: True),
             patches=(patch("janus_cli.plugins.invoke_hook", side_effect=hook),))
    reply = t.result["final_response"]
    assert reply.startswith("shouted: All edited.") and "/x/a.py" in reply
    assert t.result["response_transformed"] is True
    assert seen["post_llm_call"]["assistant_response"] == reply
    assert seen["on_session_end"]["completed"] is True
    assert seen["pre_llm_call"]["turn_id"] == seen["on_session_end"]["turn_id"]


# ---------------------------------------------------------------------------
# Reasoning that was cut off, and a crash between a call and its result
# ---------------------------------------------------------------------------

CUT_OFF = "<REASONING_SCRATCHPAD>half a thought"


def test_cut_off_reasoning_is_asked_again(turn):
    t = turn(call(command="ls"), say(CUT_OFF), say("Done."))
    assert t.result["final_response"] == "Done."
    assert t.sent[2] == t.sent[1]  # the broken reply is not kept
    assert_rules(t)


def test_cut_off_reasoning_ends_the_turn_the_third_time(turn):
    t = turn(call(command="ls"), *[say(CUT_OFF)] * 3, say("not asked for"))
    assert t.result["partial"] is True and t.result["completed"] is False
    assert "REASONING_SCRATCHPAD" in t.result["error"]
    assert len(t.sent) == 4
    assert_well_formed(t.result["messages"])


def test_crash_between_tool_calls_leaves_none_unanswered(turn):
    def prepare(agent):
        real = agent._execute_tool_calls

        def crash_once(assistant_message, messages, *args):
            agent._execute_tool_calls = real
            first = assistant_message.tool_calls[0]
            messages.append({"role": "tool", "tool_call_id": first.id, "content": "ok"})
            raise RuntimeError("lost the terminal")

        agent._execute_tool_calls = crash_once

    t = turn(calls(("terminal", {"command": "a"}), ("web_search", {"query": "b"})), say("Done."), prepare=prepare)
    assert t.result["final_response"] == "Done."
    assert "lost the terminal" in t.sent[1][-1]["content"]
    assert_rules(t)


# ---------------------------------------------------------------------------
# Ways out of a failed model call
# ---------------------------------------------------------------------------

RATE_LIMIT = _Refused("Rate limit reached, slow down", 429)
DOWN = RuntimeError("upstream timed out")


def _no_wait():
    return patch("agent.conversation_loop.jittered_backoff", return_value=0)


def _with_fallback(agent):
    """Give the agent one other provider; switching keeps the scripted client."""
    agent._fallback_chain, agent._fallback_index = [{"provider": "other", "model": "m2"}], 0

    def switch(*args, **kwargs):
        left = agent._fallback_index < len(agent._fallback_chain)
        agent._fallback_index += 1
        return left

    agent._try_activate_fallback = MagicMock(side_effect=switch)


def test_failing_call_is_tried_max_retries_times(turn):
    t = turn(call(command="ls"), *[DOWN] * 9, patches=(_no_wait(),),
             prepare=lambda agent: setattr(agent, "_api_max_retries", 4))
    assert t.result["failed"] is True
    assert len(t.sent) == 1 + 4


def test_rotated_credential_is_used_without_counting_a_retry(turn):
    def prepare(agent):
        agent._api_max_retries = 1
        agent._recover_with_credential_pool = MagicMock(return_value=(True, False))

    t = turn(call(command="ls"), RATE_LIMIT, say("Done."), prepare=prepare)
    assert t.result["final_response"] == "Done."
    assert t.sent[2] == t.sent[1]
    assert_rules(t)


def test_interrupt_while_handling_a_failed_call(turn):
    def prepare(agent):
        def stop(**kwargs):
            agent.interrupt("stop")
            return False, False

        agent._recover_with_credential_pool = stop

    t = turn(call(command="ls"), DOWN, say("not asked for"), prepare=prepare)
    assert t.result["interrupted"] is True and t.result["completed"] is False
    assert "handling API error" in t.result["final_response"]
    assert len(t.sent) == 2
    assert_rules(t)


@pytest.mark.parametrize("pool_may_recover, failures", [(False, 1), (True, 3)])
def test_rate_limit_switches_provider_at_once_unless_the_pool_may_recover(turn, pool_may_recover, failures):
    """The loop must ask through run_agent, where wrappers and tests patch it."""
    may_recover = patch("run_agent._pool_may_recover_from_rate_limit", return_value=pool_may_recover)

    def prepare(agent):
        _with_fallback(agent)
        agent._api_max_retries = 3

    t = turn(call(command="ls"), *[RATE_LIMIT] * failures, say("Done."),
             prepare=prepare, patches=(may_recover, _no_wait()))
    assert t.result["final_response"] == "Done."
    assert t.agent._try_activate_fallback.call_count == 1
    assert len(t.sent) == 1 + failures + 1
    assert_rules(t)


def test_refused_request_goes_to_the_other_provider(turn):
    t = turn(call(command="ls"), _BadRequest(), say("Done."), prepare=_with_fallback)
    assert t.result["final_response"] == "Done."
    assert t.agent._try_activate_fallback.call_count == 1
    assert_rules(t)


def test_connection_is_rebuilt_once_when_retries_run_out(turn):
    def prepare(agent):
        agent._api_max_retries = 2
        agent._try_recover_primary_transport = MagicMock(return_value=True)

    t = turn(call(command="ls"), DOWN, DOWN, say("Done."), prepare=prepare, patches=(_no_wait(),))
    assert t.result["final_response"] == "Done."
    assert_rules(t)

    t = turn(call(command="ls"), *[DOWN] * 9, prepare=prepare, patches=(_no_wait(),))
    assert t.result["failed"] is True
    assert t.agent._try_recover_primary_transport.call_count == 1
    assert len(t.sent) == 1 + 2 + 2
    assert_rules(t)
