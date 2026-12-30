"""What belongs to one person does not exist for anyone else."""

from __future__ import annotations

import asyncio
import os
import stat
import threading

import pytest
import pytest_asyncio
from aiohttp.test_utils import TestClient, TestServer

from gateway.portal.audit import AuditLog
from gateway.portal.config import PortalConfig
from gateway.portal.runs import Outcome
from gateway.portal.server import PASS_HEADER, PortalServer
from gateway.portal.store import PortalStore
from tests.gateway._portal_helpers import API_KEY, Signer, portal_section

SIGNER = Signer()
WHO = {"alice": ("alice", "org-1"), "bob": ("bob", "org-1"),
       "other-org alice": ("alice", "org-2")}
STRANGERS = ["bob", "other-org alice"]


class EchoEngine:
    """Stands in for the agent: repeats the message, and can be held mid-run."""

    def __init__(self):
        self.go = threading.Event()
        self.go.set()
        self.runs = []

    def __call__(self, run):
        self.runs.append(run)
        run.on_stop(self.go.set)
        run.emit("message.delta", delta="echo: ")
        run.emit("message.delta", delta=run.message)
        assert self.go.wait(20)
        text = f"echo: {run.message}"
        messages = [*run.history, {"role": "user", "content": run.message},
                    {"role": "assistant", "content": text}]
        if run.stop_reason:
            return Outcome("cancelled", messages=messages)
        return Outcome("completed", output=text, messages=messages,
                       usage={"input_tokens": 3, "output_tokens": 2, "total_tokens": 5})


class Person:
    def __init__(self, client, name):
        self._client, self._who = client, WHO[name]

    async def __call__(self, method, path, body=None, **headers):
        headers = {k.replace("_", "-"): v for k, v in headers.items()}
        response = await self._client.request(method, path, json=body, headers={
            "Authorization": f"Bearer {API_KEY}", PASS_HEADER: SIGNER.issue(*self._who), **headers})
        data = await response.json() if response.content_type == "application/json" else await response.text()
        return response.status, data


@pytest_asyncio.fixture
async def world(tmp_path):
    engine = EchoEngine()
    store = PortalStore(tmp_path / "portal.db")
    server = PortalServer(PortalConfig.parse(portal_section(tmp_path, SIGNER)), API_KEY, engine, store,
                          AuditLog(tmp_path / "audit.jsonl"))
    async with TestClient(TestServer(server.app)) as client:
        yield type("World", (), {
            "engine": engine, "store": store, "server": server, "client": client,
            "alice": Person(client, "alice"), "bob": Person(client, "bob"),
            "stranger": staticmethod(lambda name: Person(client, name)),
        })
        engine.go.set()
    store.close()


async def _wait_status(person, run_id, status):
    for _ in range(200):
        _, run = await person("GET", f"/v1/runs/{run_id}")
        if run.get("status") == status:
            return run
        await asyncio.sleep(0.02)
    raise AssertionError(f"run stayed {run}")


async def _alices_things(world):
    _, made = await world.alice("POST", "/api/sessions", {"title": "Alice's salary"})
    session = made["session"]["id"]
    status, _ = await world.alice("POST", f"/api/sessions/{session}/chat", {"input": "zebra secret"})
    assert status == 200
    _, response = await world.alice("POST", "/v1/responses", {"input": "remember zebra"})
    _, run = await world.alice("POST", "/v1/runs", {"input": "zebra run", "session_id": session})
    await _wait_status(world.alice, run["run_id"], "completed")
    return session, response["id"], run["run_id"]


@pytest.mark.asyncio
async def test_owner_can_use_their_own_things(world):
    session, response, run = await _alices_things(world)
    _, messages = await world.alice("GET", f"/api/sessions/{session}/messages")
    assert [m["content"] for m in messages["data"]] == [
        "zebra secret", "echo: zebra secret", "zebra run", "echo: zebra run"]
    _, found = await world.alice("GET", "/api/sessions?q=zebra")
    assert session in [s["id"] for s in found["data"]]
    assert (await world.alice("GET", f"/v1/responses/{response}"))[0] == 200
    assert (await world.alice("GET", f"/v1/runs/{run}"))[1]["output"] == "echo: zebra run"


@pytest.mark.asyncio
@pytest.mark.parametrize("who", STRANGERS)
async def test_strangers_get_the_same_answer_as_for_nothing(world, who):
    session, response, run = await _alices_things(world)
    stranger = world.stranger(who)
    requests = [
        ("GET", "/api/sessions/{}", session, None),
        ("DELETE", "/api/sessions/{}", session, None),
        ("GET", "/api/sessions/{}/messages", session, None),
        ("POST", "/api/sessions/{}/chat", session, {"input": "hi"}),
        ("GET", "/v1/runs/{}", run, None),
        ("GET", "/v1/runs/{}/events", run, None),
        ("POST", "/v1/runs/{}/stop", run, None),
        ("GET", "/v1/responses/{}", response, None),
        ("DELETE", "/v1/responses/{}", response, None),
    ]
    for method, path, real, body in requests:
        made_up = real[:-6] + "000000"
        real_answer = await stranger(method, path.format(real), body)
        assert real_answer == await stranger(method, path.format(made_up), body)
        assert real_answer[0] == 404, (method, path)
    for path, key, real in (("/v1/runs", "session_id", session),
                            ("/v1/responses", "previous_response_id", response)):
        real_answer = await stranger("POST", path, {"input": "hi", key: real})
        assert real_answer == await stranger("POST", path, {"input": "hi", key: "nope"})
        assert real_answer[0] == 404
    # Nothing was changed by trying.
    assert len((await world.alice("GET", f"/api/sessions/{session}/messages"))[1]["data"]) == 4
    assert (await world.alice("GET", f"/v1/responses/{response}"))[0] == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("who", STRANGERS)
async def test_lists_and_search_show_only_own_sessions(world, who):
    await _alices_things(world)
    stranger = world.stranger(who)
    _, mine = await stranger("POST", "/api/sessions", {"title": "mine"})
    for query in ("", "?q=zebra", "?q=Alice", "?q=%25", "?q=_"):
        _, listed = await stranger("GET", f"/api/sessions{query}")
        assert {s["id"] for s in listed["data"]} <= {mine["session"]["id"]}


@pytest.mark.asyncio
async def test_stranger_cannot_stop_a_working_run(world):
    world.engine.go.clear()
    _, run = await world.alice("POST", "/v1/runs", {"input": "long"})
    await _wait_status(world.alice, run["run_id"], "running")
    assert (await world.bob("POST", f"/v1/runs/{run['run_id']}/stop"))[0] == 404
    assert world.engine.runs[0].stop_reason is None
    assert (await world.alice("POST", f"/v1/runs/{run['run_id']}/stop"))[0] == 200
    assert (await _wait_status(world.alice, run["run_id"], "cancelled"))["status"] == "cancelled"


@pytest.mark.asyncio
@pytest.mark.parametrize("path, body", [
    ("/v1/runs", {"input": "same"}),
    ("/v1/responses", {"input": "same"}),
    ("/v1/chat/completions", {"messages": [{"role": "user", "content": "same"}]}),
])
async def test_idempotency_key_belongs_to_one_person(world, path, body):
    first = await world.alice("POST", path, body, Idempotency_Key="k1")
    assert await world.alice("POST", path, body, Idempotency_Key="k1") == first
    assert len(world.engine.runs) == 1
    others = await world.bob("POST", path, body, Idempotency_Key="k1")
    assert others != first and len(world.engine.runs) == 2
    assert world.engine.runs[1].owner.user_id == "bob"


@pytest.mark.asyncio
async def test_idempotency_key_with_another_body_is_refused(world):
    await world.alice("POST", "/v1/runs", {"input": "one"}, Idempotency_Key="k1")
    status, _ = await world.alice("POST", "/v1/runs", {"input": "two"}, Idempotency_Key="k1")
    assert status == 409


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/api/sessions", "/v1/runs"])
@pytest.mark.parametrize("field", ["id", "user_id", "run_id", "conversation_history"])
async def test_caller_cannot_choose_ids_or_owners(world, path, field):
    status, _ = await world.alice("POST", path, {"input": "x", field: "mine"})
    assert status == 400


@pytest.mark.asyncio
async def test_history_reaches_the_next_turn_of_the_same_session_only(world):
    session, response, _ = await _alices_things(world)
    await world.alice("POST", f"/api/sessions/{session}/chat", {"input": "again"})
    assert "zebra secret" in str(world.engine.runs[-1].history)
    await world.alice("POST", "/v1/responses", {"input": "and?", "previous_response_id": response})
    assert "remember zebra" in str(world.engine.runs[-1].history)
    await world.bob("POST", "/v1/runs", {"input": "hello"})
    assert world.engine.runs[-1].history == []


@pytest.mark.asyncio
async def test_one_run_at_a_time_in_a_session(world):
    _, made = await world.alice("POST", "/api/sessions", {})
    session = made["session"]["id"]
    world.engine.go.clear()
    assert (await world.alice("POST", "/v1/runs", {"input": "a", "session_id": session}))[0] == 202
    assert (await world.alice("POST", "/v1/runs", {"input": "b", "session_id": session}))[0] == 409


@pytest.mark.asyncio
async def test_deleted_session_stays_deleted_when_its_run_ends(world):
    _, made = await world.alice("POST", "/api/sessions", {})
    session = made["session"]["id"]
    world.engine.go.clear()
    _, run = await world.alice("POST", "/v1/runs", {"input": "a", "session_id": session})
    assert (await world.alice("DELETE", f"/api/sessions/{session}"))[0] == 200
    assert (await world.alice("GET", f"/v1/runs/{run['run_id']}"))[0] == 404
    for _ in range(100):
        if world.server.runs.active_count() == 0:
            break
        await asyncio.sleep(0.02)
    assert (await world.alice("GET", f"/api/sessions/{session}"))[0] == 404


@pytest.mark.asyncio
async def test_event_stream_can_be_read_twice(world):
    _, run = await world.alice("POST", "/v1/runs", {"input": "hey"})
    _, first = await world.alice("GET", f"/v1/runs/{run['run_id']}/events")
    _, again = await world.alice("GET", f"/v1/runs/{run['run_id']}/events")
    assert first == again and '"run.completed"' in first and "hey" in first


@pytest.mark.asyncio
async def test_streamed_chat_completion(world):
    status, text = await world.alice("POST", "/v1/chat/completions", {
        "stream": True, "messages": [{"role": "system", "content": "be brief"},
                                     {"role": "user", "content": "hey"}]})
    assert status == 200 and "hey" in text and text.rstrip().endswith("data: [DONE]")
    assert world.engine.runs[0].instructions == "be brief"


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [
    {}, {"messages": []}, {"messages": "hi"}, {"messages": [{"role": "assistant", "content": "x"}]},
    {"messages": [{"role": "tool", "content": "x"}, {"role": "user", "content": "x"}]},
    {"messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "file:///etc/passwd"}}]}]},
    {"messages": [{"role": "user", "content": "x"}], "tools": [{"type": "function"}]},
])
async def test_bad_chat_completion_is_refused(world, body):
    assert (await world.alice("POST", "/v1/chat/completions", body))[0] == 400
    assert world.engine.runs == []


@pytest.mark.skipif(os.name != "posix", reason="file modes")
def test_store_file_is_private(tmp_path):
    store = PortalStore(tmp_path / "portal.db")
    store.close()
    assert stat.S_IMODE((tmp_path / "portal.db").stat().st_mode) == 0o600


@pytest.mark.asyncio
async def test_half_an_emoji_does_not_lose_the_turn(world):
    status, answer = await world.alice("POST", "/v1/runs", {"input": "cut \ud83d here"})
    assert status == 202
    await _wait_status(world.alice, answer["run_id"], "completed")
    _, messages = await world.alice("GET", f"/api/sessions/{answer['session_id']}/messages")
    assert len(messages["data"]) == 2
    assert (await world.alice("POST", "/api/sessions", {"title": "\ud83d"}))[0] == 201


@pytest.mark.asyncio
async def test_a_run_whose_thread_cannot_start_leaves_nothing_taken(world, monkeypatch):
    _, session = await world.alice("POST", "/api/sessions", {})
    path = f"/api/sessions/{session['session']['id']}/chat"
    real = threading.Thread.start

    def failing(thread):
        if thread.name.startswith("portal-run"):
            raise RuntimeError("can't start new thread")
        real(thread)
    monkeypatch.setattr(threading.Thread, "start", failing)
    assert (await world.alice("POST", path, {"message": "a"}))[0] == 503
    monkeypatch.setattr(threading.Thread, "start", real)
    assert world.server.runs.active_count() == 0
    assert (await world.alice("POST", path, {"message": "a"}))[0] == 200


@pytest.mark.asyncio
async def test_a_lost_listener_does_not_stop_the_run_for_its_retry(world):
    world.engine.go.clear()
    body = {"messages": [{"role": "user", "content": "a"}], "stream": True}
    headers = {"Authorization": f"Bearer {API_KEY}", PASS_HEADER: SIGNER.issue(*WHO["alice"]), "Idempotency-Key": "k"}
    first = await world.client.post("/v1/chat/completions", json=body, headers=headers)
    second = await world.client.post("/v1/chat/completions", json=body, headers=headers)
    await second.content.readany()
    first.close()
    await asyncio.sleep(0.1)
    for _ in range(3):  # writes that the first listener no longer takes
        world.engine.runs[0].emit("message.delta", delta="more")
        await asyncio.sleep(0.05)
    assert len(world.engine.runs) == 1 and world.engine.runs[0].stop_reason is None
    world.engine.go.set()
    assert '"finish_reason": "stop"' in (await second.read()).decode()


@pytest.mark.asyncio
async def test_a_run_that_nobody_waits_for_is_not_given_to_a_retry(world):
    world.engine.go.clear()
    body = {"messages": [{"role": "user", "content": "a"}], "stream": True}
    headers = {"Authorization": f"Bearer {API_KEY}", PASS_HEADER: SIGNER.issue(*WHO["alice"]), "Idempotency-Key": "k"}
    first = await world.client.post("/v1/chat/completions", json=body, headers=headers)
    first.close()
    for _ in range(40):
        if world.engine.runs[0].stop_reason:
            break
        world.engine.runs[0].emit("message.delta", delta="more")
        await asyncio.sleep(0.05)
    assert world.engine.runs[0].stop_reason
    assert (await world.client.post("/v1/chat/completions", json=body, headers=headers)).status == 200
    assert len(world.engine.runs) == 2


@pytest.mark.asyncio
async def test_no_run_starts_while_the_server_stops(world):
    world.server.runs.stop_all("server_stopping")
    status, refused = await world.alice("POST", "/v1/responses", {"input": "a"})
    assert (status, refused["error"]["code"]) == (503, "server_stopping")


@pytest.mark.asyncio
async def test_an_abandoned_run_that_acted_is_not_repeated_by_a_retry(world):
    """An Idempotency-Key is there so that an action is not done twice."""
    world.engine.go.clear()
    body = {"messages": [{"role": "user", "content": "a"}], "stream": True}
    headers = {"Authorization": f"Bearer {API_KEY}", PASS_HEADER: SIGNER.issue(*WHO["alice"]), "Idempotency-Key": "k"}
    first = await world.client.post("/v1/chat/completions", json=body, headers=headers)
    world.engine.runs[0].acted = True
    first.close()
    for _ in range(40):
        if world.engine.runs[0].stop_reason:
            break
        world.engine.runs[0].emit("message.delta", delta="more")
        await asyncio.sleep(0.05)
    second = await world.client.post("/v1/chat/completions", json=body, headers=headers)
    assert "The run was stopped." in (await second.read()).decode() and len(world.engine.runs) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("path, body", [
    ("/v1/chat/completions", {"messages": [{"role": "user", "content": "a"}], "stream": True}), ("events", None)])
async def test_a_stream_says_that_the_pass_expired(world, path, body):
    """The events that tell of the stop come after the expiry themselves."""
    world.engine.go.clear()
    headers = {"Authorization": f"Bearer {API_KEY}", PASS_HEADER: SIGNER.issue(*WHO["alice"], ttl=2)}
    if body is None:
        _, run = await world.alice("POST", "/v1/runs", {"input": "a"})
        stream = await world.client.get(f"/v1/runs/{run['run_id']}/events", headers=headers)
    else:
        stream = await world.client.post(path, json=body, headers=headers)
    await asyncio.sleep(2.2)
    world.engine.runs[0].emit("message.delta", delta="SECRET-AFTER-EXPIRY")
    world.engine.runs[0].stop("user_pass_expired")
    text = (await asyncio.wait_for(stream.read(), 10)).decode()
    assert "user_pass_expired" in text and "SECRET-AFTER-EXPIRY" not in text
