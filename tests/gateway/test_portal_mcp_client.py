"""The pass goes to the portal's MCP server with each tool call, and nowhere else."""

from __future__ import annotations

import threading
import time

import pytest

from gateway.portal.config import McpSettings, PortalConfig
from gateway.portal.mcp_client import PortalClient, PortalCallError
from gateway.portal.passes import PassVerifier
from tests.gateway._portal_fakes import FakeWorld
from tests.gateway._portal_helpers import Signer, portal_section

SIGNER = Signer()


@pytest.fixture
def world():
    with FakeWorld(SIGNER, lambda messages, tools: "unused") as running:
        yield running


@pytest.fixture
def open_client(world, tmp_path):
    verifier = PassVerifier(PortalConfig.parse(portal_section(tmp_path, SIGNER)).passes)
    opened = []

    def make(user=None, timeout=10, token=None):
        settings = McpSettings(url=f"{world.url}/mcp", tools=("list_orders",), timeout_seconds=timeout)
        token = token or (SIGNER.issue(user) if user else None)
        client = PortalClient(settings, verifier.verify(token) if token else None)
        client.token = token
        opened.append(client)
        return client

    yield make
    for client in opened:
        client.close()


@pytest.mark.parametrize("sse", [False, True])
def test_every_tool_call_carries_the_pass(world, open_client, sse):
    world.answer_with_sse = sse
    client = open_client("alice")
    assert client.call("list_orders", {}).text == "order A-1 of alice"
    client.call("list_orders", {})
    assert [c["headers"]["Authorization"] for c in world.calls()] == [f"Bearer {client.token}"] * 2
    assert [r["method"] for r in world.mcp_requests] == [
        "initialize", "notifications/initialized", "tools/call", "tools/call"]


def test_the_tool_list_needs_no_pass(world, open_client):
    names = [t["name"] for t in open_client().list_tools()]
    assert "list_orders" in names
    assert all("Authorization" not in r["headers"] for r in world.mcp_requests)


def test_a_client_without_a_pass_calls_no_tool(world, open_client):
    with pytest.raises(PortalCallError):
        open_client().call("list_orders", {})
    assert world.calls() == []


def test_a_redirect_is_not_followed(world, open_client):
    world.redirect = True
    with pytest.raises(PortalCallError):
        open_client("alice").call("list_orders", {})
    assert world.elsewhere == []


@pytest.mark.parametrize("status", [401, 403, 404, 500, 503])
def test_a_failed_call_is_not_sent_again(world, open_client, status):
    world.broken_status = status
    client = open_client("alice")
    with pytest.raises(PortalCallError) as caught:
        client.call("list_orders", {})
    assert client.token not in repr(caught.value) and len(world.calls()) == 1
    world.broken_status = 0
    assert client.call("list_orders", {}).text == "order A-1 of alice"


def test_an_unreachable_portal_is_a_clear_error(open_client, world):
    client = open_client("alice")
    client._settings = McpSettings(url="http://127.0.0.1:1/mcp", tools=("x",), timeout_seconds=5)
    with pytest.raises(PortalCallError):
        client.call("list_orders", {})


def test_a_slow_tool_times_out(world, open_client):
    started = time.monotonic()
    with pytest.raises(PortalCallError):
        open_client("alice", timeout=1).call("slow", {"seconds": 20})
    assert time.monotonic() - started < 8


def test_cancel_ends_a_call_in_progress(world, open_client):
    client = open_client("alice", timeout=60)
    threading.Timer(0.5, client.cancel).start()
    started = time.monotonic()
    with pytest.raises(PortalCallError):
        client.call("slow", {"seconds": 30})
    assert time.monotonic() - started < 10
    with pytest.raises(PortalCallError):
        client.call("list_orders", {})  # cancelled for good


def test_the_environment_proxy_is_not_used(world, open_client, monkeypatch):
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:1")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    assert open_client("alice").call("list_orders", {}).text


def test_two_people_at_once_each_with_their_own_pass(world, open_client):
    """Hold each call until the other person's call has arrived."""
    meet = threading.Barrier(2, timeout=10)
    world.before_answer = lambda user: meet.wait()
    clients = {user: open_client(user) for user in ("alice", "bob")}
    answers = {user: [] for user in clients}

    def work(user):
        for _ in range(5):
            answers[user].append(clients[user].call("list_orders", {}).text)

    threads = [threading.Thread(target=work, args=(user,)) for user in clients]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    assert answers == {"alice": ["order A-1 of alice"] * 5, "bob": ["order B-7 of bob; order B-8 of bob"] * 5}
    for call in world.calls():
        assert call["headers"]["Authorization"] == f"Bearer {clients[call['user']].token}"


def test_answers_are_read(world, open_client):
    client = open_client("alice")
    assert client.call("cancel_order", {"id": "A-1"}).approval == {"id": "appr-1", "summary": "Cancel A-1"}
    failed = client.call("fail", {})
    assert failed.is_error and failed.text == "No such order."


def test_works_with_a_server_made_with_the_official_sdk(open_client, tmp_path):
    """The client is our own, so check it against someone else's server."""
    pytest.importorskip("uvicorn")
    server_module = pytest.importorskip("mcp.server.fastmcp")
    import uvicorn

    mcp = server_module.FastMCP("portal")

    @mcp.tool()
    def add(a: int, b: int) -> int:
        """Add."""
        return a + b

    server = uvicorn.Server(uvicorn.Config(mcp.streamable_http_app(), port=0, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    port = server.servers[0].sockets[0].getsockname()[1]
    client = open_client("alice")
    client._settings = McpSettings(url=f"http://127.0.0.1:{port}/mcp", tools=("add",), timeout_seconds=10)
    try:
        assert [t["name"] for t in client.list_tools()] == ["add"]
        assert client.call("add", {"a": 2, "b": 3}).text == "5"
    finally:
        client.close()
        server.should_exit = True
        thread.join(10)


def test_a_long_error_that_quotes_the_pass_is_cleaned_before_it_is_cut(world, open_client):
    token = SIGNER.issue("alice", note="n" * 400)
    client = open_client(token=token)
    world.refuse_with = lambda headers: f"Token rejected: {headers['Authorization']}"
    with pytest.raises(PortalCallError) as caught:
        client.call("list_orders", {})
    assert token[:60] not in str(caught.value) and "Token rejected" in str(caught.value)
