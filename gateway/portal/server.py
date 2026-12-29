"""The HTTP server of portal mode.

It has its own short list of routes and shares none with the normal API
server. A route that is not in ``_ROUTES`` does not exist, and nothing but
``/health`` is reached without the API key and a user pass.
"""

from __future__ import annotations

import hmac
import logging
import traceback
from typing import Any

from aiohttp import web

from gateway.portal.config import PortalConfig
from gateway.portal.passes import PassError, PassVerifier, UserPass

logger = logging.getLogger(__name__)

PASS_HEADER = "X-Janus-User-Pass"
_MAX_BODY_BYTES = 2 * 1024 * 1024
_USER_PASS = web.RequestKey("user_pass", UserPass)

_ROUTES = (
    ("GET", "/api/sessions", "on_list_sessions"),
)


class ApiError(Exception):
    """A refusal to send to the caller as it is."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(code)
        self.status, self.code, self.message = status, code, message

    def response(self) -> web.Response:
        kind = "server_error" if self.status >= 500 else "invalid_request_error"
        return web.json_response(
            {"error": {"message": self.message, "type": kind, "code": self.code}}, status=self.status)


class PortalServer:
    def __init__(self, config: PortalConfig, api_key: str) -> None:
        self.config = config
        self._api_key = api_key.encode()
        self._verifier = PassVerifier(config.passes)
        self.app = web.Application(middlewares=[self._guard], client_max_size=_MAX_BODY_BYTES)
        self.app.router.add_get("/health", _health)
        for method, path, name in _ROUTES:
            self.app.router.add_route(method, path, self._handler(name))

    def _handler(self, name: str) -> Any:
        async def handle(request: web.Request) -> web.StreamResponse:
            return await getattr(self, name)(request)
        return handle

    @web.middleware
    async def _guard(self, request: web.Request, handler: Any) -> web.StreamResponse:
        """Check who is asking, before anything else looks at the request."""
        try:
            if handler is not _health:
                self._check_api_key(request)
                request[_USER_PASS] = self._check_pass(request)
            response = await handler(request)
        except ApiError as exc:
            response = exc.response()
        except web.HTTPException as exc:  # no such route, wrong method, body too large
            code = "not_found" if exc.status in (404, 405) else "invalid_request"
            response = ApiError(404 if code == "not_found" else exc.status, code, "Not found."
                                if code == "not_found" else "The request was not accepted.").response()
        except Exception as exc:
            log_failure("request", exc)
            response = ApiError(500, "internal_error", "Something went wrong.").response()
        if not response.prepared:
            response.headers["Cache-Control"] = "no-store"
            response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    def _check_api_key(self, request: web.Request) -> None:
        values = request.headers.getall("Authorization", [])
        scheme, _, key = (values[0] if len(values) == 1 else "").partition(" ")
        given = key.strip().encode("utf-8", "surrogateescape")
        if scheme.lower() != "bearer" or not hmac.compare_digest(given, self._api_key):
            raise ApiError(401, "invalid_api_key", "The API key is not valid.")

    def _check_pass(self, request: web.Request) -> UserPass:
        values = request.headers.getall(PASS_HEADER, [])
        if len(values) > 1:
            raise ApiError(401, "user_pass_invalid", "Send one user pass.")
        try:
            return self._verifier.verify(values[0] if values else None)
        except PassError as exc:
            raise ApiError(401, exc.code, exc.message) from None

    async def on_list_sessions(self, request: web.Request) -> web.Response:
        return web.json_response({"object": "list", "data": []})


async def _health(request: web.Request) -> web.Response:
    return web.json_response({"status": "ok"})


def log_failure(what: str, exc: BaseException) -> None:
    """Log where something failed, without its message: that may quote a person."""
    places = " < ".join(f"{frame.filename}:{frame.lineno} {frame.name}"
                        for frame in reversed(traceback.extract_tb(exc.__traceback__)))
    logger.error("portal %s failed: %s at %s", what, type(exc).__name__, places)
