"""RFC 9207: an authorization response that names its issuer must name ours.

Without the check, a malicious authorization server can pass off a code that
the real one issued (a "mix-up" attack). The MCP SDK does not check ``iss``.
"""

import asyncio
from io import BytesIO
from unittest.mock import MagicMock, patch

import pytest

pytest.importorskip("mcp.client.auth.oauth2", reason="MCP SDK 1.26.0+ required for OAuth support")

import tools.mcp_oauth as mod
from tools.mcp_oauth import (
    _find_free_port,
    _make_callback_handler,
    _paste_callback_reader,
    _wait_for_callback,
)

EXPECTED = "https://auth.example.com/"


@pytest.fixture()
def answered(monkeypatch):
    """Make the callback server look already answered with the given values."""
    monkeypatch.setattr(mod, "_oauth_port", _find_free_port())
    monkeypatch.setattr(mod, "_is_interactive", lambda: False)
    real = _make_callback_handler

    def _answer(**values):
        handler_cls, result = real()
        result.update(values)
        monkeypatch.setattr(mod, "_make_callback_handler", lambda: (handler_cls, result))

    return _answer


def test_the_http_callback_records_the_issuer():
    handler_cls, result = _make_callback_handler()
    handler = handler_cls.__new__(handler_cls)
    handler.path = "/callback?code=c&state=s&iss=https%3A%2F%2Fauth.example.com"
    handler.wfile = BytesIO()
    handler.send_response = MagicMock()
    handler.send_header = MagicMock()
    handler.end_headers = MagicMock()
    handler.do_GET()
    assert result["iss"] == "https://auth.example.com"


def test_a_pasted_redirect_records_the_issuer():
    _, result = _make_callback_handler()
    pasted = "http://127.0.0.1:1/callback?code=c&state=s&iss=https%3A%2F%2Fauth.example.com\n"
    with patch.object(mod.sys, "stdin", MagicMock(readline=lambda: pasted)):
        _paste_callback_reader(result)
    assert result["iss"] == "https://auth.example.com"


def test_a_response_from_another_issuer_is_rejected(answered):
    answered(auth_code="c", state="s", iss="https://evil.example.net")
    with pytest.raises(RuntimeError, match="issuer"):
        asyncio.run(_wait_for_callback(expected_issuer=lambda: EXPECTED))


@pytest.mark.parametrize("iss", ["https://auth.example.com/", "https://auth.example.com"])
def test_the_expected_issuer_is_accepted(answered, iss):
    answered(auth_code="c", state="s", iss=iss)
    assert asyncio.run(_wait_for_callback(expected_issuer=lambda: EXPECTED)) == ("c", "s")


def test_a_response_that_names_no_issuer_is_accepted(answered):
    answered(auth_code="c", state="s")
    assert asyncio.run(_wait_for_callback(expected_issuer=lambda: EXPECTED)) == ("c", "s")


def test_with_no_known_issuer_the_response_is_accepted(answered):
    answered(auth_code="c", state="s", iss="https://auth.example.com")
    assert asyncio.run(_wait_for_callback(expected_issuer=lambda: None)) == ("c", "s")


def test_a_built_provider_checks_against_the_issuer_it_discovered(answered, tmp_path, monkeypatch):
    from mcp.shared.auth import OAuthMetadata

    from tools.mcp_oauth_manager import MCPOAuthManager

    monkeypatch.setenv("JANUS_HOME", str(tmp_path))
    provider = MCPOAuthManager().get_or_build_provider("srv", "https://mcp.example.com/mcp", None)
    provider.context.oauth_metadata = OAuthMetadata(
        issuer="https://auth.example.com",
        authorization_endpoint="https://auth.example.com/authorize",
        token_endpoint="https://auth.example.com/token",
    )
    answered(auth_code="c", state="s", iss="https://evil.example.net")
    with pytest.raises(RuntimeError, match="issuer"):
        asyncio.run(provider.context.callback_handler())
