"""Runs a compiled tool's cases. Janus owns this file; the tool's writer does not.

Stand-alone and stdlib-only: it is copied into each proposal bundle and run
inside Docker as ``python -I compile_harness.py cases`` (no network, bundle
mounted read-only), or on the host as ``... live <home>`` when a person opens
the proposal. It prints one JSON object on stdout.

``cases`` checks, for every entry of ``cases.json``
(``{"evidence": {...}, "expected": "<verdict>"}``):
- the tool returns the expected verdict;
- the expected verdict is pinned: it is one of the tool's ``VERDICTS`` and the
  tool has at least two, so no other verdict would also pass;
- the verdict depends on the evidence: emptying at least one top-level field
  changes it (or makes the tool fail).
The suite also needs at least two distinct expected verdicts.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent


def _load_tool():
    spec = importlib.util.spec_from_file_location("compiled_tool", HERE / "tool.py")
    if spec is None or spec.loader is None:
        raise SystemExit("tool.py cannot be loaded")
    module = importlib.util.module_from_spec(spec)
    sys.modules["compiled_tool"] = module  # dataclasses look their module up here
    spec.loader.exec_module(module)
    return module


def _verdict(tool, evidence) -> str:
    try:
        convert = getattr(tool, "evidence_from_dict", None)
        ev = convert(evidence) if convert else evidence
        return str(tool.assess(ev)["verdict"])
    except Exception as exc:  # a crash is an answer too: it is not the expected verdict
        return f"error: {type(exc).__name__}: {exc}"


def _emptied(value):
    if isinstance(value, list):
        return []
    if isinstance(value, dict):
        return {}
    return None


def _sensitive(tool, evidence, got: str) -> bool:
    if not isinstance(evidence, dict):
        return False
    for key in evidence:
        changed = dict(evidence)
        changed[key] = _emptied(evidence[key])
        if _verdict(tool, changed) != got:
            return True
    return False


def check_cases(tool, cases) -> dict:
    verdicts = tuple(getattr(tool, "VERDICTS", ()) or ())
    report: dict[str, Any] = {"cases": [], "pinned": [], "sensitive": [], "ok": False}
    for i, case in enumerate(cases):
        expected = str(case.get("expected", ""))
        evidence = case.get("evidence")
        got = _verdict(tool, evidence)
        report["cases"].append({"i": i, "expected": expected, "got": got, "ok": got == expected})
        report["pinned"].append({"i": i, "ok": expected in verdicts and len(verdicts) >= 2})
        report["sensitive"].append({"i": i, "ok": _sensitive(tool, evidence, got)})
    distinct = {c["expected"] for c in report["cases"]}
    report["ok"] = bool(cases) and len(distinct) >= 2 and all(
        r["ok"] for part in ("cases", "pinned", "sensitive") for r in report[part])
    return report


def main(argv) -> int:
    mode = argv[1] if len(argv) > 1 else "cases"
    noise = io.StringIO()
    with contextlib.redirect_stdout(noise):
        tool = _load_tool()
        if mode == "live":
            home = Path(argv[2]) if len(argv) > 2 else Path.home() / ".janus"
            result = tool.assess(tool.gather(home))
        else:
            cases = json.loads((HERE / "cases.json").read_text(encoding="utf-8"))
            if not isinstance(cases, list):
                raise SystemExit("cases.json must be a list")
            result = check_cases(tool, cases)
    print(json.dumps(result, indent=2, default=str, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
