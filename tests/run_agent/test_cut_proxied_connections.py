"""A request that hangs behind a proxy can be cut off from another thread.

/stop and the silence check shut a request's socket down so its blocked read
wakes up.  httpx keeps proxied connections apart from direct ones, so this runs
a real request through a real (silent) proxy instead of imitating the layout.
"""

import socket
import threading
from types import SimpleNamespace

import httpx
import pytest

from agent.agent_runtime_helpers import force_close_tcp_sockets


@pytest.fixture
def silent_server():
    """Accepts connections, reads the request and never answers."""
    got_request = threading.Event()
    listener = socket.create_server(("127.0.0.1", 0))
    accepted = []

    def serve():
        while True:
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            accepted.append(conn)
            conn.recv(65536)
            got_request.set()

    threading.Thread(target=serve, daemon=True).start()
    yield SimpleNamespace(url=f"http://127.0.0.1:{listener.getsockname()[1]}", got_request=got_request)
    listener.close()
    for conn in accepted:
        conn.close()


@pytest.mark.parametrize(
    "target", [None, "http://provider.invalid/v1", "https://provider.invalid/v1"],
    ids=["direct", "http_through_proxy", "https_through_proxy"],
)
def test_hanging_request_is_cut_off(silent_server, monkeypatch, target):
    for name in ("NO_PROXY", "no_proxy", "ALL_PROXY", "all_proxy", "http_proxy", "https_proxy"):
        monkeypatch.delenv(name, raising=False)
    if target:
        monkeypatch.setenv("HTTP_PROXY", silent_server.url)
        monkeypatch.setenv("HTTPS_PROXY", silent_server.url)
    client = httpx.Client(timeout=20)
    errors = []

    def request():
        try:
            client.get(target or silent_server.url)
        except httpx.HTTPError as error:
            errors.append(error)

    worker = threading.Thread(target=request, daemon=True)
    worker.start()
    assert silent_server.got_request.wait(10)

    # The SDK clients keep their httpx client in ``_client``.
    assert force_close_tcp_sockets(SimpleNamespace(_client=client)) == 1

    worker.join(10)
    assert not worker.is_alive()
    assert errors and not isinstance(errors[0], httpx.TimeoutException)


def test_client_with_a_proxy_exception_has_nothing_to_cut(monkeypatch):
    """NO_PROXY hosts are mounted without a transport of their own."""
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("NO_PROXY", "localhost")

    with httpx.Client() as client:
        assert None in client._mounts.values()
        assert force_close_tcp_sockets(SimpleNamespace(_client=client)) == 0
