"""A restart waits for the work in progress: chats, cron jobs and the rest."""

import asyncio
import threading
from unittest.mock import AsyncMock, MagicMock

import pytest

import cron.scheduler as cron_scheduler
from agent.i18n import t
from gateway.platforms.base import MessageEvent, MessageType
from gateway.runner import GatewayRunner, _start_cron_ticker
from tests.gateway.restart_test_helpers import make_restart_runner, make_restart_source


@pytest.fixture(autouse=True)
def _no_cron_jobs(monkeypatch):
    monkeypatch.setattr(cron_scheduler, "_running_job_ids", set())
    monkeypatch.setattr(GatewayRunner, "_RESTART_IDLE_SECONDS", 0.0)


def _waiting_runner(wait=30.0):
    runner, adapter = make_restart_runner()
    runner._restart_wait_for_work = wait
    runner._read_restart_wait_for_work = lambda: wait
    runner.stop = AsyncMock()
    return runner


async def _until(condition, timeout=3.0):
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.01)


# -- what counts as work -------------------------------------------------


def test_work_counts_chats_cron_jobs_and_api_runs():
    runner, adapter = make_restart_runner()
    assert runner._work_in_progress() == 0
    runner._running_agents["chat"] = MagicMock()
    cron_scheduler._running_job_ids.add("job")
    adapter.active_run_count = lambda: 2
    assert runner._work_in_progress() == 4


def test_work_counts_background_delegations(monkeypatch):
    import agent.background_delegation as bd

    monkeypatch.setattr(bd, "_manager", MagicMock(running_count=lambda: 3))
    runner, _ = make_restart_runner()
    assert runner._work_in_progress() == 3


def test_counting_work_does_not_create_a_delegation_manager(monkeypatch):
    import agent.background_delegation as bd

    monkeypatch.setattr(bd, "_manager", None)
    runner, _ = make_restart_runner()
    runner._work_in_progress()
    assert bd._manager is None


@pytest.mark.asyncio
async def test_work_counts_background_command_tasks_only():
    runner, _ = make_restart_runner()
    tasks = [
        asyncio.create_task(asyncio.sleep(30), name="background-prompt:bg_1"),
        asyncio.create_task(asyncio.sleep(30)),
    ]
    runner._background_tasks.update(tasks)
    assert runner._work_in_progress() == 1
    for task in tasks:
        task.cancel()


# -- the drain, always on ------------------------------------------------


@pytest.mark.asyncio
async def test_drain_waits_for_a_running_cron_job():
    runner, _ = make_restart_runner()
    cron_scheduler._running_job_ids.add("job")
    drain = asyncio.create_task(runner._drain_active_agents(5.0))
    await asyncio.sleep(0.25)
    assert not drain.done()
    cron_scheduler._running_job_ids.clear()
    _snapshot, timed_out = await asyncio.wait_for(drain, 2)
    assert timed_out is False


@pytest.mark.asyncio
async def test_drain_gives_up_on_a_cron_job_without_blaming_chats():
    """timed_out marks chats to resume, so a cron job alone must not set it."""
    runner, _ = make_restart_runner()
    cron_scheduler._running_job_ids.add("job")
    _snapshot, timed_out = await asyncio.wait_for(runner._drain_active_agents(0.2), 2)
    assert timed_out is False


def test_ticker_starts_no_job_while_the_gateway_is_stopping(monkeypatch):
    stop = threading.Event()
    ticks = []
    monkeypatch.setattr(cron_scheduler, "tick", lambda **kw: ticks.append(1))
    checks = []

    def paused():
        checks.append(1)
        stop.set()
        return True

    _start_cron_ticker(stop, interval=1, paused=paused)
    assert checks and not ticks


# -- the wait before the drain, opt-in -----------------------------------


@pytest.mark.asyncio
async def test_restart_waits_until_work_is_done():
    runner = _waiting_runner()
    cron_scheduler._running_job_ids.add("job")
    assert runner.request_restart(via_service=True) is True
    await asyncio.sleep(0.3)
    runner.stop.assert_not_awaited()
    # Still serving: nothing looks like a restart or a drain yet.
    assert runner._draining is False and runner._restart_requested is False
    cron_scheduler._running_job_ids.clear()
    await _until(lambda: runner.stop.await_count)
    runner.stop.assert_awaited_once_with(
        restart=True, detached_restart=False, service_restart=True
    )


@pytest.mark.asyncio
async def test_restart_stops_waiting_at_the_limit():
    runner = _waiting_runner(wait=0.2)
    runner._running_agents["chat"] = MagicMock()
    runner.request_restart()
    await _until(lambda: runner.stop.await_count)


@pytest.mark.asyncio
async def test_off_by_default_restarts_at_once():
    runner = _waiting_runner(wait=0.0)
    runner._running_agents["chat"] = MagicMock()
    runner.request_restart()
    assert runner._restart_requested is True
    await _until(lambda: runner.stop.await_count)


@pytest.mark.asyncio
async def test_stopping_the_gateway_cancels_the_wait():
    """A stop must not be turned into a restart by one that was waiting."""
    runner = _waiting_runner()
    runner._running_agents["chat"] = MagicMock()
    runner.request_restart(detached=True)
    await asyncio.sleep(0.1)
    runner._running = False
    runner._running_agents.clear()
    await asyncio.sleep(0.4)
    runner.stop.assert_not_awaited()
    assert runner._restart_requested is False


def _restart_event(text):
    return MessageEvent(
        text=text,
        message_type=MessageType.TEXT,
        source=make_restart_source(),
        message_id="m1",
    )


@pytest.mark.asyncio
async def test_restart_command_says_it_is_waiting_and_now_skips_the_wait(monkeypatch, tmp_path):
    import gateway.runner as gr

    monkeypatch.delenv("INVOCATION_ID", raising=False)
    monkeypatch.setattr(gr, "_janus_home", tmp_path)
    runner = _waiting_runner()
    runner._running_agents["chat"] = MagicMock()
    waiting = t("gateway.restart.waiting", count=1)
    assert "/restart now" in waiting

    assert await runner._handle_restart_command(_restart_event("/restart")) == waiting
    # Asking again neither restarts nor starts a second wait.
    assert await runner._handle_restart_command(_restart_event("/restart")) == waiting
    await asyncio.sleep(0.2)
    runner.stop.assert_not_awaited()

    await runner._handle_restart_command(_restart_event("/restart now"))
    await _until(lambda: runner.stop.await_count)
    assert runner.stop.await_count == 1


@pytest.mark.asyncio
async def test_restart_now_skips_the_wait_the_first_time(monkeypatch, tmp_path):
    import gateway.runner as gr

    monkeypatch.delenv("INVOCATION_ID", raising=False)
    monkeypatch.setattr(gr, "_janus_home", tmp_path)
    runner = _waiting_runner()
    runner._running_agents["chat"] = MagicMock()
    await runner._handle_restart_command(_restart_event("/restart now"))
    await _until(lambda: runner.stop.await_count)


# -- the wait is read when the restart is asked for -----------------------


@pytest.mark.asyncio
async def test_wait_set_after_start_applies_to_next_restart(gateway_home):
    """Turning the wait on must work for the very next restart.

    The gateway used to read the setting only when it started, so the first
    restart after `janus config set agent.restart_wait_for_work 600` still
    interrupted running work while the CLI said it was waiting.
    """
    runner, _ = make_restart_runner()
    runner._restart_wait_for_work = 0.0
    runner.stop = AsyncMock()
    (gateway_home / "config.yaml").write_text(
        "agent:\n  restart_wait_for_work: 30\n", encoding="utf-8"
    )
    runner._running_agents["chat"] = MagicMock()
    runner.request_restart()
    await asyncio.sleep(0.2)
    assert runner._restart_waiting is True
    runner.stop.assert_not_awaited()
    runner._running = False


@pytest.mark.asyncio
async def test_wait_turned_off_after_start_restarts_at_once(gateway_home):
    runner, _ = make_restart_runner()
    runner._restart_wait_for_work = 30.0
    runner.stop = AsyncMock()
    (gateway_home / "config.yaml").write_text(
        "agent:\n  restart_wait_for_work: 0\n", encoding="utf-8"
    )
    runner._running_agents["chat"] = MagicMock()
    runner.request_restart()
    assert runner._restart_requested is True
    await _until(lambda: runner.stop.await_count)


@pytest.mark.parametrize(
    "text",
    ["agent: [unclosed\n", "just a string\n"],
    ids=["malformed-yaml", "not-a-mapping"],
)
def test_unreadable_config_keeps_the_last_wait(gateway_home, text):
    runner, _ = make_restart_runner()
    runner._restart_wait_for_work = 30.0
    (gateway_home / "config.yaml").write_text(text, encoding="utf-8")
    assert runner._read_restart_wait_for_work() == 30.0


def test_config_without_the_key_turns_the_wait_off(gateway_home):
    runner, _ = make_restart_runner()
    runner._restart_wait_for_work = 30.0
    (gateway_home / "config.yaml").write_text("agent:\n  max_turns: 90\n", encoding="utf-8")
    assert runner._read_restart_wait_for_work() == 0.0
