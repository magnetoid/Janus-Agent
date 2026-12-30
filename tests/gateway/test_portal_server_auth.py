"""Every route needs the API key and a valid user pass."""

from __future__ import annotations

import logging

import pytest
import pytest_asyncio
from aiohttp.test_utils import TestClient, TestServer

from gateway.portal.audit import AuditLog
from gateway.portal.config import PortalConfig
from gateway.portal.server import PASS_HEADER, PortalServer
from gateway.portal.store import PortalStore
from tests.gateway._portal_helpers import API_KEY, Signer, portal_section

SIGNER = Signer()


@pytest_asyncio.fixture
async def client(tmp_path):
    store = PortalStore(tmp_path / "portal.db")
    server = PortalServer(PortalConfig.parse(portal_section(tmp_path, SIGNER)), API_KEY, None, store,
                          AuditLog(tmp_path / "audit.jsonl"))
    async with TestClient(TestServer(server.app)) as test_client:
        test_client.portal = server
        yield test_client
    store.close()


def _headers(key=API_KEY, token=None):
    headers = {}
    if key is not None:
        headers["Authorization"] = f"Bearer {key}"
    if token is not None:
        headers[PASS_HEADER] = token
    return headers


def _guarded_routes(server):
    for route in server.app.router.routes():
        path = route.resource.canonical
        if path != "/health" and route.method != "HEAD":
            yield route.method, path.replace("{", "").replace("}", "")


BAD = {
    "no key": lambda: _headers(None, SIGNER.issue()),
    "wrong key": lambda: _headers("wrong", SIGNER.issue()),
    "non-ascii key": lambda: {"Authorization": "Bearer ključ", PASS_HEADER: SIGNER.issue()},
    "no pass": lambda: _headers(),
    "expired pass": lambda: _headers(token=SIGNER.issue(ttl=-60)),
    "wrong signature": lambda: _headers(token=Signer().issue()),
    "wrong audience": lambda: _headers(token=SIGNER.issue(aud="other")),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("why", BAD)
async def test_every_route_refuses(client, why):
    routes = list(_guarded_routes(client.portal)) + [("GET", "/v1/config"), ("POST", "/api/jobs")]
    for method, path in routes:
        response = await client.request(method, path, headers=BAD[why]())
        assert response.status == 401, f"{method} {path} answered {response.status} with {why}"


@pytest.mark.asyncio
async def test_refusal_says_what_was_wrong(client):
    async def code(headers):
        response = await client.get("/api/sessions", headers=headers)
        return (await response.json())["error"]["code"]

    assert await code(BAD["wrong key"]()) == "invalid_api_key"
    assert await code(BAD["no pass"]()) == "user_pass_missing"
    assert await code(BAD["expired pass"]()) == "user_pass_expired"
    assert await code(BAD["wrong signature"]()) == "user_pass_invalid"


@pytest.mark.asyncio
async def test_two_passes_in_one_request_are_refused(client):
    headers = [("Authorization", f"Bearer {API_KEY}"),
               (PASS_HEADER, SIGNER.issue("alice")), (PASS_HEADER, SIGNER.issue("bob"))]
    assert (await client.get("/api/sessions", headers=headers)).status == 401


@pytest.mark.asyncio
async def test_pass_in_the_address_is_not_read(client):
    response = await client.get(f"/api/sessions?{PASS_HEADER}={SIGNER.issue()}", headers=_headers())
    assert response.status == 401


@pytest.mark.asyncio
@pytest.mark.parametrize("method, path", [
    ("GET", "/v1/config"), ("PUT", "/v1/config"), ("GET", "/api/jobs"), ("POST", "/api/jobs"),
    ("GET", "/v1/skills"), ("GET", "/v1/toolsets"), ("POST", "/a2a"), ("POST", "/v1/agui"),
    ("GET", "/health/detailed"), ("POST", "/v1/runs/run_x/approval"), ("GET", "/no/such/path"),
])
async def test_other_api_server_routes_do_not_exist(client, method, path):
    response = await client.request(method, path, headers=_headers(token=SIGNER.issue()))
    assert response.status == 404


@pytest.mark.asyncio
async def test_health_needs_nothing_and_says_nothing(client):
    response = await client.get("/health")
    assert (response.status, await response.json()) == (200, {"status": "ok"})


@pytest.mark.asyncio
async def test_no_cross_origin_access(client):
    response = await client.options("/api/sessions", headers={"Origin": "https://evil.test"})
    assert "Access-Control-Allow-Origin" not in response.headers


@pytest.mark.asyncio
async def test_unexpected_error_hides_its_text(client, caplog):
    token = SIGNER.issue()

    async def broken(request):
        raise RuntimeError(f"boom {token} private words")

    client.portal.on_list_sessions = broken
    with caplog.at_level(logging.DEBUG):
        response = await client.get("/api/sessions", headers=_headers(token=token))
    text = await response.text()
    assert response.status == 500 and "internal_error" in text
    assert "boom" not in text and "boom" not in caplog.text and token not in caplog.text
    assert "RuntimeError" in caplog.text
