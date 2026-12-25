"""
Cron subcommand for janus CLI.

Handles standalone cron management commands like list, create, edit,
pause/resume/run/remove, status, and tick.
"""

import json
import logging
import re
import sqlite3
import sys
from pathlib import Path
from typing import Iterable, List, Optional

PROJECT_ROOT = Path(__file__).parent.parent.resolve()
sys.path.insert(0, str(PROJECT_ROOT))

from janus_cli.colors import Colors, color

logger = logging.getLogger(__name__)

# Patterns that indicate a cron job targets the gateway lifecycle.
# Matches commands that restart/stop the gateway or its service manager.
# Deliberately specific — a bare "gateway ... restart" catch-all would block
# legitimate prompts that merely mention an unrelated gateway (e.g. "summarize
# the API gateway logs and report restart events").
_GATEWAY_LIFECYCLE_PATTERNS = re.compile(
    r"(?i)"
    r"(janus\s+gateway\s+(restart|stop|start))"
    r"|(launchctl\s+(kickstart|unload|load|stop|restart)\s+.*janus)"
    r"|(systemctl\s+(restart|stop|start)\s+.*janus)"
    r"|(p?kill\s+.*janus.*gateway)"
)


def _contains_gateway_lifecycle_command(text: str) -> bool:
    """Return True if *text* contains a gateway lifecycle command pattern."""
    return bool(_GATEWAY_LIFECYCLE_PATTERNS.search(text))


def _normalize_skills(single_skill=None, skills: Optional[Iterable[str]] = None) -> Optional[List[str]]:
    if skills is None:
        if single_skill is None:
            return None
        raw_items = [single_skill]
    else:
        raw_items = list(skills)

    normalized: List[str] = []
    for item in raw_items:
        text = str(item or "").strip()
        if text and text not in normalized:
            normalized.append(text)
    return normalized


def _cron_api(**kwargs):
    from tools.cronjob_tools import cronjob as cronjob_tool

    return json.loads(cronjob_tool(**kwargs))


def cron_list(show_all: bool = False):
    """List all scheduled jobs."""
    from cron.jobs import list_jobs

    jobs = list_jobs(include_disabled=show_all)

    if not jobs:
        print(color("No scheduled jobs.", Colors.DIM))
        print(color("Create one with 'janus cron create ...' or the /cron command in chat.", Colors.DIM))
        return

    print()
    print(color("┌─────────────────────────────────────────────────────────────────────────┐", Colors.CYAN))
    print(color("│                         Scheduled Jobs                                  │", Colors.CYAN))
    print(color("└─────────────────────────────────────────────────────────────────────────┘", Colors.CYAN))
    print()

    for job in jobs:
        job_id = job.get("id", "?")
        name = job.get("name", "(unnamed)")
        schedule = job.get("schedule_display", job.get("schedule", {}).get("value", "?"))
        state = job.get("state", "scheduled" if job.get("enabled", True) else "paused")
        next_run = job.get("next_run_at", "?")

        # `repeat` may be present-but-null in the job record (e.g. a one-shot
        # job persisted with "repeat": null), so coalesce to {} rather than
        # relying on the dict-default, which only applies to a missing key.
        repeat_info = job.get("repeat") or {}
        repeat_times = repeat_info.get("times")
        repeat_completed = repeat_info.get("completed", 0)
        repeat_str = f"{repeat_completed}/{repeat_times}" if repeat_times else "∞"

        deliver = job.get("deliver", ["local"])
        if isinstance(deliver, str):
            deliver = [deliver]
        deliver_str = ", ".join(deliver)

        skills = job.get("skills") or ([job["skill"]] if job.get("skill") else [])
        if state == "paused":
            status = color("[paused]", Colors.YELLOW)
        elif state == "completed":
            status = color("[completed]", Colors.BLUE)
        elif job.get("enabled", True):
            status = color("[active]", Colors.GREEN)
        else:
            status = color("[disabled]", Colors.RED)

        print(f"  {color(job_id, Colors.YELLOW)} {status}")
        print(f"    Name:      {name}")
        print(f"    Schedule:  {schedule}")
        print(f"    Repeat:    {repeat_str}")
        print(f"    Next run:  {next_run}")
        print(f"    Deliver:   {deliver_str}")
        if skills:
            print(f"    Skills:    {', '.join(skills)}")
        script = job.get("script")
        if script:
            print(f"    Script:    {script}")
        if job.get("no_agent"):
            print(f"    Mode:      {color('no-agent', Colors.DIM)} (script stdout delivered directly)")
        workdir = job.get("workdir")
        if workdir:
            print(f"    Workdir:   {workdir}")
        profile = job.get("profile")
        if profile:
            print(f"    Profile:   {profile}")

        # Execution history
        last_status = job.get("last_status")
        if last_status:
            last_run = job.get("last_run_at", "?")
            if last_status == "ok":
                status_display = color("ok", Colors.GREEN)
            else:
                status_display = color(f"{last_status}: {job.get('last_error', '?')}", Colors.RED)
            print(f"    Last run:  {last_run}  {status_display}")

        last_outcome = job.get("last_outcome")
        if last_outcome:
            from cron.outcomes import outcome_label
            print(f"    Outcome:   {outcome_label(last_outcome) or last_outcome}")

        delivery_err = job.get("last_delivery_error")
        if delivery_err:
            print(f"    {color('⚠ Delivery failed:', Colors.YELLOW)} {delivery_err}")

        print()

    _mention_suggestions()

    from janus_cli.gateway import find_gateway_pids
    if not find_gateway_pids():
        print(color("  ⚠  Gateway is not running — jobs won't fire automatically.", Colors.YELLOW))
        print(color("     Start it with: janus gateway install", Colors.DIM))
        print(color("                    sudo janus gateway install --system  # Linux servers", Colors.DIM))
        print()


def cron_runs(args) -> int:
    """Print a job's recent runs, newest first. Returns 1 if the job is unknown."""
    from cron.jobs import resolve_job_ref
    from cron.outcomes import outcome_label, read_runs

    job = resolve_job_ref(args.job_id)
    if not job:
        print(color(f"Job not found: {args.job_id}", Colors.RED))
        return 1
    limit = getattr(args, "limit", None) or 10
    try:
        runs = read_runs(job["id"], limit=limit)
    except ValueError as exc:
        print(color(str(exc), Colors.RED))
        return 1

    print()
    print(f"  {color(job.get('name') or job['id'], Colors.CYAN)}  ({job['id']})")
    if not runs:
        print(color(
            "  No run history yet. History is recorded while "
            "cron.reliability.enabled is true.",
            Colors.DIM,
        ))
        print()
        return 0
    for run in runs:
        outcome = run.get("outcome") or ""
        label = outcome_label(outcome) or outcome or "?"
        finished = run.get("finished_at") or "?"
        attempt = run.get("attempt") or 1
        print(f"  {finished}  {label}  (attempt {attempt})")
        error = run.get("error")
        if error:
            print(color(f"      {str(error)[:120]}", Colors.DIM))
        steps = run.get("steps_done")
        if isinstance(steps, list) and steps:
            print(f"      Steps: {', '.join(str(s) for s in steps)}")
        declared = run.get("declared")
        if isinstance(declared, dict) and declared.get("status"):
            reason = str(declared.get("reason") or "")[:120]
            print(f"      Declared: {declared['status']} — {reason}")
    print()
    return 0


def cron_tick():
    """Run due jobs once and exit."""
    from cron.scheduler import tick
    tick(verbose=True)


def cron_status():
    """Show cron execution status."""
    from cron.jobs import list_jobs
    from janus_cli.gateway import find_gateway_pids

    print()

    pids = find_gateway_pids()
    if pids:
        print(color("✓ Gateway is running — cron jobs will fire automatically", Colors.GREEN))
        print(f"  PID: {', '.join(map(str, pids))}")
    else:
        print(color("✗ Gateway is not running — cron jobs will NOT fire", Colors.RED))
        print()
        print("  To enable automatic execution:")
        print("    janus gateway install    # Install as a user service")
        print("    sudo janus gateway install --system  # Linux servers: boot-time system service")
        print("    janus gateway            # Or run in foreground")

    print()

    jobs = list_jobs(include_disabled=False)
    if jobs:
        next_runs = [j.get("next_run_at") for j in jobs if j.get("next_run_at")]
        print(f"  {len(jobs)} active job(s)")
        if next_runs:
            print(f"  Next run: {min(next_runs)}")
    else:
        print("  No active jobs")

    print()


def cron_create(args):
    # Defense: reject cron jobs that contain gateway lifecycle commands.
    # Prevents agents from scheduling their own restart/stop, which creates
    # SIGTERM-respawn loops under launchd/systemd KeepAlive (#30719).
    prompt = getattr(args, "prompt", None) or ""
    script = getattr(args, "script", None)
    combined = prompt
    if script:
        try:
            script_text = Path(script).read_text(encoding="utf-8")
            combined = f"{combined}\n{script_text}"
        except (OSError, UnicodeDecodeError):
            pass
    if _contains_gateway_lifecycle_command(combined):
        print(color(
            "Blocked: cron job contains a gateway lifecycle command "
            "(restart/stop/kill).\n"
            "This is blocked to prevent restart loops (#30719).\n"
            "Use `janus gateway restart` from a shell outside the gateway.",
            Colors.RED,
        ))
        return 1

    result = _cron_api(
        action="create",
        schedule=args.schedule,
        prompt=args.prompt,
        name=getattr(args, "name", None),
        deliver=getattr(args, "deliver", None),
        repeat=getattr(args, "repeat", None),
        skill=getattr(args, "skill", None),
        skills=_normalize_skills(getattr(args, "skill", None), getattr(args, "skills", None)),
        script=getattr(args, "script", None),
        workdir=getattr(args, "workdir", None),
        profile=getattr(args, "profile", None),
        no_agent=getattr(args, "no_agent", False) or None,
    )
    if not result.get("success"):
        print(color(f"Failed to create job: {result.get('error', 'unknown error')}", Colors.RED))
        return 1
    print(color(f"Created job: {result['job_id']}", Colors.GREEN))
    print(f"  Name: {result['name']}")
    print(f"  Schedule: {result['schedule']}")
    if result.get("skills"):
        print(f"  Skills: {', '.join(result['skills'])}")
    job_data = result.get("job", {})
    if job_data.get("script"):
        print(f"  Script: {job_data['script']}")
    if job_data.get("no_agent"):
        print("  Mode: no-agent (script stdout delivered directly)")
    if job_data.get("workdir"):
        print(f"  Workdir: {job_data['workdir']}")
    if job_data.get("profile"):
        print(f"  Profile: {job_data['profile']}")
    print(f"  Next run: {result['next_run_at']}")
    return 0


def cron_edit(args):
    from cron.jobs import AmbiguousJobReference, resolve_job_ref

    try:
        job = resolve_job_ref(args.job_id)
    except AmbiguousJobReference as exc:
        print(color(str(exc), Colors.RED))
        for m in exc.matches:
            print(f"  {m['id']}  (name: {m.get('name')!r})")
        return 1
    if not job:
        print(color(f"Job not found: {args.job_id}", Colors.RED))
        return 1

    existing_skills = list(job.get("skills") or ([] if not job.get("skill") else [job.get("skill")]))
    replacement_skills = _normalize_skills(getattr(args, "skill", None), getattr(args, "skills", None))
    add_skills = _normalize_skills(None, getattr(args, "add_skills", None)) or []
    remove_skills = set(_normalize_skills(None, getattr(args, "remove_skills", None)) or [])

    final_skills = None
    if getattr(args, "clear_skills", False):
        final_skills = []
    elif replacement_skills is not None:
        final_skills = replacement_skills
    elif add_skills or remove_skills:
        final_skills = [skill for skill in existing_skills if skill not in remove_skills]
        for skill in add_skills:
            if skill not in final_skills:
                final_skills.append(skill)

    result = _cron_api(
        action="update",
        job_id=args.job_id,
        schedule=getattr(args, "schedule", None),
        prompt=getattr(args, "prompt", None),
        name=getattr(args, "name", None),
        deliver=getattr(args, "deliver", None),
        repeat=getattr(args, "repeat", None),
        skills=final_skills,
        script=getattr(args, "script", None),
        workdir=getattr(args, "workdir", None),
        profile=getattr(args, "profile", None),
        no_agent=getattr(args, "no_agent", None),
    )
    if not result.get("success"):
        print(color(f"Failed to update job: {result.get('error', 'unknown error')}", Colors.RED))
        return 1

    updated = result["job"]
    print(color(f"Updated job: {updated['job_id']}", Colors.GREEN))
    print(f"  Name: {updated['name']}")
    print(f"  Schedule: {updated['schedule']}")
    if updated.get("skills"):
        print(f"  Skills: {', '.join(updated['skills'])}")
    else:
        print("  Skills: none")
    if updated.get("script"):
        print(f"  Script: {updated['script']}")
    if updated.get("no_agent"):
        print("  Mode: no-agent (script stdout delivered directly)")
    if updated.get("workdir"):
        print(f"  Workdir: {updated['workdir']}")
    if updated.get("profile"):
        print(f"  Profile: {updated['profile']}")
    return 0


def _job_action(action: str, job_id: str, success_verb: str) -> int:
    result = _cron_api(action=action, job_id=job_id)
    if not result.get("success"):
        print(color(f"Failed to {action} job: {result.get('error', 'unknown error')}", Colors.RED))
        return 1
    job = result.get("job") or result.get("removed_job") or {}
    print(color(f"{success_verb} job: {job.get('name', job_id)} ({job_id})", Colors.GREEN))
    if action in {"resume", "run"} and result.get("job", {}).get("next_run_at"):
        print(f"  Next run: {result['job']['next_run_at']}")
    if action == "run":
        print("  It will run on the next scheduler tick.")
    return 0


def _run_history():
    from janus_constants import get_janus_home
    from janus_state import SessionDB

    return SessionDB(get_janus_home() / "state.db", read_only=True)


def _mention_suggestions() -> None:
    """One line when some jobs may not need the model (``scripts.suggest_cron``)."""
    from agent.feature_flags import flag_enabled

    if not flag_enabled("scripts", "suggest_cron"):
        return
    try:
        from cron.to_script import offers

        db = _run_history()
        try:
            count = len(offers(db))
        finally:
            db.close()
    except Exception as exc:
        logger.debug("cron list: no suggestions: %s", exc)
        return
    if count:
        jobs = "1 job" if count == 1 else f"{count} jobs"
        print(color(f"  {jobs} may not need the model. See: janus cron suggest", Colors.DIM))
        print()


def cron_suggest(args) -> int:
    """`janus cron suggest`: find jobs that could run from a script, and switch one to it."""
    from cron.jobs import AmbiguousJobReference, resolve_job_ref
    from cron.to_script import NoScript

    job = None
    if args.job_id:
        try:
            job = resolve_job_ref(args.job_id)
        except AmbiguousJobReference as exc:
            print(color(str(exc), Colors.RED))
            return 1
        if not job:
            print(color(f"Job not found: {args.job_id}", Colors.RED))
            return 1
    elif args.try_draft or args.approve or args.undo:
        print(color("Name the job: janus cron suggest <job> --try", Colors.RED))
        return 1
    try:
        if job is None:
            return _suggest_list()
        if args.undo:
            return _suggest_undo(job)
        if args.approve:
            return _suggest_approve(job)
        return _suggest_try(job) if args.try_draft else _suggest_draft(job)
    except NoScript as exc:
        print(color(f"{job['name'] if job else 'Cron'}: {exc}", Colors.YELLOW))
        return 1
    except sqlite3.OperationalError as exc:
        print(color(f"The history of earlier runs could not be read: {exc}", Colors.RED))
        return 1


def _suggest_list() -> int:
    from cron.to_script import offers

    db = _run_history()
    try:
        found = offers(db)
    finally:
        db.close()
    if not found:
        print("No job looks like it could run without the model.")
        print(color("A job is suggested when its last runs (at least 3) only ran commands, read files or saved code and data.", Colors.DIM))
        return 0
    print("In their last runs these jobs did only work that a script can do too. They may not need the model.\n")
    for offer in found:
        use = f" A typical run uses {offer.tokens:,} tokens" if offer.tokens else ""
        use += f", about ${offer.cost_usd:.3f}." if use and offer.cost_usd else "." if use else ""
        print(f"  {color(offer.job_id, Colors.YELLOW)}  {offer.name}")
        print(f"    {offer.schedule}. Looked at {offer.runs} runs.{use}")
    print("\nTo have the model write a script for one of them (one model call, the job does not change):")
    print("  janus cron suggest <job>")
    return 0


def _suggest_draft(job) -> int:
    from cron.to_script import draft

    print(f"Asking the model for a script for '{job['name']}'...")
    db = _run_history()
    try:
        path = draft(job, db)
    finally:
        db.close()
    print(f"\n{path.read_text(encoding='utf-8').rstrip()}\n")
    print(f"Saved as {path}")
    print("The job has not changed. Read the script, then run it once on this computer. Nothing is sent to anyone:")
    print(f"  janus cron suggest {job['id']} --try")
    return 0


def _suggest_try(job) -> int:
    from cron.to_script import last_reply, try_draft

    ok, output = try_draft(job)
    db = _run_history()
    try:
        before = last_reply(job, db)
    finally:
        db.close()
    print(color("The script printed:" if ok else "The script failed:", Colors.GREEN if ok else Colors.RED))
    print(f"\n{output or '(nothing: the job would stay silent)'}\n")
    print(color("The model's last reply:", Colors.CYAN))
    print(f"\n{before or '(none)'}\n")
    if not ok:
        print(f"Fix the draft, or have it written again: janus cron suggest {job['id']}")
        return 1
    print("If the script says what you need, switch the job to it:")
    print(f"  janus cron suggest {job['id']} --approve")
    return 0


def _suggest_approve(job) -> int:
    from cron.to_script import approvable, approve

    approvable(job)
    print(f"'{job['name']}' will run the script instead of the model, on this computer, with no command approval.")
    if not sys.stdin.isatty():
        print(color("Not switched: answer this in a terminal.", Colors.RED))
        return 1
    try:
        answer = input("Switch the job? [y/N] ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        answer = ""
    if answer not in {"y", "yes"}:
        print("Not switched.")
        return 1
    name = approve(job)
    print(color(f"Switched. The job runs {name} from its next run on.", Colors.GREEN))
    print(f"To give it back to the model: janus cron suggest {job['id']} --undo")
    return 0


def _suggest_undo(job) -> int:
    from cron.to_script import undo

    if not undo(job):
        print(color(f"'{job['name']}' was not switched to a script by this command.", Colors.YELLOW))
        return 1
    print(color(f"The model runs '{job['name']}' again. The script stays in the scripts folder.", Colors.GREEN))
    return 0


def cron_command(args):
    """Handle cron subcommands."""
    subcmd = getattr(args, 'cron_command', None)

    if subcmd is None or subcmd == "list":
        show_all = getattr(args, 'all', False)
        cron_list(show_all)
        return 0

    if subcmd == "status":
        cron_status()
        return 0

    if subcmd == "tick":
        cron_tick()
        return 0

    if subcmd in {"create", "add"}:
        return cron_create(args)

    if subcmd == "edit":
        return cron_edit(args)

    if subcmd == "suggest":
        return cron_suggest(args)

    if subcmd == "runs":
        return cron_runs(args)

    if subcmd == "pause":
        return _job_action("pause", args.job_id, "Paused")

    if subcmd == "resume":
        return _job_action("resume", args.job_id, "Resumed")

    if subcmd == "run":
        return _job_action("run", args.job_id, "Triggered")

    if subcmd in {"remove", "rm", "delete"}:
        return _job_action("remove", args.job_id, "Removed")

    print(f"Unknown cron command: {subcmd}")
    print("Usage: janus cron [list|create|edit|pause|resume|run|runs|remove|suggest|status|tick]")
    sys.exit(1)
