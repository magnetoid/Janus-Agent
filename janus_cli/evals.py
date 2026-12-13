"""CLI subcommand: `janus evals <subcommand>`.

Thin shell around agent/evals.py. Lists specs, scaffolds an example,
runs the suite, and shows the latest results.

This module intentionally has no side effects at import time — main.py wires
the argparse subparsers on demand.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Optional


def _resolve_path(args) -> Optional[Path]:
    if getattr(args, "bundled", False):
        from agent.evals import bundled_evals_dir

        return bundled_evals_dir()
    raw = getattr(args, "path", None)
    return Path(raw) if raw else None


def _add_path_arguments(parser: argparse.ArgumentParser) -> None:
    where = parser.add_mutually_exclusive_group()
    where.add_argument(
        "path", nargs="?", default=None,
        help="Spec file or directory (default: $JANUS_HOME/evals/)",
    )
    where.add_argument(
        "--bundled", action="store_true",
        help="The specs and task folders that ship with Janus",
    )


def _cmd_list(args) -> int:
    from agent.evals import evals_dir, load_eval_specs

    try:
        specs = load_eval_specs(_resolve_path(args))
    except FileNotFoundError:
        print(
            f"evals: no specs found (looked in {_resolve_path(args) or evals_dir()}).\n"
            "Create one with `janus evals init`."
        )
        return 1
    except ValueError as exc:
        print(f"evals: bad spec — {exc}", file=sys.stderr)
        return 2

    if not specs:
        print("evals: no specs found. Create one with `janus evals init`.")
        return 1
    print(f"{len(specs)} eval(s):")
    for spec in specs:
        print(f"  {spec.name:40s} checks={len(spec.checks)}  ({spec.source_file})")
    return 0


def _cmd_init(args) -> int:
    from agent.evals import evals_dir, scaffold_starters

    written = scaffold_starters(force=bool(getattr(args, "force", False)))
    try:
        from tools.evals_sync import sync_evals

        synced = sync_evals(quiet=True)
        seeded = synced.get("copied", []) + synced.get("updated", [])
        if seeded:
            print(f"evals: seeded {len(seeded)} bundled spec file(s):")
            for name in seeded:
                print(f"  {evals_dir() / name}")
    except Exception:
        pass
    if written:
        print(f"evals: wrote {len(written)} starter spec(s):")
        for path in written:
            print(f"  {path}")
    else:
        print(f"evals: starter specs already present in {evals_dir()} (use --force to rewrite)")
    print("Edit them, then run `janus evals run`.")
    print("The dialectic pair needs the moa toolset: janus evals run --filter dialectic")
    return 0


def _false_done_and_cost_lines(summary) -> list[str]:
    """How often "done" was false, and what a pass cost."""
    rows = summary.get("results") or []
    claimed = [r for r in rows if r.get("claimed_done")]
    if claimed:
        wrong = sum(1 for r in claimed if not r.get("passed"))
        done_line = (
            f"false-done: {wrong} of {len(claimed)} runs that said they were done "
            f"failed their checks ({wrong / len(claimed):.0%})"
        )
    else:
        done_line = "false-done: no run said it was done"
    cost = summary.get("cost_usd")
    if cost is None:
        return [done_line, "cost: unknown (no run was fully priced)"]
    per_pass = summary.get("cost_per_pass")
    cost_line = f"cost: ${cost:.4f} total, " + (
        f"${per_pass:.4f} per pass" if per_pass is not None else "no passes"
    )
    unknown = summary.get("cost_unknown_runs") or 0
    if unknown:
        cost_line += f" (cost unknown for {unknown} run{'s' if unknown != 1 else ''})"
    return [done_line, cost_line]


def _cmd_run(args) -> int:
    from agent.evals import load_eval_specs, run_evals

    try:
        specs = load_eval_specs(_resolve_path(args))
    except FileNotFoundError:
        print("evals: no specs found. Create one with `janus evals init`.")
        return 1
    except ValueError as exc:
        print(f"evals: bad spec — {exc}", file=sys.stderr)
        return 2

    name_filter = getattr(args, "filter", None)
    if name_filter:
        specs = [s for s in specs if name_filter in s.name]
        if not specs:
            print(f"evals: no spec matches filter {name_filter!r}")
            return 1

    model = getattr(args, "model", None)
    provider = getattr(args, "provider", None)
    for spec in specs:
        if model:
            spec.model = model
        if provider:
            spec.provider = provider

    print(f"running {len(specs)} eval(s)...")
    summary = run_evals(specs, on_progress=print)

    print(f"\n{summary['passed']}/{summary['total']} passed")
    for line in _false_done_and_cost_lines(summary):
        print(line)
    for r in summary["results"]:
        if r["passed"]:
            continue
        print(f"\nFAIL {r['name']}" + (f" — error: {r['error']}" if r["error"] else ""))
        for c in r["checks"]:
            if not c["passed"]:
                print(f"  ✗ {c['type']}: {c['detail']}")
    if summary.get("results_path"):
        print(f"\nresults saved: {summary['results_path']}")
    return 0 if summary["failed"] == 0 else 1


def _cmd_results(args) -> int:
    from agent.evals import results_dir

    out_dir = results_dir()
    files = sorted(out_dir.glob("*.jsonl")) if out_dir.exists() else []
    if not files:
        print("evals: no saved results yet — run `janus evals run` first")
        return 1
    latest = files[-1]
    print(f"latest results ({latest.name}):")
    passed = failed = 0
    for line in latest.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        ok = r.get("passed")
        passed += 1 if ok else 0
        failed += 0 if ok else 1
        print(f"  {'PASS' if ok else 'FAIL'}  {r.get('name')}  ({r.get('duration_s')}s)")
    print(f"\n{passed} passed, {failed} failed")
    return 0


def _cmd_trend(args) -> int:
    from agent import eval_trend as et

    rec = et.run_trend(path=_resolve_path(args))
    if rec.get("error"):
        print(f"evals: trend run failed — {rec['error']}", file=sys.stderr)
        return 1
    print(f"trend point: pass_rate={rec['pass_rate']} "
          f"({rec['passed']}/{rec['total']}) suite={rec['suite_hash']}")
    curve = et.learning_curve()
    if curve["learned"]:
        print(f"  learned since first run: {', '.join(curve['learned'])}")
    if curve["regressed"]:
        print(f"  REGRESSED since first run: {', '.join(curve['regressed'])}")
    return 0


def _cmd_gate(args) -> int:
    """Exit non-zero if the eval suite regressed — a CI/cron regression gate."""
    from agent import eval_trend as et

    fail_closed = bool(getattr(args, "fail_closed", False))
    if getattr(args, "run", False):
        rec = et.run_trend(path=_resolve_path(args))
        if rec.get("error"):
            print(f"evals: trend run failed — {rec['error']}", file=sys.stderr)
            return 2
    gate = et.regression_gate(window=getattr(args, "window", None),
                              fail_closed=fail_closed)
    print(gate["message"])
    if gate.get("pass_rate") is not None:
        jump = gate.get("jump")
        jump_s = f" jump={jump:+.4f}" if isinstance(jump, (int, float)) else ""
        print(f"  pass_rate={gate['pass_rate']} suite={gate.get('suite_hash')}{jump_s}")
    return 0 if gate["ok"] else 1


def _fmt_minutes(m) -> str:
    if not m:
        return "—"
    m = float(m)
    if m < 60:
        return f"{m:g}m"
    if m < 1440:
        return f"{m / 60:g}h"
    return f"{m / 1440:g}d"


def _cmd_horizon(args) -> int:
    """Show the METR-style time-horizon KPI over recorded trend points."""
    from agent import eval_trend as et

    lc = et.learning_curve()
    pts = [p for p in lc.get("points", []) if p.get("horizon_minutes") is not None]
    if not pts:
        print("evals: no horizon data yet. Tag evals with `est_minutes:` and run "
              "`janus evals trend` (or `gate --run`).")
        return 0
    first, last = pts[0]["horizon_minutes"], pts[-1]["horizon_minutes"]
    print(f"time horizon (longest task passed >=50% of the time): "
          f"{_fmt_minutes(last)}")
    if len(pts) >= 2:
        delta = (last or 0) - (first or 0)
        arrow = "↑" if delta > 0 else ("↓" if delta < 0 else "→")
        print(f"  {arrow} {_fmt_minutes(first)} → {_fmt_minutes(last)} "
              f"over {len(pts)} trend point(s)")
    return 0


def _parse_overrides(items) -> dict:
    """``["agent.max_turns=7", ...]`` to ``{"agent.max_turns": 7}``; values are YAML."""
    import yaml

    overrides = {}
    for item in items or []:
        key, sep, raw = item.partition("=")
        key = key.strip()
        if not sep or not key or not raw.strip():
            raise ValueError(f"--set wants key=value, got {item!r} (use key=null for null)")
        overrides[key] = yaml.safe_load(raw)
    return overrides


def _fmt(value, spec=""):
    return "-" if value is None else format(value, spec)


def _cmd_ab(args) -> int:
    from agent import eval_trend as et

    flag = getattr(args, "flag", None)
    sets = getattr(args, "set", None) or []
    if bool(flag) == bool(sets):
        print("evals: ab takes a feature flag or one or more --set key=value, not both",
              file=sys.stderr)
        return 2
    if flag and (getattr(args, "filter", None) or (getattr(args, "trials", None) or 1) != 1):
        print("evals: --filter and --trials work with --set only", file=sys.stderr)
        return 2
    if flag:
        out = et.compare_feature(flag, path=_resolve_path(args))
        if out.get("error"):
            print(f"evals: ab failed — {out['error']}", file=sys.stderr)
            return 1
        print(f"A/B {out['flag']}: ON={out['pass_rate_on']} OFF={out['pass_rate_off']} "
              f"delta={out['delta']:+.4f}")
        return 0

    from agent.evals import gate_specs, load_eval_specs

    try:
        overrides = _parse_overrides(sets)
        where = _resolve_path(args)
        specs = load_eval_specs(where) if where is not None else gate_specs()
    except Exception as exc:  # bad YAML in a value, a missing path, a bad spec
        print(f"evals: ab failed — {exc}", file=sys.stderr)
        return 1
    name_filter = getattr(args, "filter", None)
    if name_filter:
        specs = [s for s in specs if name_filter in s.name]
    if not specs:
        print("evals: no specs to compare", file=sys.stderr)
        return 1
    trials = max(1, int(getattr(args, "trials", None) or 1))
    print(f"A/B {', '.join(f'{k}={v!r}' for k, v in overrides.items())}: "
          f"{len(specs)} spec(s) x {trials} trial(s) x 2 arms = "
          f"{len(specs) * trials * 2} agent runs, each in a fresh home")
    try:
        out = et.compare_config(overrides, specs=specs, trials=trials, on_progress=print, save=True)
    except ValueError as exc:
        print(f"evals: ab failed — {exc}", file=sys.stderr)
        return 1
    for key in out.get("unknown_keys") or []:
        print(f"evals: warning — {key} is not a known setting; check the spelling",
              file=sys.stderr)
    print(f"{'':10}{'pass^k':>8}{'runs':>8}{'false-done':>12}{'cost $':>10}{'$/pass':>10}{'horizon':>9}")
    for arm in ("base", "variant"):
        a = out[arm]
        runs = f"{a.get('passing_runs', '?')}/{a['runs']}"
        print(f"{arm:10}{_fmt(a['pass_rate'], '.2f'):>8}{runs:>8}{_fmt(a['false_done_rate'], '.2f'):>12}"
              f"{_fmt(a['cost_usd'], '.4f'):>10}{_fmt(a['cost_per_pass'], '.4f'):>10}"
              f"{_fmt(a['horizon_minutes'], '.0f'):>9}")
    for arm in ("base", "variant"):
        a = out[arm]
        if a.get("errors"):
            print(f"{arm}: {a['errors']} run(s) errored and count as failed")
        if a.get("cost_unknown_runs"):
            print(f"{arm}: cost unknown for {a['cost_unknown_runs']} run(s); "
                  "its cost is a floor and $/pass is not shown")
    print(f"delta pass^k: {_fmt(out['delta'], '+.4f')}")
    flips = {n: v for n, v in out["per_eval"].items() if v["base"] != v["variant"]}
    for name, v in sorted(flips.items()):
        print(f"  {name}: {v['base']:.2f} -> {v['variant']:.2f}")
    if out.get("results_path"):
        print(f"saved: {out['results_path']}")
    return 0


def _cmd_learning(args) -> int:
    from agent import evals as ev
    from agent import learning_gain as lg

    where = _resolve_path(args) or ev.bundled_evals_dir()
    try:
        specs = ev.load_eval_specs(where)
    except Exception as exc:
        print(f"evals: learning failed — {exc}", file=sys.stderr)
        return 1
    if args.family:
        specs = [s for s in specs if s.family == args.family]
    trials = max(1, int(args.trials or 1))
    found = lg.families(specs)
    if not found:
        print("evals: no family has both tasks to train on and held-out tasks", file=sys.stderr)
        return 1
    print(f"Learning gain: {', '.join(found)} x {trials} trial(s) = {lg.run_count(found, trials)} agent runs, "
          f"and {len(found) * trials} sleep cycle(s)")
    out = lg.measure(specs, trials=trials, on_progress=print)
    print(f"{'family':16}{'without':>9}{'with':>7}{'gain':>8}{'runs':>6}  learned")
    for name, f in out["families"].items():
        learned = ", ".join(f"{n} {what.replace('_', ' ')}" for what, n in f["learned"].items() if n) or "nothing"
        print(f"{name:16}{f['without']:>9.2f}{f['with']:>7.2f}{f['gain']:>+8.2f}{f['runs']:>6}  {learned}")
    cost = out["cost_usd"]
    print(f"cost: {'unknown' if cost is None else f'${cost:.4f}'}")
    for error in out["errors"]:
        print(f"errored: {error}")
    return 0


# ---------------------------------------------------------------------------
# argparse wiring (called from janus_cli.main)
# ---------------------------------------------------------------------------

def register_cli(parent: argparse.ArgumentParser) -> None:
    """Attach `evals` subcommands to *parent*.

    main.py calls this with the ArgumentParser returned by
    ``subparsers.add_parser("evals", ...)``.
    """
    parent.set_defaults(func=lambda a: (parent.print_help(), 0)[1])
    subs = parent.add_subparsers(dest="evals_command")

    p_run = subs.add_parser("run", help="Run eval specs and report pass/fail")
    _add_path_arguments(p_run)
    p_run.add_argument(
        "--filter", default=None,
        help="Only run evals whose name contains this substring",
    )
    p_run.add_argument(
        "--model", default=None,
        help="Override the model for every eval in this run",
    )
    p_run.add_argument(
        "--provider", default=None,
        help="The provider for --model (e.g. openrouter); default: the configured one",
    )
    p_run.set_defaults(func=_cmd_run)

    p_list = subs.add_parser("list", help="List discovered eval specs")
    _add_path_arguments(p_list)
    p_list.set_defaults(func=_cmd_list)

    p_init = subs.add_parser("init", help="Scaffold an example eval spec")
    p_init.add_argument(
        "--force", action="store_true",
        help="Overwrite the example spec if it already exists",
    )
    p_init.set_defaults(func=_cmd_init)

    p_results = subs.add_parser("results", help="Show the most recent saved results")
    p_results.set_defaults(func=_cmd_results)

    p_trend = subs.add_parser("trend", help="Run the suite and record a learning-curve point")
    p_trend.add_argument("--path", help="Spec file or directory (default $JANUS_HOME/evals/)")
    p_trend.set_defaults(func=_cmd_trend)

    p_gate = subs.add_parser(
        "gate", help="Exit non-zero if the eval suite regressed — for CI / cron")
    p_gate.add_argument("--run", action="store_true",
                        help="Run the suite first (record a trend point), then gate")
    p_gate.add_argument("--path", help="Spec file or directory (default $JANUS_HOME/evals/)")
    p_gate.add_argument("--window", type=int, default=None,
                        help="Only compare the last N trend points")
    p_gate.add_argument("--fail-closed", action="store_true", dest="fail_closed",
                        help="Also fail on missing history or gate errors (CI mode)")
    p_gate.set_defaults(func=_cmd_gate)

    p_hz = subs.add_parser(
        "horizon", help="Show the METR-style time-horizon KPI over trend points")
    p_hz.set_defaults(func=_cmd_horizon)

    p_learning = subs.add_parser(
        "learning", help="Measure what a sleep cycle's learning gains on held-out tasks (many agent runs)")
    _add_path_arguments(p_learning)
    p_learning.add_argument("--family", help="Only this family of tasks")
    p_learning.add_argument("--trials", type=int, default=1, help="Repeat the whole measurement (default 1)")
    p_learning.set_defaults(func=_cmd_learning)

    p_ab = subs.add_parser(
        "ab", help="A/B the suite: a feature flag ON vs OFF, or --set key=value vs your config",
    )
    p_ab.add_argument("flag", nargs="?", default=None,
                      help="section.key flag, e.g. memory.write_time_reconcile")
    p_ab.add_argument("--set", action="append", metavar="KEY=VALUE",
                      help="A config override for the variant arm (repeatable; value is YAML)")
    ab_where = p_ab.add_mutually_exclusive_group()
    ab_where.add_argument(
        "--path",
        help="Spec file or directory (default: evals.gate_source with --set, "
             "$JANUS_HOME/evals/ with a flag)",
    )
    ab_where.add_argument("--bundled", action="store_true",
                          help="The specs and task folders that ship with Janus")
    p_ab.add_argument("--filter", default=None,
                      help="Only compare evals whose name contains this substring")
    p_ab.add_argument("--trials", type=int, default=1,
                      help="Runs per spec per arm; a spec passes only if every run passed")
    p_ab.set_defaults(func=_cmd_ab)


def cli_main(argv=None) -> int:
    """Standalone entry (also usable by janus_cli.main fallthrough)."""
    parser = argparse.ArgumentParser(prog="janus evals")
    register_cli(parser)
    args = parser.parse_args(argv)
    fn = getattr(args, "func", None)
    if fn is None:
        parser.print_help()
        return 0
    return int(fn(args) or 0)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(cli_main())
