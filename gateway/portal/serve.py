"""Starts the portal server in place of the normal gateway."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
from typing import Any, Mapping

from aiohttp import web
from aiohttp.web_protocol import RequestHandler

from agent import isolation
from janus_constants import get_janus_home
from gateway.portal.config import PortalConfig, PortalConfigError, _is_loopback
from gateway.portal.server import ApiError, PortalServer

logger = logging.getLogger(__name__)

_MIN_KEY_CHARS = 16


def check_ready(config: PortalConfig, api_key: str, platforms: Mapping[str, bool]) -> None:
    """Raise PortalConfigError unless this profile is fit for portal mode only."""
    from janus_cli.auth import has_usable_secret

    problems = []
    if not api_key.isascii() or not has_usable_secret(api_key, min_length=_MIN_KEY_CHARS):
        problems.append(f"API_SERVER_KEY must be set to a real secret of at least {_MIN_KEY_CHARS} characters")
    others = sorted(name for name, enabled in platforms.items() if enabled and name != "api_server")
    if others:
        problems.append(f"turn off the other platforms in this profile: {', '.join(others)}")
    try:
        from cron.jobs import list_jobs
        if list_jobs(include_disabled=True):
            problems.append("this profile has cron jobs; use a profile without them")
    except Exception as exc:
        problems.append(f"cannot check for cron jobs ({type(exc).__name__})")
    plugins = _plugins()
    if plugins:
        problems.append(f"this profile has plugins; use a profile without them: {', '.join(plugins)}")
    if problems:
        raise PortalConfigError("; ".join(problems))
    if not _is_loopback(config.host):
        logger.warning("The portal server listens on %s. Put TLS in front of it: "
                       "the API key and the user passes travel in headers.", config.host)


def _plugins() -> list[str]:
    """Plugins of this profile. Their code runs before portal mode takes over,
    so silencing them afterwards would not be enough."""
    from janus_cli.config import read_raw_config

    settings = read_raw_config().get("plugins")
    enabled = settings.get("enabled") if isinstance(settings, dict) else None
    folder = get_janus_home() / "plugins" / "model-providers"
    own = [path.name for path in folder.iterdir() if path.is_dir()] if folder.is_dir() else []
    return sorted({*map(str, enabled or []), *own})


class _Handler(RequestHandler):
    """aiohttp's answer to a request it cannot parse quotes the bad line, which
    may hold a user pass."""

    def handle_error(self, request: Any, status: int = 500, exc: Any = None, message: Any = None) -> web.StreamResponse:
        response = ApiError(status, "invalid_request", "The request was not accepted.").response()
        response.headers["Cache-Control"] = "no-store"
        response.force_close()
        return response


class _Server(web.Server):
    def __call__(self) -> RequestHandler:
        return _Handler(self, loop=self._loop, **self._kwargs)


class _Runner(web.AppRunner):
    async def _make_server(self) -> web.Server:
        server = await super()._make_server()
        server.__class__ = _Server
        return server


def _enabled_platforms() -> dict[str, bool]:
    from gateway.config import load_gateway_config

    return {str(platform.value): bool(settings.enabled)
            for platform, settings in load_gateway_config().platforms.items()}


async def run(config: PortalConfig) -> bool:
    """Serve until the process is told to stop. False when it could not start."""
    import atexit

    from gateway.portal.agent import PortalEngine, runtime_settings, system_prompt
    from gateway.portal.audit import AuditLog, log_failure, withhold_text_from_logs
    from gateway.portal.store import PortalStore
    from gateway.status import (
        acquire_gateway_runtime_lock, release_gateway_runtime_lock, remove_pid_file, write_pid_file,
        write_runtime_status,
    )

    api_key = os.getenv("API_SERVER_KEY", "").strip()
    isolation.enable(system_prompt(config))
    withhold_text_from_logs()
    sys.stdout = open(os.devnull, "w", encoding="utf-8")  # the agent prints; journals keep it
    home = get_janus_home()
    audit = AuditLog(home / "logs" / "portal-audit.jsonl")

    if not acquire_gateway_runtime_lock():
        logger.error("Another gateway already runs in this profile.")
        return False
    atexit.register(release_gateway_runtime_lock)

    def refused(reason: str) -> bool:
        write_runtime_status(gateway_state="startup_failed", exit_reason=reason)
        release_gateway_runtime_lock()
        return False

    write_runtime_status(gateway_state="starting", exit_reason=None)
    try:
        check_ready(config, api_key, _enabled_platforms())
        runtime_settings()
        engine = await asyncio.to_thread(PortalEngine, config, audit)
    except PortalConfigError as exc:
        logger.error("Portal mode refuses to start: %s", exc)
        return refused(str(exc))
    except Exception as exc:
        log_failure("start", exc)
        return refused(type(exc).__name__)

    try:
        write_pid_file()
    except FileExistsError:
        logger.error("Another gateway already runs in this profile.")
        return refused("another gateway wrote its process id first")
    atexit.register(remove_pid_file)

    store = PortalStore(home / "portal.db")
    server = PortalServer(config, api_key, engine, store, audit)
    runner = _Runner(server.app, access_log=None)
    stopped = asyncio.Event()
    restart = False
    ended = {"gateway_state": "stopped"}

    def stop(for_restart: bool) -> None:
        nonlocal restart
        restart = restart or for_restart
        stopped.set()

    loop = asyncio.get_running_loop()
    # SIGUSR1 is how `janus gateway restart` and `janus update` ask for a restart.
    for name in ("SIGINT", "SIGTERM", "SIGUSR1"):
        if not hasattr(signal, name):
            continue
        try:
            loop.add_signal_handler(getattr(signal, name), stop, name == "SIGUSR1")  # windows-footgun: ok — guarded below
        except (NotImplementedError, RuntimeError):
            pass
    try:
        await runner.setup()
        await web.TCPSite(runner, config.host, config.port).start()
        logger.info("Portal server listening on http://%s:%d", config.host, config.port)
        write_runtime_status(gateway_state="running")
        await stopped.wait()
    except OSError as exc:
        logger.error("Portal server cannot listen on %s:%d: %s", config.host, config.port, type(exc).__name__)
        ended = {"gateway_state": "startup_failed", "exit_reason": f"cannot listen on port {config.port}"}
        return False
    finally:
        server.runs.stop_all("server_stopping")
        for _ in range(100):  # let them save and say how they ended
            if not server.runs.active_count():
                break
            await asyncio.sleep(0.1)
        await runner.cleanup()
        store.close()
        write_runtime_status(**ended)
        remove_pid_file()
        release_gateway_runtime_lock()
    if restart:
        raise SystemExit(75)  # the service manager starts it again
    return True
