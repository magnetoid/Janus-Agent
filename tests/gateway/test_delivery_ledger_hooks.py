"""Where the delivery ledger plugs into the live send paths (plan item 2.2).

Three call sites owe a reply to a platform: the adapter's final-reply send
(``BasePlatformAdapter._process_message_background``), cron result delivery
(``cron.scheduler._deliver_result``), and the gateway's replay watcher that
drains what the first two could not deliver.
"""
import asyncio
import threading
import time
from types import SimpleNamespace

import pytest

from gateway import delivery_ledger as dl
from gateway.config import Platform, PlatformConfig
from gateway.delivery_ledger import DeliveryLedger
from gateway.platforms.base import BasePlatformAdapter, MessageEvent, SendResult
from gateway.session import SessionSource, build_session_key
from janus_state import SessionDB


@pytest.fixture()
def db(tmp_path):
    session_db = SessionDB(db_path=tmp_path / "state.db")
    yield session_db
    session_db.close()


@pytest.fixture()
def ledger(db):
    return DeliveryLedger(db)


# ---------------------------------------------------------------------------
# Adapter final-reply send
# ---------------------------------------------------------------------------

class StubAdapter(BasePlatformAdapter):
    def __init__(self, db, results=None):
        super().__init__(PlatformConfig(enabled=True, token="fake"), Platform.DISCORD)
        self._db = db
        self._results = list(results or [])
        self.sent = []
        self.status_at_send = []

    async def connect(self):
        return True

    async def disconnect(self):
        pass

    async def send(self, chat_id, content, reply_to=None, metadata=None):
        self.sent.append({"chat_id": chat_id, "content": content, "metadata": metadata})
        rows = self._db.list_obligations()
        self.status_at_send.append(rows[0]["status"] if rows else None)
        if self._results:
            res = self._results.pop(0)
            if isinstance(res, Exception):
                raise res
            return res
        return SendResult(success=True, message_id="msg1")

    async def send_typing(self, chat_id, metadata=None):
        pass

    async def get_chat_info(self, chat_id):
        return {"id": chat_id}


def _event(text="hello", chat_id="c1", thread_id=None):
    return MessageEvent(
        text=text,
        source=SessionSource(platform=Platform.DISCORD, chat_id=chat_id,
                             chat_type="dm", user_id="u1", thread_id=thread_id),
        message_id="m1",
    )


async def _reply(adapter, text="the reply", thread_id=None):
    async def handler(event):
        return text

    adapter.set_message_handler(handler)
    event = _event(thread_id=thread_id)
    await adapter._process_message_background(event, build_session_key(event.source))
    await adapter.cancel_background_tasks()


@pytest.mark.asyncio
async def test_final_reply_is_recorded_before_send_and_delivered_after(db, ledger):
    adapter = StubAdapter(db)
    adapter.set_delivery_ledger(ledger)
    await _reply(adapter, thread_id="t9")

    assert adapter.status_at_send == ["sending"]          # row existed before the send
    rows = db.list_obligations()
    assert len(rows) == 1
    row = rows[0]
    assert row["kind"] == "reply"
    assert row["platform"] == "discord"
    assert row["chat_id"] == "c1"
    assert row["thread_id"] == "t9"
    assert row["content"] == "the reply"
    assert row["status"] == "delivered"
    assert row["message_id"] == "msg1"
    assert row["metadata"]["notify"] is True


@pytest.mark.asyncio
async def test_failed_final_reply_stays_owed(db, ledger):
    adapter = StubAdapter(db, results=[SendResult(success=False, error="platform down")] * 4)
    adapter.set_delivery_ledger(ledger)
    await _reply(adapter)

    rows = db.list_obligations()
    assert len(rows) == 1
    assert rows[0]["status"] == "pending"
    assert rows[0]["attempts"] == 1
    assert rows[0]["last_error"] == "platform down"


@pytest.mark.asyncio
async def test_timed_out_final_reply_is_not_sent_again_by_the_replay(db, ledger):
    # The platform may have posted it; _send_with_retry does not resend a
    # timeout, and the replay watcher must not either.
    adapter = StubAdapter(db, results=[SendResult(success=False, error="Timed out", retryable=False)])
    adapter.set_delivery_ledger(ledger)
    await _reply(adapter)
    live_sends = [s["content"] for s in adapter.sent]
    assert live_sends == ["the reply"]

    await ledger.replay_once({Platform.DISCORD: adapter}, now=time.time() + 3600)
    assert [s["content"] for s in adapter.sent] == live_sends
    assert db.list_obligations()[0]["status"] == "abandoned"


@pytest.mark.asyncio
async def test_send_exception_is_recorded_not_lost(db, ledger):
    adapter = StubAdapter(db, results=[ConnectionError("reset")] * 4)
    adapter.set_delivery_ledger(ledger)
    await _reply(adapter)

    rows = db.list_obligations()
    assert len(rows) == 1
    assert rows[0]["status"] == "pending"
    assert "reset" in rows[0]["last_error"]


class SlowFirstSendAdapter(StubAdapter):
    """The first send stays in flight until released, like a long reply
    working through Telegram flood-control waits."""

    def __init__(self, db):
        super().__init__(db)
        self.first_send_started = asyncio.Event()
        self.release_first_send = asyncio.Event()

    async def send(self, chat_id, content, reply_to=None, metadata=None):
        result = await super().send(chat_id, content, reply_to=reply_to, metadata=metadata)
        if len(self.sent) == 1:
            self.first_send_started.set()
            await self.release_first_send.wait()
        return result


class Clock:
    def __init__(self):
        self.t = 1_800_000_000.0

    def __call__(self):
        return self.t


async def _until(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        await asyncio.sleep(0.005)


@pytest.mark.asyncio
async def test_a_reply_still_sending_past_the_stale_window_is_not_replayed(db, monkeypatch):
    monkeypatch.setattr(dl, "HEARTBEAT_S", 0.01)
    clock = Clock()
    ledger = DeliveryLedger(db, clock=clock)
    adapter = SlowFirstSendAdapter(db)
    adapter.set_delivery_ledger(ledger)

    reply = asyncio.create_task(_reply(adapter))
    await asyncio.wait_for(adapter.first_send_started.wait(), 5)
    clock.t += dl.STALE_SENDING_S + 30
    await _until(lambda: db.list_obligations()[0]["updated_at"] == clock.t)
    counts = await ledger.replay_once({Platform.DISCORD: adapter})
    adapter.release_first_send.set()
    await asyncio.wait_for(reply, 5)

    assert counts == {"delivered": 0, "failed": 0, "skipped": 0, "abandoned": 0}
    assert [s["content"] for s in adapter.sent] == ["the reply"]
    assert db.list_obligations()[0]["status"] == "delivered"


@pytest.mark.asyncio
async def test_adapter_without_ledger_sends_normally(db):
    adapter = StubAdapter(db)
    await _reply(adapter)
    assert [s["content"] for s in adapter.sent] == ["the reply"]
    assert db.list_obligations() == []


# ---------------------------------------------------------------------------
# Cron result delivery
# ---------------------------------------------------------------------------

def _cron_env(monkeypatch, ledger, send_results):
    from cron import scheduler

    monkeypatch.setattr(scheduler, "_delivery_ledger", lambda: ledger)
    monkeypatch.setattr(
        "gateway.config.load_gateway_config",
        lambda: SimpleNamespace(platforms={Platform.TELEGRAM: SimpleNamespace(enabled=True)}),
    )
    calls = []

    async def fake_send(platform, pconfig, chat_id, message, thread_id=None, media_files=None, **kw):
        calls.append({"platform": platform, "chat_id": chat_id, "message": message, "thread_id": thread_id})
        return send_results.pop(0) if send_results else {}

    monkeypatch.setattr("tools.send_message_tool._send_to_platform", fake_send)
    return scheduler, calls


def test_cron_delivery_records_an_obligation_and_settles_it(db, ledger, monkeypatch):
    scheduler, calls = _cron_env(monkeypatch, ledger, send_results=[{}])
    job = {"id": "job-1", "name": "digest", "deliver": "telegram:42:7"}

    assert scheduler._deliver_result(job, "report body") is None
    assert len(calls) == 1
    rows = db.list_obligations()
    assert len(rows) == 1
    row = rows[0]
    assert row["kind"] == "cron"
    assert row["source_ref"] == "job-1"
    assert row["platform"] == "telegram"
    assert row["chat_id"] == "42"
    assert row["thread_id"] == "7"
    assert row["content"] == calls[0]["message"]      # the exact text that went out
    assert row["status"] == "delivered"


def test_cron_delivery_failure_leaves_the_obligation_pending(db, ledger, monkeypatch):
    scheduler, _ = _cron_env(monkeypatch, ledger, send_results=[{"error": "rate limited"}])
    job = {"id": "job-2", "name": "digest", "deliver": "telegram:42"}

    err = scheduler._deliver_result(job, "report body")
    assert err and "rate limited" in err
    rows = db.list_obligations()
    assert len(rows) == 1
    assert rows[0]["status"] == "pending"
    assert "rate limited" in rows[0]["last_error"]


def test_cron_delivery_to_unconfigured_platform_records_nothing(db, ledger, monkeypatch):
    scheduler, _ = _cron_env(monkeypatch, ledger, send_results=[])
    job = {"id": "job-3", "name": "digest", "deliver": "discord:1"}
    assert scheduler._deliver_result(job, "report body")      # error string
    assert db.list_obligations() == []


@pytest.fixture()
def gateway_loop():
    """A running event loop on its own thread, like the gateway's while cron
    delivers from the scheduler thread."""
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    yield loop
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)
    loop.close()


class LiveAdapter:
    def __init__(self, reply=None):
        self.sent = []
        self._reply = reply

    async def send(self, chat_id, content, reply_to=None, metadata=None):
        self.sent.append(content)
        if self._reply is None:
            await asyncio.sleep(3600)   # reached the platform, never heard back
        return self._reply


def test_cron_live_send_still_waiting_at_the_timeout_is_not_sent_again(
    db, ledger, monkeypatch, gateway_loop,
):
    scheduler, standalone = _cron_env(monkeypatch, ledger, send_results=[{}])
    monkeypatch.setattr(scheduler, "_LIVE_SEND_TIMEOUT_S", 0.2)
    live = LiveAdapter()
    job = {"id": "job-4", "name": "digest", "deliver": "telegram:42"}

    err = scheduler._deliver_result(
        job, "report body", adapters={Platform.TELEGRAM: live}, loop=gateway_loop,
    )

    assert len(live.sent) == 1
    assert standalone == []
    assert err and "may have been delivered" in err
    assert db.list_obligations()[0]["status"] == "abandoned"


def test_cron_live_send_reporting_a_timeout_is_not_sent_again(db, ledger, monkeypatch, gateway_loop):
    scheduler, standalone = _cron_env(monkeypatch, ledger, send_results=[{}])
    live = LiveAdapter(reply=SendResult(success=False, error="Timed out", retryable=False))
    job = {"id": "job-5", "name": "digest", "deliver": "telegram:42"}

    err = scheduler._deliver_result(
        job, "report body", adapters={Platform.TELEGRAM: live}, loop=gateway_loop,
    )

    assert len(live.sent) == 1
    assert standalone == []
    assert err and "may have been delivered" in err
    assert db.list_obligations()[0]["status"] == "abandoned"


def test_cron_live_send_that_never_started_falls_back_and_never_starts_late(
    db, ledger, monkeypatch, gateway_loop,
):
    scheduler, standalone = _cron_env(monkeypatch, ledger, send_results=[{}])
    monkeypatch.setattr(scheduler, "_LIVE_SEND_TIMEOUT_S", 0.2)
    live = LiveAdapter(reply=SendResult(success=True, message_id="late"))
    job = {"id": "job-6", "name": "digest", "deliver": "telegram:42"}
    gateway_loop.call_soon_threadsafe(time.sleep, 0.6)   # the loop is too busy to start it

    err = scheduler._deliver_result(
        job, "report body", adapters={Platform.TELEGRAM: live}, loop=gateway_loop,
    )
    time.sleep(0.8)   # the loop is free again: the abandoned send must not run now

    assert err is None
    assert len(standalone) == 1
    assert live.sent == []
    assert db.list_obligations()[0]["status"] == "delivered"


def _wait_until(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.005)


def test_a_cron_delivery_still_sending_past_the_stale_window_is_not_replayed(db, monkeypatch):
    monkeypatch.setattr(dl, "HEARTBEAT_S", 0.01)
    clock = Clock()
    ledger = DeliveryLedger(db, clock=clock)
    scheduler, _ = _cron_env(monkeypatch, ledger, send_results=[])
    started, release = threading.Event(), threading.Event()
    standalone, replayed, outcome = [], [], {}

    async def slow_send(platform, pconfig, chat_id, message, thread_id=None, media_files=None, **kw):
        standalone.append(message)
        started.set()
        await asyncio.get_running_loop().run_in_executor(None, release.wait, 5)
        return {}

    async def replay_send(ob):
        replayed.append(ob)
        return SendResult(success=True, message_id="dup")

    monkeypatch.setattr("tools.send_message_tool._send_to_platform", slow_send)
    job = {"id": "job-7", "name": "digest", "deliver": "telegram:42"}
    worker = threading.Thread(
        target=lambda: outcome.update(err=scheduler._deliver_result(job, "report body")),
    )
    worker.start()
    assert started.wait(5)
    clock.t += dl.STALE_SENDING_S + 30
    _wait_until(lambda: db.list_obligations()[0]["updated_at"] == clock.t)
    counts = asyncio.run(ledger.replay_once(send=replay_send))
    release.set()
    worker.join(5)

    assert counts == {"delivered": 0, "failed": 0, "skipped": 0, "abandoned": 0}
    assert replayed == []
    assert len(standalone) == 1
    assert outcome == {"err": None}
    assert db.list_obligations()[0]["status"] == "delivered"


# ---------------------------------------------------------------------------
# Gateway replay watcher
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_replay_watcher_drains_the_ledger_through_connected_adapters(monkeypatch):
    from gateway.runner import GatewayRunner

    runner = GatewayRunner.__new__(GatewayRunner)
    runner._running = True
    runner.adapters = {Platform.DISCORD: object()}
    calls = []

    class FakeLedger:
        async def replay_once(self, adapters, **kwargs):
            calls.append(adapters)
            return {"delivered": 0, "failed": 0, "skipped": 0, "abandoned": 0}

    runner._delivery_ledger = FakeLedger()
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) >= 2:
            runner._running = False

    monkeypatch.setattr("gateway.runner.asyncio.sleep", fake_sleep)
    await runner._delivery_replay_watcher(interval=0)
    assert calls == [runner.adapters]


@pytest.mark.asyncio
async def test_replay_watcher_is_a_noop_without_a_ledger(monkeypatch):
    from gateway.runner import GatewayRunner

    runner = GatewayRunner.__new__(GatewayRunner)
    runner._running = True
    runner.adapters = {}
    runner._delivery_ledger = None
    await runner._delivery_replay_watcher(interval=0)   # returns immediately
