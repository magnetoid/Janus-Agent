"""done_when: the commands that show delegated or planned work is done."""
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from agent import model_strengths, plan_mode, turn_result
from agent.evidence import TurnEvidence
from tools import delegate_tool as dt
from tools.plan_tool import propose_plan

CREDS = {"provider": None, "base_url": None, "api_key": None, "api_mode": None, "model": None}


@pytest.fixture
def delegate(monkeypatch):
    """Delegate to a child whose turn ends with ``verification``."""

    def go(verification=None, *, reply="did it", **args):
        child = MagicMock()
        child._credential_pool = None
        child._delegate_saved_tool_names = []
        child._delegate_worktree = None
        child.session_prompt_tokens = child.session_completion_tokens = 0
        child.run_conversation.return_value = {
            "final_response": reply, "completed": True, "api_calls": 1, "messages": [],
            "verification": verification or {"status": "unverified", "gaps": []},
        }
        parent = MagicMock(_delegate_depth=0, _active_children=[], _memory_manager=None, session_id="p")
        parent._active_children_lock = MagicMock()
        outcomes = []
        monkeypatch.setattr(dt, "_load_config", lambda: {})
        monkeypatch.setattr(dt, "_resolve_delegation_credentials", lambda *a: dict(CREDS))
        monkeypatch.setattr(dt, "_maybe_route_task_credentials",
                            lambda *a: (dict(CREDS), {"band": "simple", "model": "m"}))
        monkeypatch.setattr(dt, "_build_child_agent", lambda **kw: child)
        monkeypatch.setattr(model_strengths, "record_outcome", lambda *a, **kw: outcomes.append(a[2]))
        out = json.loads(dt.delegate_task(parent_agent=parent, **args))
        return SimpleNamespace(entry=out["results"][0], child=child, outcomes=outcomes,
                               prompt=child.run_conversation.call_args.kwargs["user_message"])

    return go


@pytest.mark.parametrize("args", [
    {"goal": "g", "done_when": ["pytest -q"]},
    {"tasks": [{"goal": "g", "done_when": ["pytest -q"]}]},
    {"tasks": [{"goal": "g"}], "done_when": ["pytest -q"]},
    {"goal": "g", "done_when": "pytest -q"},
])
def test_a_child_gets_its_criteria(delegate, args):
    run = delegate({"status": "pass"}, **args)
    (criterion,) = run.child._completion_criteria
    assert (criterion.text, criterion.source, criterion.command) == ("pytest -q", "parent", True)
    assert "pytest -q" in run.prompt


def test_done_when_optional_roundtrip(delegate):
    run = delegate(goal="g")
    assert run.prompt == "g"
    assert run.entry["status"] == "completed" and "verification" not in run.entry
    assert run.outcomes == [True]


@pytest.mark.parametrize("status, entry_status, learned", [
    ("pass", "completed", [True]), ("fail", "failed", [False]), ("blocked", "failed", []),
])
def test_a_childs_status_follows_its_verification(delegate, status, entry_status, learned):
    run = delegate({"status": status, "gaps": ["`pytest -q` has not passed"]}, goal="g", done_when=["pytest -q"])
    assert run.entry["status"] == entry_status
    assert run.entry["verification"]["status"] == status
    assert run.entry["summary"] == "did it"
    assert run.outcomes == learned
    if entry_status == "failed":
        assert "has not passed" in run.entry["error"]


def test_unverified_child_does_not_train_routing(delegate):
    run = delegate({"status": "unverified"}, goal="g", done_when=["pytest -q"])
    assert run.entry["status"] == "completed" and run.outcomes == []


def test_every_way_to_call_the_tool_passes_it_on():
    from run_agent import AIAgent

    agent = AIAgent.__new__(AIAgent)
    with patch("tools.delegate_tool.delegate_task") as called:
        agent._dispatch_delegate_task({"goal": "g", "done_when": ["x"]})
    assert called.call_args.kwargs["done_when"] == ["x"]


@pytest.mark.parametrize("code, status", [(0, "pass"), (1, "fail")])
def test_criteria_are_checked_with_the_gate_off(code, status):
    from agent.verifier import Criterion

    evidence = TurnEvidence()
    evidence.record("terminal", {"command": "make lint"}, json.dumps({"exit_code": code}), is_error=bool(code))
    agent = SimpleNamespace(session_id="s", _turn_evidence=evidence,
                            _completion_criteria=[Criterion("make lint", "parent", True)])
    result = turn_result.finalize_turn(agent, {"final_response": "Done.", "completed": True})
    assert result["verification"]["status"] == status
    assert result["verification"]["criteria_source"] == "parent"


def test_a_child_in_its_own_worktree_is_not_elsewhere(tmp_path):
    from agent.runtime_cwd import _SESSION_CWD, set_session_cwd

    evidence = TurnEvidence()
    token = set_session_cwd(str(tmp_path))
    try:
        evidence.record("terminal", {"command": "make lint", "workdir": str(tmp_path)},
                        json.dumps({"exit_code": 0}), is_error=False)
    finally:
        _SESSION_CWD.reset(token)
    assert evidence.passed("make lint")


# -- plans -----------------------------------------------------------------


def test_a_plans_criteria_apply_to_the_turn_that_approves_it():
    out = propose_plan(["a"], task_id="p", done_when=["pytest -q"])
    assert "pytest -q" in out
    assert plan_mode.load_plan("p") == ["a"]
    (criterion,) = plan_mode.take_criteria("p", "go")
    assert (criterion.text, criterion.source, criterion.command) == ("pytest -q", "agent", True)
    assert plan_mode.take_criteria("p", "go") == []


@pytest.mark.parametrize("reply", ["no, leave it", "what does step 2 do?", "go through step 2 again? I don't get it " * 3])
def test_an_unapproved_plan_sets_no_criteria(reply):
    propose_plan(["a"], task_id="p", done_when=["pytest -q"])
    assert plan_mode.take_criteria("p", reply) == []


def test_a_new_plan_replaces_the_criteria():
    propose_plan(["a"], task_id="p", done_when=["pytest -q"])
    propose_plan(["b"], task_id="p")
    assert plan_mode.take_criteria("p", "go") == []


def test_plans_stored_before_load():
    path = plan_mode._store_path("old")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('["a"]', encoding="utf-8")
    assert plan_mode.load_plan("old") == ["a"] and plan_mode.take_criteria("old", "go") == []


def _turn(session_id, task_id, message, act=lambda: None):
    """A turn of a conversation, up to what the model would do; the criteria it ran with."""
    from agent import conversation_loop

    agent = SimpleNamespace(session_id=session_id, _current_task_id=task_id, _completion_gate=None)
    found = []

    def inner(*_):
        found.extend(plan_mode.take_criteria(agent.session_id or task_id, message))
        act()
        return {"final_response": "ok", "completed": True}

    with patch.object(conversation_loop, "_run_conversation_inner", inner):
        conversation_loop.run_conversation(agent, message)
    return [c.text for c in found]


def test_a_plan_is_found_again_when_each_turn_has_its_own_task_id():
    assert _turn("s", "t1", "do it all", lambda: propose_plan(["a"], task_id="t1", done_when=["pytest -q"])) == []
    assert _turn("s", "t2", "go") == ["pytest -q"]
    assert _turn("s", "t3", "go") == []


def test_a_later_plan_without_criteria_replaces_them_across_task_ids():
    _turn("s", "t1", "plan", lambda: propose_plan(["a"], task_id="t1", done_when=["pytest -q"]))
    _turn("s", "t2", "another", lambda: propose_plan(["b"], task_id="t2"))
    assert _turn("s", "t3", "go") == []


def test_the_approving_turn_looks_its_criteria_up_by_session():
    from run_agent import AIAgent

    with (
        patch("run_agent.get_tool_definitions", return_value=[]),
        patch("run_agent.check_toolset_requirements", return_value={}),
        patch("run_agent.OpenAI"),
    ):
        agent = AIAgent(api_key="test-key-1234567890", base_url="https://openrouter.ai/api/v1",
                        quiet_mode=True, skip_context_files=True, skip_memory=True, max_iterations=3)
    agent.client = MagicMock()
    agent._cached_system_prompt = "You are helpful."
    agent.compression_enabled = False
    message = SimpleNamespace(content="Hi.", tool_calls=None, reasoning_content=None, reasoning=None)
    agent.client.chat.completions.create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason="stop")], model="m", usage=None)
    plan_mode.record_criteria(agent.session_id, ["pytest -q"])
    with patch.object(agent, "_persist_session"), patch("janus_cli.plugins.invoke_hook", return_value=[]):
        agent.run_conversation("go")
    assert [c.text for c in agent._completion_criteria] == ["pytest -q"]


def test_a_plan_follows_its_session_through_compression():
    from agent.conversation_compression import _carry_goal_to_new_session

    plan_mode.record_criteria("old", ["pytest -q"])
    _carry_goal_to_new_session(MagicMock(), "old", "new")
    assert [c.text for c in plan_mode.take_criteria("new", "go")] == ["pytest -q"]


def test_no_command_is_dropped(delegate):
    commands = [f"check {i}" for i in range(25)]
    run = delegate({"status": "pass"}, goal="g", done_when=commands)
    assert [c.text for c in run.child._completion_criteria] == commands
    propose_plan(["a"], task_id="many", done_when=commands)
    assert [c.text for c in plan_mode.take_criteria("many", "go")] == commands
