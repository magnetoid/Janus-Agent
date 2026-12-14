"""The completion gate in the real conversation loop."""
import copy
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from agent import verifier
from agent.completion_gate import PREFIX, CompletionGate, is_check_message
from agent.verifier import Verdict
from run_agent import AIAgent


def _tool(name):
    return {"type": "function", "function": {"name": name, "description": name,
                                             "parameters": {"type": "object", "properties": {}}}}


def _say(content):
    msg = SimpleNamespace(content=content, tool_calls=None, reasoning_content=None, reasoning=None)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason="stop")], model="m", usage=None)


def _call(name, **args):
    call = SimpleNamespace(id=f"c{id(args)}", type="function",
                           function=SimpleNamespace(name=name, arguments=json.dumps(args)))
    msg = SimpleNamespace(content="", tool_calls=[call], reasoning_content=None, reasoning=None)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason="tool_calls")], model="m", usage=None)


EDIT = lambda: _call("write_file", path="a.py", content="x")
TEST = lambda: _call("terminal", command="pytest")


@pytest.fixture
def run():
    """Run a turn: the model's scripted replies, and the exit codes of its terminal calls."""

    def go(*replies, codes=(), mode="enforce", max_iterations=20, prepare=None, history=None, **config):
        codes = iter(codes)

        def tool(name, args, *a, **kw):
            if name == "terminal":
                return json.dumps({"output": "", "exit_code": next(codes), "error": None})
            return json.dumps({"bytes_written": 1})

        with (
            patch("run_agent.get_tool_definitions",
                  return_value=[_tool(n) for n in ("write_file", "terminal", "propose_plan")]),
            patch("run_agent.check_toolset_requirements", return_value={}),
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
        statuses = []
        agent._emit_status = statuses.append
        if prepare:
            prepare(agent)
        gate = CompletionGate({"mode": mode, **config})
        with (
            patch.object(agent, "_save_trajectory"),
            patch.object(agent, "_cleanup_task_resources"),
            patch.object(CompletionGate, "from_config", return_value=gate),
            patch("run_agent.handle_function_call", side_effect=tool),
        ):
            result = agent.run_conversation("Fix the bug", conversation_history=history)
        return SimpleNamespace(result=result, sent=sent, statuses=statuses, agent=agent,
                               roles=[m["role"] for m in result["messages"]],
                               checks=[m for m in result["messages"] if is_check_message(m)])

    return go


FAILED_THEN_FIXED = dict(codes=[1, 0])


def _failed_then_fixed():
    return EDIT(), TEST(), _say("Done."), TEST(), _say("Fixed.")


def test_off_is_identical_and_calls_no_verifier(run, monkeypatch):
    monkeypatch.setattr(verifier, "verify", MagicMock(side_effect=AssertionError))
    turn = run(EDIT(), TEST(), _say("Done."), codes=[1], mode="off")
    assert turn.result["final_response"] == "Done."
    assert turn.result["verification"]["status"] == "unverified"
    assert not turn.checks and not turn.statuses


@pytest.mark.parametrize("mode", [None, False, "off", "nonsense", True])
def test_it_is_off_unless_turned_on(mode):
    from janus_cli.config import DEFAULT_CONFIG

    assert CompletionGate({"mode": mode}).mode == "off"
    assert CompletionGate(DEFAULT_CONFIG["completion"]).mode == "off"


def test_enforce_rejects_once_then_accepts_with_alternating_roles(run):
    turn = run(*_failed_then_fixed(), **FAILED_THEN_FIXED)
    assert turn.result["final_response"] == "Fixed."
    assert len(turn.checks) == 1 and "pytest" in turn.checks[0]["content"]
    assert turn.result["verification"]["rounds"] == 1
    assert turn.result["verification"]["status"] == "unverified"  # no gap left, but no criteria either
    assert turn.result["turn_exit_reason"].startswith("text_response")
    assert all(not (a == b == "user" or a == b == "assistant") for a, b in zip(turn.roles, turn.roles[1:]))


@pytest.mark.parametrize("rounds", [0, 1, 2])
def test_rounds_never_exceed_max_when_verifier_always_fails(run, rounds):
    turn = run(EDIT(), TEST(), *[_say(f"Done {i}.") for i in range(6)], codes=[1], max_verify_rounds=rounds)
    assert len(turn.checks) == rounds
    assert turn.result["final_response"] == f"Done {rounds}."
    assert turn.result["verification"]["status"] == "fail"


def test_round_consumes_iteration_budget(run):
    turn = run(*_failed_then_fixed(), **FAILED_THEN_FIXED)
    assert turn.result["api_calls"] == turn.agent.iteration_budget.used == 5


def test_running_out_of_budget_in_a_round_is_reported_as_that(run):
    turn = run(EDIT(), TEST(), _say("Done."), TEST(), TEST(), _say("Summary."), codes=[1, 1, 1], max_iterations=5)
    assert turn.result["turn_exit_reason"].startswith("max_iterations_reached")
    assert turn.result["final_response"] == "Summary."
    assert turn.result["completed"] is False


def _interrupted(agent):
    agent._interrupt_requested = True
    return InterruptedError()


def test_an_interrupted_round_leaves_no_check_behind(run):
    turn = run(EDIT(), TEST(), _say("Done."), _interrupted, codes=[1])
    assert turn.result["interrupted"] is True and turn.result["completed"] is False
    assert turn.result["final_response"] == "Done."
    assert not turn.checks and not any(is_check_message(m) for m in turn.agent._session_messages)


def test_a_round_the_model_never_answers_keeps_the_reply(run):
    turn = run(EDIT(), TEST(), _say("Done."), *[_say("")] * 12, codes=[1])
    assert turn.result["final_response"] == "Done."
    assert not turn.result["failed"] and not turn.checks
    assert turn.result["verification"]["status"] == "fail"


def test_a_steer_during_the_rejected_reply_reaches_the_check_message(run):
    def steered(agent):
        agent._pending_steer = "use the new API"
        return _say("Done.")

    turn = run(EDIT(), TEST(), steered, TEST(), _say("Fixed."), codes=[1, 0])
    for before, after in zip(turn.sent, turn.sent[1:]):
        assert after[:len(before)] == before
    assert "use the new API" in turn.checks[0]["content"]


def test_a_steer_after_the_check_was_sent_changes_nothing_already_sent(run):
    def steered(agent):
        agent._pending_steer = "use the new API"
        return _say("")

    turn = run(EDIT(), TEST(), _say("Done."), steered, TEST(), _say("Fixed."), codes=[1, 0])
    for before, after in zip(turn.sent, turn.sent[1:]):
        assert after[:len(before)] == before
    assert "use the new API" not in turn.checks[0]["content"]
    assert "use the new API" in json.dumps(turn.sent[-1])


def test_the_next_reply_starts_on_a_line_of_its_own(run):
    breaks = []

    def second(agent):
        breaks.append(agent._stream_needs_break)
        return _say("Expected.")

    def first(agent):
        agent._stream_needs_break = False
        return _say("Done.")

    run(EDIT(), TEST(), first, second, codes=[1])
    assert breaks == [True]


def test_compression_keeps_the_users_request_not_the_check():
    from agent.context_compressor import ContextCompressor

    messages = [{"role": "user", "content": "Fix the bug"}, {"role": "assistant", "content": "Done."},
                {"role": "user", "content": f"{PREFIX} gaps"}]
    assert ContextCompressor._find_last_user_message_idx(None, messages, 0) == 0


def test_no_round_is_started_without_budget_for_it(run):
    turn = run(EDIT(), TEST(), _say("Done."), codes=[1], max_iterations=3)
    assert turn.result["final_response"] == "Done."
    assert not turn.checks


def _during_verify(monkeypatch, act):
    real = verifier.verify

    def slow(**kw):
        act()
        return real(**kw)

    monkeypatch.setattr(verifier, "verify", slow)


def test_interrupt_during_verifier_ends_turn(run, monkeypatch):
    agents = []
    _during_verify(monkeypatch, lambda: setattr(agents[0], "_interrupt_requested", True))
    turn = run(*_failed_then_fixed(), prepare=agents.append, **FAILED_THEN_FIXED)
    assert turn.result["interrupted"] is True
    assert turn.result["final_response"] == "Done."
    assert turn.roles[-1] == "assistant"  # no check is left unanswered


def test_cost_cap_stops_round(run, monkeypatch):
    monkeypatch.setattr(verifier, "verify", lambda **kw: Verdict("fail", ["g"], "judge", "user", 2.0))
    turn = run(*_failed_then_fixed(), prepare=lambda a: setattr(a, "_session_cost_limit_usd_override", 1.0),
               **FAILED_THEN_FIXED)
    assert turn.result["estimated_cost_usd"] == 2.0
    assert turn.result["api_calls"] == 3
    assert turn.result["final_response"] == "Done." and turn.result["completed"] is False
    assert turn.roles[-1] == "assistant"


def test_advise_leaves_messages_and_response_untouched(run):
    plain = run(EDIT(), TEST(), _say("Done."), codes=[1], mode="off")
    turn = run(EDIT(), TEST(), _say("Done."), codes=[1], mode="advise")
    assert turn.roles == plain.roles
    assert turn.result["final_response"] == "Done."
    assert turn.result["verification"]["status"] == "fail"
    assert any("pytest" in status for status in turn.statuses)


def test_read_only_turn_not_gated(run):
    turn = run(TEST(), _say("The tests fail."), codes=[1])
    assert not turn.checks and turn.result["verification"]["status"] == "unverified"


def test_a_turn_that_ends_with_a_plan_to_approve_is_not_gated(run):
    turn = run(EDIT(), TEST(), _call("propose_plan", steps=["a"]), _say("OK?"), codes=[1])
    assert not turn.checks


def test_a_sub_agent_without_criteria_is_not_gated(run):
    turn = run(EDIT(), TEST(), _say("Done."), codes=[1], prepare=lambda a: setattr(a, "_delegate_depth", 1))
    assert not turn.checks


def test_a_broken_verifier_lets_the_turn_end(run, monkeypatch):
    monkeypatch.setattr(verifier, "verify", MagicMock(side_effect=RuntimeError("boom")))
    turn = run(EDIT(), TEST(), _say("Done."), codes=[1])
    assert turn.result["final_response"] == "Done."


def test_prefix_append_only_across_gate(run):
    turn = run(*_failed_then_fixed(), **FAILED_THEN_FIXED)
    for before, after in zip(turn.sent, turn.sent[1:]):
        assert after[:len(before)] == before


def test_gate_rows_not_counted_as_user_turns(run):
    history = [
        {"role": "user", "content": "a"}, {"role": "assistant", "content": "b"},
        {"role": "user", "content": f"{PREFIX} gaps"}, {"role": "assistant", "content": "c"},
    ]
    assert run(_say("Hi."), history=history).agent._user_turn_count == 2


def test_undo_and_the_tui_transcript_skip_the_gates_messages(tmp_path):
    from janus_state import SessionDB
    from tui_gateway.server import _history_to_messages

    check = f"{PREFIX} gaps"
    history = [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"},
               {"role": "user", "content": check}, {"role": "assistant", "content": "c"}]
    db = SessionDB(tmp_path / "s.db")
    try:
        db.create_session("s", source="cli")
        for message in history:
            db.append_message("s", message["role"], message["content"])
        assert [m["preview"] for m in db.list_recent_user_messages("s", limit=1)] == ["a"]
    finally:
        db.close()
    assert check not in json.dumps(_history_to_messages(history))


def test_cli_undo_takes_back_the_whole_turn():
    from cli import JanusCLI

    cli = JanusCLI.__new__(JanusCLI)
    cli._session_db, cli.session_id, cli.agent = None, None, None
    cli.conversation_history = [
        {"role": "user", "content": "a"}, {"role": "assistant", "content": "b"},
        {"role": "user", "content": f"{PREFIX} gaps"}, {"role": "assistant", "content": "c"},
    ]
    cli.undo_last(prefill=False)
    assert cli.conversation_history == []


def test_the_directorys_test_command_is_asked_for_before_done(run, monkeypatch):
    """``completion.done_when_from_env``: an edit alone is not done; the reply after the tests passed is."""
    from janus_constants import get_janus_home

    (get_janus_home() / "config.yaml").write_text("completion:\n  done_when_from_env: true\n", encoding="utf-8")
    monkeypatch.setattr("agent.environment_card.criterion", lambda: ("pytest", False))
    r = run(EDIT(), _say("Done."), TEST(), _say("Tested."), codes=[0])
    assert len(r.checks) == 1 and "`pytest`" in r.checks[0]["content"]
    assert r.result["final_response"] == "Tested."
    assert (r.result["verification"]["status"], r.result["verification"]["criteria_source"]) == ("pass", "agent")
