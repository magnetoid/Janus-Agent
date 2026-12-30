"""Talks to the portal's MCP server for one person, for one run.

A small client of its own, not the shared one in ``tools/mcp_tool.py``: that
one keeps a connection per server, follows redirects and retries. Here a
connection is made for a run with that run's pass and closed after it, so
there is nothing two people could share. A call that fails is never repeated.
"""

from __future__ import annotations

import asyncio
import json
import threading
from dataclasses import dataclass
from typing import Any, Optional

import httpx

from gateway.portal.config import McpSettings
from gateway.portal.passes import PassError, UserPass

_PROTOCOL = "2025-06-18"
_MAX_ANSWER_BYTES = 4 * 1024 * 1024
_MAX_PAGES = 50


class PortalCallError(Exception):
    """A call that got no usable answer. The message is safe to show."""


@dataclass(frozen=True)
class ToolAnswer:
    text: str
    is_error: bool = False
    approval: Optional[dict[str, Any]] = None


class PortalClient:
    def __init__(self, settings: McpSettings, user_pass: Optional[UserPass]) -> None:
        self._settings = settings
        self._pass = user_pass
        self._runner = asyncio.Runner()
        self._http: Optional[httpx.AsyncClient] = None
        self._headers: dict[str, str] = {}
        self._next_id = 0
        self._busy = threading.Lock()  # one call at a time, whichever thread it comes from
        self._state = threading.Lock()
        self._task: Optional[tuple[asyncio.AbstractEventLoop, asyncio.Task]] = None
        self._cancelled = self._closed = False

    def list_tools(self) -> list[dict[str, Any]]:
        """The server's tools. Asked without a pass, when Janus starts."""
        return self._run(self._list_tools())

    def call(self, name: str, arguments: dict[str, Any]) -> ToolAnswer:
        if self._pass is None:
            raise PortalCallError("There is no user pass for this call.")
        return _read_answer(self._run(self._request("tools/call", {"name": name, "arguments": arguments})))

    def cancel(self) -> None:
        """End the call in progress, if any, and allow no more. From any thread."""
        with self._state:
            self._cancelled = True
            if self._task is not None:
                loop, task = self._task
                loop.call_soon_threadsafe(task.cancel)

    def close(self) -> None:
        self.cancel()
        with self._busy:
            if self._closed:
                return
            self._closed = True
            try:
                self._runner.run(self._disconnect())
            finally:
                self._runner.close()

    def _run(self, work: Any) -> Any:
        with self._busy:
            try:
                return self._runner.run(self._guarded(work))
            except (asyncio.CancelledError, PortalCallError) as exc:
                reason = str(exc) if isinstance(exc, PortalCallError) else "The call was stopped."
            except (TimeoutError, httpx.TimeoutException):
                reason = "The portal did not answer in time."
            except (httpx.HTTPError, ValueError, PassError):
                reason = "The portal could not be reached or gave no usable answer."
            # The connection may be half used: the next call opens a new one.
            self._runner.run(self._disconnect())
        raise PortalCallError(reason)  # outside the handlers: no library error travels along

    async def _guarded(self, work: Any) -> Any:
        task = asyncio.current_task()
        assert task is not None
        with self._state:
            if self._cancelled:
                work.close()
                raise PortalCallError("The call was stopped.")
            self._task = (asyncio.get_running_loop(), task)
        try:
            async with asyncio.timeout(self._settings.timeout_seconds):
                return await work
        finally:
            with self._state:
                self._task = None

    async def _connect(self) -> httpx.AsyncClient:
        headers = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": _PROTOCOL}
        if self._pass is not None:
            headers["Authorization"] = f"Bearer {self._pass.reveal()}"
        self._headers = {}
        self._http = httpx.AsyncClient(
            headers=headers, follow_redirects=False, trust_env=False, timeout=self._settings.timeout_seconds)
        await self._request("initialize", {
            "protocolVersion": _PROTOCOL, "capabilities": {}, "clientInfo": {"name": "janus", "version": "1"}})
        await self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return self._http

    async def _disconnect(self) -> None:
        http, self._http = self._http, None
        if http is not None:
            await http.aclose()

    async def _list_tools(self) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = []
        cursor: dict[str, Any] = {}
        for _ in range(_MAX_PAGES):
            page = await self._request("tools/list", cursor)
            tools += [tool for tool in page.get("tools") or [] if isinstance(tool, dict)]
            if not page.get("nextCursor"):
                return tools
            cursor = {"cursor": page["nextCursor"]}
        raise PortalCallError("The portal's tool list does not end.")

    async def _request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if self._http is None and method != "initialize":
            await self._connect()
        self._next_id += 1
        number = self._next_id
        reply = await self._post({"jsonrpc": "2.0", "id": number, "method": method, "params": params}, number)
        error = reply.get("error")
        if error is not None:
            detail = error.get("message") if isinstance(error, dict) else None
            reason = str(detail or "no reason given")
            if self._pass is not None:
                reason = self._pass.scrub(reason)  # before the cut: a part of the pass is not recognised
            raise PortalCallError(f"The portal refused the call: {reason[:300]}")
        if not isinstance(reply.get("result"), dict):
            raise PortalCallError("The portal gave no usable answer.")
        return reply["result"]

    async def _post(self, message: dict[str, Any], number: Optional[int] = None) -> dict[str, Any]:
        assert self._http is not None
        async with self._http.stream("POST", self._settings.url, json=message, headers=self._headers) as response:
            if not 200 <= response.status_code < 300:
                raise PortalCallError(f"The portal answered with HTTP status {response.status_code}.")
            session_id = response.headers.get("Mcp-Session-Id")
            if session_id:
                self._headers = {"Mcp-Session-Id": session_id}
            if number is None:
                return {}
            if response.headers.get("Content-Type", "").lower().startswith("text/event-stream"):
                return await _from_events(response, number)
            data = bytearray()
            async for part in response.aiter_bytes():
                data += part
                if len(data) > _MAX_ANSWER_BYTES:
                    raise PortalCallError("The portal's answer is too large.")
            reply = json.loads(data)
            if not isinstance(reply, dict) or reply.get("id") != number:
                raise PortalCallError("The portal gave no usable answer.")
            return reply


async def _from_events(response: httpx.Response, number: int) -> dict[str, Any]:
    """The answer to request ``number`` in a stream of server-sent events."""
    size, lines = 0, []
    async for line in response.aiter_lines():
        size += len(line)
        if size > _MAX_ANSWER_BYTES:
            raise PortalCallError("The portal's answer is too large.")
        if line.startswith("data:"):
            lines.append(line[5:].removeprefix(" "))
        elif not line and lines:
            message, lines = json.loads("\n".join(lines)), []
            if isinstance(message, dict) and message.get("id") == number and "method" not in message:
                return message
    raise PortalCallError("The portal ended the answer early.")


def _read_answer(result: dict[str, Any]) -> ToolAnswer:
    structured = result.get("structuredContent")
    if isinstance(structured, dict) and structured.get("approval_required"):
        approval = structured["approval_required"]
        return ToolAnswer("", approval=approval if isinstance(approval, dict) else {})
    parts = [part for part in result.get("content") or [] if isinstance(part, dict)]
    text = "\n".join(str(p.get("text", "")) if p.get("type") == "text" else f"[{p.get('type')} left out]" for p in parts)
    if not text and structured is not None:
        text = json.dumps(structured, ensure_ascii=False)
    return ToolAnswer(text, is_error=result.get("isError") is True)
