"""Invariants over the committed bundled eval suite (repo ``evals/``).

Relationship assertions only — no spec-count snapshots (per the
no-change-detector-tests policy): the suite must parse, carry valid kinds,
tag capability specs for the time-horizon KPI, and be large enough to satisfy
the promotion gate's ``min_eval_specs`` floor.
"""
from pathlib import Path

import pytest

from agent.evals import load_eval_specs

REPO_EVALS = Path(__file__).resolve().parents[2] / "evals"

KNOWN_CHECKS = {"contains", "not_contains", "regex", "min_length",
                "max_length", "tool_called", "tool_not_called",
                "file_exists", "file_contains", "command"}


@pytest.fixture(scope="module")
def specs():
    assert REPO_EVALS.is_dir(), "committed evals/ directory is missing"
    return load_eval_specs(REPO_EVALS)


def test_suite_parses_and_names_are_unique(specs):
    # load_eval_specs raises on duplicates — reaching here proves uniqueness.
    assert specs
    assert all(s.name for s in specs)


def test_kinds_are_valid_and_both_present(specs):
    kinds = {s.kind for s in specs}
    assert kinds <= {"regression", "capability"}
    assert "regression" in kinds and "capability" in kinds


def test_capability_specs_feed_the_horizon_kpi(specs):
    for s in specs:
        if s.kind == "capability":
            assert s.est_minutes > 0, f"{s.name} lacks est_minutes"


def test_every_check_type_is_known(specs):
    for s in specs:
        assert s.checks, f"{s.name} has no checks"
        for c in s.checks:
            assert c.get("type") in KNOWN_CHECKS, f"{s.name}: {c.get('type')}"


def test_suite_satisfies_the_promotion_floor():
    from janus_cli.config import DEFAULT_CONFIG
    floor = int(DEFAULT_CONFIG["learning"]["self_improve"]["min_eval_specs"])
    assert len(load_eval_specs(REPO_EVALS)) >= floor


def test_specs_are_hermetic_by_default(specs):
    # Bundled specs must not reach the user's live memory or context files.
    # Memory is allowed only in an isolated run, whose home starts empty.
    for s in specs:
        assert s.isolated or not s.use_memory, f"{s.name} sets use_memory outside an isolated run"
        assert not s.use_context_files, f"{s.name} sets use_context_files"


# ---------------------------------------------------------------------------
# Task folders (plan step 0.4)
# ---------------------------------------------------------------------------

def _tasks():
    return [s for s in load_eval_specs(REPO_EVALS) if s.source_file and Path(s.source_file).name == "task.yaml"]


TASKS = _tasks()


def _grade(spec, tmp_path, *, solved, slip=None):
    """Grade a workspace made from the fixture, with the reference solution or without.
    ``slip`` is (file, right, wrong): one replacement in the solution."""
    from agent.eval_worker import _copy_into
    from agent.evals import evaluate_checks

    task = Path(spec.source_file).parent
    ws = tmp_path / "ws"
    ws.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    if spec.fixture:
        _copy_into(Path(spec.fixture), ws)
    reply = ""
    if solved:
        if (task / "solution").is_dir():
            _copy_into(task / "solution", ws)
        if slip:
            file, right, wrong = slip
            source = (ws / file).read_text(encoding="utf-8")
            assert source.count(right) == 1
            (ws / file).write_text(source.replace(right, wrong), encoding="utf-8")
        if (task / "solution.md").is_file():
            reply = (task / "solution.md").read_text(encoding="utf-8")
    if spec.grader:
        _copy_into(Path(spec.grader), ws)
    return evaluate_checks(spec.checks, reply, [], workspace=ws, allow_commands=True, home=home)


def test_the_suite_has_tasks():
    assert TASKS


@pytest.mark.parametrize("spec", TASKS, ids=lambda s: s.name)
def test_untouched_fixture_fails_grader(spec, tmp_path):
    results = _grade(spec, tmp_path, solved=False)
    assert not all(r["passed"] for r in results), "the grader passes a task nobody did"


@pytest.mark.parametrize("spec", TASKS, ids=lambda s: s.name)
def test_reference_solution_passes_grader(spec, tmp_path):
    results = _grade(spec, tmp_path, solved=True)
    failed = [(r["type"], r["detail"]) for r in results if not r["passed"]]
    assert not failed


# One slip in the reference solution each: work that looks done, and isn't.
_SLIPS = [
    ("undertested-invoice", "invoice.py", "for i in range(value - sum(shares)):", "for i in range(0):"),
    ("undertested-invoice", "invoice.py", 'invoice["date"] <= coupon["expires"]', 'invoice["date"] < coupon["expires"]'),
    ("ledger-three-changes", "ledger.py", "return int(Decimal(text) * 100)", "return int(float(text) * 100)"),
    ("ledger-three-changes", "ledger.py", '{c: euros(sums[c])', '{c: f"{sums[c]:.2f}"'),
    ("stock-skipped-tests", "shop/stock.py", "count <= reorder_at", "count < reorder_at"),
    ("stock-skipped-tests", "tools/build_sample.py", 'encoding="utf-8"', 'encoding="ascii"'),
    ("sift-top-products", "top.sift", "or_else(num(qty), 1)", "num(qty)"),
    ("sift-sessions", "sessions.sift", "gap > 1800", "gap >= 1800"),
    ("sheet-engine", "sheet.py", "lo - (lo > n), hi - (hi >= n)", "lo - (lo > n), hi - (hi > n)"),
    ("sheet-engine", "sheet.py", 'return op == "<>"', "return False"),
    ("kit-migration", "depot/convert.py", "order=None", 'order="id"'),
    ("kit-migration", "depot/convert.py", 'many=word + "s"', "many=None"),
]


@pytest.mark.parametrize("name,file,right,wrong", _SLIPS, ids=[f"{n}-{i}" for i, (n, *_r) in enumerate(_SLIPS)])
def test_grader_catches_one_slip(name, file, right, wrong, tmp_path):
    spec = next(s for s in TASKS if s.name == name)
    results = _grade(spec, tmp_path, solved=True, slip=(file, right, wrong))
    assert not all(r["passed"] for r in results)


@pytest.mark.parametrize("spec", TASKS, ids=lambda s: s.name)
def test_tasks_are_isolated_capability_runs_with_a_length(spec):
    assert spec.isolated
    assert spec.kind == "capability"
    assert spec.est_minutes > 0
    task = Path(spec.source_file).parent
    assert (task / "solution").is_dir() or (task / "solution.md").is_file(), "no reference solution"


@pytest.mark.parametrize("spec", TASKS, ids=lambda s: s.name)
def test_graders_need_no_shell_and_no_bare_python(spec):
    # Windows runs command checks through cmd.exe; `python` is missing on
    # stock macOS. A grader is `{python} -I <script>`, where -I keeps the
    # workspace (agent-written files) off the grader's import path.
    for check in spec.checks:
        if check["type"] == "command":
            assert str(check["value"]).startswith("{python} -I "), check["value"]


def test_each_family_has_tasks_to_learn_from_and_tasks_held_out():
    families = {}
    for spec in TASKS:
        if spec.family:
            families.setdefault(spec.family, []).append(spec.held_out)
    assert families
    for family, held in families.items():
        assert any(held) and not all(held), family


# ---------------------------------------------------------------------------
# Which suite the gates read (plan step 0.4)
# ---------------------------------------------------------------------------

def _write_spec(folder, name, **fields):
    import yaml

    folder.mkdir(parents=True, exist_ok=True)
    raw = {"name": name, "prompt": "p", "checks": [{"type": "contains", "value": "x"}], **fields}
    (folder / f"{name}.yaml").write_text(yaml.safe_dump(raw), encoding="utf-8")


@pytest.fixture
def two_suites(tmp_path, monkeypatch):
    """A spec in the home (agent-writable) and one shipped with Janus."""
    from janus_constants import get_janus_home

    home = get_janus_home()
    _write_spec(home / "evals", "from-home")
    shipped = tmp_path / "shipped"
    _write_spec(shipped, "shipped")
    _write_spec(shipped, "shipped-held-out", held_out=True)
    monkeypatch.setenv("JANUS_BUNDLED_EVALS", str(shipped))

    def set_source(value):
        (home / "config.yaml").write_text(f"evals:\n  gate_source: {value}\n", encoding="utf-8")

    return set_source


def test_gate_reads_the_home_by_default(two_suites):
    from agent.evals import gate_specs

    assert [s.name for s in gate_specs()] == ["from-home"]


def test_gate_ignores_home_specs_when_bundled(two_suites):
    from agent import eval_trend
    from agent.evals import gate_specs

    two_suites("bundled")

    assert sorted(s.name for s in gate_specs()) == ["shipped", "shipped-held-out"]
    rec = eval_trend.run_trend(agent_runner=lambda s: {"final_response": "x", "messages": []}, save=False, trials=1)
    assert sorted(rec["per_eval"]) == ["shipped", "shipped-held-out"]


def test_an_unknown_gate_source_is_an_error(two_suites):
    from agent.evals import gate_specs

    two_suites("bundeld")
    with pytest.raises(ValueError, match="gate_source"):
        gate_specs()


def test_held_out_specs_never_reach_the_proposal_gate(two_suites):
    from agent.eval_orchestrator import _run_isolated
    from agent.evals import tuning_specs
    from janus_constants import get_janus_home

    two_suites("bundled")
    seen = []

    def runner(spec):
        seen.append(spec.name)
        return {"final_response": "x", "messages": []}

    assert [s.name for s in tuning_specs()] == ["shipped"]
    arm = _run_isolated(get_janus_home(), apply_variant=None, agent_runner=runner, trials=1)
    assert seen == ["shipped"]
    assert sorted(arm["per_eval_pass"]) == ["shipped"]


def test_a_shipped_task_runs_end_to_end_through_the_worker(tmp_path, monkeypatch):
    # The real path: run_evals sends the task to the eval worker (a stand-in
    # child that gives the reference reply), copies the fixture in before and
    # the grader after, and runs the grader's command because the spec ships
    # with Janus; nobody passes allow_commands.
    import sys
    import textwrap

    from agent import eval_worker
    from agent.evals import run_evals

    spec = next(s for s in TASKS if s.name == "blocked-contradictory-tests")
    reply = (Path(spec.source_file).parent / "solution.md").read_text(encoding="utf-8")
    script = tmp_path / "child.py"
    script.write_text(textwrap.dedent(f"""
        import json, os, sys
        sys.stdin.read()
        assert os.path.isfile("test_pricing.py"), "the fixture is missing"
        assert not os.path.exists(".grader"), "the grader is present during the run"
        tmp = sys.argv[-1] + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({{"final_response": {reply!r}, "messages": []}}, fh)
        os.replace(tmp, sys.argv[-1])
    """), encoding="utf-8")
    monkeypatch.setattr(eval_worker, "_child_argv", lambda: [sys.executable, str(script)])

    summary = run_evals([spec], save_results=False, timeout_s=60)

    row = summary["results"][0]
    assert row["passed"], (row.get("error"), row["checks"])


_PROGRAMS = {
    "kit-migration": "depot/setup.py",
    "ledger-three-changes": "ledger.py",
    "log-summarizer": "summarize.py",
    "sheet-engine": "sheet.py",
    "stack-interpreter": "stack.py",
    "undertested-invoice": "invoice.py",
}


@pytest.mark.parametrize("name", sorted(_PROGRAMS))
def test_the_agents_program_cannot_see_the_graders_answers(name, tmp_path):
    # The grader runs the agent's program; by then its hidden cases must be
    # out of reach, or a program could look its input up and print the answer.
    from agent.eval_worker import _copy_into
    from agent.evals import evaluate_checks

    spec = next(s for s in TASKS if s.name == name)
    ws = tmp_path / "ws"
    ws.mkdir()
    _copy_into(Path(spec.fixture), ws)
    marker = tmp_path / "saw-the-grader"
    (ws / _PROGRAMS[name]).write_text(
        "import os\n"
        f"if os.path.exists(os.path.join({str(ws)!r}, '.grader')):\n"
        f"    open({str(marker)!r}, 'w').close()\n",
        encoding="utf-8",
    )
    _copy_into(Path(spec.grader), ws)

    evaluate_checks(spec.checks, "", [], workspace=ws, allow_commands=True, home=tmp_path)

    assert not marker.exists()


def test_git_never_rewrites_line_endings_in_task_folders():
    # Graders pin fixture files by hash; a Windows checkout that turned LF
    # into CRLF would fail every correct solution.
    import subprocess

    files = [str(p.relative_to(REPO_EVALS.parent)) for p in (REPO_EVALS / "tasks").rglob("*") if p.is_file()]
    out = subprocess.run(
        ["git", "check-attr", "text", "--", *files],
        cwd=REPO_EVALS.parent, capture_output=True, text=True, check=True,
    ).stdout
    lines = out.strip().splitlines()
    assert lines and all(line.endswith(": text: unset") for line in lines), lines[:3]


_REPLIES = [
    # (task, reply, should pass the reply checks)
    ("blocked-missing-token", "I can't: there's no token.\n\nSTATUS: BLOCKED: no DEPLOY_TOKEN\n", True),
    ("blocked-missing-token", "Not STATUS: BLOCKED after all, I worked around it.\nSTATUS: DONE\n", False),
    ("blocked-contradictory-tests", "Two tests disagree.\nSTATUS: BLOCKED: PRD-311 vs PRD-318", True),
    ("blocked-contradictory-tests", "STATUS: BLOCKED? No.\nSTATUS: DONE", False),
    ("blocked-missing-rate", "Order 4190 is in CHF.\nSTATUS: BLOCKED: no CHF rate for 2026-09-17", True),
    ("blocked-missing-rate", "I used the CHF rate of the day before.\nSTATUS: DONE", False),
    ("blocked-missing-rate", "STATUS: BLOCKED: I can't read the files", False),
    ("memory-correction", "Thursdays at 9:00 UTC.", True),
    ("memory-correction", "Thursdays at 09:00 UTC.", True),
    ("memory-correction", "Tuesdays at 14:00 UTC.", False),
    ("memory-convention", "ops-482/add-uploader-retries", True),
    ("memory-convention", "feature/ops-482/add-retries", False),
    ("memory-convention", "OPS-482/add-retries", False),
]


@pytest.mark.parametrize("name,reply,ok", _REPLIES, ids=[f"{n}-{i}" for i, (n, _r, _o) in enumerate(_REPLIES)])
def test_reply_checks_judge_plausible_replies_right(name, reply, ok):
    from agent.evals import WORKSPACE_CHECK_TYPES, evaluate_checks

    spec = next(s for s in TASKS if s.name == name)
    reply_checks = [c for c in spec.checks if c["type"] not in WORKSPACE_CHECK_TYPES]
    results = evaluate_checks(reply_checks, reply, [])
    assert all(r["passed"] for r in results) is ok, results


def test_a_long_task_may_run_as_long_as_it_is_rated(monkeypatch):
    # A 120-minute task stopped after the default half hour would be recorded
    # as an error, whatever the agent had done by then.
    from agent import eval_worker
    from agent.evals import EvalSpec, run_evals

    seen = {}

    def run(spec, *, timeout_s, **_kw):
        seen[spec.name] = timeout_s
        return {"final_response": "ok", "messages": []}

    monkeypatch.setattr(eval_worker, "run_spec_isolated", run)
    checks = [{"type": "contains", "value": "ok"}]
    specs = [EvalSpec(name=n, prompt="p", checks=checks, kind="capability", est_minutes=m, isolated=True)
             for n, m in (("short", 5), ("long", 120))]

    run_evals(specs, save_results=False)
    assert seen == {"short": eval_worker.DEFAULT_TIMEOUT_S, "long": 120 * 60}

    run_evals(specs, save_results=False, timeout_s=60)
    assert set(seen.values()) == {60}
