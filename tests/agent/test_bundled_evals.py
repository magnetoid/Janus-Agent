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
                "max_length", "tool_called", "tool_not_called"}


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
    # Bundled specs must not opt into live memory/context — the isolated
    # eval home has neither, and promotion comparisons need hermetic runs.
    for s in specs:
        assert not s.use_memory, f"{s.name} sets use_memory"
        assert not s.use_context_files, f"{s.name} sets use_context_files"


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
