"""The HTTP server of portal mode.

It has its own short list of routes and shares none with the normal API
server. A route that is not in ``_ROUTES`` does not exist, and nothing but
``/health`` is reached without the API key and a user pass.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import threading
import time
from typing import Any, Callable, Optional

from aiohttp import web

from gateway.portal.audit import AuditLog, log_failure
from gateway.portal.config import PortalConfig
from gateway.portal.passes import PassError, PassVerifier, UserPass
from gateway.portal.runs import Outcome, Run, RunRegistry, whole_characters
from gateway.portal.store import PortalStore

logger = logging.getLogger(__name__)

PASS_HEADER = "X-Janus-User-Pass"
_MAX_BODY_BYTES = 2 * 1024 * 1024
_USER_PASS = web.RequestKey("user_pass", UserPass)

_MAX_TITLE_CHARS = 200
_MAX_KEY_CHARS = 200

_ROUTES = (
    ("GET", "/api/sessions", "on_list_sessions"),
    ("POST", "/api/sessions", "on_create_session"),
    ("GET", "/api/sessions/{id}", "on_get_session"),
    ("DELETE", "/api/sessions/{id}", "on_delete_session"),
    ("GET", "/api/sessions/{id}/messages", "on_get_messages"),
    ("POST", "/api/sessions/{id}/chat", "on_session_chat"),
    ("POST", "/v1/runs", "on_start_run"),
    ("GET", "/v1/runs/{id}", "on_get_run"),
    ("GET", "/v1/runs/{id}/events", "on_run_events"),
    ("POST", "/v1/runs/{id}/stop", "on_stop_run"),
    ("POST", "/v1/responses", "on_create_response"),
    ("GET", "/v1/responses/{id}", "on_get_response"),
    ("DELETE", "/v1/responses/{id}", "on_delete_response"),
    ("POST", "/v1/chat/completions", "on_chat_completion"),
)
# How a run that ended early is told to a caller that waited for it.
_ERROR_STATUS = {"user_pass_expired": 401, "run_time_limit": 429, "token_limit": 429,
                 "daily_token_limit": 429, "turn_limit": 429, "server_stopping": 503}


class ApiError(Exception):
    """A refusal to send to the caller as it is."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(code)
        self.status, self.code, self.message = status, code, message

    def response(self) -> web.Response:
        kind = "server_error" if self.status >= 500 else "invalid_request_error"
        return web.json_response(
            {"error": {"message": self.message, "type": kind, "code": self.code}}, status=self.status)


def _busy() -> ApiError:
    return ApiError(503, "server_busy", "The server is busy. Try again shortly.")


def not_found() -> ApiError:
    """The one answer for an unknown id, a foreign id and an unknown route."""
    return ApiError(404, "not_found", "Not found.")


class PortalServer:
    def __init__(self, config: PortalConfig, api_key: str,
                 engine: Callable[[Run], Outcome], store: PortalStore, audit: AuditLog) -> None:
        self.config = config
        self.store = store
        self._audit = audit
        self.runs = RunRegistry(engine, self._account_for, log_failure)
        self._counting = threading.Lock()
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
            known = exc.status not in (404, 405)
            response = (ApiError(exc.status, "invalid_request", "The request was not accepted.")
                        if known else not_found()).response()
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

    # -- sessions ---------------------------------------------------------

    async def on_list_sessions(self, request: web.Request) -> web.Response:
        limit = _number(request, "limit", 50, 200)
        offset = _number(request, "offset", 0, 1_000_000)
        rows = self.store.list_sessions(_owner(request), request.query.get("q", ""), limit, offset)
        return web.json_response({"object": "list", "data": rows, "limit": limit,
                                  "offset": offset, "has_more": len(rows) == limit})

    async def on_create_session(self, request: web.Request) -> web.Response:
        body = await _body(request, "title")
        session = self.store.create_session(_owner(request), _string(body, "title")[:_MAX_TITLE_CHARS])
        return web.json_response({"object": "janus.session", "session": session}, status=201)

    async def on_get_session(self, request: web.Request) -> web.Response:
        return web.json_response({"object": "janus.session", "session": self._session(request)})

    async def on_delete_session(self, request: web.Request) -> web.Response:
        session_id = self._session(request)["id"]
        self.runs.stop_session(_owner(request), session_id)
        self.store.delete_session(_owner(request), session_id)
        return web.json_response({"object": "janus.session.deleted", "id": session_id, "deleted": True})

    async def on_get_messages(self, request: web.Request) -> web.Response:
        session_id = self._session(request)["id"]
        rows = self.store.get_messages(_owner(request), session_id)
        return web.json_response({"object": "list", "session_id": session_id, "data": rows})

    async def on_session_chat(self, request: web.Request) -> web.Response:
        session_id = self._session(request)["id"]
        body = await _body(request, "input", "message", "instructions")
        body = {"input": body.get("input", body.get("message")), "instructions": body.get("instructions")}
        run = self._start_in_session(request, body, session_id)
        outcome = await run.done()
        _raise_for(outcome)
        return web.json_response({
            "object": "janus.session.chat.completion", "session_id": session_id, "run_id": run.id,
            "status": outcome.status, "message": {"role": "assistant", "content": outcome.output},
            "usage": outcome.usage, **_approval(outcome)})

    def _session(self, request: web.Request, session_id: Optional[str] = None) -> dict[str, Any]:
        session = self.store.get_session(_owner(request), session_id or request.match_info["id"])
        if session is None:
            raise not_found()
        return session

    # -- runs -------------------------------------------------------------

    async def on_start_run(self, request: web.Request) -> web.Response:
        body = await _body(request, "input", "session_id", "instructions")
        chosen = _string(body, "session_id")
        session_id = self._session(request, chosen)["id"] if chosen else None
        run = self._start_in_session(request, body, session_id)
        return web.json_response(
            {"run_id": run.id, "session_id": run.session_id, "status": "started"}, status=202)

    async def on_get_run(self, request: web.Request) -> web.Response:
        return web.json_response(self._run(request).describe())

    async def on_stop_run(self, request: web.Request) -> web.Response:
        run = self._run(request)
        run.stop("cancelled")
        return web.json_response({"run_id": run.id, "status": "stopping" if run.outcome is None else run.status})

    async def on_run_events(self, request: web.Request) -> web.StreamResponse:
        run = self._run(request)
        stream = await _open_stream(request)
        async for event in _while_allowed(request, run):
            await stream.write(b": keepalive\n\n" if event is None else _sse(event))
        return stream

    def _run(self, request: web.Request) -> Run:
        run = self.runs.get(_owner(request), request.match_info["id"])
        if run is None:
            raise not_found()
        return run

    def _start_in_session(self, request: web.Request, body: dict[str, Any], session_id: Optional[str]) -> Run:
        """Start a run that continues a session, or opens a new one."""
        owner, message = _owner(request), _text(body.get("input"))
        instructions = _string(body, "instructions")

        def make() -> Run:
            if session_id is not None and self.runs.busy(owner, session_id):
                raise ApiError(409, "session_busy", "This session already has a run in progress.")
            target = session_id or self.store.create_session(owner, message[:_MAX_TITLE_CHARS])["id"]
            return Run(request[_USER_PASS], message, self.store.get_context(owner, target), instructions, target,
                       loop=asyncio.get_running_loop())

        def save(run: Run, outcome: Outcome) -> None:
            if outcome.messages and run.session_id:
                self.store.add_turn(owner, run.session_id, outcome.messages, run.message, outcome.output)

        return self._start(request, [body, session_id], make, save)

    def _start(self, request: web.Request, content: Any, make: Callable[[], Run],
               save: Callable[[Run, Outcome], None]) -> Run:
        """Start a run, or find the one that this Idempotency-Key started."""
        owner, route = _owner(request), request.path
        key = request.headers.get("Idempotency-Key", "")
        if len(key) > _MAX_KEY_CHARS:
            raise bad_request("The Idempotency-Key is too long.")
        fingerprint = hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()
        earlier = self.runs.recall(owner, route, key) if key else None
        if earlier is not None:
            if earlier[0] != fingerprint:
                raise ApiError(409, "idempotency_key_reused", "This Idempotency-Key was used for another request.")
            return earlier[1]
        self._check_limits(owner)
        run = make()
        run.over_daily_limit = lambda: self._over_daily_limit(owner)
        try:
            self.runs.start(run, save)
        except RuntimeError as exc:  # no more threads
            log_failure("run", exc)
            raise _busy() from None
        if key:
            self.runs.remember(owner, route, key, fingerprint, run)
        return run

    def _check_limits(self, owner: Any) -> None:
        limits = self.config.limits
        if self.runs.stopping:
            raise ApiError(503, "server_stopping", "The server is stopping. Try again shortly.")
        if self.runs.active_count(owner) >= limits.concurrent_runs_per_user:
            raise ApiError(429, "too_many_runs", "You have too many runs in progress.")
        if self._over_daily_limit(owner):
            raise ApiError(429, "daily_token_limit", "You have reached today's token limit.")
        if self.runs.active_count() >= limits.concurrent_runs_total:
            raise _busy()

    def _over_daily_limit(self, owner: Any) -> bool:
        with self._counting:
            used = self.store.tokens_today(owner) + self.runs.tokens_in_progress(owner)
        return used >= self.config.limits.tokens_per_user_per_day

    def _account_for(self, run: Run, outcome: Outcome) -> None:
        self._audit.run(run, outcome)
        with self._counting:  # they move from the run to the day in one step
            self.store.add_tokens(run.owner, outcome.usage.get("total_tokens", 0))
            run.tokens = 0

    # -- responses --------------------------------------------------------

    async def on_create_response(self, request: web.Request) -> web.Response:
        body = await _body(request)
        _refuse_tools(body)
        if body.get("stream"):
            raise bad_request("Streaming is available on /v1/runs and /v1/chat/completions.")
        owner, previous = _owner(request), _string(body, "previous_response_id")
        history: list[dict[str, Any]] = []
        if previous:
            found = self.store.get_response(owner, previous)
            if found is None:
                raise not_found()
            history = found[0]
        given = body.get("input")
        if isinstance(given, list):
            extra, message, system = _conversation(given)
        else:
            extra, message, system = [], _text(given), ""
        instructions = "\n\n".join(filter(None, (_string(body, "instructions"), system)))

        def make() -> Run:
            return Run(request[_USER_PASS], message, [*history, *extra], instructions,
                       loop=asyncio.get_running_loop())

        def save(run: Run, outcome: Outcome) -> None:
            if body.get("store", True) and outcome.messages and _succeeded(outcome):
                view = _response_view(run, outcome, previous)
                self.store.save_response(owner, view["id"], outcome.messages, view)

        run = self._start(request, body, make, save)
        outcome = await run.done()
        _raise_for(outcome)
        return web.json_response(_response_view(run, outcome, previous))

    async def on_get_response(self, request: web.Request) -> web.Response:
        found = self.store.get_response(_owner(request), request.match_info["id"])
        if found is None:
            raise not_found()
        return web.json_response(found[1])

    async def on_delete_response(self, request: web.Request) -> web.Response:
        response_id = request.match_info["id"]
        if not self.store.delete_response(_owner(request), response_id):
            raise not_found()
        return web.json_response({"id": response_id, "object": "response", "deleted": True})

    # -- chat completions -------------------------------------------------

    async def on_chat_completion(self, request: web.Request) -> web.StreamResponse:
        body = await _body(request)
        _refuse_tools(body)
        history, message, instructions = _conversation(body.get("messages"))
        run = self._start(request, body,
                          lambda: Run(request[_USER_PASS], message, history, instructions,
                                      loop=asyncio.get_running_loop()),
                          lambda run, outcome: None)
        base = {"id": f"chatcmpl-{run.id.removeprefix('run_')}", "created": int(run.created_at), "model": "janus"}
        run.listeners += 1
        try:
            if body.get("stream"):
                return await self._stream_completion(request, run, base)
            outcome = await run.done()
        finally:
            run.listeners -= 1
        _raise_for(outcome)
        return web.json_response({
            **base, "object": "chat.completion",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": outcome.output}}],
            "usage": _openai_usage(outcome), **_approval(outcome)})

    async def _stream_completion(self, request: web.Request, run: Run, base: dict[str, Any]) -> web.StreamResponse:
        def chunk(delta: dict[str, Any], finish: Optional[str] = None, **extra: Any) -> bytes:
            return _sse({**base, "object": "chat.completion.chunk", **extra,
                         "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]})

        stream = await _open_stream(request)
        try:
            await stream.write(chunk({"role": "assistant"}))
            sent, expired = False, None
            async for event in _while_allowed(request, run):
                if event is None:
                    await stream.write(b": keepalive\n\n")
                elif event["event"] == "message.delta":
                    sent = True
                    await stream.write(chunk({"content": event["delta"]}))
                elif event["event"] == "error":
                    expired = event["error"]
            outcome = None if expired else run.outcome
            if outcome is not None and _succeeded(outcome):
                if outcome.output and not sent:
                    await stream.write(chunk({"content": outcome.output}))
                await stream.write(chunk({}, "stop", usage=_openai_usage(outcome), **_approval(outcome)))
            else:
                error = expired or (outcome.error if outcome else None) or {"code": "stopped", "message": "The run was stopped."}
                await stream.write(chunk({}, "error", error=error))
            await stream.write(b"data: [DONE]\n\n")
        except (ConnectionError, asyncio.CancelledError):
            if run.listeners == 1:  # nobody else waits for this answer
                run.stop("abandoned")
            raise
        return stream


# -- reading requests -----------------------------------------------------


def bad_request(message: str) -> ApiError:
    return ApiError(400, "invalid_request", message)


def _owner(request: web.Request) -> Any:
    return request[_USER_PASS].owner


def _number(request: web.Request, name: str, default: int, highest: int) -> int:
    value = request.query.get(name, "")
    return min(int(value), highest) if value.isascii() and value.isdigit() and len(value) < 10 else default


async def _body(request: web.Request, *allowed: str) -> dict[str, Any]:
    """The JSON object in a request. With ``allowed``, no other fields."""
    try:
        body = whole_characters(json.loads(await request.text() or "{}"))
    except (ValueError, RecursionError, LookupError):
        raise bad_request("The body must be JSON.") from None
    if not isinstance(body, dict):
        raise bad_request("The body must be a JSON object.")
    unknown = sorted(set(body) - set(allowed)) if allowed else []
    if unknown:
        raise bad_request(f"Only these fields are accepted here: {', '.join(allowed)}.")
    return body


def _string(body: dict[str, Any], key: str) -> str:
    value = body.get(key)
    if value is not None and not isinstance(value, str):
        raise bad_request(f"{key} must be a string.")
    return (value or "").strip()


def _text(content: Any) -> str:
    """Message content as text. Pictures and files are not accepted: a link in
    one would be fetched outside the portal's control."""
    if isinstance(content, list) and all(
            isinstance(part, dict) and part.get("type") in ("text", "input_text", "output_text")
            and isinstance(part.get("text"), str) for part in content):
        content = "\n".join(part["text"] for part in content)
    if not isinstance(content, str) or not content.strip():
        raise bad_request("A message must have text, and only text.")
    return content


def _conversation(messages: Any) -> tuple[list[dict[str, Any]], str, str]:
    """Split a list of messages into history, the last message and instructions."""
    if not isinstance(messages, list) or not messages or not all(isinstance(m, dict) for m in messages):
        raise bad_request("messages must be a list of messages.")
    system, turns = [], []
    for message in messages:
        role = message.get("role")
        if role in ("system", "developer"):
            system.append(_text(message.get("content")))
        elif role in ("user", "assistant"):
            turns.append({"role": role, "content": _text(message.get("content"))})
        else:
            raise bad_request("Messages may only have the roles system, user and assistant.")
    if not turns or turns[-1]["role"] != "user":
        raise bad_request("The last message must be from the user.")
    return turns[:-1], turns[-1]["content"], "\n\n".join(system)


def _refuse_tools(body: dict[str, Any]) -> None:
    if body.get("tools") or body.get("functions"):
        raise bad_request("Tools come from the portal's MCP server, not from the request.")


# -- writing answers ------------------------------------------------------


def _succeeded(outcome: Outcome) -> bool:
    return outcome.status in ("completed", "waiting_for_approval")


def _raise_for(outcome: Outcome) -> None:
    if not _succeeded(outcome):
        error = outcome.error or {"code": "stopped", "message": "The run was stopped."}
        raise ApiError(_ERROR_STATUS.get(error["code"], 502), error["code"], error["message"])


def _approval(outcome: Outcome) -> dict[str, Any]:
    if outcome.status != "waiting_for_approval":
        return {}
    return {"janus": {"status": outcome.status, "approval": outcome.approval}}


def _openai_usage(outcome: Outcome) -> dict[str, int]:
    usage = outcome.usage
    return {"prompt_tokens": usage.get("input_tokens", 0), "completion_tokens": usage.get("output_tokens", 0),
            "total_tokens": usage.get("total_tokens", 0)}


def _response_view(run: Run, outcome: Outcome, previous: str) -> dict[str, Any]:
    key = run.id.removeprefix("run_")
    return {
        "id": f"resp_{key}", "object": "response", "created_at": int(run.created_at), "model": "janus",
        "status": "completed" if outcome.status == "completed" else "incomplete",
        "previous_response_id": previous or None, "usage": outcome.usage, **_approval(outcome),
        "output": [{"id": f"msg_{key}", "type": "message", "role": "assistant", "status": "completed",
                    "content": [{"type": "output_text", "text": outcome.output, "annotations": []}]}],
    }


def _sse(data: dict[str, Any]) -> bytes:
    return f"data: {json.dumps(data)}\n\n".encode()


async def _open_stream(request: web.Request) -> web.StreamResponse:
    stream = web.StreamResponse(headers={
        "Content-Type": "text/event-stream", "Cache-Control": "no-store",
        "X-Accel-Buffering": "no", "X-Content-Type-Options": "nosniff"})
    await stream.prepare(request)
    return stream


async def _while_allowed(request: web.Request, run: Run) -> Any:
    """The run's events, for as long as the reader's own pass holds. When it
    no longer does, the last event says so, and nothing about the run."""
    expires_at = request[_USER_PASS].expires_at
    async for event in run.events():
        if time.time() >= expires_at:
            yield {"event": "error", "error": {
                "code": "user_pass_expired", "message": "The user pass expired. Sign in again."}}
            return
        yield event


async def _health(request: web.Request) -> web.Response:
    return web.json_response({"status": "ok"})
