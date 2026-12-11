"""One slow dashboard request must not hold up the others.

The server runs a single event loop. An ``async def`` route that does its work
without awaiting holds that loop for the whole call, so every other request,
and every open chat, waits for it.
"""
import asyncio
import threading

import httpx
import pytest


@pytest.fixture
def web(_isolate_janus_home):
    import janus_cli.web_server as web_server

    return web_server


def _async_client(web):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=web.app),
        base_url="http://127.0.0.1",
        headers={web._SESSION_HEADER_NAME: web._SESSION_TOKEN},
        timeout=20,
    )


def _sync_client(web):
    from starlette.testclient import TestClient

    client = TestClient(web.app)
    client.headers[web._SESSION_HEADER_NAME] = web._SESSION_TOKEN
    return client


# What each route spends its time in: (path, object to patch, attribute).
SLOW_READS = [
    ("/api/sessions", "janus_state.SessionDB", "list_sessions_rich"),
    ("/api/sessions/search?q=x", "janus_state.SessionDB", "search_messages"),
    ("/api/sessions/some-id", "janus_state.SessionDB", "resolve_session_id"),
    ("/api/sessions/some-id/messages", "janus_state.SessionDB", "resolve_session_id"),
    ("/api/sessions/some-id/export", "janus_state.SessionDB", "resolve_session_id"),
    ("/api/sessions/some-id/latest-descendant", "janus_cli.web_server", "_session_latest_descendant"),
    ("/api/profiles", "janus_cli.profiles", "list_profiles"),
    ("/api/profiles/sessions", "janus_cli.profiles", "list_profiles"),
    ("/api/analytics/usage", "janus_state", "SessionDB"),
    ("/api/analytics/models", "janus_state", "SessionDB"),
    ("/api/status", "janus_cli.web_server", "check_config_version"),
    ("/api/messaging/platforms", "janus_cli.web_server", "load_env"),
    ("/api/logs", "janus_cli.web_server", "get_janus_home"),
    ("/api/cron/jobs", "janus_cli.web_server", "_cron_profile_dicts"),
    ("/api/cron/jobs/some-id", "janus_cli.web_server", "_find_cron_job_profile"),
    ("/api/cron/jobs/some-id/runs", "janus_cli.web_server", "_find_cron_job_profile"),
    ("/api/skills", "tools.skills_tool", "_find_all_skills"),
    ("/api/skills/graph", "agent.skill_graph", "build_graph_from_skills"),
    ("/api/tools/toolsets", "janus_cli.tools_config", "_get_platform_tools"),
    ("/api/learning/stats", "agent.outcome_tracker", "skill_stats"),
    ("/api/learning/thinking", "agent.insights.InsightsEngine", "thinking_report"),
    ("/api/system/stats", "janus_cli.web_server.os", "cpu_count"),
]


@pytest.mark.parametrize("path, owner, attr", SLOW_READS, ids=[r[0] for r in SLOW_READS])
def test_slow_read_leaves_the_event_loop_free(web, monkeypatch, path, owner, attr):
    from _pytest.monkeypatch import derive_importpath

    _, target = derive_importpath(f"{owner}.{attr}", raising=True)
    loop_thread = threading.get_ident()
    ran_on = []

    def slow_work(*_args, **_kwargs):
        ran_on.append(threading.get_ident())
        raise RuntimeError("stop here: only the thread matters")

    monkeypatch.setattr(target, attr, slow_work)

    async def request():
        async with _async_client(web) as client:
            try:
                await client.get(path)
            except RuntimeError:
                pass

    asyncio.run(request())

    assert ran_on, f"{path} never reached {owner}.{attr}"
    assert loop_thread not in ran_on


def test_a_fast_request_finishes_while_a_slow_one_is_running(web, monkeypatch):
    from janus_state import SessionDB

    started, release = threading.Event(), threading.Event()

    def stuck(self, *_args, **_kwargs):
        started.set()
        assert release.wait(10), "the other request never got its turn"
        return []

    monkeypatch.setattr(SessionDB, "list_sessions_rich", stuck)

    async def scenario():
        async with _async_client(web) as client:
            slow = asyncio.create_task(client.get("/api/sessions"))
            while not started.is_set():
                await asyncio.sleep(0.01)
            fast = await client.get("/api/config/defaults")
            slow_still_running = not slow.done()
            release.set()
            return fast.status_code, slow_still_running, (await slow).status_code

    assert asyncio.run(scenario()) == (200, True, 200)


def test_chat_launch_is_prepared_off_the_event_loop_one_at_a_time(web, monkeypatch):
    """Preparing a chat may run npm: two at once would fight over node_modules."""
    import janus_cli.routers.pty as pty_router

    loop_thread = []
    running = threading.Semaphore(1)
    seen = []

    def prepare(resume=None, sidecar_url=None):
        alone = running.acquire(blocking=False)
        seen.append((threading.get_ident(), alone))
        threading.Event().wait(0.1)
        if alone:
            running.release()
        return ["true"], None, None

    monkeypatch.setattr(web, "_resolve_chat_argv", prepare)

    async def two_launches():
        loop_thread.append(threading.get_ident())
        return await asyncio.gather(
            pty_router._prepare_chat_launch(None, None),
            pty_router._prepare_chat_launch(None, None),
        )

    assert asyncio.run(two_launches()) == [(["true"], None, None)] * 2
    assert all(thread != loop_thread[0] for thread, _ in seen)
    assert all(alone for _, alone in seen)


def test_messaging_page_reads_the_gateway_config_once(web, monkeypatch):
    import gateway.config as gateway_config

    real, calls = gateway_config.load_gateway_config, []
    monkeypatch.setattr(
        gateway_config, "load_gateway_config", lambda: calls.append(1) or real()
    )

    platforms = _sync_client(web).get("/api/messaging/platforms").json()["platforms"]

    assert len(platforms) > 1
    assert len(calls) == 1


def test_usage_page_builds_only_the_skill_part_of_the_insights_report(web, monkeypatch):
    from agent.insights import InsightsEngine
    from janus_state import SessionDB

    db = SessionDB()
    try:
        db.create_session(session_id="s1", source="cli", model="m")
        db.append_message("s1", role="assistant", content="x", tool_calls=[
            {"function": {"name": "skill_view", "arguments": '{"name":"deploy"}'}},
            {"function": {"name": "terminal", "arguments": "{}"}},
        ])
        db.append_message("s1", role="assistant", content="y", tool_calls=[
            {"function": {"name": "terminal", "arguments": '{"command":"ls"}'}},
        ])
        expected = InsightsEngine(db).generate(days=30)["skills"]
    finally:
        db.close()
    assert expected["summary"]["total_skill_loads"] == 1

    def not_needed(*_args, **_kwargs):
        raise AssertionError("the usage page does not show this")

    for unused in ("generate", "_get_tool_usage", "_get_ledger_summary"):
        monkeypatch.setattr(InsightsEngine, unused, not_needed)

    assert _sync_client(web).get("/api/analytics/usage?days=30").json()["skills"] == expected
