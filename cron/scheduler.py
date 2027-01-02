"""
Cron job scheduler - executes due jobs.

Provides tick() which checks for due jobs and runs them. The gateway
calls this every 60 seconds from a background thread.

Uses a file-based lock (~/.janus/cron/.tick.lock) so only one tick
runs at a time if multiple processes overlap.
"""

import asyncio
import atexit
import concurrent.futures
import contextlib
import contextvars
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid

# fcntl is Unix-only; on Windows use msvcrt for file locking
try:
    import fcntl
except ImportError:
    fcntl = None
    try:
        import msvcrt
    except ImportError:
        msvcrt = None
from pathlib import Path
from typing import Any, List, Optional

# Add parent directory to path for imports BEFORE repo-level imports.
# Without this, standalone invocations (e.g. after `janus update` reloads
# the module) fail with ModuleNotFoundError for janus_time et al.
sys.path.insert(0, str(Path(__file__).parent.parent))

from janus_constants import get_janus_home
from janus_cli._subprocess_compat import windows_hide_flags
from janus_cli.config import load_config, _expand_env_vars
from janus_time import now as _janus_now

logger = logging.getLogger(__name__)


class CronPromptInjectionBlocked(Exception):
    """Raised by _build_job_prompt when the fully-assembled prompt trips the
    injection scanner. Caught in run_job so the operator sees a clean
    "job blocked" delivery instead of the scheduler crashing.

    Assembled-prompt scanning (including loaded skill content) plugs the
    gap from #3968: create-time scanning only covers the user-supplied
    prompt field; skill content loaded at runtime was never scanned, so a
    malicious skill could carry an injection payload that reached the
    non-interactive (auto-approve) cron agent.
    """


def _resolve_cron_disabled_toolsets(cfg: dict) -> list[str]:
    """Toolsets a cron-spawned agent must never receive.

    Three protected toolsets are always disabled in cron context:
      - ``cronjob`` — would let a cron-spawned agent schedule more cron jobs
      - ``messaging`` — interactive, needs a live gateway session
      - ``clarify`` — interactive, blocks waiting for user input

    User-level ``agent.disabled_toolsets`` from config.yaml is layered on top
    so per-job ``enabled_toolsets`` cannot bypass policy that applies to
    ordinary agent runs (#25752 — LLM-supplied enabled_toolsets was widening
    past config.yaml's denylist).
    """
    # ``memory`` stays write-disabled so a cron tick cannot rewrite USER.md.
    # Cron still *loads* MEMORY.md when skip_memory is False (default).
    disabled = ["cronjob", "messaging", "clarify", "memory"]
    agent_cfg = (cfg or {}).get("agent") or {}
    user_disabled = agent_cfg.get("disabled_toolsets") or []
    for name in user_disabled:
        name = str(name).strip()
        if name and name not in disabled:
            disabled.append(name)
    return disabled


def _resolve_cron_enabled_toolsets(job: dict, cfg: dict) -> list[str] | None:
    """Resolve the toolset list for a cron job.

    Precedence:
    1. Per-job ``enabled_toolsets`` (set via ``cronjob`` tool on create/update).
       Keeps the agent's job-scoped toolset override intact — #6130.
    2. Per-platform ``janus tools`` config for the ``cron`` platform.
       Mirrors gateway behavior (``_get_platform_tools(cfg, platform_key)``)
       so users can gate cron toolsets globally without recreating every job.
    3. ``None`` on any lookup failure — AIAgent loads the full default set
       (legacy behavior before this change, preserved as the safety net).

    _DEFAULT_OFF_TOOLSETS ({moa, homeassistant, rl}) are removed by
    ``_get_platform_tools`` for unconfigured platforms, so fresh installs
    get cron WITHOUT ``moa`` by default (issue reported by Norbert —
    surprise $4.63 run).
    """
    per_job = job.get("enabled_toolsets")
    if per_job:
        return per_job
    try:
        from janus_cli.tools_config import _get_platform_tools  # lazy: avoid heavy import at cron module load
        return sorted(_get_platform_tools(cfg or {}, "cron"))
    except Exception as exc:
        logger.warning(
            "Cron toolset resolution failed, falling back to full default toolset: %s",
            exc,
        )
        return None

def _cron_toolsets(job: dict, cfg: dict) -> tuple[list[str] | None, list[str]]:
    """Enabled and disabled toolsets for a cron agent run.

    ``cron_progress`` is given only to a run the scheduler marked with
    ``_cron_run_id`` (reliability on and the job has checks). Every other run
    has it disabled, so even ``enabled_toolsets=None`` (all toolsets) never
    exposes it.
    """
    enabled = _resolve_cron_enabled_toolsets(job, cfg)
    disabled = _resolve_cron_disabled_toolsets(cfg)
    if job.get("_cron_run_id"):
        if enabled is None:
            # None means "every toolset", and that set leaves explicit-only
            # toolsets out. Spell it out so cron_progress can be added.
            from toolsets import EXPLICIT_ONLY_TOOLSETS, get_all_toolsets

            enabled = [t for t in get_all_toolsets() if t not in EXPLICIT_ONLY_TOOLSETS]
        if "cron_progress" not in enabled:
            enabled = [*enabled, "cron_progress"]
        disabled = [t for t in disabled if t != "cron_progress"]
    else:
        if enabled is not None:
            enabled = [t for t in enabled if t != "cron_progress"]
        if "cron_progress" not in disabled:
            disabled = [*disabled, "cron_progress"]
    return enabled, disabled


# Valid delivery platforms — used to validate user-supplied platform names
# in cron delivery targets, preventing env var enumeration via crafted names.
_KNOWN_DELIVERY_PLATFORMS = frozenset({
    "telegram", "discord", "slack", "whatsapp", "signal",
    "matrix", "mattermost", "homeassistant", "dingtalk", "feishu",
    "wecom", "wecom_callback", "weixin", "sms", "email", "webhook", "bluebubbles",
    "qqbot", "yuanbao",
})

# Platforms that support a configured cron/notification home target, mapped to
# the environment variable used by gateway setup/runtime config.
_HOME_TARGET_ENV_VARS = {
    "matrix": "MATRIX_HOME_ROOM",
    "telegram": "TELEGRAM_HOME_CHANNEL",
    "discord": "DISCORD_HOME_CHANNEL",
    "slack": "SLACK_HOME_CHANNEL",
    "signal": "SIGNAL_HOME_CHANNEL",
    "mattermost": "MATTERMOST_HOME_CHANNEL",
    "sms": "SMS_HOME_CHANNEL",
    "email": "EMAIL_HOME_ADDRESS",
    "dingtalk": "DINGTALK_HOME_CHANNEL",
    "feishu": "FEISHU_HOME_CHANNEL",
    "wecom": "WECOM_HOME_CHANNEL",
    "weixin": "WEIXIN_HOME_CHANNEL",
    "bluebubbles": "BLUEBUBBLES_HOME_CHANNEL",
    "qqbot": "QQBOT_HOME_CHANNEL",
    "whatsapp": "WHATSAPP_HOME_CHANNEL",
}

# Legacy env var names kept for back-compat.  Each entry is the current
# primary env var → the previous name.  _get_home_target_chat_id falls
# back to the legacy name if the primary is unset, so users who set the
# old name before the rename keep working until they migrate.
_LEGACY_HOME_TARGET_ENV_VARS = {
    "QQBOT_HOME_CHANNEL": "QQ_HOME_CHANNEL",
}

from cron.jobs import get_due_jobs, is_silent_response, mark_job_run, save_job_output, advance_next_run
from cron.outcomes import declared_outcome, record_run, reliability_enabled, unverified_outcome
from cron.progress import (
    progress_enabled,
    prune_receipts,
    read_receipt,
    receipt_summary,
    run_context,
)

# Sentinel: when a cron agent has nothing new to report, it can start its
# response with this marker to suppress delivery.  Output is still saved
# locally for audit.
SILENT_MARKER = "[SILENT]"

# ---------------------------------------------------------------------------
# Persistent thread pool for cron jobs.
# The tick function submits jobs here and returns immediately so the ticker
# thread is never blocked by long-running jobs (e.g. the fixer running 15+ min).
# Profile jobs and agent workdir jobs share it with every other job: the
# process-wide state they change (os.environ, TERMINAL_CWD) changes only in
# their own process (see run_job), so they need not wait for one another.
# ---------------------------------------------------------------------------
_parallel_pool: Optional[concurrent.futures.ThreadPoolExecutor] = None
_parallel_pool_max_workers: Optional[int] = None
_running_job_ids: set = set()
_running_lock = threading.Lock()


def running_job_count() -> int:
    """How many jobs this process is running or has queued."""
    with _running_lock:
        return len(_running_job_ids)


def _get_parallel_pool(max_workers: Optional[int]) -> concurrent.futures.ThreadPoolExecutor:
    """Return (or create) the persistent parallel pool."""
    global _parallel_pool, _parallel_pool_max_workers
    if _parallel_pool is None or _parallel_pool_max_workers != max_workers:
        if _parallel_pool is not None:
            _parallel_pool.shutdown(wait=False, cancel_futures=False)
        _parallel_pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix="cron-parallel",
        )
        _parallel_pool_max_workers = max_workers
    return _parallel_pool


def _shutdown_parallel_pool() -> None:
    """Shut down the persistent pool on process exit."""
    global _parallel_pool, _parallel_pool_max_workers
    if _parallel_pool is not None:
        _parallel_pool.shutdown(wait=True, cancel_futures=False)
        _parallel_pool = None
        _parallel_pool_max_workers = None


atexit.register(_shutdown_parallel_pool)


# Backward-compatible module override used by tests and emergency monkeypatches.
# The scheduler never assigns it per job: it is process-wide, so a per-job value
# here would reach every job running at the same time. A job pinned to another
# profile runs in its own process instead (see _run_job_in_own_process).
_janus_home: Path | None = None


def _get_janus_home() -> Path:
    """Resolve Janus home: the module hook if set, else get_janus_home()."""
    return _janus_home or get_janus_home()


def _get_lock_paths() -> tuple[Path, Path]:
    """Resolve cron lock paths at call time so profile/env changes are honored."""
    janus_home = _get_janus_home()
    lock_dir = janus_home / "cron"
    return lock_dir, lock_dir / ".tick.lock"


def _job_profile_home(job_id: str, profile: Optional[str]) -> Optional[Path]:
    """Return the home a profile-pinned job must run under, or None.

    None means the job runs in this process: it has no profile, its profile
    is the scheduler's own, or the profile no longer resolves (logged, and
    the job falls back to the scheduler's profile rather than failing).
    """
    raw_profile = str(profile or "").strip()
    if not raw_profile:
        return None

    from janus_cli.profiles import normalize_profile_name, resolve_profile_env

    normalized_profile = normalize_profile_name(raw_profile)
    try:
        profile_home = Path(resolve_profile_env(normalized_profile)).resolve()
    except (FileNotFoundError, ValueError) as exc:
        logger.warning(
            "Job '%s': configured profile %r no longer valid (%s) — "
            "falling back to scheduler default",
            job_id, raw_profile, exc,
        )
        return None
    if profile_home == _get_janus_home().resolve():
        return None
    logger.info(
        "Job '%s': using Janus profile '%s' (%s), in its own process",
        job_id,
        normalized_profile,
        profile_home,
    )
    return profile_home


def _profile_job_argv() -> list[str]:
    """Command that starts a job process (cron/profile_job.py).

    ``-P`` keeps the scheduler's working directory (wherever the gateway was
    started) off the child's ``sys.path``, where a file such as ``json.py``
    would shadow the module the job imports. The bootstrap puts the directory
    this package was loaded from first, so the child runs the same code as
    the scheduler.
    """
    package_root = str(Path(__file__).resolve().parent.parent)
    bootstrap = (
        "import sys; sys.path.insert(0, sys.argv.pop(1)); "
        "from janus_cli.private_env import receive; receive(); "
        "from cron.profile_job import run; run()"
    )
    return [sys.executable, "-P", "-c", bootstrap, package_root]


# How much of a failed job process's output goes into the job's error.
_PROFILE_JOB_OUTPUT_TAIL = 2000

# How often the scheduler checks whether a job process has written its result.
_JOB_RESULT_POLL_S = 0.1


# The running job as it was when its sandbox settings were read.
_job_at_start: contextvars.ContextVar = contextvars.ContextVar("job_at_start", default=None)


def _job_ref(job: dict, janus_home: Path):
    from cron.sandbox_jobs import ref_if_listed

    return ref_if_listed(job, janus_home)


def _sandbox_value(job: dict, janus_home: Optional[Path] = None) -> str:
    """``JANUS_TERMINAL_SANDBOX`` for *job*. Raises ``FenceError``."""
    from tools.environments.fence import value_for_run

    ref = _job_ref(job, janus_home or _get_janus_home())
    return value_for_run(str(janus_home) if janus_home else None, job=ref)


def _tell_if_sandbox_lapsed(job: dict, adapters, loop) -> None:
    """To the owner's home channel: the agent can change where a job delivers."""
    from cron.sandbox_jobs import tell_if_lapsed

    def deliver(text: str) -> Optional[str]:
        targets = [t["platform"] for t in _resolve_delivery_targets(job)]
        homes = _expand_routing_tokens("all")
        if not homes and not targets:
            return "no home channel is set"
        where = {"deliver": next((h for h in homes if h in targets), homes[0])} if homes else {}
        return _deliver_result({**job, **where}, text, adapters=adapters, loop=loop)

    tell_if_lapsed(
        job, lambda: _job_profile_home(job["id"], job.get("profile")) or _get_janus_home(), deliver)


def _cap_notice_path() -> Path:
    return _get_janus_home() / "cron" / "spend_cap_notice"


def _tell_if_spend_cap(adapters, loop) -> None:
    """Tell the owner, once a day, that a cap stopped their scheduled jobs. Never raises.

    Without it every job would just stop, which looks like a broken Janus. A
    freeze needs no message: the owner did that.
    """
    from agent.autonomy_guard import frozen
    from agent.cost_ledger import spend_cap_exceeded
    from agent.store_lock import locked_store

    try:
        reason = None if frozen() else spend_cap_exceeded()
        if not reason:
            return
        notice = _cap_notice_path()
        notice.parent.mkdir(parents=True, exist_ok=True)
        with locked_store(notice):  # the gateway and the dashboard can both tick
            if notice.exists() and time.time() - notice.stat().st_mtime < 86400:
                return
            notice.write_text(reason, encoding="utf-8")
            os.utime(notice)
        text = (f"⚠️ Janus has paused its unattended work: {reason}. Scheduled jobs, board tasks and "
                "subagents start again by themselves as the use of the last 24 hours drops. "
                "Chat still works.")
        logger.warning("%s", text)
        homes = _expand_routing_tokens("all")
        for home in homes:  # the first one that works; a home can be set for a platform that is off
            if not _deliver_result(
                    {"id": "spend-cap", "name": "spend cap", "deliver": home, "wrap_response": False},
                    text, adapters=adapters, loop=loop):
                return
        if homes:
            notice.unlink(missing_ok=True)  # it did not arrive: try again on the next tick
    except Exception as exc:
        logger.warning("Could not tell about the spend cap: %s", exc)


def _child_env(env: dict):
    """The environment of a job process, its keys out of sight of a sandboxed job."""
    from janus_cli.private_env import hidden

    return hidden(env) if env["JANUS_TERMINAL_SANDBOX"] else contextlib.nullcontext((env, {}))


def _run_job_in_own_process(
    job: dict, janus_home: Path
) -> tuple[bool, str, str, Optional[str]]:
    """Run one job in a child process whose JANUS_HOME is *janus_home*.

    For a job pinned to another profile that is the profile's home; for a
    workdir job, this scheduler's own (see run_job). Saving the output,
    delivery and marking the run stay here, in the scheduler, and the child
    keeps using this scheduler's cron storage: the job's previous runs,
    context_from sources and jobs.json are the scheduler's, not the profile's.

    The job's result is taken as soon as the child writes it. The child may
    stay up after that, until the job's background delegations finish (see
    cron/profile_job.py), so its exit is waited for on a thread of its own.
    """
    from cron.jobs import cron_storage_home

    env = dict(os.environ)
    env["JANUS_HOME"] = str(janus_home)
    env["JANUS_TERMINAL_SANDBOX"] = _sandbox_value(job, janus_home)
    popen_kwargs: dict = {"creationflags": windows_hide_flags()} if sys.platform == "win32" else {}
    tmp = Path(tempfile.mkdtemp(prefix="janus-cron-"))
    result_path = tmp / "result.json"
    output_path = tmp / "output.log"
    proc: Optional[subprocess.Popen] = None
    try:
        # The output goes to a file: a pipe nobody reads once the result is
        # in would block a child that keeps running and logging.
        with open(output_path, "w", encoding="utf-8") as output_file, \
                _child_env(env) as (child_env, env_kwargs):
            proc = subprocess.Popen(
                [*_profile_job_argv(), str(result_path)],
                stdin=subprocess.PIPE,
                stdout=output_file,
                stderr=subprocess.STDOUT,
                env=child_env,
                text=True,
                encoding="utf-8",
                errors="replace",
                **popen_kwargs,
                **env_kwargs,
            )
        payload = json.dumps({"job": job, "cron_home": str(cron_storage_home())}, default=str)
        try:
            if proc.stdin is not None:
                with proc.stdin as stdin:
                    stdin.write(payload)
        except OSError:
            pass  # the child already exited; reported below, from its output
        while not result_path.exists():
            try:
                proc.wait(timeout=_JOB_RESULT_POLL_S)
            except subprocess.TimeoutExpired:
                continue
            break
        try:
            result = json.loads(result_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            result = None
        output_tail = output_path.read_text(
            encoding="utf-8", errors="replace"
        ).strip()[-_PROFILE_JOB_OUTPUT_TAIL:]
    finally:
        _collect_job_process(job["id"], proc, tmp)

    if not isinstance(result, dict):
        detail = f":\n{output_tail}" if output_tail else ""
        raise RuntimeError(
            f"job process exited with code {proc.returncode if proc else None} "
            f"without a result{detail}"
        )
    if output_tail:
        logger.debug("Job '%s': job process output:\n%s", job["id"], output_tail)
    if "exception" in result:
        raise RuntimeError(str(result["exception"]))
    return (
        bool(result.get("success")),
        str(result.get("output") or ""),
        str(result.get("final_response") or ""),
        result.get("error"),
    )


def _collect_job_process(job_id: str, proc: Optional[subprocess.Popen], tmp: Path) -> None:
    """Wait for a job process to exit, then remove its temporary directory.

    A process still running (it is finishing the job's background
    delegations) is waited for on a daemon thread, so the scheduler never
    blocks on it.
    """
    def _wait_and_clean() -> None:
        if proc is not None:
            proc.wait()
        shutil.rmtree(tmp, ignore_errors=True)

    if proc is None or proc.poll() is not None:
        _wait_and_clean()
        return
    threading.Thread(
        target=_wait_and_clean, name=f"cron-job-{job_id}-exit", daemon=True
    ).start()


def _resolve_origin(job: dict) -> Optional[dict]:
    """Extract origin info from a job, preserving any extra routing metadata.

    Treats non-dict origins (free-form provenance strings, ints, lists from
    migration scripts or hand-edited jobs.json) as missing instead of
    crashing with ``AttributeError`` on ``origin.get(...)``. Without this
    guard, a job tagged with e.g. ``"combined-digest-replaces-x-and-y"``
    crashed every fire attempt with
    ``'str' object has no attribute 'get'`` — ``mark_job_run`` recorded the
    failure, but the next tick re-loaded the same poisoned origin and
    crashed identically until the field was patched manually (#18722).
    """
    origin = job.get("origin")
    if not isinstance(origin, dict):
        return None
    platform = origin.get("platform")
    chat_id = origin.get("chat_id")
    if platform and chat_id:
        return origin
    return None


def _cron_job_origin_log_suffix(job: dict) -> str:
    """Return safe provenance details for security warnings about a cron job.

    The scheduler normally has no live HTTP request object when it detects a
    bad stored ``context_from`` reference. Including the job's saved origin
    makes future probe logs actionable without exposing secrets: platform/chat
    metadata for gateway-created jobs, and optional source-IP fields for API
    surfaces that persist them in origin metadata.
    """
    origin = job.get("origin")
    if not isinstance(origin, dict):
        return ""

    fields = []
    for key in ("platform", "chat_id", "thread_id", "source_ip", "remote", "forwarded_for"):
        value = origin.get(key)
        if value is None:
            continue
        text = str(value).replace("\r", " ").replace("\n", " ").strip()
        if text:
            fields.append(f"origin_{key}={text[:200]!r}")
    return " " + " ".join(fields) if fields else ""


def _plugin_cron_env_var(platform_name: str) -> str:
    """Return the cron home-channel env var registered by a plugin platform.

    Falls through the platform registry so plugins that set
    ``cron_deliver_env_var`` on their ``PlatformEntry`` get cron delivery
    support without editing this module.
    """
    try:
        from janus_cli.plugins import discover_plugins
        discover_plugins()  # idempotent
        from gateway.platform_registry import platform_registry
        entry = platform_registry.get(platform_name.lower())
        if entry and entry.cron_deliver_env_var:
            return entry.cron_deliver_env_var
    except Exception:
        pass
    return ""


def _is_known_delivery_platform(platform_name: str) -> bool:
    """Whether ``platform_name`` is a valid cron delivery target.

    Hardcoded built-ins in ``_KNOWN_DELIVERY_PLATFORMS`` are checked first;
    plugin platforms registered via ``PlatformEntry`` are accepted if they
    provide a ``cron_deliver_env_var``.
    """
    name = platform_name.lower()
    if name in _KNOWN_DELIVERY_PLATFORMS:
        return True
    return bool(_plugin_cron_env_var(name))


def _resolve_home_env_var(platform_name: str) -> str:
    """Return the env var name for a platform's cron home channel.

    Built-in platforms are in ``_HOME_TARGET_ENV_VARS``; plugin platforms are
    resolved from the platform registry.
    """
    name = platform_name.lower()
    env_var = _HOME_TARGET_ENV_VARS.get(name)
    if env_var:
        return env_var
    return _plugin_cron_env_var(name)


def _get_home_target_chat_id(platform_name: str) -> str:
    """Return the configured home target chat/room ID for a delivery platform."""
    env_var = _resolve_home_env_var(platform_name)
    if not env_var:
        return ""
    value = os.getenv(env_var, "")
    if not value:
        legacy = _LEGACY_HOME_TARGET_ENV_VARS.get(env_var)
        if legacy:
            value = os.getenv(legacy, "")
    return value


def _get_home_target_thread_id(platform_name: str) -> Optional[str]:
    """Return the optional thread/topic ID for a platform home target.

    Telegram-only override: ``TELEGRAM_CRON_THREAD_ID`` takes precedence over
    ``TELEGRAM_HOME_CHANNEL_THREAD_ID`` for cron delivery. When topic mode is
    enabled, deliveries that land in the root DM (thread_id unset) end up in
    the system-only lobby where the user cannot reply — the gateway returns
    the lobby reminder and drops ``reply_to_message_id`` (#24409). Pointing
    cron at a dedicated topic via this env var lets replies work as expected
    without changing the lobby invariant.
    """
    env_var = _resolve_home_env_var(platform_name)
    if not env_var:
        return None
    if platform_name.lower() == "telegram":
        cron_thread = os.getenv("TELEGRAM_CRON_THREAD_ID", "").strip()
        if cron_thread:
            return cron_thread
    value = os.getenv(f"{env_var}_THREAD_ID", "").strip()
    if not value:
        legacy = _LEGACY_HOME_TARGET_ENV_VARS.get(env_var)
        if legacy:
            value = os.getenv(f"{legacy}_THREAD_ID", "").strip()
    return value or None


def _iter_home_target_platforms():
    """Iterate built-in + plugin platform names that expose a home channel.

    Used by the ``deliver=origin`` fallback when the job has no origin.
    """
    for name in _HOME_TARGET_ENV_VARS:
        yield name
    try:
        from janus_cli.plugins import discover_plugins
        discover_plugins()  # idempotent
        from gateway.platform_registry import platform_registry
        for entry in platform_registry.plugin_entries():
            if entry.cron_deliver_env_var and entry.name not in _HOME_TARGET_ENV_VARS:
                yield entry.name
    except Exception:
        pass


def cron_delivery_targets() -> list[dict]:
    """Return the platforms a cron job can auto-deliver to.

    Single source of truth for any UI (dashboard dropdown, etc.) that lets a
    user pick a cron delivery target. A platform is included when it is a valid
    cron delivery platform AND its gateway is configured (enabled + credentials
    present). Each entry reports whether the platform's home target (the
    room/channel cron posts to) is set — a platform can be configured for
    interactive use but still lack the home target an unattended cron job needs.

    Returns a list of dicts: ``{"id", "name", "home_target_set", "home_env_var"}``
    ordered by the gateway's canonical platform order. Callers should always
    prepend the implicit ``local`` option themselves — it needs no config.
    """
    targets: list[dict] = []
    try:
        from gateway.config import load_gateway_config

        gateway_config = load_gateway_config()
        connected = {p.value for p in gateway_config.get_connected_platforms()}
    except Exception:
        logger.debug("cron_delivery_targets: gateway config unavailable", exc_info=True)
        connected = set()

    for name in _iter_home_target_platforms():
        if name not in connected:
            continue
        if not _is_known_delivery_platform(name):
            continue
        env_var = _resolve_home_env_var(name)
        targets.append(
            {
                "id": name,
                "name": name.replace("_", " ").title(),
                "home_target_set": bool(_get_home_target_chat_id(name)),
                "home_env_var": env_var or None,
            }
        )
    return targets


def _resolve_single_delivery_target(job: dict, deliver_value: str) -> Optional[dict]:
    """Resolve one concrete auto-delivery target for a cron job."""

    origin = _resolve_origin(job)

    if deliver_value == "local":
        return None

    if deliver_value == "origin":
        if origin:
            return {
                "platform": origin["platform"],
                "chat_id": str(origin["chat_id"]),
                "thread_id": origin.get("thread_id"),
            }
        # Origin missing (e.g. job created via API/script) — try each
        # platform's home channel as a fallback instead of silently dropping.
        for platform_name in _iter_home_target_platforms():
            chat_id = _get_home_target_chat_id(platform_name)
            if chat_id:
                logger.info(
                    "Job '%s' has deliver=origin but no origin; falling back to %s home channel",
                    job.get("name", job.get("id", "?")),
                    platform_name,
                )
                return {
                    "platform": platform_name,
                    "chat_id": chat_id,
                    "thread_id": _get_home_target_thread_id(platform_name),
                }
        return None

    if ":" in deliver_value:
        platform_name, rest = deliver_value.split(":", 1)
        platform_key = platform_name.lower()

        from tools.send_message_tool import _parse_target_ref

        parsed_chat_id, parsed_thread_id, is_explicit = _parse_target_ref(platform_key, rest)
        if is_explicit:
            chat_id, thread_id = parsed_chat_id, parsed_thread_id
        else:
            chat_id, thread_id = rest, None

        # Resolve human-friendly labels like "Alice (dm)" to real IDs.
        try:
            from gateway.channel_directory import resolve_channel_name
            resolved = resolve_channel_name(platform_key, chat_id)
            if resolved:
                parsed_chat_id, parsed_thread_id, resolved_is_explicit = _parse_target_ref(platform_key, resolved)
                if resolved_is_explicit:
                    chat_id = parsed_chat_id
                    if parsed_thread_id is not None:
                        thread_id = parsed_thread_id
                else:
                    chat_id = resolved
        except Exception:
            pass

        return {
            "platform": platform_name,
            "chat_id": chat_id,
            "thread_id": thread_id,
        }

    platform_name = deliver_value
    if origin and origin.get("platform") == platform_name:
        return {
            "platform": platform_name,
            "chat_id": str(origin["chat_id"]),
            "thread_id": origin.get("thread_id"),
        }

    if not _is_known_delivery_platform(platform_name):
        return None
    chat_id = _get_home_target_chat_id(platform_name)
    if not chat_id:
        return None

    return {
        "platform": platform_name,
        "chat_id": chat_id,
        "thread_id": _get_home_target_thread_id(platform_name),
    }


def _normalize_deliver_value(deliver) -> str:
    """Normalize a stored/submitted ``deliver`` value to its canonical string form.

    The contract is that ``deliver`` is a string (``"local"``, ``"origin"``,
    ``"telegram"``, ``"telegram:-1001:17"``, or comma-separated combinations).
    Historically some callers — MCP clients passing an array, direct edits of
    ``jobs.json``, or stale code paths — have stored a list/tuple like
    ``["telegram"]``.  ``str(["telegram"])`` would serialize to the literal
    string ``"['telegram']"``, which is not a known platform and fails
    resolution silently.  Flatten lists/tuples into a comma-separated string
    so both forms work.  Returns ``"local"`` for anything falsy.
    """
    if deliver is None or deliver == "":
        return "local"
    if isinstance(deliver, (list, tuple)):
        parts = [str(p).strip() for p in deliver if str(p).strip()]
        return ",".join(parts) if parts else "local"
    return str(deliver)


# Routing intent tokens — resolved at fire time, not create time, so a
# job created before Telegram was wired up will pick up Telegram once it
# comes online.  ``all`` expands into the set of connected platforms
# (those with a configured home chat_id) in _expand_routing_tokens.
_ROUTING_TOKENS = frozenset({"all"})


def tell_owner(name: str, text: str, adapters=None, loop=None) -> bool:
    """Send *text* to the first home channel that takes it. True also when none is set."""
    homes = _expand_routing_tokens("all")
    if not homes:
        logger.info("%s", text)
    return not homes or any(
        not _deliver_result({"id": name, "name": name, "deliver": home, "wrap_response": False},
                            text, adapters=adapters, loop=loop)
        for home in homes)


def _expand_routing_tokens(part: str) -> List[str]:
    """Expand a routing-intent token to concrete platform names.

    ``all`` expands to every platform in ``_iter_home_target_platforms()``
    that has a configured home chat_id right now.  Unknown / non-token
    values pass through unchanged as a single-element list, so the caller
    can treat every token uniformly.
    """
    token = part.lower()
    if token not in _ROUTING_TOKENS:
        return [part]
    expanded: List[str] = []
    for platform_name in _iter_home_target_platforms():
        if _get_home_target_chat_id(platform_name):
            expanded.append(platform_name)
    return expanded


def _resolve_delivery_targets(job: dict) -> List[dict]:
    """Resolve all concrete auto-delivery targets for a cron job.

    Accepts the legacy comma-separated ``deliver`` string plus the
    ``all`` routing-intent token, which expands to every platform with
    a configured home channel.  Tokens may be combined with explicit
    targets: ``origin,all`` and ``all,telegram:-100:17`` both work.
    Duplicate (platform, chat_id, thread_id) tuples are collapsed by the
    existing dedup pass.
    """
    deliver = _normalize_deliver_value(job.get("deliver", "local"))
    if deliver == "local":
        return []

    raw_parts = [p.strip() for p in deliver.split(",") if p.strip()]

    # Expand routing intents.
    parts: List[str] = []
    for raw in raw_parts:
        parts.extend(_expand_routing_tokens(raw))

    seen = set()
    targets = []
    for part in parts:
        target = _resolve_single_delivery_target(job, part)
        if target:
            key = (target["platform"].lower(), str(target["chat_id"]), target.get("thread_id"))
            if key not in seen:
                seen.add(key)
                targets.append(target)
    return targets


def _resolve_delivery_target(job: dict) -> Optional[dict]:
    """Resolve the concrete auto-delivery target for a cron job, if any."""
    targets = _resolve_delivery_targets(job)
    return targets[0] if targets else None


# Media extension sets — audio routing is centralized in gateway.platforms.base
# via should_send_media_as_audio() so Telegram-specific rules stay in one place.
_VIDEO_EXTS = frozenset({'.mp4', '.mov', '.avi', '.mkv', '.webm', '.3gp'})
_IMAGE_EXTS = frozenset({'.jpg', '.jpeg', '.png', '.webp', '.gif'})


def _send_media_via_adapter(
    adapter,
    chat_id: str,
    media_files: list,
    metadata: dict | None,
    loop,
    job: dict,
    platform=None,
) -> None:
    """Send extracted MEDIA files as native platform attachments via a live adapter.

    Routes each file to the appropriate adapter method (send_voice, send_image_file,
    send_video, send_document) based on file extension — mirroring the routing logic
    in ``BasePlatformAdapter._process_message_background``.
    """
    from pathlib import Path

    from gateway.platforms.base import BasePlatformAdapter, should_send_media_as_audio

    media_files = BasePlatformAdapter.filter_media_delivery_paths(media_files)

    for media_path, _is_voice in media_files:
        try:
            ext = Path(media_path).suffix.lower()
            route_platform = platform if platform is not None else getattr(adapter, "platform", None)
            if should_send_media_as_audio(route_platform, ext, is_voice=_is_voice):
                coro = adapter.send_voice(chat_id=chat_id, audio_path=media_path, metadata=metadata)
            elif ext in _VIDEO_EXTS:
                coro = adapter.send_video(chat_id=chat_id, video_path=media_path, metadata=metadata)
            elif ext in _IMAGE_EXTS:
                coro = adapter.send_image_file(chat_id=chat_id, image_path=media_path, metadata=metadata)
            else:
                coro = adapter.send_document(chat_id=chat_id, file_path=media_path, metadata=metadata)

            from agent.async_utils import safe_schedule_threadsafe
            future = safe_schedule_threadsafe(coro, loop)
            if future is None:
                logger.warning(
                    "Job '%s': cannot send media %s, gateway loop unavailable",
                    job.get("id", "?"), media_path,
                )
                return
            try:
                result = future.result(timeout=30)
            except TimeoutError:
                future.cancel()
                raise
            if result and not getattr(result, "success", True):
                logger.warning(
                    "Job '%s': media send failed for %s: %s",
                    job.get("id", "?"), media_path, getattr(result, "error", "unknown"),
                )
        except Exception as e:
            logger.warning("Job '%s': failed to send media %s: %s", job.get("id", "?"), media_path, e)


# ---------------------------------------------------------------------------
# Delivery-obligation ledger (gateway/delivery_ledger.py)
# ---------------------------------------------------------------------------
# Cron results are journaled per target before delivery so a failed send is
# retried by the gateway's replay watcher (or `janus gateway obligations
# --replay`) instead of being lost until the job fires again. The gateway
# hands its own ledger over via set_delivery_ledger(); standalone runs
# (`janus cron run`) open one lazily on state.db.

_LEDGER_UNSET = object()
_ledger_instance: Any = _LEDGER_UNSET


def set_delivery_ledger(ledger) -> None:
    """Share the gateway's DeliveryLedger (or None to disable journaling)."""
    global _ledger_instance
    _ledger_instance = ledger


def _delivery_ledger():
    global _ledger_instance
    if _ledger_instance is _LEDGER_UNSET:
        try:
            from janus_state import SessionDB
            from gateway.delivery_ledger import DeliveryLedger
            # Resolve the path now rather than via janus_state.DEFAULT_DB_PATH,
            # which is fixed at import time and can predate a profile switch.
            _ledger_instance = DeliveryLedger.from_config(
                SessionDB(db_path=get_janus_home() / "state.db")
            )
        except Exception as e:
            logger.debug("cron: delivery ledger unavailable: %s", e)
            _ledger_instance = None
    return _ledger_instance


def _ledger_record(job: dict, platform_name: str, chat_id: str, thread_id, content: str):
    try:
        ledger = _delivery_ledger()
        if ledger is None:
            return None
        return ledger.record(
            kind="cron", platform=platform_name, chat_id=chat_id, content=content,
            thread_id=thread_id, source_ref=job.get("id"),
        )
    except Exception as e:
        logger.debug("cron: delivery ledger record failed: %s", e)
        return None


def _ledger_settle(oid, error: Optional[str] = None) -> None:
    if not oid:
        return
    try:
        ledger = _delivery_ledger()
        if ledger is None:
            return
        if error:
            ledger.settle(oid, error=error)
        else:
            from types import SimpleNamespace
            ledger.settle(oid, SimpleNamespace(success=True, message_id=None, error=None))
    except Exception as e:
        logger.debug("cron: delivery ledger settle failed: %s", e)


def _ledger_in_flight(oid):
    """Keep the obligation fresh while this thread delivers it, so the
    gateway's replay never takes a slow delivery for an abandoned one."""
    if not oid:
        return contextlib.nullcontext()
    try:
        ledger = _delivery_ledger()
        if ledger is not None:
            return ledger.sending_blocking(oid)
    except Exception as e:
        logger.debug("cron: delivery ledger heartbeat unavailable: %s", e)
    return contextlib.nullcontext()


# How long cron waits for the gateway's live adapter to deliver a result.
_LIVE_SEND_TIMEOUT_S = 60.0


class _LiveSendGate:
    """Settles, without a race, whether a live send cron gave up on had begun.

    The gateway loop calls begin() as the send starts; cron calls abandon()
    when its wait runs out, and whichever comes first wins. A send that had
    begun may already be on the platform, so it is not resent. One that had
    not begun never will, so the standalone fallback cannot post it twice.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state: Optional[str] = None

    def begin(self) -> bool:
        """True if the send may start: cron has not given up on it."""
        with self._lock:
            if self._state is None:
                self._state = "started"
            return self._state == "started"

    def abandon(self) -> bool:
        """Give up on the send. True if it had already started."""
        with self._lock:
            if self._state is None:
                self._state = "abandoned"
            return self._state == "started"


async def _gated_live_send(gate: _LiveSendGate, adapter, chat_id, content, metadata):
    if not gate.begin():
        return None
    return await adapter.send(chat_id, content, metadata=metadata)


def _deliver_result(job: dict, content: str, adapters=None, loop=None) -> Optional[str]:
    """
    Deliver job output to the configured target(s) (origin chat, specific platform, etc.).

    When ``adapters`` and ``loop`` are provided (gateway is running), tries to
    use the live adapter first — this supports E2EE rooms (e.g. Matrix) where
    the standalone HTTP path cannot encrypt.  Falls back to standalone send if
    the adapter path fails or is unavailable, but not when the live send may
    already have been delivered (it timed out after it started): that is
    reported as an error instead of being sent twice.

    Returns None on success, or an error string on failure.
    """
    targets = _resolve_delivery_targets(job)
    if not targets:
        if job.get("deliver", "local") != "local":
            msg = f"no delivery target resolved for deliver={job.get('deliver', 'local')}"
            logger.warning("Job '%s': %s", job["id"], msg)
            return msg
        return None  # local-only jobs don't deliver — not a failure

    from tools.send_message_tool import _send_to_platform
    from gateway.config import load_gateway_config, Platform

    # Optionally wrap the content with a header/footer so the user knows this
    # is a cron delivery.  Wrapping is on by default; set cron.wrap_response: false
    # in config.yaml for clean output.
    wrap_response = True
    try:
        user_cfg = load_config()
        wrap_response = job.get("wrap_response", user_cfg.get("cron", {}).get("wrap_response", True))
    except Exception:
        pass

    if wrap_response:
        task_name = job.get("name", job["id"])
        job_id = job.get("id", "")
        delivery_content = (
            f"Cronjob Response: {task_name}\n"
            f"(job_id: {job_id})\n"
            f"-------------\n\n"
            f"{content}\n\n"
            f"To stop or manage this job, send me a new message (e.g. \"stop reminder {task_name}\")."
        )
    else:
        delivery_content = content

    # Extract MEDIA: tags so attachments are forwarded as files, not raw text
    from gateway.platforms.base import BasePlatformAdapter
    media_files, cleaned_delivery_content = BasePlatformAdapter.extract_media(delivery_content)
    media_files = BasePlatformAdapter.filter_media_delivery_paths(media_files)

    try:
        config = load_gateway_config()
    except Exception as e:
        msg = f"failed to load gateway config: {e}"
        logger.error("Job '%s': %s", job["id"], msg)
        return msg

    delivery_errors = []

    for target in targets:
        platform_name = target["platform"]
        chat_id = target["chat_id"]
        thread_id = target.get("thread_id")

        # Diagnostic: log thread_id for topic-aware delivery debugging
        origin = _resolve_origin(job) or {}
        origin_thread = origin.get("thread_id")
        if origin_thread and not thread_id:
            logger.warning(
                "Job '%s': origin has thread_id=%s but delivery target lost it "
                "(deliver=%s, target=%s)",
                job["id"], origin_thread, job.get("deliver", "local"), target,
            )
        elif thread_id:
            logger.debug(
                "Job '%s': delivering to %s:%s thread_id=%s",
                job["id"], platform_name, chat_id, thread_id,
            )

        # Built-in names resolve to their enum member; plugin platform names
        # create dynamic members via Platform._missing_().
        try:
            platform = Platform(platform_name.lower())
        except (ValueError, KeyError):
            msg = f"unknown platform '{platform_name}'"
            logger.warning("Job '%s': %s", job["id"], msg)
            delivery_errors.append(msg)
            continue

        pconfig = config.platforms.get(platform)
        if not pconfig or not pconfig.enabled:
            msg = f"platform '{platform_name}' not configured/enabled"
            logger.warning("Job '%s': %s", job["id"], msg)
            delivery_errors.append(msg)
            continue

        # Journal the delivery before attempting it (see _ledger_record).
        _obligation_id = _ledger_record(
            job, platform_name, chat_id, thread_id, cleaned_delivery_content.strip(),
        )

        with _ledger_in_flight(_obligation_id):
            # Prefer the live adapter when the gateway is running — this supports E2EE
            # rooms (e.g. Matrix) where the standalone HTTP path cannot encrypt.
            runtime_adapter = (adapters or {}).get(platform)
            delivered = False
            if runtime_adapter is not None and loop is not None and getattr(loop, "is_running", lambda: False)():
                send_metadata = {"thread_id": thread_id} if thread_id else None
                try:
                    # Send cleaned text (MEDIA tags stripped) — not the raw content
                    text_to_send = cleaned_delivery_content.strip()
                    adapter_ok = True
                    if text_to_send:
                        from agent.async_utils import safe_schedule_threadsafe
                        from gateway.delivery_ledger import outcome_unknown
                        gate = _LiveSendGate()
                        future = safe_schedule_threadsafe(
                            _gated_live_send(gate, runtime_adapter, chat_id, text_to_send, send_metadata),
                            loop,
                        )
                        if future is None:
                            adapter_ok = False
                        else:
                            try:
                                send_result = future.result(timeout=_LIVE_SEND_TIMEOUT_S)
                            except TimeoutError:
                                future.cancel()
                                if not gate.abandon():
                                    raise  # it never started: the standalone path is safe
                                from types import SimpleNamespace
                                send_result = SimpleNamespace(
                                    success=False, retryable=False,
                                    error=f"timed out after {_LIVE_SEND_TIMEOUT_S:g}s",
                                )
                            if send_result and not getattr(send_result, "success", True):
                                err = getattr(send_result, "error", "unknown")
                                if outcome_unknown(str(err), retryable=bool(getattr(send_result, "retryable", False))):
                                    # The platform may already have posted it, so the
                                    # standalone path would deliver it twice. Same rule
                                    # the delivery ledger applies to its replays.
                                    msg = (
                                        f"live delivery to {platform_name}:{chat_id} may have been "
                                        f"delivered; not resent ({err})"
                                    )
                                    logger.warning("Job '%s': %s", job["id"], msg)
                                    delivery_errors.append(msg)
                                    _ledger_settle(_obligation_id, error=msg)
                                    continue
                                logger.warning(
                                    "Job '%s': live adapter send to %s:%s failed (%s), falling back to standalone",
                                    job["id"], platform_name, chat_id, err,
                                )
                                adapter_ok = False  # fall through to standalone path
                            elif (
                                send_result
                                and thread_id
                                and getattr(send_result, "raw_response", None)
                                and send_result.raw_response.get("thread_fallback")
                            ):
                                requested_thread_id = send_result.raw_response.get("requested_thread_id") or thread_id
                                msg = (
                                    f"configured thread_id {requested_thread_id} for "
                                    f"{platform_name}:{chat_id} was not found; delivered without thread_id"
                                )
                                logger.warning("Job '%s': %s", job["id"], msg)
                                delivery_errors.append(msg)

                    # Send extracted media files as native attachments via the live adapter
                    if adapter_ok and media_files:
                        _send_media_via_adapter(
                            runtime_adapter,
                            chat_id,
                            media_files,
                            send_metadata,
                            loop,
                            job,
                            platform=platform,
                        )

                    if adapter_ok:
                        logger.info("Job '%s': delivered to %s:%s via live adapter", job["id"], platform_name, chat_id)
                        delivered = True
                except Exception as e:
                    logger.warning(
                        "Job '%s': live adapter delivery to %s:%s failed (%s), falling back to standalone",
                        job["id"], platform_name, chat_id, e,
                    )

            if not delivered:
                # Standalone path: run the async send in a fresh event loop (safe from any thread)
                coro = _send_to_platform(platform, pconfig, chat_id, cleaned_delivery_content, thread_id=thread_id, media_files=media_files)
                try:
                    result = asyncio.run(coro)
                except RuntimeError:
                    # asyncio.run() checks for a running loop before awaiting the coroutine;
                    # when it raises, the original coro was never started — close it to
                    # prevent "coroutine was never awaited" RuntimeWarning, then retry in a
                    # fresh thread that has no running loop.
                    coro.close()
                    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                        future = pool.submit(asyncio.run, _send_to_platform(platform, pconfig, chat_id, cleaned_delivery_content, thread_id=thread_id, media_files=media_files))
                        result = future.result(timeout=30)
                except Exception as e:
                    msg = f"delivery to {platform_name}:{chat_id} failed: {e}"
                    logger.error("Job '%s': %s", job["id"], msg)
                    delivery_errors.append(msg)
                    _ledger_settle(_obligation_id, error=msg)
                    continue

                if result and result.get("error"):
                    msg = f"delivery error: {result['error']}"
                    logger.error("Job '%s': %s", job["id"], msg)
                    delivery_errors.append(msg)
                    _ledger_settle(_obligation_id, error=msg)
                    continue

                logger.info("Job '%s': delivered to %s:%s", job["id"], platform_name, chat_id)

            _ledger_settle(_obligation_id)

    if delivery_errors:
        return "; ".join(delivery_errors)
    return None


_DEFAULT_SCRIPT_TIMEOUT = 120  # seconds
# Backward-compatible module override used by tests and emergency monkeypatches.
_SCRIPT_TIMEOUT = _DEFAULT_SCRIPT_TIMEOUT


def _get_script_timeout() -> int:
    """Resolve cron pre-run script timeout from module/env/config with a safe default."""
    if _SCRIPT_TIMEOUT != _DEFAULT_SCRIPT_TIMEOUT:
        try:
            timeout = int(float(_SCRIPT_TIMEOUT))
            if timeout > 0:
                return timeout
        except Exception:
            logger.warning("Invalid patched _SCRIPT_TIMEOUT=%r; using env/config/default", _SCRIPT_TIMEOUT)

    env_value = os.getenv("JANUS_CRON_SCRIPT_TIMEOUT", "").strip()
    if env_value:
        try:
            timeout = int(float(env_value))
            if timeout > 0:
                return timeout
        except Exception:
            logger.warning("Invalid JANUS_CRON_SCRIPT_TIMEOUT=%r; using config/default", env_value)

    try:
        cfg = load_config() or {}
        cron_cfg = cfg.get("cron", {}) if isinstance(cfg, dict) else {}
        configured = cron_cfg.get("script_timeout_seconds")
        if configured is not None:
            timeout = int(float(configured))
            if timeout > 0:
                return timeout
    except Exception as exc:
        logger.debug("Failed to load cron script timeout from config: %s", exc)

    return _DEFAULT_SCRIPT_TIMEOUT


def _run_job_script(script_path: str, cwd: Optional[str] = None) -> tuple[bool, str]:
    """Execute a cron job's data-collection script and capture its output.

    Scripts must reside within JANUS_HOME/scripts/.  Both relative and
    absolute paths are resolved and validated against this directory to
    prevent arbitrary script execution via path traversal or absolute
    path injection.

    Supported interpreters (chosen by file extension):

    * ``.sh`` / ``.bash`` — run with ``/bin/bash``
    * anything else — run with the current Python interpreter
      (``sys.executable``), preserving the original behaviour for
      Python-based pre-check and data-collection scripts.

    Shell support lets ``no_agent=True`` jobs ship classic bash watchdogs
    (the `memory-watchdog.sh` pattern) without wrapping them in Python.

    Args:
        script_path: Path to the script.  Relative paths are resolved
            against JANUS_HOME/scripts/.  Absolute and ~-prefixed paths
            are also validated to ensure they stay within the scripts dir.
        cwd: Directory the script runs in.  Defaults to the script's own
            directory.

    Returns:
        (success, output) — on failure *output* contains the error message so the
        LLM can report the problem to the user.
    """
    scripts_dir = _get_janus_home() / "scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)
    scripts_dir_resolved = scripts_dir.resolve()

    raw = Path(script_path).expanduser()
    if raw.is_absolute():
        path = raw.resolve()
    else:
        path = (scripts_dir / raw).resolve()

    # Guard against path traversal, absolute path injection, and symlink
    # escape — scripts MUST reside within JANUS_HOME/scripts/.
    try:
        path.relative_to(scripts_dir_resolved)
    except ValueError:
        return False, (
            f"Blocked: script path resolves outside the scripts directory "
            f"({scripts_dir_resolved}): {script_path!r}"
        )

    if not path.exists():
        return False, f"Script not found: {path}"
    if not path.is_file():
        return False, f"Script path is not a file: {path}"

    return _run_script_file(path, cwd)


def _run_script_file(path: Path, cwd: Optional[str] = None) -> tuple[bool, str]:
    """Run a script that was already found fit to run; the result of ``_run_job_script``."""
    script_timeout = _get_script_timeout()

    # Pick an interpreter by extension.  Bash for .sh/.bash, Python for
    # everything else.  We deliberately do NOT honour the file's own
    # shebang: the scripts dir is trusted, but keeping the interpreter
    # choice explicit here keeps the allowed surface small and auditable.
    suffix = path.suffix.lower()
    if suffix in {".sh", ".bash"}:
        # Resolve bash dynamically so Windows (Git Bash) and Linux/macOS
        # all work.  On native Windows without Git for Windows installed
        # shutil.which returns None — fall back to a clear error rather
        # than a FileNotFoundError with a confusing "[WinError 2]"
        # traceback.
        _bash = shutil.which("bash") or (
            "/bin/bash" if os.path.isfile("/bin/bash") else None
        )
        if _bash is None:
            return False, (
                f"Cannot run .sh/.bash script {path.name!r}: bash not found on PATH. "
                "On Windows, install Git for Windows (which ships Git Bash) "
                "or rewrite the script as Python (.py)."
            )
        argv = [_bash, str(path)]
    else:
        argv = [sys.executable, str(path)]

    # Same scrub as the terminal tool: provider keys and gateway tokens stay
    # out of the script's environment. There is no override: env passthrough
    # refuses those names too.
    try:
        from tools.environments.local import _sanitize_subprocess_env

        run_env = _sanitize_subprocess_env(os.environ.copy())
    except Exception as exc:
        return False, f"Cannot prepare a safe environment for script {path.name!r}: {exc}"
    run_env["JANUS_HOME"] = str(_get_janus_home())
    try:
        from janus_constants import get_subprocess_home

        profile_home = get_subprocess_home()
        if profile_home:
            run_env["HOME"] = profile_home
    except Exception:
        pass

    from tools.environments.fence import FenceError, host_policy, owner_hint, run_as_current

    try:
        popen_kwargs = {"creationflags": windows_hide_flags()} if sys.platform == "win32" else {}
        result = run_as_current(
            argv,
            capture_output=True,
            text=True,
            timeout=script_timeout,
            cwd=cwd or str(path.parent),
            env=run_env,
            **popen_kwargs,
        )
        stdout = (result.stdout or "").strip()
        stderr = (result.stderr or "").strip()

        from agent.script_runs import record as record_script_run
        record_script_run(path, result.returncode, stderr)

        # Redact secrets from both stdout and stderr before any return path.
        try:
            from agent.redact import redact_sensitive_text
            stdout = redact_sensitive_text(stdout)
            stderr = redact_sensitive_text(stderr)
        except Exception:
            pass

        if result.returncode != 0:
            parts = [f"Script exited with code {result.returncode}"]
            if stderr:
                parts.append(f"stderr:\n{stderr}")
            if stdout:
                parts.append(f"stdout:\n{stdout}")
            policy = host_policy()
            if policy is not None and not policy.report:
                parts.append(owner_hint(policy))
            return False, "\n".join(parts)

        return True, stdout

    except subprocess.TimeoutExpired:
        return False, f"Script timed out after {script_timeout}s: {path}"
    except FenceError as exc:
        return False, f"Script not run: the terminal sandbox could not be applied: {exc}"
    except Exception as exc:
        return False, f"Script execution failed: {exc}"


def _parse_wake_gate(script_output: str) -> bool:
    """Parse the last non-empty stdout line of a cron job's pre-check script
    as a wake gate.

    The convention (ported from nanoclaw #1232): if the last stdout line is
    JSON like ``{"wakeAgent": false}``, the agent is skipped entirely — no
    LLM run, no delivery. Any other output (non-JSON, missing flag, gate
    absent, or ``wakeAgent: true``) means wake the agent normally.

    Returns True if the agent should wake, False to skip.
    """
    if not script_output:
        return True
    stripped_lines = [line for line in script_output.splitlines() if line.strip()]
    if not stripped_lines:
        return True
    last_line = stripped_lines[-1].strip()
    try:
        gate = json.loads(last_line)
    except (json.JSONDecodeError, ValueError):
        return True
    if not isinstance(gate, dict):
        return True
    return gate.get("wakeAgent", True) is not False


def _outline_cron_skill(job: dict, skill_name: str, loaded: dict, content: str) -> str | None:
    """Outline of a long attached skill (``skills.outline``), or None to send it whole.

    Attached skills work without the skills toolset, so most jobs do not have
    skill_view. A job with read_file gets the file and each section's lines.
    A job that could not open a section gets the full text.
    """
    from agent.redact import redact_sensitive_text
    from agent.skill_outline import build_outline, outline_min_chars

    min_chars = outline_min_chars()
    if min_chars is None or len(content) < min_chars:
        return None
    from toolsets import resolve_multiple_toolsets
    from tools.cronjob_tools import _scan_cron_skill_assembled
    from tools.skills_tool import _get_terminal_backend_name
    from tools.file_tools import _get_max_read_chars
    from tools.tool_output_limits import get_max_line_length, get_max_lines

    try:
        from janus_cli.config import load_config
        cfg = load_config() or {}
    except Exception:
        cfg = {}
    enabled = _resolve_cron_enabled_toolsets(job, cfg)
    tools = set(resolve_multiple_toolsets(enabled if enabled is not None else ["all"]))
    tools -= set(resolve_multiple_toolsets(_resolve_cron_disabled_toolsets(cfg)))
    if "skill_view" in tools:
        return build_outline(
            content, f'Open sections with skill_view(name="{skill_name}", section="4") or several with section="4,7".'
        )

    # read_file shows the file on disk, so it must hold the very text that was
    # checked here: no rendered template and nothing the scan would strip.
    if "read_file" not in tools or _get_terminal_backend_name() != "local":
        return None
    if not loaded.get("skill_dir"):
        return None
    path = Path(loaded["skill_dir"]) / "SKILL.md"
    try:
        on_disk = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    if on_disk != loaded.get("content") or _scan_cron_skill_assembled(on_disk)[0] != on_disk:
        return None
    max_line, max_lines, max_chars = get_max_line_length(), get_max_lines(), _get_max_read_chars()
    number_width = len(str(on_disk.count("\n") + 1)) + 1  # the "123|" before each line

    def read_file_would_change(section: str) -> bool:
        """Whether one read_file call would not return the section as it is.

        It cuts long lines, returns so many lines at most, refuses a result
        that is too large, and masks secrets.
        """
        lines = section.split("\n")
        return (
            len(lines) > max_lines
            or len(section) + number_width * len(lines) > max_chars
            or any(len(line) > max_line for line in lines)
            or redact_sensitive_text(section, code_file=True) != section
        )

    return build_outline(
        on_disk,
        f'Open a section with read_file(path="{path}") and the offset and limit shown beside it.',
        line_ranges=True,
        keep=read_file_would_change,
    )


def _build_job_prompt(job: dict, prerun_script: Optional[tuple] = None) -> str:
    """Build the effective prompt for a cron job, optionally loading one or more skills first.

    Args:
        job: The cron job dict.
        prerun_script: Optional ``(success, stdout)`` from a script that has
            already been executed by the caller (e.g. for a wake-gate check).
            When provided, the script is not re-executed and the cached
            result is used for prompt injection. When omitted, the script
            (if any) runs inline as before.
    """
    prompt = str(job.get("prompt") or "")
    skills = job.get("skills")

    # Run data-collection script if configured, inject output as context.
    script_path = job.get("script")
    if script_path:
        if prerun_script is not None:
            success, script_output = prerun_script
        else:
            success, script_output = _run_job_script(script_path)
        if success:
            if script_output:
                prompt = (
                    "## Script Output\n"
                    "The following data was collected by a pre-run script. "
                    "Use it as context for your analysis.\n\n"
                    f"```\n{script_output}\n```\n\n"
                    f"{prompt}"
                )
            else:
                # Script produced no output — nothing to report, skip AI call.
                return None
        else:
            prompt = (
                "## Script Error\n"
                "The data-collection script failed. Report this to the user.\n\n"
                f"```\n{script_output}\n```\n\n"
                f"{prompt}"
            )

    # Inject output from referenced cron jobs as context.
    context_from = job.get("context_from")
    if context_from:
        from cron.jobs import latest_job_output
        if isinstance(context_from, str):
            context_from = [context_from]
        for source_job_id in context_from:
            # Guard against path traversal — valid job IDs are 12-char hex strings
            if not source_job_id or not all(c in "0123456789abcdef" for c in source_job_id):
                logger.warning(
                    "context_from: skipping invalid job_id %r for job_id=%r name=%r%s",
                    source_job_id,
                    job.get("id"),
                    job.get("name"),
                    _cron_job_origin_log_suffix(job),
                )
                continue
            latest_output = latest_job_output(source_job_id)
            if latest_output:
                prompt = (
                    f"## Output from job '{source_job_id}'\n"
                    "The following is the most recent output from a preceding "
                    "cron job. Use it as context for your analysis.\n\n"
                    f"```\n{latest_output}\n```\n\n"
                    f"{prompt}"
                )

    # Same-job continuity: inject this job's last report unless skip_memory.
    # Isolated JANUS_HOME (Linda / Morpheus subprocess) still works — output
    # lives under that home's cron/output, never the operator ~/.janus.
    if not job.get("skip_memory"):
        from cron.jobs import last_job_report
        prior = last_job_report(str(job.get("id") or ""))
        if prior and _prior_report_is_safe(prior, job):
            prompt = (
                "## Previous run of this job\n"
                "The following is the last report this cron job gave. "
                "Use it as continuity — do not repeat "
                "unchanged findings; report only what is new or different. "
                "One exception: if this run is still blocked by the problem "
                "reported there, say so in one or two lines, with what blocks "
                "it and since when. Check first that it is still there.\n\n"
                f"```\n{prior}\n```\n\n"
                f"{prompt}"
            )

    # Always prepend cron execution guidance so the agent knows how
    # delivery works and can suppress delivery when appropriate.
    from tools.approval import _get_cron_approval_mode
    approvals = (
        "APPROVALS: Commands that need approval are refused, because nobody is "
        "here to approve them. That includes inline scripts (python -c, node -e, "
        "bash -c). To read, search or parse files, use read_file and search_files. "
        if _get_cron_approval_mode() == "deny" else ""
    )
    # Offered only when the scheduler that runs this job reads the markers;
    # otherwise they would be delivered as plain text and mean nothing. The
    # scheduler says so on the job itself (see _process_job), because a job
    # pinned to another profile builds this prompt under that profile's config.
    outcome_markers = (
        "Start that report with [BLOCKED] when someone has to act before the "
        "job can work, or with [FAILED] otherwise, then the details. "
        if job.get("_outcome_markers") is True else ""
    )
    cron_hint = (
        "[IMPORTANT: You are running as a scheduled cron job. "
        "DELIVERY: Your final response will be automatically delivered "
        "to the user — do NOT use send_message or try to deliver "
        "the output yourself. Just produce your report/output as your "
        "final response and the system handles the rest. "
        f"{approvals}"
        "SILENT: If there is genuinely nothing new to report, respond "
        "with exactly \"[SILENT]\" (nothing else) to suppress delivery. "
        "BLOCKED: A run that could not do what the job asks is not silence, "
        "even when the reason has not changed since the last run: report it "
        "in one or two lines. "
        f"{outcome_markers}"
        "Never combine [SILENT] with content — either report your "
        "findings normally, or say [SILENT] and nothing more.]\n\n"
    )
    prompt = cron_hint + prompt
    if skills is None:
        legacy = job.get("skill")
        skills = [legacy] if legacy else []
    elif isinstance(skills, str):
        skills = [skills]

    skill_names = [str(name).strip() for name in skills if str(name).strip()]
    if not skill_names:
        return _scan_assembled_cron_prompt(prompt, job, has_skills=False)

    from tools.skills_tool import skill_view
    from tools.skill_usage import bump_use
    from agent.skill_bundles import build_bundle_invocation_message, resolve_bundle_command_key

    parts = []
    skipped: list[str] = []
    outlined: list[str] = []
    for skill_name in skill_names:
        # Cron jobs historically accepted only skill names here, but the CLI/gateway
        # slash-command path lets bundles shadow skills with the same slug. Mirror
        # that behavior so `skills: ["my-bundle"]` expands bundle members instead
        # of being treated as a missing skill.
        bundle_key = resolve_bundle_command_key(skill_name.lstrip("/"))
        if bundle_key:
            bundle_payload = build_bundle_invocation_message(
                bundle_key,
                user_instruction="",
                task_id=str(job.get("id") or "") or None,
            )
            if bundle_payload:
                bundle_message, _loaded_bundle_skills, _missing_bundle_skills = bundle_payload
                if parts:
                    parts.append("")
                parts.append(bundle_message)
                continue
            logger.warning(
                "Cron job '%s': bundle '%s' could not load any skills, skipping",
                job.get("name", job.get("id")),
                skill_name,
            )
            skipped.append(skill_name)
            continue

        try:
            loaded = json.loads(skill_view(skill_name))
        except (json.JSONDecodeError, TypeError):
            logger.warning("Cron job '%s': skill '%s' returned invalid JSON, skipping", job.get("name", job.get("id")), skill_name)
            skipped.append(skill_name)
            continue
        if not loaded.get("success"):
            error = loaded.get("error") or f"Failed to load skill '{skill_name}'"
            logger.warning("Cron job '%s': skill not found, skipping — %s", job.get("name", job.get("id")), error)
            skipped.append(skill_name)
            continue

        # Bump usage so the curator sees this skill as actively used.
        try:
            bump_use(skill_name)
        except Exception:
            logger.debug("Cron job: failed to bump skill usage for '%s'", skill_name, exc_info=True)

        content = str(loaded.get("content") or "").strip()
        try:
            outline = _outline_cron_skill(job, skill_name, loaded, content)
        except Exception:
            logger.warning("Cron job '%s': could not outline skill '%s', sending it in full",
                           job.get("name", job.get("id")), skill_name, exc_info=True)
            outline = None
        loaded_note = "The full skill content is loaded below."
        if outline:
            # The scan below sees only what is sent; the rest is scanned here.
            outlined.append(content)
            content = outline.strip()
            loaded_note = "Its outline is loaded below; open the sections this job needs."
        if parts:
            parts.append("")
        parts.extend(
            [
                f'[IMPORTANT: The user has invoked the "{skill_name}" skill, indicating they want you to follow its instructions. {loaded_note}]',
                "",
                content,
            ]
        )

    if skipped:
        notice = (
            f"[IMPORTANT: The following skill(s) were listed for this job but could not be found "
            f"and were skipped: {', '.join(skipped)}. "
            f"Start your response with a brief notice so the user is aware, e.g.: "
            f"'⚠️ Skill(s) not found and skipped: {', '.join(skipped)}']"
        )
        parts.insert(0, notice)

    for full_text in outlined:
        _scan_assembled_cron_prompt(full_text, job, has_skills=True)

    if prompt:
        parts.extend(["", f"The user has provided the following instruction alongside the skill invocation: {prompt}"])
    return _scan_assembled_cron_prompt("\n".join(parts), job, has_skills=True)


def _prior_report_is_safe(prior: str, job: dict) -> bool:
    """Whether a job's last report may go into its next prompt.

    The assembled prompt is scanned as a whole and a match stops the run. A
    report that quotes such text would stop this job on every run from then
    on, so it is left out instead.
    """
    from tools.cronjob_tools import _scan_cron_prompt, _scan_cron_skill_assembled

    if job.get("skills") or job.get("skill"):
        error = _scan_cron_skill_assembled(prior)[1]
    else:
        error = _scan_cron_prompt(prior)
    if error:
        logger.warning("Cron job '%s': last report left out of the prompt — %s",
                       job.get("name") or job.get("id"), error)
    return not error


def _scan_assembled_cron_prompt(assembled: str, job: dict, *, has_skills: bool = False) -> str:
    """Scan the fully-assembled cron prompt for injection patterns. Raises
    ``CronPromptInjectionBlocked`` when a match fires so ``run_job`` can
    surface a clear refusal to the operator.

    Plugs the #3968 gap: ``_scan_cron_prompt`` runs on the user-supplied
    prompt at create/update, but skill content is loaded from disk at
    runtime and was never scanned. Since cron runs non-interactively
    (auto-approves tool calls), a malicious skill carrying an injection
    payload bypassed every gate.

    Two pattern tiers:

    - When ``has_skills=False`` (no skills attached) the assembled prompt
      is essentially the user prompt + the cron hint, so the STRICT
      ``_scan_cron_prompt`` patterns apply.
    - When ``has_skills=True`` the assembled prompt includes loaded skill
      markdown — often security docs / runbooks that *describe* attack
      commands in prose. The LOOSER ``_scan_cron_skill_assembled``
      pattern set is used: only unambiguous prompt-injection directives
      block; command-shape patterns are dropped and invisible unicode is
      sanitized (stripped + logged) rather than blocked, to avoid
      false-positives that permanently kill a job. Skill bodies are
      vetted at install time by ``skills_guard.py``.
    """
    from tools.cronjob_tools import _scan_cron_prompt, _scan_cron_skill_assembled

    if has_skills:
        # Skill content is install-time vetted by skills_guard.py. Invisible
        # unicode is sanitized (not blocked) so a stray zero-width space in a
        # skill code example can't permanently kill the job; the cleaned
        # prompt is what actually runs.
        cleaned, scan_error = _scan_cron_skill_assembled(assembled)
        assembled = cleaned
    else:
        scan_error = _scan_cron_prompt(assembled)
    if scan_error:
        job_label = job.get("name") or job.get("id") or "<unknown>"
        logger.warning(
            "Cron job '%s': assembled prompt blocked by injection scanner — %s",
            job_label,
            scan_error,
        )
        raise CronPromptInjectionBlocked(scan_error)
    return assembled


def run_job(job: dict) -> tuple[bool, str, str, Optional[str]]:
    """Execute a single cron job.

    A job pinned to another profile, or an agent job with a workdir, runs in
    a process of its own. Either job changes state that is shared by the
    whole process: a profile job loads the profile's .env into os.environ,
    and an agent workdir job points TERMINAL_CWD at its workdir. In the
    gateway or the desktop backend this process also runs other cron jobs and
    live chats, whose terminal and file tools would otherwise use that state
    for as long as the job runs. A no_agent job's workdir is only the cwd its
    script process starts in, so that job runs here.
    """
    from tools.environments.fence import FenceError

    try:
        profile_home = _job_profile_home(job["id"], job.get("profile"))
        if profile_home is not None:
            return _run_job_in_own_process(job, profile_home)
        if (job.get("workdir") or "").strip() and not job.get("no_agent"):
            return _run_job_in_own_process(job, _get_janus_home())
        return _run_job_impl(job)
    except FenceError as exc:
        error = f"Job not run: the terminal sandbox could not be applied: {exc}"
        logger.error("Job '%s': %s", job["id"], error)
        return False, "", "", error


def _script_job_cwd(job: dict) -> Optional[str]:
    """The folder a no_agent job's script runs in; None for the script's own."""
    workdir = (job.get("workdir") or "").strip()
    return workdir if workdir and Path(workdir).is_dir() else None


def _run_job_impl(job: dict) -> tuple[bool, str, str, Optional[str]]:
    """Execute a single cron job in this process, under ``terminal.sandbox``.

    The policy is set here, around everything: a skill's inline shell runs while
    the prompt is still being built, long before the agent starts.
    """
    from gateway.session_context import _VAR_MAP
    from cron.jobs import cron_storage_home
    from tools.environments.fence import FenceError, end_run, name_run

    try:
        ref = _job_ref(job, _get_janus_home())  # before the policy is made from it
        sandbox = _sandbox_value(job)
    except FenceError as exc:
        return False, "", "", f"Job not run: the terminal sandbox could not be applied: {exc}"
    if not sandbox:
        return _run_job_body(job)

    name_run(sandbox, job["id"], str(cron_storage_home()))  # a pinned job is listed here, not in its profile
    token = _VAR_MAP["JANUS_TERMINAL_SANDBOX"].set(sandbox)
    ref_token = _job_at_start.set(ref)
    if ref is not None:
        from cron.sandbox_jobs import bytecode_folder

        _VAR_MAP["PYTHONPYCACHEPREFIX"].set(str(bytecode_folder(_get_janus_home())))
    try:
        _set_job_backend()
        return _run_job_body(job)
    finally:
        _job_at_start.reset(ref_token)
        _VAR_MAP["PYTHONPYCACHEPREFIX"].set("")
        _VAR_MAP["JANUS_TERMINAL_BACKEND"].set("")
        _VAR_MAP["JANUS_TERMINAL_SANDBOX"].reset(token)
        end_run(sandbox)


def _changed_since_start(job: dict) -> Optional[str]:
    """Why a job with sandbox settings of its own may not go on, or ``None``.

    Its skills are read only after its script ran, which can take minutes.
    """
    ref = _job_at_start.get()
    if ref is None or _job_ref(job, _get_janus_home()) == ref:
        return None
    error = "Job not run: its skills or files changed while it was starting. The next run uses the new ones."
    logger.warning("Job '%s': %s", job["id"], error)
    return error


def _set_job_backend() -> None:
    """Per-job terminal backend for UNATTENDED execution (terminal.headless_backend).

    A contextvar, not os.environ: this thread shares the gateway process with
    live interactive sessions that read the process-global TERMINAL_ENV.
    """
    from gateway.session_context import _VAR_MAP

    try:
        from janus_cli.config import load_config
        from tools.environments.headless import resolve_headless_backend
        _VAR_MAP["JANUS_TERMINAL_BACKEND"].set(resolve_headless_backend(load_config()) or "")
    except Exception:
        _VAR_MAP["JANUS_TERMINAL_BACKEND"].set("")


def _run_job_body(job: dict) -> tuple[bool, str, str, Optional[str]]:
    """
    Execute a single cron job.
    
    Returns:
        Tuple of (success, full_output_doc, final_response, error_message)
    """
    job_id = job["id"]
    job_name = str(job.get("name") or job.get("prompt") or job_id or "cron job")

    # ---------------------------------------------------------------
    # no_agent short-circuit — the script IS the job, no LLM involvement.
    # ---------------------------------------------------------------
    # This mirrors the classic "run a bash script on a timer, send its
    # stdout to telegram" watchdog pattern. The agent path is skipped
    # entirely: no AIAgent, no prompt, no tool loop, no token spend.
    #
    # We check this BEFORE importing run_agent / constructing SessionDB so
    # a pure-script tick never pays for the agent machinery it isn't going
    # to use. Keep this block self-contained.
    #
    # Semantics:
    #   - script stdout (trimmed) → delivered verbatim as the final message
    #   - empty stdout            → silent run (no delivery, success=True)
    #   - non-zero exit / timeout → delivered as an error alert, success=False
    #   - wakeAgent=false gate    → treated like empty stdout (silent), since
    #                               the whole point of no_agent is that there
    #                               is no agent to wake
    if job.get("no_agent"):
        script_path = job.get("script")
        if not script_path:
            err = "no_agent=True but no script is set for this job"
            logger.error("Job '%s': %s", job_id, err)
            return False, "", "", err

        # Run the script in the workdir if configured — lets scripts use
        # predictable relative paths. For no_agent jobs this is just the
        # script's cwd (not an agent TERMINAL_CWD bridge).
        ok, output = _run_job_script(script_path, cwd=_script_job_cwd(job))

        now_iso = _janus_now().strftime("%Y-%m-%d %H:%M:%S")

        if not ok:
            # Script crashed / timed out / exited non-zero.  Deliver the
            # error so the user knows the watchdog itself broke — silent
            # failure for an alerting job is the worst-case outcome.
            alert = (
                f"⚠ Cron watchdog '{job_name}' script failed\n\n"
                f"{output}\n\n"
                f"Time: {now_iso}"
            )
            doc = (
                f"# Cron Job: {job_name}\n\n"
                f"**Job ID:** {job_id}\n"
                f"**Run Time:** {now_iso}\n"
                f"**Mode:** no_agent (script)\n"
                f"**Status:** script failed\n\n"
                f"{output}\n"
            )
            return False, doc, alert, output

        # Honour the wakeAgent gate as a silent signal — `wakeAgent: false`
        # means "nothing to report this tick", same as empty stdout.
        if not _parse_wake_gate(output):
            logger.info(
                "Job '%s' (no_agent): wakeAgent=false gate — silent run", job_id
            )
            silent_doc = (
                f"# Cron Job: {job_name}\n\n"
                f"**Job ID:** {job_id}\n"
                f"**Run Time:** {now_iso}\n"
                f"**Mode:** no_agent (script)\n"
                f"**Status:** silent (wakeAgent=false)\n"
            )
            return True, silent_doc, SILENT_MARKER, None

        if not output.strip():
            logger.info("Job '%s' (no_agent): empty stdout — silent run", job_id)
            silent_doc = (
                f"# Cron Job: {job_name}\n\n"
                f"**Job ID:** {job_id}\n"
                f"**Run Time:** {now_iso}\n"
                f"**Mode:** no_agent (script)\n"
                f"**Status:** silent (empty output)\n"
            )
            return True, silent_doc, SILENT_MARKER, None

        doc = (
            f"# Cron Job: {job_name}\n\n"
            f"**Job ID:** {job_id}\n"
            f"**Run Time:** {now_iso}\n"
            f"**Mode:** no_agent (script)\n\n"
            f"---\n\n"
            f"{output}\n"
        )
        return True, doc, output, None

    # ---------------------------------------------------------------
    # Default (LLM) path — import and construct the agent machinery now
    # that we know we actually need it. Doing these imports here instead of
    # at module top keeps no_agent ticks from paying for AIAgent / SessionDB
    # construction costs.
    # ---------------------------------------------------------------
    from run_agent import AIAgent

    # Initialize SQLite session store so cron job messages are persisted
    # and discoverable via session_search (same pattern as gateway/run.py).
    _session_db = None
    try:
        from janus_state import SessionDB
        _session_db = SessionDB()
    except Exception as e:
        logger.debug("Job '%s': SQLite session store not available: %s", job.get("id", "?"), e)

    # Wake-gate: if this job has a pre-check script, run it BEFORE building
    # the prompt so a ``{"wakeAgent": false}`` response can short-circuit
    # the whole agent run. We pass the result into _build_job_prompt so
    # the script is only executed once.
    prerun_script = None
    script_path = job.get("script")
    if script_path:
        prerun_script = _run_job_script(script_path)
        _ran_ok, _script_output = prerun_script
        if _ran_ok and not _parse_wake_gate(_script_output):
            logger.info(
                "Job '%s' (ID: %s): wakeAgent=false, skipping agent run",
                job_name, job_id,
            )
            silent_doc = (
                f"# Cron Job: {job_name}\n\n"
                f"**Job ID:** {job_id}\n"
                f"**Run Time:** {_janus_now().strftime('%Y-%m-%d %H:%M:%S')}\n\n"
                "Script gate returned `wakeAgent=false` — agent skipped.\n"
            )
            return True, silent_doc, SILENT_MARKER, None

    if changed := _changed_since_start(job):
        return False, "", "", changed
    try:
        prompt = _build_job_prompt(job, prerun_script=prerun_script)
        if changed := _changed_since_start(job):
            return False, "", "", changed
    except CronPromptInjectionBlocked as block_exc:
        # Assembled prompt (user prompt + loaded skill content) tripped the
        # injection scanner. Refuse to run the agent this tick and surface
        # a clear failure to the operator so they see WHY the scheduled job
        # didn't run and can audit the offending skill.
        logger.warning(
            "Job '%s' (ID: %s): blocked by prompt-injection scanner — %s",
            job_name, job_id, block_exc,
        )
        blocked_doc = (
            f"# Cron Job: {job_name}\n\n"
            f"**Job ID:** {job_id}\n"
            f"**Run Time:** {_janus_now().strftime('%Y-%m-%d %H:%M:%S')}\n"
            f"**Status:** BLOCKED\n\n"
            "The assembled prompt (user prompt + loaded skill content) tripped "
            "the cron injection scanner and the agent was NOT run.\n\n"
            f"**Scanner result:** {block_exc}\n\n"
            "Audit the skill(s) attached to this job for prompt-injection "
            "payloads or invisible-unicode markers. If the skill is legitimate "
            "and the match is a false positive, rephrase the content to avoid "
            "the threat pattern (`tools/cronjob_tools.py::_CRON_THREAT_PATTERNS`)."
        )
        return False, blocked_doc, "", str(block_exc)
    if prompt is None:
        logger.info("Job '%s': script produced no output, skipping AI call.", job_name)
        return True, "", SILENT_MARKER, None
    # As it will read back from the saved file, whose reader finds the answer
    # by this text's length: the answer may hold the same headings.
    saved_prompt = prompt.replace("\r\n", "\n").replace("\r", "\n")
    origin = _resolve_origin(job)
    _cron_session_id = f"cron_{job_id}_{_janus_now().strftime('%Y%m%d_%H%M%S')}"

    logger.info("Running job '%s' (ID: %s)", job_name, job_id)
    logger.info("Prompt: %s", prompt[:100])

    agent = None

    # Use ContextVars for per-job session/delivery state so parallel jobs
    # don't clobber each other's targets (os.environ is process-global).
    from gateway.session_context import set_session_vars, clear_session_vars, _VAR_MAP

    # Mark this job as a cron session so the approval system can apply
    # cron_mode. A contextvar, not os.environ: the gateway and the desktop
    # backend run this scheduler in-process, and a process-wide flag would make
    # every live chat turn after the first job a cron session (execute_code
    # blocked under cron_mode: deny, silently approved under approve). The
    # agent, tool and execute_code RPC threads all copy this context, and local
    # terminal subprocesses get the flag through their env (environments/local).
    _cron_session_token = _VAR_MAP["JANUS_CRON_SESSION"].set("1")
    # Reliability engine: the run the cron_progress tool records into.
    _progress_ctx = contextlib.ExitStack()
    if job.get("_cron_run_id"):
        _progress_ctx.enter_context(run_context(job["id"], job["_cron_run_id"]))

    # Cron execution is an internal scheduler context, not a live inbound
    # gateway message. Do not seed JANUS_SESSION_* contextvars from the
    # stored ``origin`` (which is delivery routing metadata, not a sender
    # identity). Several tool consumers branch on these vars during job
    # execution and would otherwise behave as if a real user from the
    # origin chat was driving the agent:
    #   - tools/terminal_tool.py: background-process notification routing
    #     (notify_on_complete / watch_patterns) reads JANUS_SESSION_PLATFORM
    #     and JANUS_SESSION_CHAT_ID to populate watcher_platform / chat_id,
    #     which would route completion notifications to the origin chat
    #     instead of via JANUS_CRON_AUTO_DELIVER_* below.
    #   - tools/tts_tool.py: picks Opus vs MP3 based on
    #     JANUS_SESSION_PLATFORM == "telegram".
    #   - tools/skills_tool.py + agent/prompt_builder.py: per-platform
    #     skill-disable lists and the system-prompt cache key both consume
    #     JANUS_SESSION_PLATFORM.
    #   - tools/send_message_tool.py: mirror source labelling and the
    #     send_message gate read JANUS_SESSION_PLATFORM.
    # Cron output delivery itself reads job["origin"] directly via
    # _resolve_origin(job) and the JANUS_CRON_AUTO_DELIVER_* vars set
    # below, so clearing JANUS_SESSION_* here does not affect delivery.
    _ctx_tokens = set_session_vars(
        platform="",
        chat_id="",
        chat_name="",
    )
    _cron_delivery_vars = (
        "JANUS_CRON_AUTO_DELIVER_PLATFORM",
        "JANUS_CRON_AUTO_DELIVER_CHAT_ID",
        "JANUS_CRON_AUTO_DELIVER_THREAD_ID",
    )
    for _var_name in _cron_delivery_vars:
        _VAR_MAP[_var_name].set("")
    _set_job_backend()

    # Per-job working directory.  When set (and validated at create/update
    # time), we point TERMINAL_CWD at it so:
    #   - build_context_files_prompt() picks up AGENTS.md / CLAUDE.md /
    #     .cursorrules from the job's project dir, AND
    #   - the terminal, file, and code-exec tools run commands from there.
    #
    # run_job runs a workdir job in a process of its own, so this change to
    # os.environ["TERMINAL_CWD"] never reaches other cron jobs or live chats.
    # For workdir-less jobs we leave TERMINAL_CWD untouched — preserves the
    # original behaviour (skip_context_files=True, tools use whatever cwd the
    # scheduler has).
    _job_workdir = (job.get("workdir") or "").strip() or None
    if _job_workdir and not Path(_job_workdir).is_dir():
        # Directory was removed between create-time validation and now.  Log
        # and drop back to old behaviour rather than crashing the job.
        logger.warning(
            "Job '%s': configured workdir %r no longer exists — running without it",
            job_id, _job_workdir,
        )
        _job_workdir = None
    _prior_terminal_cwd = os.environ.get("TERMINAL_CWD", "_UNSET_")
    if _job_workdir:
        os.environ["TERMINAL_CWD"] = _job_workdir
        logger.info("Job '%s': using workdir %s", job_id, _job_workdir)

    try:
        # Re-read .env and config.yaml fresh every run so provider/key
        # changes take effect without a gateway restart.
        from dotenv import load_dotenv
        try:
            load_dotenv(str(_get_janus_home() / ".env"), override=True, encoding="utf-8")
        except UnicodeDecodeError:
            load_dotenv(str(_get_janus_home() / ".env"), override=True, encoding="latin-1")

        delivery_target = _resolve_delivery_target(job)
        if delivery_target:
            _VAR_MAP["JANUS_CRON_AUTO_DELIVER_PLATFORM"].set(delivery_target["platform"])
            _VAR_MAP["JANUS_CRON_AUTO_DELIVER_CHAT_ID"].set(str(delivery_target["chat_id"]))
            _VAR_MAP["JANUS_CRON_AUTO_DELIVER_THREAD_ID"].set(
                ""
                if delivery_target.get("thread_id") is None
                else str(delivery_target["thread_id"])
            )

        model = job.get("model") or os.getenv("JANUS_MODEL") or ""

        # Load config.yaml for model, reasoning, prefill, toolsets, provider routing
        _cfg = {}
        try:
            import yaml
            _cfg_path = str(_get_janus_home() / "config.yaml")
            if os.path.exists(_cfg_path):
                with open(_cfg_path, encoding="utf-8") as _f:
                    _cfg = yaml.safe_load(_f) or {}
                _cfg = _expand_env_vars(_cfg)
                _model_cfg = _cfg.get("model", {})
                if not job.get("model"):
                    if isinstance(_model_cfg, str):
                        model = _model_cfg
                    elif isinstance(_model_cfg, dict):
                        model = _model_cfg.get("default", model)
        except Exception as e:
            logger.warning("Job '%s': failed to load config.yaml, using defaults: %s", job_id, e)

        # Apply IPv4 preference if configured.
        try:
            from janus_constants import apply_ipv4_preference
            _net_cfg = _cfg.get("network", {})
            if isinstance(_net_cfg, dict) and _net_cfg.get("force_ipv4"):
                apply_ipv4_preference(force=True)
        except Exception:
            pass

        # Reasoning config from config.yaml
        from janus_constants import parse_reasoning_effort
        effort = str(_cfg.get("agent", {}).get("reasoning_effort", "")).strip()
        reasoning_config = parse_reasoning_effort(effort)

        # Prefill messages from env or config.yaml. The top-level
        # prefill_messages_file key is canonical; agent.prefill_messages_file is
        # retained as a legacy fallback for older CLI/godmode configs.
        prefill_messages = None
        agent_cfg = _cfg.get("agent", {}) if isinstance(_cfg.get("agent", {}), dict) else {}
        prefill_file = (
            os.getenv("JANUS_PREFILL_MESSAGES_FILE", "")
            or _cfg.get("prefill_messages_file", "")
            or agent_cfg.get("prefill_messages_file", "")
        )
        if prefill_file:
            pfpath = Path(prefill_file).expanduser()
            if not pfpath.is_absolute():
                pfpath = _get_janus_home() / pfpath
            if pfpath.exists():
                try:
                    with open(pfpath, "r", encoding="utf-8") as _pf:
                        prefill_messages = json.load(_pf)
                    if not isinstance(prefill_messages, list):
                        prefill_messages = None
                except Exception as e:
                    logger.warning("Job '%s': failed to parse prefill messages file '%s': %s", job_id, pfpath, e)
                    prefill_messages = None

        # Max iterations
        max_iterations = _cfg.get("agent", {}).get("max_turns") or _cfg.get("max_turns") or 90

        # Provider routing
        pr = _cfg.get("provider_routing", {})

        from janus_cli.runtime_provider import (
            resolve_runtime_provider,
            format_runtime_provider_error,
        )
        from janus_cli.auth import AuthError
        try:
            # Do not inject JANUS_INFERENCE_PROVIDER here. resolve_runtime_provider()
            # already prefers persisted config over stale shell/env overrides when
            # no explicit provider is requested. Passing the env var here short-
            # circuits that precedence and can resurrect old providers (for
            # example DeepSeek) for cron jobs that do not pin provider/model.
            runtime_kwargs = {
                "requested": job.get("provider"),
            }
            if job.get("base_url"):
                runtime_kwargs["explicit_base_url"] = job.get("base_url")
            runtime = resolve_runtime_provider(**runtime_kwargs)
        except AuthError as auth_exc:
            # Primary provider auth failed — try fallback chain before giving up.
            logger.warning("Job '%s': primary auth failed (%s), trying fallback", job_id, auth_exc)
            fb = _cfg.get("fallback_providers") or _cfg.get("fallback_model")
            fb_list = (fb if isinstance(fb, list) else [fb]) if fb else []
            runtime = None
            for entry in fb_list:
                if not isinstance(entry, dict):
                    continue
                try:
                    fb_kwargs = {"requested": entry.get("provider")}
                    if entry.get("base_url"):
                        fb_kwargs["explicit_base_url"] = entry["base_url"]
                    if entry.get("api_key"):
                        fb_kwargs["explicit_api_key"] = entry["api_key"]
                    runtime = resolve_runtime_provider(**fb_kwargs)
                    logger.info("Job '%s': fallback resolved to %s", job_id, runtime.get("provider"))
                    break
                except Exception as fb_exc:
                    logger.debug("Job '%s': fallback %s failed: %s", job_id, entry.get("provider"), fb_exc)
            if runtime is None:
                raise RuntimeError(format_runtime_provider_error(auth_exc)) from auth_exc
        except Exception as exc:
            message = format_runtime_provider_error(exc)
            raise RuntimeError(message) from exc

        fallback_model = _cfg.get("fallback_providers") or _cfg.get("fallback_model") or None
        credential_pool = None
        runtime_provider = str(runtime.get("provider") or "").strip().lower()
        if runtime_provider:
            try:
                from agent.credential_pool import load_pool
                pool = load_pool(runtime_provider)
                if pool.has_credentials():
                    credential_pool = pool
                    logger.info(
                        "Job '%s': loaded credential pool for provider %s with %d entries",
                        job_id,
                        runtime_provider,
                        len(pool.entries()),
                    )
            except Exception as e:
                logger.debug("Job '%s': failed to load credential pool for %s: %s", job_id, runtime_provider, e)

        # Initialize MCP servers so configured mcp_servers are available to
        # the agent's tool registry before AIAgent is constructed. Without
        # this, cron jobs never saw any MCP tools — only the gateway / CLI
        # paths called discover_mcp_tools() at startup. Idempotent: subsequent
        # ticks short-circuit on already-connected servers inside
        # register_mcp_servers(). Non-fatal on failure: a broken MCP server
        # shouldn't kill an otherwise-working cron job. See #4219.
        try:
            from tools.mcp_tool import discover_mcp_tools
            _mcp_tools = discover_mcp_tools()
            if _mcp_tools:
                logger.info(
                    "Job '%s': %d MCP tool(s) available",
                    job_id, len(_mcp_tools),
                )
        except Exception as _mcp_exc:
            logger.warning(
                "Job '%s': MCP initialization failed (non-fatal): %s",
                job_id, _mcp_exc,
            )

        _cron_enabled, _cron_disabled = _cron_toolsets(job, _cfg)
        agent = AIAgent(
            model=model,
            api_key=runtime.get("api_key"),
            base_url=runtime.get("base_url"),
            provider=runtime.get("provider"),
            api_mode=runtime.get("api_mode"),
            acp_command=runtime.get("command"),
            acp_args=runtime.get("args"),
            max_iterations=max_iterations,
            reasoning_config=reasoning_config,
            prefill_messages=prefill_messages,
            fallback_model=fallback_model,
            credential_pool=credential_pool,
            providers_allowed=pr.get("only"),
            providers_ignored=pr.get("ignore"),
            providers_order=pr.get("order"),
            provider_sort=pr.get("sort"),
            openrouter_min_coding_score=(_cfg.get("openrouter") or {}).get("min_coding_score"),
            enabled_toolsets=_cron_enabled,
            disabled_toolsets=_cron_disabled,
            quiet_mode=True,
            # Cron jobs should always inherit the user's SOUL.md identity from
            # JANUS_HOME. When a workdir is configured, also inject project
            # context files (AGENTS.md / CLAUDE.md / .cursorrules) from there.
            # Without a workdir, keep cwd context discovery disabled.
            skip_context_files=not bool(_job_workdir),
            load_soul_identity=True,
            # Default False: cron loads MEMORY.md / USER.md (read-only — the
            # memory toolset is in disabled_toolsets). Per-job skip_memory=True
            # restores the old goldfish behaviour for hermetic watchdogs.
            skip_memory=bool(job.get("skip_memory", False)),
            platform="cron",
            session_id=_cron_session_id,
            session_db=_session_db,
        )
        
        # Run the agent with an *inactivity*-based timeout: the job can run
        # for hours if it's actively calling tools / receiving stream tokens,
        # but a hung API call or stuck tool with no activity for the configured
        # duration is caught and killed.  Default 600s (10 min inactivity);
        # override via JANUS_CRON_TIMEOUT env var.  0 = unlimited.
        #
        # Uses the agent's built-in activity tracker (updated by
        # _touch_activity() on every tool call, API call, and stream delta).
        _raw_cron_timeout = os.getenv("JANUS_CRON_TIMEOUT", "").strip()
        if _raw_cron_timeout:
            try:
                _cron_timeout = float(_raw_cron_timeout)
            except (ValueError, TypeError):
                logger.warning(
                    "Invalid JANUS_CRON_TIMEOUT=%r; using default 600s",
                    _raw_cron_timeout,
                )
                _cron_timeout = 600.0
        else:
            _cron_timeout = 600.0
        _cron_inactivity_limit = _cron_timeout if _cron_timeout > 0 else None
        _POLL_INTERVAL = 5.0
        _cron_pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        # Preserve scheduler-scoped ContextVar state (for example skill-declared
        # env passthrough registrations) when the cron run hops into the worker
        # thread used for inactivity timeout monitoring.
        _cron_context = contextvars.copy_context()
        _cron_future = _cron_pool.submit(_cron_context.run, agent.run_conversation, prompt)
        _inactivity_timeout = False
        try:
            if _cron_inactivity_limit is None:
                # Unlimited — just wait for the result.
                result = _cron_future.result()
            else:
                result = None
                while True:
                    done, _ = concurrent.futures.wait(
                        {_cron_future}, timeout=_POLL_INTERVAL,
                    )
                    if done:
                        result = _cron_future.result()
                        break
                    # Agent still running — check inactivity.
                    _idle_secs = 0.0
                    if hasattr(agent, "get_activity_summary"):
                        try:
                            _act = agent.get_activity_summary()
                            _idle_secs = _act.get("seconds_since_activity", 0.0)
                        except Exception:
                            pass
                    if _idle_secs >= _cron_inactivity_limit:
                        _inactivity_timeout = True
                        break
        except Exception:
            _cron_pool.shutdown(wait=False, cancel_futures=True)
            raise
        finally:
            _cron_pool.shutdown(wait=False, cancel_futures=True)

        if _inactivity_timeout:
            # Build diagnostic summary from the agent's activity tracker.
            _activity = {}
            if hasattr(agent, "get_activity_summary"):
                try:
                    _activity = agent.get_activity_summary()
                except Exception:
                    pass
            _last_desc = _activity.get("last_activity_desc", "unknown")
            _secs_ago = _activity.get("seconds_since_activity", 0)
            _cur_tool = _activity.get("current_tool")
            _iter_n = _activity.get("api_call_count", 0)
            _iter_max = _activity.get("max_iterations", 0)

            logger.error(
                "Job '%s' idle for %.0fs (inactivity limit %.0fs) "
                "| last_activity=%s | iteration=%s/%s | tool=%s",
                job_name, _secs_ago, _cron_inactivity_limit,
                _last_desc, _iter_n, _iter_max,
                _cur_tool or "none",
            )
            if hasattr(agent, "interrupt"):
                agent.interrupt("Cron job timed out (inactivity)")
            raise TimeoutError(
                f"Cron job '{job_name}' idle for "
                f"{int(_secs_ago)}s (limit {int(_cron_inactivity_limit)}s) "
                f"— last activity: {_last_desc}"
            )

        # Guard against non-dict returns from run_conversation under error conditions
        if not isinstance(result, dict):
            raise RuntimeError(
                f"agent.run_conversation returned {type(result).__name__} instead of dict: {result!r}"
            )

        # If the agent itself reported failure (e.g. all retries exhausted on
        # API errors, model abort, mid-run interrupt), do not silently mark the
        # job as successful. run_agent populates `failed=True`/`completed=False`
        # on these paths and may put the error into `final_response`, which
        # would otherwise be delivered as if it were the agent's reply and the
        # job's `last_status` set to "ok". Raise so the except handler below
        # builds the proper failure tuple. (issue #17855)
        if result.get("failed") is True or result.get("completed") is False:
            _err_text = (
                result.get("error")
                or (result.get("final_response") or "").strip()
                or "agent reported failure"
            )
            raise RuntimeError(_err_text)

        final_response = result.get("final_response", "") or ""
        # Strip leaked placeholder text that upstream may inject on empty completions.
        if final_response.strip() == "(No response generated)":
            final_response = ""
        # Use a separate variable for log display; keep final_response clean
        # for delivery logic (an empty response is reported as a failed run).
        logged_response = final_response if final_response else "(No response generated)"
        
        output = f"""# Cron Job: {job_name}

**Job ID:** {job_id}
**Run Time:** {_janus_now().strftime('%Y-%m-%d %H:%M:%S')}
**Schedule:** {job.get('schedule_display', 'N/A')}
**Prompt Length:** {len(saved_prompt)} characters

## Prompt

{saved_prompt}

## Response

{logged_response}
"""
        
        logger.info("Job '%s' completed successfully", job_name)
        return True, output, final_response, None
        
    except Exception as e:
        error_msg = f"{type(e).__name__}: {str(e)}"
        logger.exception("Job '%s' failed: %s", job_name, error_msg)
        
        output = f"""# Cron Job: {job_name} (FAILED)

**Job ID:** {job_id}
**Run Time:** {_janus_now().strftime('%Y-%m-%d %H:%M:%S')}
**Schedule:** {job.get('schedule_display', 'N/A')}
**Prompt Length:** {len(saved_prompt)} characters

## Prompt

{saved_prompt}

## Error

```
{error_msg}
```
"""
        return False, output, "", error_msg

    finally:
        # Restore TERMINAL_CWD to whatever it was before this job ran.  We
        # only ever mutate it when the job has a workdir, and that job runs
        # in its own process (see run_job).
        if _job_workdir:
            if _prior_terminal_cwd == "_UNSET_":
                os.environ.pop("TERMINAL_CWD", None)
            else:
                os.environ["TERMINAL_CWD"] = _prior_terminal_cwd
        # Clean up ContextVar session/delivery state for this job.
        clear_session_vars(_ctx_tokens)
        for _var_name in _cron_delivery_vars:
            _VAR_MAP[_var_name].set("")
        _VAR_MAP["JANUS_TERMINAL_BACKEND"].set("")
        _VAR_MAP["JANUS_CRON_SESSION"].reset(_cron_session_token)
        _progress_ctx.close()
        if _session_db:
            # Title the cron session from the job (name → short prompt → id) so
            # sidebars/history show a meaningful label instead of the injected
            # "[IMPORTANT: …]" hint that is the session's first message. Set here
            # (not at create time) so the agent's own INSERT keeps model /
            # system_prompt; this only UPDATEs the title column. The run-time
            # suffix keeps it unique against the sessions.title index across runs.
            try:
                _title_base = " ".join(job_name.split())[:60].strip() or f"cron {job_id}"
                _cron_title = f"{_title_base} · {_janus_now().strftime('%b %d %H:%M')}"
                _session_db.set_session_title(_cron_session_id, _cron_title)
            except (Exception, KeyboardInterrupt) as e:
                logger.debug("Job '%s': failed to set cron session title: %s", job_id, e)
            try:
                _session_db.end_session(_cron_session_id, "cron_complete")
            except (Exception, KeyboardInterrupt) as e:
                logger.debug("Job '%s': failed to end session: %s", job_id, e)
            try:
                _session_db.close()
            except (Exception, KeyboardInterrupt) as e:
                logger.debug("Job '%s': failed to close SQLite session store: %s", job_id, e)
        # Release subprocesses, terminal sandboxes, browser daemons, and the
        # main OpenAI/httpx client held by this ephemeral cron agent. Without
        # this, a gateway that ticks cron every N minutes leaks fds per job
        # until it hits EMFILE (#10200 / "too many open files").
        try:
            if agent is not None:
                agent.close()
        except (Exception, KeyboardInterrupt) as e:
            logger.debug("Job '%s': failed to close agent resources: %s", job_id, e)
        # Each cron run spins up a short-lived worker thread whose event loop
        # dies as soon as the ``ThreadPoolExecutor`` shuts down. Any async
        # httpx clients cached under that loop are now unusable — reap them
        # so their transports don't accumulate in the process-global cache.
        try:
            from agent.auxiliary_client import cleanup_stale_async_clients
            cleanup_stale_async_clients()
        except Exception as e:
            logger.debug("Job '%s': failed to reap stale auxiliary clients: %s", job_id, e)


def tick(verbose: bool = True, adapters=None, loop=None, sync: bool = True) -> int:
    """
    Check and run all due jobs.
    
    Uses a file lock so only one tick runs at a time, even if the gateway's
    in-process ticker and a standalone daemon or manual tick overlap.
    
    Args:
        verbose: Whether to print status messages
        adapters: Optional dict mapping Platform → live adapter (from gateway)
        loop: Optional asyncio event loop (from gateway) for live adapter sends
    
    Returns:
        Number of jobs executed (0 if another tick is already running)
    """
    # Safety floor (move 3): if autonomy is frozen or a rolling spend cap is
    # hit, skip the ENTIRE tick cleanly — before advancing next_run_at, running
    # any job, or marking anything. This is checked at the PROCESS (ambient) home
    # so a single `janus autonomy freeze` is a global kill switch that stops all
    # cron LLM work regardless of a job's per-profile home; and it is a benign
    # skip (jobs stay due for the next tick), NOT a failure — so it never delivers
    # a "failed" alert, burns a repeat quota, or auto-deletes a limited-repeat job.
    # Zero-cost no_agent script jobs are also paused while frozen; unfreeze to
    # resume. The per-agent-turn per-session ceiling (B-PR2) still bounds any job
    # already in flight when the freeze/cap engaged.
    try:
        from agent.autonomy_guard import blocked_reason
        _blocked = blocked_reason()
    except Exception:
        _blocked = None
    if _blocked:
        if verbose:
            logger.warning("Cron tick skipped — %s (autonomy safety floor).", _blocked)
        _tell_if_spend_cap(adapters, loop)
        return 0

    lock_dir, lock_file = _get_lock_paths()
    lock_dir.mkdir(parents=True, exist_ok=True)

    # Cross-platform file locking: fcntl on Unix, msvcrt on Windows
    lock_fd = None
    try:
        lock_fd = open(lock_file, "w", encoding="utf-8")
        if fcntl:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        elif msvcrt:
            msvcrt.locking(lock_fd.fileno(), msvcrt.LK_NBLCK, 1)
    except (OSError, IOError):
        logger.debug("Tick skipped — another instance holds the lock")
        if lock_fd is not None:
            lock_fd.close()
        return 0

    try:
        due_jobs = get_due_jobs()

        if verbose and not due_jobs:
            logger.info("%s - No jobs due", _janus_now().strftime('%H:%M:%S'))
            return 0

        if verbose:
            logger.info("%s - %s job(s) due", _janus_now().strftime('%H:%M:%S'), len(due_jobs))

        # Advance next_run_at for all recurring jobs FIRST, under the file lock,
        # before any execution begins.  This preserves at-most-once semantics.
        # For parallel jobs that are already running, advance_next_run keeps
        # bumping next_run_at forward so the grace window never expires.
        # mark_job_run() overwrites next_run_at on completion.
        for job in due_jobs:
            advance_next_run(job["id"])

        # Resolve max parallel workers: env var > config.yaml > unbounded.
        # Set JANUS_CRON_MAX_PARALLEL=1 to restore old serial behaviour.
        _max_workers: Optional[int] = None
        try:
            _env_par = os.getenv("JANUS_CRON_MAX_PARALLEL", "").strip()
            if _env_par:
                _max_workers = int(_env_par) or None
        except (ValueError, TypeError):
            logger.warning("Invalid JANUS_CRON_MAX_PARALLEL value; defaulting to unbounded")
        if _max_workers is None:
            try:
                _ucfg = load_config() or {}
                _cfg_par = (
                    _ucfg.get("cron", {}) if isinstance(_ucfg, dict) else {}
                ).get("max_parallel_jobs")
                if _cfg_par is not None:
                    _max_workers = int(_cfg_par) or None
            except Exception:
                pass

        if verbose:
            logger.info(
                "Running %d job(s) in parallel (max_workers=%s)",
                len(due_jobs),
                _max_workers if _max_workers else "unbounded",
            )

        def _record_history(job_id, started_at, outcome, success, error,
                            delivery_error=None, output_file=None, *,
                            run_id=None, with_receipt=False):
            """Append one run to the job's history; never breaks the tick."""
            try:
                run_id = run_id or uuid.uuid4().hex[:12]
                entry = {
                    "run_id": run_id,
                    "started_at": started_at,
                    "finished_at": _janus_now().isoformat(),
                    "attempt": 1,
                    "outcome": outcome,
                    "status": "ok" if success else "error",
                    "error": str(error)[:500] if error else None,
                    "delivery_error": (
                        str(delivery_error)[:500] if delivery_error else None
                    ),
                    "output_file": Path(output_file).name if output_file else None,
                }
                if with_receipt:
                    entry.update(receipt_summary(read_receipt(job_id, run_id)))
                record_run(job_id, entry)
                if with_receipt:
                    prune_receipts(job_id)
            except Exception as he:
                logger.warning("Could not record run history for job %s: %s", job_id, he)

        def _process_job(job: dict) -> bool:
            """Run one due job end-to-end: execute, save, deliver, mark."""
            started_at = _janus_now().isoformat()
            try:
                _rcfg = load_config() or {}
                reliability_on = reliability_enabled(_rcfg)
                with_receipt = reliability_on and progress_enabled(job, _rcfg)
            except Exception:
                reliability_on = with_receipt = False
            run_id = uuid.uuid4().hex[:12]
            _tell_if_sandbox_lapsed(job, adapters, loop)
            try:
                # The stored job is never changed: these notes ride on a copy,
                # which also reaches a job that runs in its own process.
                run_target = job
                if reliability_on:
                    run_target = {**job, "_outcome_markers": True}
                    if with_receipt:
                        run_target["_cron_run_id"] = run_id
                success, output, final_response, error = run_job(run_target)

                output_file = save_job_output(job["id"], output)
                if verbose:
                    logger.info("Output saved to: %s", output_file)

                # An empty final_response is a soft failure, so last_status is
                # not "ok" (issue #8585). Decided before delivery, so the user
                # is told instead of hearing nothing.
                if success and not final_response.strip():
                    success = False
                    error = "Agent completed but produced empty response (model error, timeout, or misconfiguration)"

                # Deliver the final response to the origin/target chat.
                # If the response starts with [SILENT], skip delivery (but
                # output is already saved above).  Failed jobs always deliver.
                deliver_content = final_response if success else f"⚠️ Cron job '{job.get('name', job['id'])}' failed:\n{error}"
                should_deliver = bool(deliver_content.strip())
                if should_deliver and success and is_silent_response(deliver_content):
                    logger.info("Job '%s': agent returned %s — skipping delivery", job["id"], SILENT_MARKER)
                    should_deliver = False

                delivery_error = None
                if should_deliver:
                    try:
                        delivery_error = _deliver_result(job, deliver_content, adapters=adapters, loop=loop)
                    except Exception as de:
                        delivery_error = str(de)
                        logger.error("Delivery failed for job %s: %s", job["id"], de)

                if reliability_on:
                    outcome = unverified_outcome(success)
                    if success:
                        # The run itself says it could not do the task. It was
                        # delivered as the job's own report; it is not "ok".
                        declared, reason = declared_outcome(final_response)
                        if declared:
                            outcome, success, error = declared, False, reason
                    mark_job_run(job["id"], success, error,
                                 delivery_error=delivery_error, outcome=outcome)
                    _record_history(job["id"], started_at, outcome, success, error,
                                    delivery_error, output_file,
                                    run_id=run_id, with_receipt=with_receipt)
                else:
                    mark_job_run(job["id"], success, error, delivery_error=delivery_error)
                try:
                    from agent.outbound_webhooks import emit_cron_complete
                    emit_cron_complete(
                        job_id=str(job["id"]),
                        name=str(job.get("name") or ""),
                        success=bool(success),
                        error=error,
                    )
                except Exception:
                    logger.debug("cron outbound webhook emit failed", exc_info=True)
                return True

            except Exception as e:
                logger.error("Error processing job %s: %s", job['id'], e)
                if reliability_on:
                    mark_job_run(job["id"], False, str(e), outcome="failed")
                    _record_history(job["id"], started_at, "failed", False, str(e),
                                    run_id=run_id, with_receipt=with_receipt)
                else:
                    mark_job_run(job["id"], False, str(e))
                try:
                    from agent.outbound_webhooks import emit_cron_complete
                    emit_cron_complete(
                        job_id=str(job["id"]),
                        name=str(job.get("name") or ""),
                        success=False,
                        error=str(e),
                    )
                except Exception:
                    logger.debug("cron outbound webhook emit failed", exc_info=True)
                return False

        _results: list = []
        _all_futures: list = []

        def _submit_with_guard(job: dict, pool: concurrent.futures.ThreadPoolExecutor):
            """Submit a job fire-and-forget with the in-flight dedup guard.

            Returns the future, or None if the job was skipped because a prior
            tick's run of the same job is still in flight.  The running-set
            membership is released in the worker's finally block.
            """
            job_id = job["id"]
            with _running_lock:
                if job_id in _running_job_ids:
                    logger.info("Job '%s' already running — skipping", job.get("name", job_id))
                    return None
                _running_job_ids.add(job_id)
            _ctx = contextvars.copy_context()

            def _run_and_release(j=job, ctx=_ctx):
                try:
                    return ctx.run(_process_job, j)
                finally:
                    with _running_lock:
                        _running_job_ids.discard(j["id"])

            return pool.submit(_run_and_release)

        # Persistent pool, non-blocking dispatch, for every due job.
        # Jobs that are already running (from a previous tick) are skipped.
        # mark_job_run() updates next_run_at on completion, so the next tick
        # after completion finds the job due again naturally.  No catch-up
        # queue needed.
        if due_jobs:
            pool = _get_parallel_pool(_max_workers)
            for job in due_jobs:
                fut = _submit_with_guard(job, pool)
                if fut is None:
                    continue
                _all_futures.append(fut)
                if not sync:
                    _results.append(True)  # optimistically counted

        # Best-effort sweep of MCP stdio subprocesses that survived their
        # session teardown.  Must run AFTER jobs finish so active sessions
        # (including live user chats) are never touched — only PIDs explicitly
        # detected as orphans in tools.mcp_tool._run_stdio's finally block are
        # reaped.
        def _sweep_mcp_orphans() -> None:
            try:
                from tools.mcp_tool import _kill_orphaned_mcp_children
                _kill_orphaned_mcp_children()
            except Exception as _e:
                logger.debug("Post-tick MCP orphan cleanup failed: %s", _e)

        if sync:
            # Sync mode (tests / manual ticks): wait for all dispatched jobs,
            # collect results, then sweep once.
            for f in concurrent.futures.as_completed(_all_futures):
                try:
                    _results.append(f.result())
                except Exception as exc:
                    logger.error("Cron job future failed: %s", exc)
                    _results.append(False)
            _sweep_mcp_orphans()
            return sum(_results)

        # Async (gateway ticker) mode: don't block.  Sweep orphans via a
        # done-callback fired after the LAST dispatched job completes, so the
        # sweep still happens after jobs finish without stalling the tick.
        if _all_futures:
            _remaining = [len(_all_futures)]

            def _on_done(_f: concurrent.futures.Future) -> None:
                _remaining[0] -= 1
                if _remaining[0] <= 0:
                    _sweep_mcp_orphans()

            for _f in _all_futures:
                _f.add_done_callback(_on_done)
        else:
            # Nothing dispatched (all skipped / no due jobs) — sweep inline.
            _sweep_mcp_orphans()

        return sum(_results)
    finally:
        if fcntl:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            except (OSError, IOError):
                pass
        elif msvcrt:
            try:
                msvcrt.locking(lock_fd.fileno(), msvcrt.LK_UNLCK, 1)
            except (OSError, IOError):
                pass
        lock_fd.close()


if __name__ == "__main__":
    tick(verbose=True)
