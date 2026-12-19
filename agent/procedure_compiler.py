"""Procedure compiler, phase 1: sleep turns the gateway check into a tested tool proposal.

Pipeline (design: docs/superpowers/specs/2026-12-19-procedure-compiler-design.md):
real gateway snapshots → the sleep model drafts ``tool.py`` and labels the
snapshots → security scan + read-only capability check → cases and mutations
run in Docker by a harness Janus owns → a bundle under
``$JANUS_HOME/learning/compile/`` and a ``self_improve`` proposal of kind
``tool`` that points at it. Nothing is installed or applied in phase 1; a
person tries the tool once with ``janus self-improve show <id>``.

Everything that can stop the step without spending (flag, a pending or freshly
rejected proposal, self-improvement off, no sandbox, too little evidence) is
checked before the model call.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from agent import self_improve as si
from agent.compile_checks import (GATEWAY_CAPS, SandboxUnavailable, capability_findings,
                                  docker_probe, docker_runner, run_cases, scan_findings)
from agent.compile_evidence import gateway_snapshots
from agent.compile_writer import write_tool

logger = logging.getLogger(__name__)

NAME = "gateway-health"
TARGET = f"plugins/compiled-{NAME}"
SKILL = Path("skills") / "autonomous-ai-agents" / "janus-gateway-operations" / "SKILL.md"
REPLACES = ("skill `autonomous-ai-agents/janus-gateway-operations`, sections 1 "
            "(\"Silent Telegram\") and 3d (live health)")
_RECENT_REJECTION = timedelta(days=30)


def enabled() -> bool:
    try:
        from agent.feature_flags import flag_enabled
        return flag_enabled("learning", "compile.enabled", default=False)
    except Exception:
        return False


def _sandbox() -> str:
    try:
        from agent.feature_flags import _config_value
        return str(_config_value("learning", "compile.sandbox") or "docker").strip().lower()
    except Exception:
        return "docker"


def _blocked_by_archive(target: str) -> Optional[str]:
    now = datetime.now(timezone.utc)
    for rec in si.load_archive():
        if rec.get("kind") != "tool" or rec.get("target") != target:
            continue
        status = rec.get("status")
        if status in ("proposed", "evaluated", "approved"):
            return f"proposal {rec.get('id')} is pending"
        if status == "rejected":
            try:
                # updated_at is set when the status changes; ts is when it was proposed.
                ts = datetime.fromisoformat(str(rec.get("updated_at") or rec.get("ts")))
                ts = ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            if now - ts < _RECENT_REJECTION:
                return f"proposal {rec.get('id')} was rejected less than 30 days ago"
    return None


def _result(proposed: Optional[str] = None, rejected: Optional[str] = None,
            bundle: Optional[Path] = None) -> Dict[str, Any]:
    return {"proposed": proposed, "rejected": rejected, "bundle": str(bundle) if bundle else None}


def _write_bundle(home: Path, files: Dict[str, str]) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    bundle = home / "learning" / "compile" / f"{stamp}-{NAME}"
    suffix = 1
    while bundle.exists():
        suffix += 1
        bundle = bundle.with_name(f"{stamp}-{NAME}-{suffix}")
    bundle.mkdir(parents=True)
    for name, text in files.items():
        (bundle / name).write_text(text, encoding="utf-8")
    return bundle


def _reject(bundle: Path, why: str, checks: Dict[str, Any]) -> Dict[str, Any]:
    (bundle / "checks.json").write_text(json.dumps(checks, indent=1), encoding="utf-8")
    (bundle / "REJECTED.md").write_text(f"# Rejected: {NAME}\n\n{why}\n", encoding="utf-8")
    logger.info("procedure compiler: rejected %s: %s", bundle.name, why)
    return _result(rejected=why, bundle=bundle)


def _review(pid: str, bundle: Path, report: Dict[str, Any]) -> str:
    counts: Dict[str, int] = {}
    for c in report.get("cases", []):
        counts[c["expected"]] = counts.get(c["expected"], 0) + 1
    per = ", ".join(f"{v} {k}" for k, v in sorted(counts.items()))
    cases = json.loads((bundle / "cases.json").read_text(encoding="utf-8"))
    held = sum(1 for c in cases if c.get("held_out"))
    note = (bundle / "skill_note.md").read_text(encoding="utf-8").strip()
    return "\n".join([
        f"# Proposed tool: {NAME.replace('-', '_')} — replaces the gateway health check",
        "",
        f"**Replaces:** {REPLACES}.",
        f"**Verdicts it can return:** {', '.join(sorted(counts))} (see tool.py VERDICTS).",
        "**What it never does:** restart, kill, send, or write anything; it only reads "
        "logs, the process list and the local API health URL (checked before its tests ran).",
        f"**Tests:** {len(report.get('cases', []))} cases from real gateway logs ({per}); "
        f"{held} of them were held out from the writer and labelled by a separate call that "
        "never saw the tool. All passed, every expected verdict is pinned, and each depends "
        "on its evidence. Run in Docker with no network; the tool never saw the cases.",
        "",
        "**The skill would shrink to:**",
        "",
        *[f"> {line}" for line in note.splitlines()],
        "",
        f"To try it once on this Mac: `janus self-improve show {pid}`. Janus runs the tool's "
        "declared commands and URLs itself, then runs the tool in a macOS sandbox with no "
        "network and no file writes.",
        "Applying it is not possible yet (phase 2).",
        "",
    ])


def compile_gateway_check(*, llm_caller: Callable[..., Any], home: Optional[Path] = None,
                          runner: Callable[..., Any] = docker_runner,
                          probe: Callable[[], None] = docker_probe) -> Dict[str, Any]:
    """Run the phase-1 pipeline once (at most two model calls). Returns {"proposed", "rejected", "bundle"}."""
    if not enabled():
        return _result(rejected="disabled")
    blocked = _blocked_by_archive(TARGET)
    if blocked:
        return _result(rejected=blocked)
    if not si.enabled():
        return _result(rejected="self-improvement is off (learning.self_improve.enabled)")
    if _sandbox() != "docker":
        return _result(rejected=f"no sandbox for tests (learning.compile.sandbox={_sandbox()})")
    try:
        probe()
    except SandboxUnavailable as exc:
        return _result(rejected=f"sandbox unavailable: {exc}")
    if home is None:
        from janus_constants import get_janus_home
        home = get_janus_home()
    snapshots: List[Dict[str, Any]] = gateway_snapshots(home)
    if len(snapshots) < 3:
        return _result(rejected=f"not enough evidence ({len(snapshots)} gateway snapshots)")
    skill_path = home / SKILL
    skill_text = skill_path.read_text(encoding="utf-8") if skill_path.is_file() else ""

    files, why = write_tool(snapshots, skill_text, llm_caller=llm_caller, caps=GATEWAY_CAPS)
    if files is None:
        return _result(rejected=why)
    bundle = _write_bundle(home, files)
    checks: Dict[str, Any] = {"capability": capability_findings(files["tool.py"], GATEWAY_CAPS)}
    if checks["capability"]:
        return _reject(bundle, "capability check: " + "; ".join(checks["capability"][:5]), checks)
    checks["scan"] = scan_findings(bundle)
    if checks["scan"]:
        return _reject(bundle, "security scan: " + "; ".join(checks["scan"][:5]), checks)
    try:
        checks["cases"] = report = run_cases(bundle, runner=runner)
    except SandboxUnavailable as exc:
        return _reject(bundle, f"sandbox unavailable: {exc}", checks)
    if not report.get("ok"):
        failed = [c for c in report.get("cases", []) if not c.get("ok")]
        why = report.get("error") or (
            f"{len(failed)} case(s) failed, e.g. expected {failed[0]['expected']}, got {failed[0]['got']}"
            if failed else "cases are not pinned, not evidence-dependent, or show one verdict only")
        return _reject(bundle, why, checks)
    (bundle / "checks.json").write_text(json.dumps(checks, indent=1), encoding="utf-8")
    rec = si.propose("tool", TARGET, str(bundle),
                     rationale=f"Compiled {NAME}: replaces {REPLACES}")
    if rec is None:
        return _reject(bundle, "the proposal archive refused the proposal", checks)
    (bundle / "REVIEW.md").write_text(_review(rec["id"], bundle, report), encoding="utf-8")
    logger.info("procedure compiler: proposed %s (%s)", rec["id"], bundle.name)
    return _result(proposed=rec["id"], bundle=bundle)
