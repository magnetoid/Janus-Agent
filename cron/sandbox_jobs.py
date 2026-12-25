"""What the owner approved about one cron job's sandbox settings.

An entry under ``terminal.sandbox.jobs`` counts only for the job as the owner saw
it. The agent can edit jobs, skills and scripts, so the entry stores a
fingerprint of all of them; ``tools.environments.fence`` compares it.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Optional

from tools.environments.fence import JobRef, entry_state, has_entry, policy_from_config

logger = logging.getLogger(__name__)

# Everything else in a job counts, also a field added later. ``skill`` and
# ``skills`` are read together, below.
_HARMLESS = {"id", "name", "schedule", "schedule_display", "repeat", "enabled", "state", "paused_at",
             "paused_reason", "created_at", "next_run_at", "skill", "skills"}
_HARMLESS_STARTS = ("last_", "_")
_IMPORTABLE = {".py", ".pyc", ".so", ".pyd"}


class _Unknown(Exception):
    """Part of the job cannot be found or read, so nobody can approve it."""


def bytecode_folder(home: Path) -> Path:
    """Where Python keeps its caches during a job with settings of its own.

    Python runs a cache without comparing it to the source, and every run writes
    some, so ``__pycache__`` cannot be part of the fingerprint. Such a job uses
    this folder instead, where sandboxed runs may not write.
    """
    return home / "cron" / "bytecode"


def _tree(folder: Path) -> Iterator[Path]:
    for path in sorted(folder.rglob("*")):
        if "__pycache__" in path.relative_to(folder).parts:
            continue  # not read during the job: bytecode_folder
        if path.is_symlink() and path.is_dir():
            raise _Unknown(f"{path} leads to another folder")
        if path.is_file():
            yield path


def settings(job: Mapping[str, Any]) -> dict[str, Any]:
    """The job's own fields that decide what it does; the empty ones are left out."""
    return {name: value for name, value in job.items()
            if value and name not in _HARMLESS and not name.startswith(_HARMLESS_STARTS)}


def script_files(job: Mapping[str, Any], home: Path) -> list[Path]:
    """The job's script and every file of the scripts folder it can load.

    That is what it names, also through another file, and every module beside
    those: Python looks there first, also for modules that others import.
    """
    name = str(job.get("script") or "").strip()
    if not name:
        return []
    folder = (home / "scripts").resolve()
    script = (folder / Path(name).expanduser()).resolve()
    if not script.is_file() or folder not in script.parents:
        raise _Unknown(f"the script {name} is not in {folder}")
    others = [p for p in _tree(folder) if p.resolve() != script]
    found = [script]
    for path in found:  # grows while it is read
        text = path.read_bytes().decode("utf-8", "ignore")
        for other in list(others):
            beside = other.suffix in _IMPORTABLE and path.parent in other.parents
            if beside or re.search(rf"(?<!\w){re.escape(other.stem)}(?!\w)", text):
                found.append(other)
                others.remove(other)
    return found


def _skill_files(name: str) -> list[Path]:
    """All files of a skill. Looked up as ``skill_view`` does, which refuses a double."""
    from agent.skill_utils import get_all_skills_dirs, iter_skill_index_files

    if Path(name).is_absolute() or ".." in Path(name).parts:
        raise _Unknown(f"the skill {name} has a path that leaves the skills folder")
    found: dict[Path, Path] = {}
    for base in map(Path, get_all_skills_dirs()):
        if not base.is_dir():
            continue
        for index in iter_skill_index_files(base, "SKILL.md"):
            if name in (index.parent.name, index.parent.relative_to(base).as_posix()):
                found[index.resolve()] = index.parent
        for flat in base.rglob(f"{Path(name).name}.md"):
            inside = flat.relative_to(base)
            if any((base / d / "SKILL.md").exists() for d in inside.parents):
                continue  # another skill's own file
            if name in (flat.stem, inside.with_suffix("").as_posix()):
                found.setdefault(flat.resolve(), flat)
    if len(found) != 1:
        raise _Unknown(f"the skill {name} was {'found more than once' if found else 'not found'}")
    place = next(iter(found.values()))
    return list(_tree(place)) if place.is_dir() else [place]


def _listed_files(name: str) -> list[Path]:
    """Files of a skill, or of a bundle and all its skills."""
    from agent.skill_bundles import get_skill_bundles, resolve_bundle_command_key

    key = resolve_bundle_command_key(name.lstrip("/"))  # as the scheduler does
    if not key:
        return _skill_files(name)
    bundle = get_skill_bundles()[key]
    return [Path(bundle["path"]), *(p for member in bundle["skills"] for p in _skill_files(member))]


def _instructions(job: Mapping[str, Any]) -> list[str]:
    """Texts Janus loads into the prompt without being asked: SOUL.md and the folder's AGENTS.md or the like."""
    from agent.prompt_builder import build_context_files_prompt, load_soul_md

    if job.get("no_agent"):
        return []
    workdir = str(job.get("workdir") or "").strip()
    folder = build_context_files_prompt(workdir, skip_soul=True) if workdir and Path(workdir).is_dir() else ""
    return [load_soul_md() or "", folder]


def describe(job: Mapping[str, Any], home: Path) -> tuple[Optional[str], str]:
    """The job's fingerprint, or ``None`` and what stands in the way.

    ``home`` is the Janus home the job runs under. Everything the agent could
    change to make an approved job do something else is part of it.
    """
    from cron.jobs import _normalize_skill_list
    from janus_constants import reset_janus_home_override, set_janus_home_override

    token = set_janus_home_override(str(home))
    try:
        skills = _normalize_skill_list(job.get("skill"), job.get("skills"))
        files = [(str(p), hashlib.sha256(p.read_bytes()).hexdigest())
                 for paths in (script_files(job, home), *(_listed_files(s) for s in skills))
                 for p in paths]
        instructions = _instructions(job)
    except _Unknown as exc:
        return None, str(exc)
    except OSError as exc:
        return None, f"a file of the job cannot be read ({exc})"
    finally:
        reset_janus_home_override(token)
    text = json.dumps([settings(job), skills, files, instructions], sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest(), ""


def job_ref(job: Mapping[str, Any], home: Path) -> JobRef:
    return JobRef(str(job["id"]), describe(job, home)[0])


def ref_if_listed(job: Mapping[str, Any], home: Path) -> Optional[JobRef]:
    """``job_ref`` when the settings of this process or of *home* have an entry for it.

    Without one the job's files need not be read.
    """
    from janus_cli.config import load_config
    from janus_constants import reset_janus_home_override, set_janus_home_override

    configs = [load_config()]
    token = set_janus_home_override(str(home))
    try:
        configs.append(load_config())
    finally:
        reset_janus_home_override(token)
    return job_ref(job, home) if any(has_entry(c, str(job["id"])) for c in configs) else None


_notices_lock = threading.Lock()


def _notices() -> Path:
    """Job id to the changed fingerprint the owner heard about.

    Not in ``cron/state``: sandboxed jobs may write there.
    """
    from cron.jobs import cron_storage_home

    return cron_storage_home() / "cron" / "sandbox_notices.json"


def _told() -> dict[str, str]:
    try:
        told = json.loads(_notices().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return told if isinstance(told, dict) else {}


def tell_if_lapsed(
    job: Mapping[str, Any], home: Callable[[], Path], deliver: Callable[[str], Optional[str]]
) -> None:
    """Tell the owner once that a change cost the job its sandbox settings. Never raises.

    *deliver* returns an error text when the message did not arrive.
    """
    from janus_cli.config import load_config
    from utils import atomic_json_write

    try:
        config, job_id = load_config(), str(job["id"])
        if not has_entry(config, job_id):
            return
        ref = job_ref(job, home())
        now = ref.fingerprint or ""
        with _notices_lock:
            told = _told()
            if entry_state(config, ref) == "approved":
                if told.pop(job_id, None) is not None:
                    atomic_json_write(_notices(), told)
                return
            if told.get(job_id) == now or policy_from_config(config, unattended=True, job=ref) is None:
                return
        text = (f"⚠️ Cron job '{job.get('name') or job_id}' has changed since you approved its "
                "sandbox settings, so they no longer count. Check the job, then run: "
                f"janus sandbox allow {job_id}")
        logger.warning("%s", text)
        if deliver(text):
            return
        with _notices_lock:
            atomic_json_write(_notices(), {**_told(), job_id: now})
    except Exception as exc:
        logger.warning("Job '%s': could not tell about its sandbox settings: %s", job.get("id"), exc)
