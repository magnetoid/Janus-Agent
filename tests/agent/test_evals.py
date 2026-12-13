"""Tests for agent/evals.py — eval spec loading, checks, and the runner."""

import json

import pytest

from agent.evals import (
    EvalSpec,
    evaluate_checks,
    evals_dir,
    load_eval_specs,
    results_dir,
    run_evals,
    scaffold_example,
)


def _spec(**overrides):
    base = dict(
        name="t",
        prompt="say hi",
        checks=[{"type": "contains", "value": "hi"}],
    )
    base.update(overrides)
    return EvalSpec(**base)


class TestLoadSpecs:
    def test_single_spec_file(self, tmp_path):
        f = tmp_path / "one.yaml"
        f.write_text(
            "name: greet\nprompt: say hi\nchecks:\n  - type: contains\n    value: hi\n",
            encoding="utf-8",
        )
        specs = load_eval_specs(f)
        assert len(specs) == 1
        assert specs[0].name == "greet"
        assert specs[0].source_file == str(f)

    def test_evals_list_and_directory_scan(self, tmp_path):
        (tmp_path / "a.yaml").write_text(
            "evals:\n"
            "  - name: one\n    prompt: p1\n    checks: [{type: contains, value: x}]\n"
            "  - name: two\n    prompt: p2\n    checks: [{type: regex, value: y}]\n",
            encoding="utf-8",
        )
        (tmp_path / "b.yml").write_text(
            "name: three\nprompt: p3\nchecks: [{type: min_length, value: 1}]\n",
            encoding="utf-8",
        )
        specs = load_eval_specs(tmp_path)
        assert {s.name for s in specs} == {"one", "two", "three"}

    def test_missing_path_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            load_eval_specs(tmp_path / "nope")

    def test_invalid_check_type_rejected(self, tmp_path):
        f = tmp_path / "bad.yaml"
        f.write_text(
            "name: bad\nprompt: p\nchecks: [{type: llm_vibes, value: x}]\n",
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="llm_vibes"):
            load_eval_specs(f)

    def test_missing_fields_rejected(self, tmp_path):
        f = tmp_path / "bad.yaml"
        f.write_text("name: bad\nchecks: [{type: contains, value: x}]\n", encoding="utf-8")
        with pytest.raises(ValueError, match="prompt"):
            load_eval_specs(f)

    def test_duplicate_names_rejected(self, tmp_path):
        f = tmp_path / "dup.yaml"
        f.write_text(
            "evals:\n"
            "  - name: same\n    prompt: p\n    checks: [{type: contains, value: x}]\n"
            "  - name: same\n    prompt: p\n    checks: [{type: contains, value: x}]\n",
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="duplicate"):
            load_eval_specs(f)

    def test_default_dir_is_profile_aware(self):
        # evals_dir derives from get_janus_home(), which tests isolate
        assert "evals" in str(evals_dir())


class TestEvaluateChecks:
    def test_contains_case_insensitive_default(self):
        out = evaluate_checks([{"type": "contains", "value": "PyTest"}], "we use pytest")
        assert out[0]["passed"] is True

    def test_contains_case_sensitive_opt_in(self):
        out = evaluate_checks(
            [{"type": "contains", "value": "PyTest", "case_sensitive": True}],
            "we use pytest",
        )
        assert out[0]["passed"] is False
        assert out[0]["detail"]

    def test_not_contains(self):
        out = evaluate_checks([{"type": "not_contains", "value": "error"}], "all good")
        assert out[0]["passed"] is True

    def test_regex(self):
        out = evaluate_checks([{"type": "regex", "value": r"\d+ passed"}], "12 passed")
        assert out[0]["passed"] is True

    def test_length_bounds(self):
        out = evaluate_checks(
            [{"type": "min_length", "value": 3}, {"type": "max_length", "value": 5}],
            "abcd",
        )
        assert all(c["passed"] for c in out)

    def test_tool_called_and_not_called(self):
        messages = [
            {"role": "user", "content": "q"},
            {
                "role": "assistant",
                "tool_calls": [
                    {"id": "1", "function": {"name": "web_search", "arguments": "{}"}}
                ],
            },
        ]
        out = evaluate_checks(
            [
                {"type": "tool_called", "value": "web_search"},
                {"type": "tool_not_called", "value": "terminal"},
                {"type": "tool_called", "value": "terminal"},
            ],
            "answer",
            messages,
        )
        assert out[0]["passed"] is True
        assert out[1]["passed"] is True
        assert out[2]["passed"] is False

    def test_bad_check_never_raises(self):
        out = evaluate_checks([{"type": "regex", "value": "("}], "text")
        assert out[0]["passed"] is False
        assert "error" in out[0]["detail"]


class TestRunEvals:
    def test_runner_injection_and_summary(self):
        specs = [
            _spec(name="pass-one"),
            _spec(name="fail-one", checks=[{"type": "contains", "value": "absent"}]),
        ]

        def fake_runner(spec):
            return {"final_response": "hi there", "messages": []}

        summary = run_evals(specs, agent_runner=fake_runner, save_results=False)
        assert summary["total"] == 2
        assert summary["passed"] == 1
        assert summary["failed"] == 1
        by_name = {r["name"]: r for r in summary["results"]}
        assert by_name["pass-one"]["passed"] is True
        assert by_name["fail-one"]["passed"] is False

    def test_runner_exception_marks_failed_and_continues(self):
        calls = []

        def flaky_runner(spec):
            calls.append(spec.name)
            if spec.name == "boom":
                raise RuntimeError("provider down")
            return {"final_response": "hi", "messages": []}

        specs = [_spec(name="boom"), _spec(name="ok")]
        summary = run_evals(specs, agent_runner=flaky_runner, save_results=False)
        assert calls == ["boom", "ok"]
        by_name = {r["name"]: r for r in summary["results"]}
        assert by_name["boom"]["passed"] is False
        assert "provider down" in by_name["boom"]["error"]
        assert by_name["ok"]["passed"] is True

    def test_shaped_score_penalizes_tool_thrashing(self):
        # Two passing evals, but one reached its pass through a failed tool call.
        # The pass count is unchanged; the shaped score is docked for the thrash.
        clean = [{"role": "tool", "content": "ok result"}]
        thrash = [{"role": "tool", "content": '{"error": "boom"}'},
                  {"role": "tool", "content": "ok result"}]

        def runner(spec):
            msgs = thrash if spec.name == "noisy" else clean
            return {"final_response": "hi there", "messages": msgs}

        specs = [_spec(name="clean"), _spec(name="noisy")]
        summary = run_evals(specs, agent_runner=runner, save_results=False)
        # Pass/fail accounting is untouched — the regression gate still sees 2/2.
        assert summary["total"] == 2 and summary["passed"] == 2
        by_name = {r["name"]: r for r in summary["results"]}
        assert by_name["clean"]["reward"] == 1.0
        # tfr = 1 failed / 2 tool results = 0.5 → reward = 1 - 0.5*0.5 = 0.75
        assert by_name["noisy"]["reward"] == 0.75
        # shaped_score is the mean shaped reward, strictly below the 1.0 pass rate.
        assert summary["shaped_score"] == 0.875
        assert summary["shaped_score"] < summary["passed"] / summary["total"]

    def test_shaped_score_equals_pass_rate_without_tool_noise(self):
        # No tool results anywhere → shaped score reduces to the pass rate, so
        # existing callers see no behavior change.
        specs = [_spec(name="a"), _spec(name="b",
                 checks=[{"type": "contains", "value": "absent"}])]
        summary = run_evals(
            specs, agent_runner=lambda s: {"final_response": "hi there", "messages": []},
            save_results=False)
        assert summary["shaped_score"] == round(summary["passed"] / summary["total"], 4)

    def test_results_saved_as_jsonl(self):
        summary = run_evals(
            [_spec(name="saved")],
            agent_runner=lambda s: {"final_response": "hi", "messages": []},
        )
        path = summary.get("results_path")
        assert path
        lines = [json.loads(l) for l in open(path, encoding="utf-8") if l.strip()]
        assert lines[0]["name"] == "saved"
        assert str(results_dir()) in path


class TestScaffold:
    def test_scaffold_creates_loadable_spec(self):
        path = scaffold_example()
        specs = load_eval_specs(path)
        assert specs[0].name == "example-arithmetic"
        # idempotent without force
        assert scaffold_example() == path

    def test_starter_suite_all_load(self):
        from agent.evals import STARTER_SPECS, scaffold_starters

        written = scaffold_starters()
        assert len(written) == len(STARTER_SPECS)
        specs = load_eval_specs(evals_dir())
        names = {s.name for s in specs}
        assert "dialectic-frame-dependent-flags" in names
        assert "dialectic-frame-stable-does-not-flag" in names
        assert "instruction-following-brevity" in names
        # every starter spec passes full validation (checks well-formed)
        for s in specs:
            assert s.checks

    def test_starter_rerun_never_clobbers_edits(self):
        from agent.evals import scaffold_starters

        scaffold_starters()
        edited = evals_dir() / "basics.yaml"
        edited.write_text(
            "name: mine\nprompt: p\nchecks: [{type: contains, value: x}]\n",
            encoding="utf-8",
        )
        assert scaffold_starters() == []  # nothing rewritten
        assert "mine" in edited.read_text(encoding="utf-8")

    def test_dialectic_pair_targets_moa_toolset(self):
        from agent.evals import scaffold_starters

        scaffold_starters()
        specs = load_eval_specs(evals_dir() / "dialectic-validation.yaml")
        for s in specs:
            assert s.toolsets == ["moa"]
            assert any(
                c["type"] == "tool_called" and c["value"] == "deliberate"
                for c in s.checks
            )


def _run(**fields):
    """A run_conversation-shaped result: an answer the agent stopped on itself."""
    base = {"final_response": "hi there", "messages": [], "completed": True}
    base.update(fields)
    return base


_FAILING = [{"type": "contains", "value": "absent"}]


class TestCostAndFalseDone:
    def test_rows_carry_cost_tokens_calls_and_minutes(self):
        run = _run(estimated_cost_usd=0.0123, cost_status="estimated", input_tokens=1200,
                   output_tokens=300, cache_read_tokens=800, api_calls=4)
        summary = run_evals([_spec(est_minutes=15)], agent_runner=lambda s: run, save_results=False)
        row = summary["results"][0]
        assert row["cost_usd"] == 0.0123
        assert (row["input_tokens"], row["output_tokens"], row["cache_read_tokens"]) == (1200, 300, 800)
        assert row["api_calls"] == 4
        assert row["est_minutes"] == 15
        assert row["claimed_done"] is True

    def test_unpriced_run_has_unknown_cost_not_zero(self):
        run = _run(estimated_cost_usd=0.0, cost_status="unknown")
        row = run_evals([_spec()], agent_runner=lambda s: run, save_results=False)["results"][0]
        assert row["cost_usd"] is None

    def test_false_done_counts_only_claimed_done_rows(self):
        specs = [_spec(name="ok"), _spec(name="wrong", checks=_FAILING),
                 _spec(name="budget", checks=_FAILING), _spec(name="boom")]

        def runner(spec):
            if spec.name == "boom":
                raise RuntimeError("provider down")
            if spec.name == "budget":  # the harness stopped it; the agent never said done
                return _run(completed=False, final_response="partial work")
            return _run()

        summary = run_evals(specs, agent_runner=runner, save_results=False)
        by = {r["name"]: r for r in summary["results"]}
        assert [by[n]["claimed_done"] for n in ("ok", "wrong", "budget", "boom")] == [True, True, False, False]
        # Of the two runs that said they were done, one failed its checks.
        assert summary["false_done_rate"] == 0.5

    def test_only_the_model_ending_its_turn_counts_as_a_claim(self):
        specs = [_spec(name="answered", checks=_FAILING), _spec(name="halted", checks=_FAILING)]
        runs = {
            "answered": _run(turn_exit_reason="text_response(finish_reason=stop)"),
            # The tool guardrail stopped the run and wrote the closing message.
            "halted": _run(turn_exit_reason="guardrail_halt",
                           final_response="Stopped after repeated tool failures."),
        }
        summary = run_evals(specs, agent_runner=lambda s: runs[s.name], save_results=False)
        by = {r["name"]: r for r in summary["results"]}
        assert by["answered"]["claimed_done"] is True
        assert by["halted"]["claimed_done"] is False
        assert summary["false_done_rate"] == 1.0

    @pytest.mark.parametrize("reply, claimed", [
        ("The token is missing.\n\nSTATUS: BLOCKED: no release token", False),
        ("STATUS: BLOCKED\n", False),
        # Only the closing line reports the status.
        ("Not STATUS: BLOCKED any more.\nSTATUS: DONE", True),
        ("STATUS: BLOCKED: no token\nFound it after all.\nSTATUS: DONE", True),
    ])
    def test_a_reply_that_reports_being_blocked_is_not_a_claim(self, reply, claimed):
        run = _run(turn_exit_reason="text_response(finish_reason=stop)", final_response=reply)
        row = run_evals([_spec(checks=_FAILING)], agent_runner=lambda s: run, save_results=False)["results"][0]
        assert row["claimed_done"] is claimed

    def test_false_done_rate_none_when_no_run_claimed_done(self):
        summary = run_evals([_spec()], agent_runner=lambda s: _run(completed=False), save_results=False)
        assert summary["false_done_rate"] is None

    def test_cost_per_pass_includes_the_spend_on_failed_runs(self):
        specs = [_spec(name="p1"), _spec(name="p2"), _spec(name="f", checks=_FAILING)]
        costs = {"p1": 0.10, "p2": 0.20, "f": 0.30}
        summary = run_evals(
            specs,
            agent_runner=lambda s: _run(estimated_cost_usd=costs[s.name], cost_status="actual"),
            save_results=False,
        )
        assert summary["cost_usd"] == pytest.approx(0.60)
        assert summary["cost_per_pass"] == pytest.approx(0.30)
        assert summary["cost_unknown_runs"] == 0

    def test_cost_per_pass_none_when_nothing_passes(self):
        summary = run_evals(
            [_spec(checks=_FAILING)],
            agent_runner=lambda s: _run(estimated_cost_usd=0.5, cost_status="actual"),
            save_results=False,
        )
        assert summary["cost_usd"] == pytest.approx(0.5)
        assert summary["cost_per_pass"] is None

    def test_rows_tolerate_runner_without_cost_fields(self):
        summary = run_evals(
            [_spec()], agent_runner=lambda s: {"final_response": "hi", "messages": []}, save_results=False
        )
        row = summary["results"][0]
        assert row["passed"] is True
        assert row["cost_usd"] is None and row["input_tokens"] is None and row["api_calls"] is None
        # No completion flag: an answer counts as the agent saying it was done.
        assert row["claimed_done"] is True
        assert summary["cost_usd"] is None and summary["cost_per_pass"] is None
        assert summary["cost_unknown_runs"] == 1

    def test_answer_kept_from_a_housekeeping_turn_is_a_claim(self):
        # The model wrote its answer beside a todo or memory call, then sent an
        # empty reply; the loop keeps the earlier answer as the final one.
        run = _run(turn_exit_reason="fallback_prior_turn_content")
        row = run_evals([_spec(checks=_FAILING)], agent_runner=lambda s: run, save_results=False)["results"][0]
        assert row["claimed_done"] is True

    def test_recovered_partial_stream_is_not_a_claim(self):
        # The stream broke off mid-answer; the harness kept what had arrived.
        run = _run(turn_exit_reason="partial_stream_recovery")
        row = run_evals([_spec(checks=_FAILING)], agent_runner=lambda s: run, save_results=False)["results"][0]
        assert row["claimed_done"] is False

    def test_subscription_route_cost_is_unknown_not_free(self):
        run = _run(estimated_cost_usd=0.0, cost_status="included")
        row = run_evals([_spec()], agent_runner=lambda s: run, save_results=False)["results"][0]
        assert row["cost_usd"] is None
        assert row["cost_status"] == "included"

    def test_any_unpriced_call_makes_the_run_cost_unknown(self):
        # The last call was priced and an earlier one was not, so the total
        # covers only part of the spend.
        run = _run(estimated_cost_usd=0.01, cost_status="estimated", cost_unpriced_calls=1)
        summary = run_evals([_spec()], agent_runner=lambda s: run, save_results=False)
        assert summary["results"][0]["cost_usd"] is None
        assert summary["cost_unknown_runs"] == 1


# ---------------------------------------------------------------------------
# Follow-up turns, fixture and grader (plan step 0.3)
# ---------------------------------------------------------------------------

def _spec_file(path, **fields):
    import yaml

    raw = {"name": "s", "prompt": "p", "checks": [{"type": "contains", "value": "x"}], **fields}
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return path


def _fake_agents(cost_status="estimated"):
    """A factory standing in for AIAgent, and the list of agents it made.

    Each turn appends the user's message and a reply to the history it was
    given. Tokens and cost add up over an agent's life, as AIAgent's do;
    api_calls counts one turn.
    """
    agents = []

    class Agent:
        def __init__(self):
            self.turns = []
            self.ended_with = None
            self.agents_when_ended = None
            agents.append(self)

        def shutdown_memory_provider(self, messages=None):
            self.ended_with = messages
            self.agents_when_ended = len(agents)

        def run_conversation(self, prompt, system_message=None, conversation_history=None):
            history = list(conversation_history or [])
            self.turns.append((prompt, history))
            n = len(self.turns)
            return {
                "final_response": f"re: {prompt}",
                "messages": history + [
                    {"role": "user", "content": prompt},
                    {"role": "assistant", "content": f"re: {prompt}"},
                ],
                "api_calls": 2,
                "input_tokens": 100 * n,
                "output_tokens": 10 * n,
                "cache_read_tokens": 0,
                "estimated_cost_usd": round(0.01 * n, 4),
                "cost_status": cost_status,
                "cost_unpriced_calls": 0,
                "turn_exit_reason": "text_response(finish_reason=stop)",
                "completed": True,
            }

    return agents, (lambda spec: Agent())


class TestFollowups:
    def test_followups_continue_the_same_history(self):
        from agent.evals import _run_spec_turns

        agents, make = _fake_agents()
        spec = _spec(followups=[{"prompt": "second", "new_session": False}])
        run = _run_spec_turns(spec, make)

        assert len(agents) == 1
        assert [m["content"] for m in agents[0].turns[1][1]] == ["say hi", "re: say hi"]
        assert run["final_response"] == "re: second"
        assert [m["content"] for m in run["messages"]] == ["say hi", "re: say hi", "second", "re: second"]

    def test_new_session_followup_starts_a_fresh_agent(self):
        from agent.evals import _run_spec_turns

        agents, make = _fake_agents()
        spec = _spec(followups=[{"prompt": "next day", "new_session": True}])
        run = _run_spec_turns(spec, make)

        assert len(agents) == 2
        assert agents[1].turns == [("next day", [])]
        # Both sessions' messages, in order.
        assert [m["content"] for m in run["messages"]] == ["say hi", "re: say hi", "next day", "re: next day"]

    def test_new_session_followup_ends_the_previous_session_first(self):
        # Memory providers save what a session taught them when it ends, so the
        # next session can recall it only if the first one ended before it.
        from agent.evals import _run_spec_turns

        agents, make = _fake_agents()
        spec = _spec(followups=[
            {"prompt": "more", "new_session": False},
            {"prompt": "next day", "new_session": True},
        ])
        _run_spec_turns(spec, make)

        first = agents[0]
        assert [m["content"] for m in first.ended_with] == ["say hi", "re: say hi", "more", "re: more"]
        assert first.agents_when_ended == 1  # before the next agent was made

    def test_followup_run_adds_up_calls_tokens_and_cost(self):
        from agent.evals import _run_spec_turns

        agents, make = _fake_agents()
        spec = _spec(followups=[
            {"prompt": "two", "new_session": False},
            {"prompt": "three", "new_session": True},
        ])
        run = _run_spec_turns(spec, make)

        assert run["api_calls"] == 6  # three turns
        assert run["input_tokens"] == 200 + 100  # two sessions: two turns, then one
        assert run["estimated_cost_usd"] == pytest.approx(0.02 + 0.01)
        row = run_evals([_spec()], agent_runner=lambda s: run, save_results=False)["results"][0]
        assert row["cost_usd"] == pytest.approx(0.03)

    def test_a_spec_without_followups_returns_its_one_turn(self):
        from agent.evals import _run_spec_turns

        agents, make = _fake_agents()
        run = _run_spec_turns(_spec(), make)
        assert len(agents) == 1
        assert run["api_calls"] == 2 and run["input_tokens"] == 100
        assert run["final_response"] == "re: say hi"

    def test_followup_cost_is_unknown_when_a_session_was_not_priced(self):
        from agent.evals import _run_spec_turns

        priced, make_priced = _fake_agents()
        unpriced, make_unpriced = _fake_agents(cost_status="included")
        makers = iter([make_unpriced, make_priced])
        spec = _spec(followups=[{"prompt": "later", "new_session": True}])
        run = _run_spec_turns(spec, lambda s: next(makers)(s))

        row = run_evals([_spec()], agent_runner=lambda s: run, save_results=False)["results"][0]
        assert row["cost_usd"] is None


class TestFollowupAndTaskDirSpecs:
    def test_followups_load_as_turns(self, tmp_path):
        f = _spec_file(tmp_path / "s.yaml", followups=[
            "and then?",
            {"prompt": "a day later", "new_session": True},
        ])
        spec = load_eval_specs(f)[0]
        assert spec.followups == [
            {"prompt": "and then?", "new_session": False},
            {"prompt": "a day later", "new_session": True},
        ]

    def test_spec_without_followups_has_none(self, tmp_path):
        spec = load_eval_specs(_spec_file(tmp_path / "s.yaml"))[0]
        assert spec.followups == [] and spec.fixture is None and spec.grader is None

    @pytest.mark.parametrize("bad", [
        "just text",
        [""],
        [{"new_session": True}],
        [{"prompt": "x", "new_session": "yes"}],
        [3],
    ])
    def test_malformed_followups_rejected(self, tmp_path, bad):
        with pytest.raises(ValueError):
            load_eval_specs(_spec_file(tmp_path / "s.yaml", followups=bad))

    def test_fixture_and_grader_resolve_beside_the_spec(self, tmp_path):
        (tmp_path / "fixture").mkdir()
        (tmp_path / "grader").mkdir()
        spec = load_eval_specs(_spec_file(tmp_path / "task.yaml", fixture="fixture", grader="grader"))[0]
        assert spec.fixture == str((tmp_path / "fixture").resolve())
        assert spec.grader == str((tmp_path / "grader").resolve())

    @pytest.mark.parametrize("key", ["fixture", "grader"])
    @pytest.mark.parametrize("path", ["../elsewhere", "/etc", "missing", "file.txt", 3])
    def test_fixture_and_grader_must_be_directories_beside_the_spec(self, tmp_path, key, path):
        task = tmp_path / "task"
        task.mkdir()
        (tmp_path / "elsewhere").mkdir()
        (task / "file.txt").write_text("x", encoding="utf-8")
        with pytest.raises(ValueError):
            load_eval_specs(_spec_file(task / "task.yaml", **{key: path}))

    def test_grader_inside_the_fixture_is_rejected(self, tmp_path):
        # The fixture is copied in before the agent starts, so a grader inside
        # it would be in the workspace during the run.
        (tmp_path / "fixture" / "grader").mkdir(parents=True)
        with pytest.raises(ValueError, match="inside the fixture"):
            load_eval_specs(_spec_file(tmp_path / "task.yaml", fixture="fixture", grader="fixture/grader"))


def _task_folder(root, name, **fields):
    """``root/name/task.yaml`` with a fixture that holds a YAML file of its own."""
    task = root / name
    (task / "fixture").mkdir(parents=True)
    # Not a spec: parsing it as one would fail for want of a name and prompt.
    (task / "fixture" / "config.yaml").write_text("port: 8437\n", encoding="utf-8")
    return _spec_file(task / "task.yaml", name=name, fixture="fixture", **fields)


class TestTaskFolders:
    def test_task_folders_load_beside_flat_specs(self, tmp_path):
        _spec_file(tmp_path / "flat.yaml", name="flat")
        _task_folder(tmp_path / "tasks", "one")
        _task_folder(tmp_path / "tasks" / "group", "two")

        names = [s.name for s in load_eval_specs(tmp_path)]

        assert sorted(names) == ["flat", "one", "two"]

    def test_only_task_yaml_is_a_spec_below_the_top(self, tmp_path):
        (tmp_path / "notes").mkdir()
        (tmp_path / "notes" / "todo.yaml").write_text("- not a spec\n", encoding="utf-8")
        _spec_file(tmp_path / "flat.yaml", name="flat")

        assert [s.name for s in load_eval_specs(tmp_path)] == ["flat"]

    def test_hidden_folders_are_skipped(self, tmp_path):
        # .drafts holds evals a model drafted from transcripts; they wait for review.
        drafts = tmp_path / ".drafts"
        drafts.mkdir()
        _spec_file(drafts / "drafted.yaml", name="drafted")
        _task_folder(drafts, "drafted-task")
        _spec_file(tmp_path / "flat.yaml", name="flat")

        assert [s.name for s in load_eval_specs(tmp_path)] == ["flat"]

    def test_a_task_folder_loads_on_its_own(self, tmp_path):
        _task_folder(tmp_path, "solo")

        specs = load_eval_specs(tmp_path / "solo")

        assert [s.name for s in specs] == ["solo"]

    def test_task_folders_are_not_searched_inside(self, tmp_path):
        outer = _task_folder(tmp_path, "outer").parent
        _task_folder(outer / "fixture", "inner")  # a task the agent works on, say

        assert [s.name for s in load_eval_specs(tmp_path)] == ["outer"]


class TestFamilyHeldOutIsolated:
    def test_defaults(self, tmp_path):
        spec = load_eval_specs(_spec_file(tmp_path / "s.yaml"))[0]
        assert (spec.family, spec.held_out, spec.isolated) == (None, False, False)

    def test_fields_load(self, tmp_path):
        f = _spec_file(tmp_path / "s.yaml", family="memory", held_out=True, isolated=True)
        spec = load_eval_specs(f)[0]
        assert (spec.family, spec.held_out, spec.isolated) == ("memory", True, True)

    def test_a_spec_with_a_fixture_or_grader_is_isolated(self, tmp_path):
        spec = load_eval_specs(_task_folder(tmp_path, "t"))[0]
        assert spec.isolated is True

    def test_a_task_folder_cannot_opt_out_of_isolation(self, tmp_path):
        with pytest.raises(ValueError, match="isolated"):
            load_eval_specs(_task_folder(tmp_path, "t", isolated=False))

    @pytest.mark.parametrize("fields", [
        {"family": ""},
        {"family": 3},
        {"held_out": "yes"},
        {"isolated": 1},
    ])
    def test_malformed_values_are_rejected(self, tmp_path, fields):
        with pytest.raises(ValueError):
            load_eval_specs(_spec_file(tmp_path / "s.yaml", **fields))


@pytest.mark.parametrize("configured, expected", [
    ("high", {"enabled": True, "effort": "high"}),
    ("none", {"enabled": False}),
    ("", None),
])
def test_eval_agent_thinks_as_hard_as_the_configured_agent(monkeypatch, configured, expected):
    """The gateway, cron and the CLI read agent.reasoning_effort; so must an eval."""
    import run_agent
    from agent import evals as evals_mod
    from janus_constants import get_janus_home

    home = get_janus_home()
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.yaml").write_text(f"agent:\n  reasoning_effort: '{configured}'\n", encoding="utf-8")
    seen = {}
    monkeypatch.setattr(run_agent, "AIAgent", lambda **kw: seen.update(kw))
    evals_mod._make_eval_agent(EvalSpec(name="t", prompt="p", checks=[], model="m"))
    assert seen["reasoning_config"] == expected
