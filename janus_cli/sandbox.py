"""``janus sandbox``: what single cron jobs may do beyond ``terminal.sandbox``.

``report`` shows what ``mode: report`` recorded. ``allow`` and ``revoke`` are for the owner: they need a terminal and an answer,
and stop inside a run that Janus started without a person. The agent's terminal
tool also asks before it runs them (``tools/approval.py``).
"""
from __future__ import annotations

import os
import re
import shlex
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any, Optional

from janus_cli.config import ConfigParseError
from tools.environments import fence, fence_report
from tools.environments.fence import (
    FenceError, FencePolicy, JobRef, entry_state, is_inside, policy_from_config)


class _Stop(Exception):
    """Nothing was changed; the text says why."""


def _plain(text: Any) -> str:
    """Text of a job, without what could change the look of the terminal."""
    from tools.ansi_strip import strip_ansi

    return "".join(c for c in strip_ansi(str(text)) if c == "\n" or c.isprintable())


def _find_job(ref: str) -> dict:
    from cron.jobs import AmbiguousJobReference, resolve_job_ref

    try:
        job = resolve_job_ref(ref)
    except AmbiguousJobReference as exc:
        raise _Stop(str(exc)) from exc
    if job is None:
        raise _Stop(f"No cron job {ref!r}. See: janus cron list --all")
    return job


def _job_home(job: dict) -> Path:
    from cron.scheduler import _job_profile_home
    from janus_constants import get_janus_home

    return _job_profile_home(job["id"], job.get("profile")) or get_janus_home()


def _read() -> tuple[dict, dict]:
    """The settings as in the file, and their ``jobs``, both to be changed."""
    from janus_cli.config import _read_config_for_update, get_config_path

    config = _read_config_for_update(get_config_path())
    part = config
    for name in ("terminal", "sandbox", "jobs"):
        if part.get(name) is None:
            part[name] = {}
        part = part[name]
        if not isinstance(part, dict):
            raise _Stop(f"{name} in config.yaml must be a group of settings")
    return config, part


def _write(config: dict) -> None:
    from janus_cli.config import get_config_path
    from utils import atomic_yaml_write

    atomic_yaml_write(get_config_path(), config)


def _yaml_key(jobs: dict, job_id: str) -> Any:
    """The key as YAML read it: an id of digits only comes back as a number."""
    return next((key for key in jobs if str(key) == job_id), job_id)


def _confirm(question: str) -> bool:
    try:
        return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")
    except (EOFError, KeyboardInterrupt):
        print()
        return False


def _with_entry(args, job_id: str, fingerprint: str) -> tuple[dict, dict]:
    """The settings with the job's new entry, and that entry."""
    config, jobs = _read()
    key = _yaml_key(jobs, job_id)
    old = jobs.get(key)
    entry = dict(old) if isinstance(old, dict) else {}
    if args.mode:
        entry["mode"] = args.mode
    if args.write_root is not None:
        entry["write_roots"] = [os.path.abspath(os.path.expanduser(p)) for p in args.write_root]
    if args.apple_event is not None:
        entry["apple_events"] = args.apple_event
    entry["approved"] = fingerprint
    jobs[key] = entry
    return config, entry


def _show_job(job: dict, home: Path) -> None:
    from cron.jobs import _normalize_skill_list
    from cron.sandbox_jobs import script_files, settings

    files = [p.name for p in script_files(job, home)]
    skills = _normalize_skill_list(job.get("skill"), job.get("skills"))
    print(f"Job:      {_plain(job.get('name') or '')} ({job['id']})")
    print("Prompt:")
    for line in _plain(job.get("prompt") or "").splitlines():
        print(f"  | {line}")
    if files:
        print(f"Script:   {_plain(', uses '.join([files[0], ', '.join(files[1:])]) if files[1:] else files[0])}")
    if skills:
        print(f"Skills:   {_plain(', '.join(skills))}")
    labels = {"workdir": "Folder:  ", "profile": "Profile: ", "model": "Model:   ", "provider": "Provider:",
              "base_url": "Server:  ", "deliver": "Sends to:", "context_from": "Gets output of:"}
    for name, value in settings(job).items():
        if name not in ("prompt", "script", "origin"):
            print(f"{labels.get(name, name + ':')} {_plain(value)}")


def _show_policy(policy: Optional[FencePolicy]) -> None:
    if policy is not None and policy.report:
        print("Nothing will be blocked, only recorded. With mode enforce:")
    if policy is None:
        print("Will be open: everything. The job has full access to this computer.")
        return
    print(f"May write in: {', '.join(policy.write_roots) or 'no folders besides its temp folder'}")
    print(f"May control:  {', '.join(policy.apple_events) or 'no apps'}")


def _allow(args) -> None:
    from cron.sandbox_jobs import describe

    job = _find_job(args.job)
    home = _job_home(job)
    fingerprint, problem = describe(job, home)
    if fingerprint is None:
        raise _Stop(f"This job cannot be approved: {problem}")
    config, _entry = _with_entry(args, job["id"], fingerprint)
    policy = policy_from_config(config, unattended=True, job=JobRef(job["id"], fingerprint))

    _show_job(job, home)
    print()
    _show_policy(policy)
    if job.get("profile"):
        print("If that profile has its own terminal.sandbox settings, they apply as well.")
    print("This ends when the job, its skills or its scripts change.")
    if not _confirm("Allow this?"):
        raise _Stop("Nothing was changed.")
    # Read again: the file may have changed while the question was open.
    config, _entry = _with_entry(args, job["id"], fingerprint)
    policy_from_config(config, unattended=True)
    _write(config)
    print(f"Saved for {job['id']}.")


def _revoke(args) -> None:
    _config, jobs = _read()
    job_id = args.job
    if _yaml_key(jobs, job_id) not in jobs:  # not an id, or one without settings
        job_id = _find_job(args.job)["id"]
    if _yaml_key(jobs, job_id) not in jobs:
        raise _Stop(f"The job {job_id} has no sandbox settings of its own.")
    if not _confirm(f"Remove the sandbox settings of {job_id}?"):
        raise _Stop("Nothing was changed.")
    config, jobs = _read()
    jobs.pop(_yaml_key(jobs, job_id), None)
    _write(config)
    print(f"Removed for {job_id}. The general settings apply to it again.")


def _mode(policy: Optional[FencePolicy]) -> str:
    return "off" if policy is None else "report" if policy.report else "enforce"


_STATES = {"approved": "approved", "lapsed": "changed since you approved it, opens nothing now"}


def _list(_args) -> None:
    from cron.jobs import load_jobs
    from cron.sandbox_jobs import job_ref
    from janus_cli.config import load_config

    config = load_config()
    policy = policy_from_config(config, unattended=True)
    print(f"Cron jobs in general: mode {_mode(policy)}")
    if policy:
        _show_policy(policy)
    section = (config.get("terminal") or {}).get("sandbox") or {}
    jobs = {job["id"]: job for job in load_jobs()}
    for key, entry in (section.get("jobs") or {}).items():
        job = jobs.get(str(key))
        name = _plain(job.get("name") or "") if job else ""
        state = _STATES[entry_state(config, job_ref(job, _job_home(job))) or "lapsed"] if job else "job no longer exists"
        print(f"\n{key} {name}: {state}")
        mode = entry.get("mode")
        if mode is not None:
            print(f"  mode: {'off' if mode is False else mode}")
        for setting in ("write_roots", "apple_events"):
            if entry.get(setting):
                print(f"  {setting}: {', '.join(entry[setting])}")


# One folder per project is what an owner can decide about; a list of files is not.
def _folder_of(path: str) -> str:
    """The project a file is in, or a folder near the top of the user's home."""
    home = os.path.realpath(os.path.expanduser("~"))
    folder = os.path.dirname(path)
    above = folder
    while above not in ("/", home):
        if os.path.exists(os.path.join(above, ".git")):
            return above
        above = os.path.dirname(above)
    base = home if is_inside(folder, home) else "/"
    parts = os.path.relpath(folder, base).split(os.sep)
    depth = 3 if base == "/" or parts[0] == "Library" else 2
    return os.path.normpath(os.path.join(base, *parts[:depth]))


def _stays_closed(path: str, policy: FencePolicy) -> bool:
    """Whether *path* is closed also inside an open folder."""
    return fence_report.is_janus_temp(path) or any(
        is_inside(path, place) for place in (*policy.read_deny, *policy.janus_homes))


def _can_open(path: str, folder: str, policy: Optional[FencePolicy]) -> bool:
    """Whether adding *folder* to ``write_roots`` would allow writing *path*."""
    homes = fence.janus_homes()
    if fence.too_wide(folder, homes) or fence_report.is_janus_temp(path):
        return False
    if policy is None:
        return True
    return path not in policy.write_roots and not any(is_inside(path, place) for place in policy.read_deny)


def _policy_of(label: str, config: dict) -> tuple[Optional[dict], Optional[FencePolicy]]:
    """The cron job with that id, if there is one, and the policy it has now."""
    from cron.jobs import load_jobs
    from cron.sandbox_jobs import job_ref

    job = next((job for job in load_jobs() if job["id"] == label), None)
    ref = job_ref(job, _job_home(job)) if job else None
    return job, policy_from_config(config, unattended=True, job=ref)


_OTHER = {
    "read": "Read or listed closed files",
    "app": "Controlled apps",
    "program": "Started programs that cannot run in the sandbox",
    "socket": "Connected to programs on this computer",
    "other": "Other",
}
_MOST_LINES = 15


def _lines(counts: Counter) -> None:
    for target, count in counts.most_common(_MOST_LINES):
        print(f"    {_plain(target).replace(chr(10), ' ')}  ({count})")
    if len(counts) > _MOST_LINES:
        print(f"    and {len(counts) - _MOST_LINES} more")


def _show_findings(label: str, runs: list[dict], config: dict) -> None:
    job, policy = _policy_of(label, config)
    name = f"{_plain(job.get('name') or '')} ({label})" if job else _plain(label)
    unsure = [run for run in runs if run["gaps"]]
    print(f"\n{name}: {len(runs)} run{'s' if len(runs) != 1 else ''}"
          + (f", {len(unsure)} not fully recorded" if unsure else ""))
    for reason in dict.fromkeys(reason for run in unsure for reason in run["gaps"]):
        print(f"  unknown: {_plain(reason)}")
    found: dict[str, Counter] = {}
    for run in runs:
        for kind, targets in run["findings"].items():
            found.setdefault(kind, Counter()).update(targets)
    if not found:
        print("  Nothing that was recorded would be blocked." if unsure else "  Nothing would be blocked.")
        return
    can_open, closed = Counter(), Counter()
    for path, count in found.pop("write", Counter()).items():
        folder = _folder_of(path) if path.startswith("/") else path
        if policy and not _stays_closed(path, policy) and any(
                path != root and is_inside(path, root) for root in policy.write_roots):
            continue  # opened since then
        if path.startswith("/") and _can_open(path, folder, policy):
            can_open[folder] += count
        else:
            closed[path] += count
    if can_open:
        print("  Changed files in folders that are not open:")
        _lines(can_open)
        if job:
            # The command replaces the job's own folders, so it names those too.
            folders = sorted({*can_open, *_own_roots(config, label)})
            roots = " ".join(f"--write-root {shlex.quote(folder)}" for folder in folders)
            print(f"  To allow all of these: janus sandbox allow {label} {roots}")
        else:
            print("  To allow all of these, add to terminal.sandbox in config.yaml:")
            print("    write_roots:")
            for folder in sorted(can_open):
                print(f"      - {_plain(folder)}")
    if closed:
        print("  Changed files that no setting opens:")
        _lines(closed)
    for kind, title in _OTHER.items():
        if kind in found:
            print(f"  {title}:")
            _lines(found[kind])
    if "app" in found or "/usr/bin/osascript" in found.get("program", ()):
        print("  Controlling apps may fail with mode enforce even when apple_events names them.\n"
              "  Try such a job once before you rely on it, or give it --mode off.")


def _own_roots(config: dict, job_id: str) -> list[str]:
    section = (config.get("terminal") or {}).get("sandbox") or {}
    jobs = section.get("jobs") or {}
    return (jobs.get(_yaml_key(jobs, job_id)) or {}).get("write_roots") or []


def _report(args) -> None:
    from janus_cli.config import load_config

    config = load_config()
    label = args.job
    if label and not re.match(r"kanban:|one-shot$|chat$", label):
        label = _find_job(label)["id"]
    since = time.time() - args.days * 86400
    by_label: dict[str, list[dict]] = {}
    for run in fence_report.runs():
        if run["started"] >= since and label in (None, run["label"]):
            by_label.setdefault(run["label"], []).append(run)
    if not by_label:
        print(f"No run was recorded in the last {args.days} days. "
              "Recording needs terminal.sandbox.mode: report (or --mode report for a job).")
        return
    print(f"What mode enforce would have blocked in the last {args.days} days. "
          "Counts can be a little low.")
    for name, runs in sorted(by_label.items()):
        _show_findings(name, runs, config)


def health(config: dict) -> tuple[str, str]:
    """The mode for unattended runs, and why it does not work here ("" when it does)."""
    try:
        policy = policy_from_config(config, unattended=True)
        if policy is None:
            return "off", ""
        mode = _mode(policy)
        fence.check_starts(policy)
        return mode, ""
    except FenceError as exc:
        section = (config.get("terminal") or {}).get("sandbox")
        mode = section.get("mode") if isinstance(section, dict) else None
        return str(mode or "unknown"), str(exc)


def _by_owner() -> bool:
    return sys.stdin.isatty() and not os.environ.get("JANUS_TERMINAL_SANDBOX")


def cmd_sandbox(args) -> int:
    action = args.sandbox_command or "list"
    if action in ("allow", "revoke") and not _by_owner():
        print("Only you can do this, in a terminal of your own.", file=sys.stderr)
        return 2
    try:
        {"allow": _allow, "revoke": _revoke, "list": _list, "report": _report}[action](args)
    except (_Stop, FenceError, ConfigParseError) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


def register_command(subparsers) -> None:
    parser = subparsers.add_parser(
        "sandbox", help="Sandbox settings for single cron jobs",
        description="Show or change what single cron jobs may do beyond terminal.sandbox.")
    actions = parser.add_subparsers(dest="sandbox_command")
    allow = actions.add_parser(
        "allow", help="Open something for one job, or approve it again after a change")
    allow.add_argument("job", help="Job id or name")
    allow.add_argument("--mode", choices=("off", "report", "enforce"),
                       help="off: the job runs without the sandbox; report: nothing is blocked, "
                            "only recorded; enforce: always with the sandbox")
    allow.add_argument("--write-root", action="append", metavar="PATH",
                       help="A folder it may write in; repeat for more")
    allow.add_argument("--apple-event", action="append", metavar="APP_ID",
                       help="An app it may control, such as com.apple.mail; repeat for more")
    actions.add_parser("list", help="Show the settings and whether they still count")
    report = actions.add_parser(
        "report", help="Show what mode enforce would have blocked (recorded with mode report)")
    report.add_argument("--job", help="Only this job (id or name)")
    report.add_argument("--days", type=int, default=fence_report.KEEP_DAYS, metavar="N",
                        help="Only runs of the last N days (default: %(default)s)")
    revoke = actions.add_parser("revoke", help="Remove one job's settings")
    revoke.add_argument("job", help="Job id or name")
    parser.set_defaults(func=cmd_sandbox)
