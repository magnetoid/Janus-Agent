"""Does sleep learning help? Practise on some tasks of a family, sleep, try the others.

For each family: its training tasks run one after another in one home, that
home sleeps once on their graded results, and the held-out tasks then run in
copies of it ("with") and in fresh homes ("without"). Both have the same config
and memory on, so the difference is what was learned. Every run is a real agent
run with real model calls.
"""
from __future__ import annotations

import dataclasses
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

# The same in both homes, so they differ only in what was learned.
SETTINGS = {
    "learning.track_outcomes": True,
    "learning.governor.trial_drafts": True,  # else nothing would ever use a new draft
    "sleep.learn_from_results": True,
}
_SLEEP_TIMEOUT_S = 1800.0


def families(specs: List[Any]) -> Dict[str, Dict[str, List[Any]]]:
    """The families that can be measured: with tasks to train on and tasks held out."""
    found: Dict[str, Dict[str, List[Any]]] = {}
    for spec in specs:
        if spec.family:
            kinds = found.setdefault(spec.family, {"train": [], "held_out": []})
            kinds["held_out" if spec.held_out else "train"].append(spec)
    return {name: kinds for name, kinds in sorted(found.items()) if kinds["train"] and kinds["held_out"]}


def run_count(found: Dict[str, Dict[str, List[Any]]], trials: int) -> int:
    return trials * sum(len(k["train"]) + 2 * len(k["held_out"]) for k in found.values())


def _attempt(spec: Any, home: Path) -> Dict[str, Any]:
    """Run one task in ``home`` and grade it: ``{passed, cost_usd, session_id, messages}``, or ``{error}``."""
    from agent.eval_worker import run_spec_isolated
    from agent.evals import _run_cost_usd, evaluate_checks, shipped_with_janus

    workspace = Path(tempfile.mkdtemp(prefix="janus-eval-ws-"))
    try:
        run = run_spec_isolated(dataclasses.replace(spec, use_memory=True), home=home, workspace=workspace)
        if run.get("failed"):
            return {"error": str(run.get("error") or "the agent run was aborted"), "cost_usd": _run_cost_usd(run)}
        checks = evaluate_checks(
            spec.checks, run.get("final_response") or "", run.get("messages") or [],
            workspace=run.get("workspace"), allow_commands=shipped_with_janus(spec), home=home)
        return {"passed": bool(checks) and all(c["passed"] for c in checks), "cost_usd": _run_cost_usd(run),
                "session_id": run.get("session_id") or f"train-{spec.name}", "messages": run.get("messages") or []}
    except Exception as exc:
        logger.warning("learning gain: %r errored: %s", spec.name, exc)
        return {"error": str(exc), "cost_usd": None}
    finally:
        shutil.rmtree(workspace, ignore_errors=True)


def _sleep_in(home: Path, runs: List[Dict[str, Any]]) -> Dict[str, Any]:
    """One sleep cycle over graded runs, in a process of its own whose home is ``home``."""
    from agent.eval_worker import codex_token_for

    payload = {"sessions": [{k: r[k] for k in ("session_id", "messages", "passed")} for r in runs],
               "codex_token": codex_token_for(home, "the sleep cycle")}
    with tempfile.TemporaryDirectory(prefix="janus-sleep-") as tmp:
        report = Path(tmp) / "report.json"
        subprocess.run(
            [sys.executable, "-c", "from agent.learning_gain import sleep_main; sleep_main()", str(report)],
            input=json.dumps(payload, default=str).encode("utf-8"), stdout=subprocess.DEVNULL,
            env={**os.environ, "JANUS_HOME": str(home)}, cwd=str(Path(__file__).resolve().parents[1]),
            timeout=_SLEEP_TIMEOUT_S, check=True)
        return json.loads(report.read_text(encoding="utf-8"))


def sleep_main() -> None:
    """The child side of ``_sleep_in``."""
    from agent import sleep, turn_result
    from tools.memory_tool import MemoryStore

    payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    if payload["codex_token"]:
        from janus_cli.auth import lend_codex_token

        lend_codex_token(payload["codex_token"])  # its home holds no sign-in
    sessions = payload["sessions"]
    for session in sessions:
        turn_result.record_grade(session["session_id"], session["passed"])
    store = MemoryStore()
    store.load_from_disk()
    report = sleep.run_sleep_cycle(
        store, sessions=[s["messages"] for s in sessions], session_ids=[s["session_id"] for s in sessions])
    Path(sys.argv[-1]).write_text(json.dumps(report, default=str), encoding="utf-8")


def measure(
    specs: List[Any], *, trials: int = 1, on_progress: Optional[Callable[[str], None]] = None,
    attempt: Callable[[Any, Path], Dict[str, Any]] = _attempt,
    sleep_in: Callable[[Path, List[Dict[str, Any]]], Dict[str, Any]] = _sleep_in,
) -> Dict[str, Any]:
    """``{families: {name: {without, with, gain, learned}}, cost_usd, errors}``.

    ``cost_usd`` is None when any run's cost is unknown. A run that errored counts
    as failed. Raises ValueError when no family can be measured.
    """
    from agent.eval_worker import prepare_home
    from janus_constants import get_janus_home

    found = families(specs)
    if not found:
        raise ValueError("no family has both tasks to train on and held-out tasks")
    say = on_progress or (lambda _msg: None)
    costs: List[Optional[float]] = []
    errors: List[str] = []
    out: Dict[str, Any] = {}

    def run(spec: Any, home: Path, what: str) -> Dict[str, Any]:
        say(f"{what}: {spec.name} ...")
        result = attempt(spec, home)
        costs.append(result.get("cost_usd"))
        if result.get("error"):
            errors.append(f"{spec.name}: {result['error']}")
        return result

    base = prepare_home(get_janus_home(), overrides=SETTINGS)
    homes: List[Path] = [base]

    def copy_of(home: Path) -> Path:
        parent = Path(tempfile.mkdtemp(prefix="janus-eval-home-"))
        homes.append(parent)
        shutil.copytree(home, parent / "home", symlinks=True)
        return parent / "home"

    try:
        for name, kinds in found.items():
            passes = {"without": 0, "with": 0}
            learned = {"facts": 0, "lessons": 0, "skill_drafts": 0}
            for _ in range(trials):
                home = copy_of(base)
                graded = [r for r in (run(s, home, f"{name}, training") for s in kinds["train"]) if "passed" in r]
                say(f"{name}: sleeping ...")
                try:
                    report = sleep_in(home, graded)
                    costs.append(report.get("cost_usd"))
                    learned["facts"] += int(report.get("graduated_facts") or 0)
                    learned["lessons"] += len(report.get("lessons") or []) + len(report.get("contrast_lessons") or [])
                    learned["skill_drafts"] += int(report.get("graduated_skills") or 0)
                    if report.get("error"):
                        errors.append(f"sleep: {report['error']}")
                except Exception as exc:
                    costs.append(None)
                    errors.append(f"sleep: {exc}")
                for spec in kinds["held_out"]:
                    for arm, start in (("without", base), ("with", home)):
                        passes[arm] += run(spec, copy_of(start), f"{name}, {arm} learning").get("passed") is True
            total = trials * len(kinds["held_out"])
            rates = {arm: round(n / total, 4) for arm, n in passes.items()}
            out[name] = {**rates, "gain": round(rates["with"] - rates["without"], 4), "runs": total, "learned": learned}
    finally:
        for made in homes:
            shutil.rmtree(made, ignore_errors=True)
    known = [c for c in costs if c is not None]
    return {"families": out, "cost_usd": round(sum(known), 6) if len(known) == len(costs) else None, "errors": errors}
