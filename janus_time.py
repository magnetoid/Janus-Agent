"""
Timezone-aware clock for Janus.

Provides a single ``now()`` helper that returns a timezone-aware datetime
based on the user's configured IANA timezone (e.g. ``Asia/Kolkata``).

Resolution order:
  1. ``JANUS_TIMEZONE`` environment variable
  2. ``timezone`` key in ``~/.janus/config.yaml``
  3. Falls back to the server's local time (``datetime.now().astimezone()``)

Invalid timezone values log a warning and fall back safely — Janus never
crashes due to a bad timezone string.
"""

import logging
import os
from datetime import datetime
from janus_constants import get_config_path
from typing import Optional

logger = logging.getLogger(__name__)

try:
    from zoneinfo import ZoneInfo
except ImportError:
    # Python 3.8 fallback (shouldn't be needed — Janus requires 3.9+)
    from backports.zoneinfo import ZoneInfo  # type: ignore[no-redef]

# Cached state — resolved once, reused on every call.
# Call reset_cache() to force re-resolution (e.g. after config changes).
_cached_tz: Optional[ZoneInfo] = None
_cached_tz_name: Optional[str] = None
_cache_resolved: bool = False


def _resolve_timezone_name() -> str:
    """Read the configured IANA timezone string (or empty string).

    This does file I/O when falling through to config.yaml, so callers
    should cache the result rather than calling on every ``now()``.
    """
    # 1. Environment variable (highest priority — set by Supervisor, etc.)
    tz_env = os.getenv("JANUS_TIMEZONE", "").strip()
    if tz_env:
        return tz_env

    # 2. config.yaml ``timezone`` key
    try:
        import yaml
        config_path = get_config_path()
        if config_path.exists():
            with open(config_path, encoding="utf-8") as f:
                cfg = yaml.safe_load(f) or {}
            tz_cfg = cfg.get("timezone", "")
            if isinstance(tz_cfg, str) and tz_cfg.strip():
                return tz_cfg.strip()
    except Exception:
        pass

    return ""


def _get_zoneinfo(name: str) -> Optional[ZoneInfo]:
    """Validate and return a ZoneInfo, or None if invalid."""
    if not name:
        return None
    try:
        return ZoneInfo(name)
    except (KeyError, Exception) as exc:
        logger.warning(
            "Invalid timezone '%s': %s. Falling back to server local time.",
            name, exc,
        )
        return None


def get_timezone() -> Optional[ZoneInfo]:
    """Return the user's configured ZoneInfo, or None (meaning server-local).

    Resolved once and cached. Call ``reset_cache()`` after config changes.
    """
    global _cached_tz, _cached_tz_name, _cache_resolved
    if not _cache_resolved:
        _cached_tz_name = _resolve_timezone_name()
        _cached_tz = _get_zoneinfo(_cached_tz_name)
        _cache_resolved = True
    return _cached_tz


def _zone_name_from_localtime(target: str) -> Optional[str]:
    """IANA name from where ``/etc/localtime`` points, or None."""
    marker = "/zoneinfo/"
    if marker not in target:
        return None
    return target.split(marker, 1)[1] or None


def _matches_local_clock(zone: ZoneInfo) -> bool:
    """True when ``zone`` gives the UTC offset the server's clock uses now."""
    local_now = datetime.now().astimezone()
    return local_now.astimezone(zone).utcoffset() == local_now.utcoffset()


def get_system_timezone() -> Optional[ZoneInfo]:
    """Best-effort IANA zone of the server's own clock, or None.

    ``datetime.now().astimezone()`` carries only today's UTC offset. Code
    that must know when the clocks change (cron schedules) needs the zone's
    rules, which are found here from ``TZ`` or the ``/etc/localtime`` link.
    Returns None when the zone cannot be named (Windows, a POSIX rule string
    in ``TZ``, ``/etc/localtime`` copied instead of linked) or when the name
    found does not give the offset the clock is using right now.

    Not cached: a laptop changes zone when it travels.
    """
    name = os.getenv("TZ", "").strip().lstrip(":")
    if not name:
        try:
            name = _zone_name_from_localtime(os.path.realpath("/etc/localtime")) or ""
        except OSError:
            name = ""
    if not name:
        return None
    try:
        zone = ZoneInfo(name)
    except Exception:
        return None
    return zone if _matches_local_clock(zone) else None


def now() -> datetime:
    """
    Return the current time as a timezone-aware datetime.

    If a valid timezone is configured, returns wall-clock time in that zone.
    Otherwise returns the server's local time (via ``astimezone()``).
    """
    tz = get_timezone()
    if tz is not None:
        return datetime.now(tz)
    # No timezone configured — use server-local (still tz-aware)
    return datetime.now().astimezone()


