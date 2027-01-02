"""OS sandbox ("fence") around local commands: ``terminal.sandbox``.

Turns the settings into an immutable policy. Off by default. Once the setting is
anything but off, every doubt raises ``FenceError`` and the caller must refuse to
run the command: a command never runs bare because the fence could not start.
``mode: report`` is the exception. It blocks nothing and records what ``enforce``
would block (``fence_report.py``), so there the command runs anyway.

Design: docs/superpowers/specs/2026-12-25-terminal-sandbox-design.md
Import-light like ``headless.py``: callers pass the loaded config.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import asdict, dataclass, fields, replace
from typing import Any, Callable, Iterable, Iterator, Mapping, Optional

from tools.environments import fence_report

logger = logging.getLogger(__name__)

# Inside a Janus home everything is closed except these. Closing by default is
# deliberate: old copies of .env and config.yaml lie there under any name.
JANUS_WRITABLE = ("cron/state", "cache", "audio_cache", "image_cache")
JANUS_READABLE = JANUS_WRITABLE + (
    "janus-agent", "venv", "scripts", "skills", "plugins",
    "cron/output", "cron/jobs.json", "home",
)

_SETTINGS = frozenset({"mode", "scope", "write_roots", "read_deny", "apple_events", "jobs"})
_JOB_SETTINGS = frozenset({"mode", "write_roots", "apple_events", "approved"})
# What a run carries when the owner took its job out of the sandbox. Not "": that
# means nobody decided, and ``scope: all`` would then decide.
EXEMPT = "off"
_BUNDLE_ID = re.compile(r"[A-Za-z0-9.-]+")


class FenceError(RuntimeError):
    """The fence cannot be applied, so the command must not run."""


@dataclass(frozen=True)
class JobRef:
    """A cron job as it is now; no fingerprint when part of it cannot be found."""

    id: str
    fingerprint: Optional[str]


@dataclass(frozen=True)
class FencePolicy:
    """What a fenced command may do. All paths are absolute and resolved.

    ``own_folders`` were made by Janus for this run and may lie inside the Janus
    home; ``write_roots`` come from the settings and never do. With ``report``, the
    run's tag, nothing is blocked, only recorded.
    """

    write_roots: tuple[str, ...] = ()
    own_folders: tuple[str, ...] = ()
    git_dirs: tuple[str, ...] = ()
    read_deny: tuple[str, ...] = ()
    apple_events: tuple[str, ...] = ()
    janus_homes: tuple[str, ...] = ()
    report: str = ""

    def to_json(self) -> str:
        data = asdict(self)
        if not self.report:
            del data["report"]
        return json.dumps(data, sort_keys=True)

    @classmethod
    def from_json(cls, raw: str) -> "FencePolicy":
        try:
            data = json.loads(raw)
            report = data.pop("report", "")
            if report and not fence_report.TAG.fullmatch(report):
                raise ValueError("report is not a tag")
            if set(data) != {f.name for f in fields(cls)} - {"report"}:
                raise ValueError("unexpected fields")
            for name, value in data.items():
                if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                    raise ValueError(f"{name} is not a list of texts")
            return cls(**{name: tuple(value) for name, value in data.items()}, report=report)
        except (ValueError, TypeError, AttributeError) as exc:
            raise FenceError(f"the sandbox policy of this run is unreadable ({exc})") from exc

    @property
    def key(self) -> str:
        """Short stable name; runs share a shell only when it is the same."""
        return hashlib.sha256(self.to_json().encode("utf-8")).hexdigest()[:12]

    def with_folders(self, folders: Iterable[str], git_dirs: Iterable[str] = ()) -> "FencePolicy":
        """Add folders Janus itself made for the run (never ones the agent chose).

        They must be resolved already: a link here was put there by someone else.
        """
        folders, git_dirs = list(folders), list(git_dirs)
        for path in (*folders, *git_dirs):
            if os.path.realpath(path) != path:
                raise FenceError(f"{path} is not where it was made; it leads elsewhere")
        return replace(
            self,
            own_folders=_unique([*self.own_folders, *folders]),
            git_dirs=_unique([*self.git_dirs, *git_dirs]),
        )

    def stricter(self, other: "FencePolicy") -> "FencePolicy":
        """What both allow. Folders Janus made for the run stay open.

        One that only reports blocks nothing, so it does not narrow one that does.
        """
        if bool(self.report) != bool(other.report):
            blocking, reporting = (other, self) if self.report else (self, other)
            return blocking.with_folders(reporting.own_folders, reporting.git_dirs)
        return FencePolicy(
            write_roots=_unique(
                [a for a in self.write_roots if any(is_inside(a, b) for b in other.write_roots)]
                + [b for b in other.write_roots if any(is_inside(b, a) for a in self.write_roots)]),
            own_folders=_unique([*self.own_folders, *other.own_folders]),
            git_dirs=_unique([*self.git_dirs, *other.git_dirs]),
            read_deny=_unique([*self.read_deny, *other.read_deny]),
            apple_events=tuple(a for a in self.apple_events if a in other.apple_events),
            janus_homes=_unique([*self.janus_homes, *other.janus_homes]),
            report=self.report,
        )


def _unique(items: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(items))


def is_inside(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def janus_homes() -> tuple[str, ...]:
    from janus_constants import get_default_janus_root, get_janus_home

    return _unique(os.path.realpath(p) for p in (get_janus_home(), get_default_janus_root()))


def too_wide(path: str, janus_homes: Iterable[str]) -> bool:
    """True for ``/``, the user's home or above it, and anything around or in a Janus home."""
    user_home = os.path.realpath(os.path.expanduser("~"))
    return is_inside(user_home, path) or any(
        is_inside(home, path) or is_inside(path, home) for home in janus_homes)


_WHERE = "terminal.sandbox"


def _texts(section: Mapping[str, Any], name: str, where: str = _WHERE) -> list[str]:
    value = section.get(name)
    if value is None:
        return []
    if not isinstance(value, (list, tuple)) or not all(isinstance(v, str) and v.strip() for v in value):
        raise FenceError(f"{where}.{name} must be a list of texts")
    return [v.strip() for v in value]


def _paths(section: Mapping[str, Any], name: str, where: str = _WHERE) -> list[str]:
    paths = [os.path.expanduser(v) for v in _texts(section, name, where)]
    for path in paths:
        if not os.path.isabs(path):
            raise FenceError(f"{where}.{name}: {path!r} must start with / or ~")
    if name == "write_roots":
        # One inside another adds nothing, and a command could turn it into a link.
        plain = [os.path.normpath(path) for path in paths]
        paths = [p for p in plain if not any(p != q and is_inside(p, q) for q in plain)]
    return [os.path.realpath(path) for path in paths]


def _roots(section: Mapping[str, Any], homes: Iterable[str], where: str = _WHERE) -> list[str]:
    roots = _paths(section, "write_roots", where)
    for root in roots:
        if too_wide(root, homes):
            raise FenceError(f"{where}.write_roots: {root!r} is too wide or inside the Janus home")
    return roots


def _apps(section: Mapping[str, Any], where: str = _WHERE) -> list[str]:
    apps = _texts(section, "apple_events", where)
    for app in apps:
        if not _BUNDLE_ID.fullmatch(app):
            raise FenceError(f"{where}.apple_events: {app!r} is not an app id")
    return apps


def _mode(section: Mapping[str, Any], where: str = _WHERE) -> Optional[str]:
    """"off", "report" or "enforce"; ``None`` when it is not set."""
    mode = section.get("mode")
    if mode is None:
        return None
    if mode is False:  # YAML reads a bare ``off`` as False
        return "off"
    if mode not in ("off", "report", "enforce"):
        raise FenceError(f"{where}.mode: {mode!r} is unknown (off, report or enforce)")
    return mode


@dataclass(frozen=True)
class _JobEntry:
    mode: Optional[str]
    write_roots: list[str]
    apple_events: list[str]
    approved: Optional[str]


def _job_entries(section: Mapping[str, Any], homes: Iterable[str]) -> dict[str, _JobEntry]:
    """``terminal.sandbox.jobs``, checked. A mistake in one entry refuses every run."""
    jobs = section.get("jobs")
    if jobs is None:
        return {}
    if not isinstance(jobs, Mapping):
        raise FenceError("terminal.sandbox.jobs must be a group of jobs")
    entries = {}
    for job_id, entry in jobs.items():
        where = f"{_WHERE}.jobs.{job_id}"
        if not isinstance(entry, Mapping):
            raise FenceError(f"{where} must be a group of settings")
        unknown = sorted(set(map(str, entry)) - _JOB_SETTINGS)
        if unknown:
            raise FenceError(f"{where}: unknown setting {', '.join(unknown)}")
        approved = entry.get("approved")
        if approved is not None and not isinstance(approved, str):
            raise FenceError(f"{where}.approved must be a text")
        entries[str(job_id)] = _JobEntry(
            _mode(entry, where), _roots(entry, homes, where), _apps(entry, where), approved)
    return entries


def _counts(entry: _JobEntry, job: JobRef) -> bool:
    """Whether the job is still the one the owner approved."""
    return bool(entry.approved) and entry.approved == job.fingerprint


def has_entry(config: Optional[Mapping[str, Any]], job_id: str) -> bool:
    """Whether the settings mention the job, without checking them."""
    terminal = (config or {}).get("terminal")
    section = terminal.get("sandbox") if isinstance(terminal, Mapping) else None
    jobs = section.get("jobs") if isinstance(section, Mapping) else None
    return isinstance(jobs, Mapping) and job_id in map(str, jobs)


def entry_state(config: Optional[Mapping[str, Any]], job: JobRef) -> Optional[str]:
    """"approved", "lapsed", or ``None`` when the job has no entry."""
    terminal = (config or {}).get("terminal")
    section = terminal.get("sandbox") if isinstance(terminal, Mapping) else None
    entry = _job_entries(section, janus_homes()).get(job.id) if isinstance(section, Mapping) else None
    if entry is None:
        return None
    return "approved" if _counts(entry, job) else "lapsed"


def policy_from_config(
    config: Optional[Mapping[str, Any]],
    *,
    unattended: bool,
    start_dir: Optional[str] = None,
    job: Optional[JobRef] = None,
) -> Optional[FencePolicy]:
    """The policy for a run, or ``None`` when it is not fenced.

    ``start_dir`` counts only for a run a person started: a cron job's folder can
    be changed by the agent, so it must lie inside ``write_roots``.

    An entry for *job* counts as a whole only while the job is what the owner
    approved. After a change it opens nothing, but a stricter ``mode`` stays:
    otherwise an agent could leave the fence by changing its own job.
    """
    terminal = (config or {}).get("terminal")
    for name, value in terminal.items() if isinstance(terminal, Mapping) else ():
        if (name != "sandbox" and isinstance(value, Mapping)
                and difflib.get_close_matches(str(name).lower(), ["sandbox"], cutoff=0.8)):
            raise FenceError(f"terminal.{name} is unknown (did you mean terminal.sandbox?)")
    section = terminal.get("sandbox") if isinstance(terminal, Mapping) else None
    if section is None:
        return None
    if not isinstance(section, Mapping):
        raise FenceError("terminal.sandbox must be a group of settings")

    unknown = sorted(set(map(str, section)) - _SETTINGS)
    if unknown:
        raise FenceError(f"terminal.sandbox: unknown setting {', '.join(unknown)}")
    homes = janus_homes()
    mode = _mode(section) or "off"
    entries = _job_entries(section, homes)
    entry = entries.get(job.id) if job else None
    approved = entry is not None and job is not None and _counts(entry, job)
    if entry is not None and entry.mode is not None:
        strictness = ("off", "report", "enforce").index
        if approved or strictness(entry.mode) > strictness(mode):
            mode = entry.mode
    if mode == "off":
        return None
    scope = section.get("scope") or "unattended"
    if scope not in ("unattended", "all"):
        raise FenceError(f"terminal.sandbox.scope: {scope!r} is unknown (unattended or all)")

    roots = _roots(section, homes)
    read_deny = _paths(section, "read_deny")
    apps = _apps(section)
    if approved and entry is not None:
        roots += entry.write_roots
        apps += entry.apple_events

    if not unattended:
        if scope != "all":
            return None
        if start_dir:
            start = os.path.realpath(start_dir)
            if not too_wide(start, homes):
                roots.append(start)
    return FencePolicy(
        write_roots=_unique(roots),
        read_deny=_unique(read_deny),
        apple_events=_unique(apps),
        janus_homes=homes,
        report=_process_tag if mode == "report" else "",
    )


# For runs without a tag of their own: one tag, or every command of a chat would
# get a shell of its own.
_process_tag = fence_report.new_tag()


def unattended_value(
    *configs: Optional[Mapping[str, Any]],
    own_folders: Iterable[str] = (),
    git_dirs: Iterable[str] = (),
    job: Optional[JobRef] = None,
) -> str:
    """``JANUS_TERMINAL_SANDBOX`` for an unattended run: a policy's JSON, "" or ``EXEMPT``.

    With several configurations, or a policy this process inherited, the run gets
    only what all of them that ask for a fence allow. A run that only reports gets
    a tag of its own, or keeps the inherited one. Raises ``FenceError``.
    """
    tag = fence_report.new_tag()
    policies = [policy_from_config(config, unattended=True, job=job) for config in configs]
    inherited = os.environ.get("JANUS_TERMINAL_SANDBOX", "")
    if inherited not in ("", EXEMPT):
        carried = FencePolicy.from_json(inherited)
        policies.append(carried)
        tag = carried.report or tag
    result: Optional[FencePolicy] = None
    for policy in policies:
        if policy is not None:
            result = policy if result is None else result.stricter(policy)
    if result is not None:
        if result.report:
            result = replace(result, report=tag)
        return result.with_folders(own_folders, git_dirs).to_json()
    taken_out = job is not None and any(
        policy_from_config(config, unattended=True) is not None for config in configs)
    return EXEMPT if taken_out or inherited == EXEMPT else ""


def value_for_run(
    janus_home: Optional[str] = None,
    *,
    own_folders: Iterable[str] = (),
    git_dirs: Iterable[str] = (),
    job: Optional[JobRef] = None,
) -> str:
    """``unattended_value`` for this process's settings and those of *janus_home*."""
    from janus_cli.config import get_config_path, load_config
    from janus_constants import reset_janus_home_override, set_janus_home_override

    def load():
        return load_config(), get_config_path()

    loaded = [load()]
    if janus_home:
        token = set_janus_home_override(janus_home)
        try:
            loaded.append(load())
        finally:
            reset_janus_home_override(token)
    value = unattended_value(
        *(c for c, _ in loaded), own_folders=own_folders, git_dirs=git_dirs, job=job)
    if value in ("", EXEMPT):
        for _, path in loaded:
            _refuse_unreadable(path)
    return value


def _refuse_unreadable(config_path: Any, *, chat: bool = False) -> None:
    """A file with a YAML mistake is replaced by an older copy, where the fence may be off.

    With *chat*, only a file that also asks for ``scope: all`` is refused.
    """
    import yaml

    try:
        with open(config_path, encoding="utf-8") as handle:
            text = handle.read()
    except OSError:
        return
    if "sandbox" not in text or "enforce" not in text:
        return
    if chat and not re.search(r"\bscope\W+all\b", text):
        return
    try:
        yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise FenceError(f"{config_path} cannot be read, and it mentions the sandbox") from exc


# The folder this process started in, fixed at first use: a later change of
# TERMINAL_CWD must not widen what commands may write.
_start_dir: Optional[str] = None


def active_policy(task_id: Optional[str] = None) -> Optional[FencePolicy]:
    """The policy for commands of the current run, or ``None`` when not fenced.

    Unattended runs carry theirs in ``JANUS_TERMINAL_SANDBOX``. With
    ``scope: all`` every other run gets one from the settings. Raises
    ``FenceError`` when the policy or the settings cannot be used.
    """
    from tools.terminal_tool import _resolve_terminal_env

    return host_policy(task_id) if _resolve_terminal_env() == "local" else None


def host_policy(task_id: Optional[str] = None) -> Optional[FencePolicy]:
    """``active_policy`` for what runs on this machine whatever the terminal backend is."""
    from gateway.session_context import get_session_env
    from tools.terminal_tool import _task_env_overrides

    overrides = _task_env_overrides.get(task_id or "", {})
    carried = get_session_env("JANUS_TERMINAL_SANDBOX", "")
    if carried == EXEMPT:
        return None
    if carried:
        policy: Optional[FencePolicy] = FencePolicy.from_json(carried)
    else:
        from janus_cli.config import get_config_path, load_config_readonly

        config = load_config_readonly()
        policy = policy_from_config(config, unattended=False)
        if policy is None:
            _refuse_unreadable(get_config_path(), chat=True)
        else:
            global _start_dir
            if _start_dir is None:
                try:
                    start = os.environ.get("TERMINAL_CWD", "").strip() or os.getcwd()
                    _start_dir = os.path.realpath(os.path.expanduser(start))
                except OSError:
                    pass  # the folder is gone; try again next time
            start = overrides.get("cwd") or _start_dir
            policy = policy_from_config(
                config, unattended=False, start_dir=os.path.expanduser(start) if start else None)
    own = overrides.get("fence_folders")
    if policy is not None and own:
        policy = policy.with_folders(own.get("folders", ()), own.get("git_dirs", ()))
    return policy


@contextmanager
def wrapped(argv: list[str], env: Mapping[str, str],
            policy: FencePolicy) -> Iterator[tuple[list[str], dict[str, str], str]]:
    """The fenced argument list, its environment and the private folder of one process.

    The folder is gone afterwards. Raises ``FenceError`` when the fence cannot start.
    """
    private = make_private_dir()
    try:
        yield fenced_argv(argv, policy, private), {**env, "TMPDIR": f"{private}/tmp"}, private
    finally:
        shutil.rmtree(private, ignore_errors=True)


def run_as_current(argv: list[str], *, policy: Optional[FencePolicy] = None,
                   env: Optional[Mapping[str, str]] = None,
                   **kwargs: Any) -> "subprocess.CompletedProcess[str]":
    """``subprocess.run`` for a program Janus starts itself in a folder an agent may write.

    Git and the like take commands to run from files in that folder, so under a
    policy (given, or the current run's) they get the same fence and the same
    environment without keys as the agent's own commands, unless *env* is given.
    """
    from gateway.session_context import get_session_env

    policy = policy or host_policy()
    if policy is None:
        if env is None and (cache := get_session_env("PYTHONPYCACHEPREFIX")):
            env = {**os.environ, "PYTHONPYCACHEPREFIX": cache}
        if env is not None:
            kwargs["env"] = env
        return subprocess.run(argv, **kwargs)
    if env is None:
        from tools.environments.local import _make_run_env

        env = _make_run_env({})
    with wrapped(argv, env, policy) as (argv, env, _private):
        return subprocess.run(argv, env=env, **kwargs)


def make_private_dir() -> str:
    """A fresh folder only one fenced shell or process may use.

    Directly under /tmp: a Unix socket path may have only 104 bytes.
    """
    path = tempfile.mkdtemp(prefix="janus-fence-", dir="/tmp")
    os.mkdir(f"{path}/tmp", 0o700)
    return path


def blocked_hint(policy: Optional[FencePolicy], output: str, returncode: int) -> Optional[str]:
    """What to tell the agent when the fence probably stopped its command."""
    if policy is None or policy.report or returncode == 0 or "Operation not permitted" not in output:
        return None
    return owner_hint(policy)


def owner_hint(policy: FencePolicy) -> str:
    folders = ", ".join((*policy.own_folders, *policy.write_roots)) or "none besides the temp folder"
    return ("The terminal sandbox is on and may be the cause. "
            f"Writable folders: {folders}. Only the owner can change this "
            "(terminal.sandbox in config.yaml).")


def _tell_report(value: str, tell: Callable[[str], None]) -> None:
    """Pass on the tag in a ``JANUS_TERMINAL_SANDBOX`` value, if it has one."""
    tag = "" if value in ("", EXEMPT) else FencePolicy.from_json(value).report
    if tag:
        try:
            tell(tag)
        except OSError as exc:  # a lost record must not stop the run
            logger.warning("terminal.sandbox: this run is not recorded: %s", exc)


def name_run(value: str, label: str, home: Optional[str] = None) -> None:
    """Say whose run this is, for ``janus sandbox report`` in the profile at *home* (this one)."""
    _tell_report(value, lambda tag: fence_report.begin(tag, label, home))


def hold_run(value: str) -> Callable[[], None]:
    """For background work: ``end_run`` counts only after the returned function is called."""
    releases: list[Callable[[], None]] = []
    _tell_report(value, lambda tag: releases.append(fence_report.hold(tag)))

    def release() -> None:
        for done in releases:
            _tell_report(value, lambda _tag: done())

    return release


def end_run(value: str) -> None:
    """The run is over, although this process goes on."""
    _tell_report(value, fence_report.finish)


_started: set[str] = set()
_started_lock = threading.Lock()


def check_starts(policy: FencePolicy) -> None:
    """Raise ``FenceError`` with the reason when the fence does not start here."""
    private = make_private_dir()
    try:
        if sys.platform != "darwin":
            raise FenceError("terminal.sandbox works only on macOS in this version")
        _started_argv([], policy, private)
    finally:
        shutil.rmtree(private, ignore_errors=True)


def fenced_argv(argv: list[str], policy: FencePolicy, private_dir: str) -> list[str]:
    """``argv`` wrapped so that it runs inside the fence.

    Raises ``FenceError`` when the fence cannot start here. The first use of a
    policy tries it on ``/usr/bin/true``, so the reason reaches the caller
    instead of looking like the command's own failure. A policy that only reports
    gives back the plain ``argv`` then, and the run is marked as incomplete.
    """
    if sys.platform != "darwin":
        raise FenceError("terminal.sandbox works only on macOS in this version")
    if not policy.report:
        return _started_argv(argv, policy, private_dir)
    try:
        try:
            fenced = _started_argv(argv, policy, private_dir)
        except FenceError as exc:
            fence_report.gap(policy.report, str(exc))
            return argv
        fence_report.follow(policy.report)
    except OSError as exc:  # no space, no process: the record is lost, not the command
        logger.warning("terminal.sandbox: nothing is recorded for this command: %s", exc)
        return argv
    return fenced


def _started_argv(argv: list[str], policy: FencePolicy, private_dir: str) -> list[str]:
    from tools.environments import fence_macos

    if not os.access(fence_macos.SANDBOX_EXEC, os.X_OK):
        raise FenceError(f"{fence_macos.SANDBOX_EXEC} is missing")
    key = replace(policy, report=fence_report.NO_RUN).key if policy.report else policy.key
    with _started_lock:
        if key not in _started:
            try:
                trial = subprocess.run(
                    fence_macos.argv(["/usr/bin/true"], policy, private_dir),
                    capture_output=True, text=True, timeout=15, check=False,
                    stdin=subprocess.DEVNULL)
            except (OSError, subprocess.SubprocessError) as exc:
                raise FenceError(f"the sandbox did not start ({exc})") from exc
            if trial.returncode != 0:
                reason = " ".join(trial.stderr.split())[:300] or f"exit code {trial.returncode}"
                raise FenceError(f"the sandbox did not start ({reason})")
            _started.add(key)
    return fence_macos.argv(argv, policy, private_dir)
