"""Limits per person, and a log that says what happened but not what was said."""

from __future__ import annotations

import asyncio
import json
import logging
import threading

import pytest
import pytest_asyncio
from aiohttp.test_utils import TestClient, TestServer

from gateway.portal.audit import AuditLog, withhold_text_from_logs
from gateway.portal.config import PortalConfig
from gateway.portal.passes import Owner
from gateway.portal.runs import Outcome
from gateway.portal.server import PortalServer
from gateway.portal.store import PortalStore
from tests.gateway._portal_helpers import portal_section
from tests.gateway.test_portal_ownership import SIGNER, EchoEngine, Person, _wait_status


@pytest_asyncio.fixture
async def serve(tmp_path):
    opened = []

    async def go(engine=None, **limits):
        engine = engine or EchoEngine()
        store = PortalStore(tmp_path / f"portal{len(opened)}.db")
        config = PortalConfig.parse(portal_section(tmp_path, SIGNER, limits=limits))
        server = PortalServer(config, "test-api-key-0123456789abcdef", engine, store,
                              AuditLog(tmp_path / "audit.jsonl"))
        client = TestClient(TestServer(server.app))
        await client.start_server()
        opened.append((client, engine, store))
        return engine, server, Person(client, "alice"), Person(client, "bob")

    yield go
    for client, engine, store in opened:
        if hasattr(engine, "go"):
            engine.go.set()
        await client.close()
        store.close()


@pytest.mark.asyncio
async def test_concurrent_runs_are_limited_per_person(serve):
    engine, server, alice, bob = await serve(concurrent_runs_per_user=1)
    engine.go.clear()
    _, first = await alice("POST", "/v1/runs", {"input": "a"})
    status, refused = await alice("POST", "/v1/runs", {"input": "b"})
    assert (status, refused["error"]["code"]) == (429, "too_many_runs")
    assert (await bob("POST", "/v1/runs", {"input": "c"}))[0] == 202
    engine.go.set()
    await _wait_status(alice, first["run_id"], "completed")
    assert (await alice("POST", "/v1/runs", {"input": "d"}))[0] == 202


@pytest.mark.asyncio
async def test_concurrent_runs_are_limited_in_total(serve):
    engine, server, alice, bob = await serve(concurrent_runs_total=1)
    engine.go.clear()
    assert (await alice("POST", "/v1/runs", {"input": "a"}))[0] == 202
    assert (await bob("POST", "/v1/runs", {"input": "b"}))[0] == 503


@pytest.mark.asyncio
async def test_a_stopped_run_counts_until_it_is_really_gone(serve):
    """Otherwise start + stop in a loop would pass any limit."""
    engine, server, alice, _ = await serve(concurrent_runs_per_user=1)
    stuck = engine.go
    stuck.clear()
    _, run = await alice("POST", "/v1/runs", {"input": "a"})
    await _wait_status(alice, run["run_id"], "running")
    engine.runs[0].on_stop(lambda: None)  # an engine that is slow to stop
    await alice("POST", f"/v1/runs/{run['run_id']}/stop")
    assert (await alice("POST", "/v1/runs", {"input": "b"}))[0] == 429


@pytest.mark.asyncio
async def test_a_refused_run_leaves_no_session_behind(serve):
    engine, server, alice, _ = await serve(concurrent_runs_per_user=1)
    engine.go.clear()
    await alice("POST", "/v1/runs", {"input": "a"})
    await alice("POST", "/v1/runs", {"input": "b"})
    assert len((await alice("GET", "/api/sessions"))[1]["data"]) == 1


@pytest.mark.asyncio
async def test_daily_tokens_are_limited_per_person_and_survive_a_restart(serve, tmp_path):
    engine, server, alice, bob = await serve(tokens_per_user_per_day=8)
    for _ in range(2):  # five tokens each
        assert (await alice("POST", "/v1/responses", {"input": "a"}))[0] == 200
    status, refused = await alice("POST", "/v1/responses", {"input": "a"})
    assert (status, refused["error"]["code"]) == (429, "daily_token_limit")
    assert (await bob("POST", "/v1/responses", {"input": "a"}))[0] == 200

    again = PortalStore(tmp_path / "portal0.db")
    assert again.tokens_today(Owner("org-1", "alice")) == 10
    assert again.tokens_today(Owner("org-2", "alice")) == 0
    again.close()


@pytest.mark.asyncio
async def test_tokens_of_a_failed_run_count_too(serve):
    def failing(run):
        return Outcome("failed", usage={"total_tokens": 9}, error={"code": "model_error", "message": "m"})
    _, server, alice, _ = await serve(failing, tokens_per_user_per_day=8)
    await alice("POST", "/v1/responses", {"input": "a"})
    assert (await alice("POST", "/v1/responses", {"input": "a"}))[0] == 429


@pytest.mark.asyncio
async def test_the_audit_log_has_facts_and_no_words(serve, tmp_path):
    engine, server, alice, _ = await serve()
    _, run = await alice("POST", "/v1/runs", {"input": "zebra question"})
    await _wait_status(alice, run["run_id"], "completed")
    lines = [json.loads(line) for line in (tmp_path / "audit.jsonl").read_text(encoding="utf-8").splitlines()]
    ended = [line for line in lines if line["event"] == "run"][0]
    assert ended.pop("time") and ended.pop("seconds") >= 0
    assert ended == {"event": "run", "user_id": "alice", "org_id": "org-1", "session_id": run["session_id"],
                     "run_id": run["run_id"], "outcome": "completed", "code": None,
                     "input_tokens": 3, "output_tokens": 2, "total_tokens": 5}
    assert "zebra" not in json.dumps(lines) and "echo" not in json.dumps(lines)


@pytest.fixture
def quiet_logs():
    before = logging.getLogRecordFactory()
    withhold_text_from_logs()
    yield
    logging.setLogRecordFactory(before)


def test_other_loggers_lose_their_text(quiet_logs, caplog):
    try:
        raise ValueError("zebra")
    except ValueError:
        logging.getLogger("agent.something").error("failed for %s", "zebra", exc_info=True)
    logging.getLogger("gateway.portal.server").warning("listening on %s", "here")
    assert "zebra" not in caplog.text and "ValueError" in caplog.text
    assert "test_portal_limits" in caplog.text and "listening on here" in caplog.text


def test_audit_file_is_private(tmp_path):
    import os
    AuditLog(tmp_path / "a.jsonl").write("run", outcome="x")
    if os.name == "posix":
        assert (tmp_path / "a.jsonl").stat().st_mode & 0o777 == 0o600




@pytest.mark.asyncio
async def test_the_daily_limit_counts_runs_in_progress(serve):
    engine, server, alice, bob = await serve(tokens_per_user_per_day=100, concurrent_runs_per_user=5)
    engine.go.clear()
    await alice("POST", "/v1/runs", {"input": "a"})
    for _ in range(100):
        if engine.runs:
            break
        await asyncio.sleep(0.02)
    engine.runs[0].tokens = 100
    assert engine.runs[0].over_daily_limit()
    assert (await alice("POST", "/v1/runs", {"input": "b"}))[1]["error"]["code"] == "daily_token_limit"
    assert (await bob("POST", "/v1/runs", {"input": "b"}))[0] == 202


@pytest.mark.asyncio
async def test_tokens_are_never_counted_twice(serve):
    """Not even at the moment a run ends and they move to the daily total."""
    engine, server, alice, _ = await serve(tokens_per_user_per_day=100)
    engine.go.clear()
    real, seen = server.store.add_tokens, []

    def add_and_look(owner, tokens):
        real(owner, 60)
        looking = threading.Thread(target=lambda: seen.append(server._over_daily_limit(owner)))
        looking.start()
        looking.join(0.3)
    server.store.add_tokens = add_and_look
    _, run = await alice("POST", "/v1/runs", {"input": "a"})
    await _wait_status(alice, run["run_id"], "running")
    engine.runs[0].tokens = 60
    engine.go.set()
    await _wait_status(alice, run["run_id"], "completed")
    for _ in range(100):
        if seen:
            break
        await asyncio.sleep(0.02)
    assert seen == [False]
