"""When a cap stops the scheduled jobs, the owner hears about it once a day."""

import os
import time

import pytest

import cron.scheduler as scheduler
from agent import autonomy_guard, cost_ledger


@pytest.fixture
def capped(monkeypatch):
    monkeypatch.setattr("janus_cli.config.load_config", lambda *a, **k: {"budget": {"daily_tokens": 10}})
    cost_ledger.record_turn("s", "m", input_tokens=50, status="included")


@pytest.fixture
def sent(monkeypatch):
    messages = []
    monkeypatch.setattr(scheduler, "_expand_routing_tokens", lambda part: ["telegram"])
    monkeypatch.setattr(
        scheduler, "_deliver_result",
        lambda job, text, adapters=None, loop=None: messages.append((job["deliver"], text)))
    return messages


def _tick():
    return scheduler.tick(verbose=False)


def test_the_owner_is_told_once(capped, sent):
    assert _tick() == 0
    _tick()
    assert len(sent) == 1
    where, text = sent[0]
    assert where == "telegram" and "budget.daily_tokens" in text


def test_told_again_a_day_later(capped, sent):
    _tick()
    marker = scheduler._cap_notice_path()
    day_ago = time.time() - 86401
    os.utime(marker, (day_ago, day_ago))
    _tick()
    assert len(sent) == 2


def test_a_message_that_did_not_arrive_is_sent_again(capped, sent, monkeypatch):
    monkeypatch.setattr(scheduler, "_deliver_result", lambda *a, **k: "network down")
    _tick()
    assert not scheduler._cap_notice_path().exists()


def test_a_home_channel_that_does_not_work_is_passed_over(capped, monkeypatch):
    tried = []

    def deliver(job, text, adapters=None, loop=None):
        tried.append(job["deliver"])
        return "platform 'matrix' is not enabled" if job["deliver"] == "matrix" else None

    monkeypatch.setattr(scheduler, "_expand_routing_tokens", lambda part: ["matrix", "telegram", "slack"])
    monkeypatch.setattr(scheduler, "_deliver_result", deliver)
    _tick()
    _tick()
    assert tried == ["matrix", "telegram"]


def test_the_log_says_so_without_a_home_channel(capped, monkeypatch, caplog):
    monkeypatch.setattr(scheduler, "_expand_routing_tokens", lambda part: [])
    _tick()
    _tick()
    assert sum("budget.daily_tokens" in r.getMessage() for r in caplog.records) == 1


def test_a_freeze_is_the_owners_own_doing(sent):
    autonomy_guard.freeze("on purpose")
    _tick()
    assert sent == []
