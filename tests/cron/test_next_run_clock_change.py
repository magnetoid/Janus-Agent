"""A daily cron job keeps its wall-clock time across a clock change.

Two setups, both wrong before the fix:

* No ``timezone`` configured: Janus's clock carries only today's UTC
  offset, so a 07:00 job ran at 06:00 on the day the clocks go back and
  then again at 07:00, and an hour late on the day they go forward.
* ``timezone`` configured: croniter 6 adjusts for the clock change on top
  of ``zoneinfo``'s own adjustment, so the job ran an hour late in autumn
  and an hour early in spring.
"""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import cron.jobs as jobs
import janus_time

pytest.importorskip("croniter")

BELGRADE = ZoneInfo("Europe/Belgrade")
DAILY_7 = {"kind": "cron", "expr": "0 7 * * *"}


def _fresh_timezone_cache(monkeypatch):
    monkeypatch.setattr(janus_time, "_cached_tz", None)
    monkeypatch.setattr(janus_time, "_cached_tz_name", None)
    monkeypatch.setattr(janus_time, "_cache_resolved", False)


@pytest.fixture
def belgrade_server(monkeypatch):
    """Server local time is Europe/Belgrade; no Janus timezone configured.

    Janus's clock then hands out fixed-offset datetimes, as
    ``datetime.now().astimezone()`` does.
    """
    monkeypatch.delenv("JANUS_TIMEZONE", raising=False)
    _fresh_timezone_cache(monkeypatch)
    monkeypatch.setattr(janus_time, "get_system_timezone", lambda: BELGRADE, raising=False)


@pytest.fixture
def belgrade_configured(monkeypatch):
    """Janus is configured for Europe/Belgrade."""
    monkeypatch.setenv("JANUS_TIMEZONE", "Europe/Belgrade")
    _fresh_timezone_cache(monkeypatch)


def _as_janus_renders(instant_utc):
    """An instant as Janus's clock would hand it out in the current setup."""
    tz = janus_time.get_timezone()
    if tz is not None:
        return instant_utc.astimezone(tz)
    local = instant_utc.astimezone(BELGRADE)
    return local.replace(tzinfo=timezone(local.utcoffset()))


def _at(monkeypatch, instant_utc):
    """Freeze Janus's clock at an instant."""
    frozen = _as_janus_renders(instant_utc)
    monkeypatch.setattr(jobs, "_janus_now", lambda: frozen)
    return frozen


def _next(monkeypatch, last_run_local: datetime, expr: str = "0 7 * * *", fold: int = 0) -> datetime:
    """Record a run at a Belgrade wall-clock time; return the next run in UTC."""
    instant = last_run_local.replace(tzinfo=BELGRADE, fold=fold).astimezone(timezone.utc)
    _at(monkeypatch, instant + timedelta(minutes=1))
    stamped = _as_janus_renders(instant).isoformat()
    nxt = jobs.compute_next_run({"kind": "cron", "expr": expr}, last_run_at=stamped)
    return datetime.fromisoformat(nxt).astimezone(timezone.utc)


def _utc(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=timezone.utc)


SERVERS = ["belgrade_server", "belgrade_configured"]
both_setups = pytest.mark.parametrize("server", SERVERS)

# Europe/Belgrade in 2027: clocks go forward 2027-03-28 02:00 -> 03:00
# (01:00 UTC) and back 2027-10-31 03:00 -> 02:00 (01:00 UTC).


@both_setups
def test_clocks_go_back_job_stays_at_seven(server, request, monkeypatch):
    request.getfixturevalue(server)
    assert _next(monkeypatch, datetime(2027, 10, 30, 7, 0)) == _utc(2027, 10, 31, 6)


@both_setups
def test_clocks_go_back_job_runs_once_that_day(server, request, monkeypatch):
    request.getfixturevalue(server)
    assert _next(monkeypatch, datetime(2027, 10, 31, 7, 0)) == _utc(2027, 11, 1, 6)


@both_setups
def test_clocks_go_forward_job_stays_at_seven(server, request, monkeypatch):
    request.getfixturevalue(server)
    assert _next(monkeypatch, datetime(2027, 3, 27, 7, 0)) == _utc(2027, 3, 28, 5)


@both_setups
def test_ordinary_day_is_unchanged(server, request, monkeypatch):
    request.getfixturevalue(server)
    assert _next(monkeypatch, datetime(2027, 6, 10, 7, 0)) == _utc(2027, 6, 11, 5)


@both_setups
def test_fixed_time_in_the_repeated_hour_runs_once(server, request, monkeypatch):
    request.getfixturevalue(server)
    # 02:30 happens twice on 2027-10-31. A run at the first one (CEST) is
    # followed by 02:30 the next night, not by the second 02:30 (CET).
    nxt = _next(monkeypatch, datetime(2027, 10, 31, 2, 30), expr="30 2 * * *")
    assert nxt == _utc(2027, 11, 1, 1, 30)


@both_setups
def test_every_half_hour_keeps_running_through_the_repeated_hour(server, request, monkeypatch):
    request.getfixturevalue(server)
    # After 02:30 CEST (00:30 UTC) comes 02:00 CET (01:00 UTC): half an
    # hour of real time, not 03:00 CET an hour and a half later.
    nxt = _next(monkeypatch, datetime(2027, 10, 31, 2, 30), expr="*/30 * * * *")
    assert nxt == _utc(2027, 10, 31, 1, 0)
    after = _next(monkeypatch, datetime(2027, 10, 31, 2, 0), expr="*/30 * * * *", fold=1)
    assert after == _utc(2027, 10, 31, 1, 30)


@both_setups
def test_time_in_the_skipped_hour_runs_once_after_the_jump(server, request, monkeypatch):
    request.getfixturevalue(server)
    # 02:30 does not exist on 2027-03-28. The job runs at 03:30 CEST
    # (01:30 UTC) that day, then at 02:30 again the next night.
    nxt = _next(monkeypatch, datetime(2027, 3, 27, 2, 30), expr="30 2 * * *")
    assert nxt == _utc(2027, 3, 28, 1, 30)
    after = _next(monkeypatch, datetime(2027, 3, 28, 3, 30), expr="30 2 * * *")
    assert after == _utc(2027, 3, 29, 0, 30)


@both_setups
def test_every_half_hour_keeps_its_pace_across_the_jump(server, request, monkeypatch):
    request.getfixturevalue(server)
    nxt = _next(monkeypatch, datetime(2027, 3, 28, 1, 30), expr="*/30 * * * *")
    assert nxt == _utc(2027, 3, 28, 1, 0)


@both_setups
def test_next_run_carries_the_offset_of_its_own_day(server, request, monkeypatch):
    request.getfixturevalue(server)
    instant = datetime(2027, 10, 30, 7, 0, tzinfo=BELGRADE).astimezone(timezone.utc)
    stamped = _at(monkeypatch, instant)
    nxt = jobs.compute_next_run({"kind": "cron", "expr": "0 7 * * *"}, last_run_at=stamped.isoformat())
    assert nxt == "2027-10-31T07:00:00+01:00"


def test_first_run_of_a_new_job_uses_the_wall_clock(belgrade_server, monkeypatch):
    _at(monkeypatch, _utc(2027, 10, 30, 20))
    nxt = jobs.compute_next_run({"kind": "cron", "expr": "0 7 * * *"})
    assert datetime.fromisoformat(nxt).astimezone(timezone.utc) == _utc(2027, 10, 31, 6)


def test_unknown_server_zone_keeps_the_fixed_offset(belgrade_server, monkeypatch):
    """When the zone's rules cannot be found, behaviour is as before."""
    monkeypatch.setattr(janus_time, "get_system_timezone", lambda: None, raising=False)
    assert _next(monkeypatch, datetime(2027, 10, 30, 7, 0)) == _utc(2027, 10, 31, 5)


# -- finding the server's zone ------------------------------------------------


@pytest.mark.parametrize(
    "target, name",
    [
        ("/var/db/timezone/zoneinfo/Europe/Belgrade", "Europe/Belgrade"),
        ("/usr/share/zoneinfo/America/Argentina/Buenos_Aires", "America/Argentina/Buenos_Aires"),
        ("/etc/localtime", None),
    ],
)
def test_zone_name_from_the_localtime_link(target, name):
    assert janus_time._zone_name_from_localtime(target) == name


def test_system_zone_follows_the_tz_variable(monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    assert janus_time.get_system_timezone().key == "UTC"


def test_system_zone_is_unknown_for_a_posix_rule_string(monkeypatch):
    monkeypatch.setenv("TZ", "CET-1CEST,M3.5.0,M10.5.0/3")
    assert janus_time.get_system_timezone() is None


def test_zone_that_disagrees_with_the_clock_is_not_trusted(monkeypatch):
    """A stale /etc/localtime link must not move every job by hours."""
    monkeypatch.setenv("TZ", "UTC")
    assert janus_time._matches_local_clock(ZoneInfo("UTC"))
    assert not janus_time._matches_local_clock(ZoneInfo("Asia/Tokyo"))


def test_untrusted_zone_is_reported_as_unknown(monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    monkeypatch.setattr(janus_time, "_matches_local_clock", lambda zone: False)
    assert janus_time.get_system_timezone() is None
