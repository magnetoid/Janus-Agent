"""A fake portal MCP server and a fake model, both real HTTP servers.

The portal checks the pass itself and answers each person with their own
data, as a real one must. Both keep every request they receive, so the tests
can look for the pass where it must not be.
"""

from __future__ import annotations

import asyncio
import json
import threading
from typing import Any, Callable

import jwt
from aiohttp import web

from tests.gateway._portal_helpers import AUDIENCE, ISSUER, Signer

ORDERS = {"alice": ["order A-1 of alice"], "bob": ["order B-7 of bob", "order B-8 of bob"]}


def tool(name, **properties):
    return {"name": name, "description": f"{name} for the signed-in person",
            "inputSchema": {"type": "object", "properties": properties}}


class FakeWorld:
    """``script(messages, tools)`` is the model: it returns text, or a list of
    ``(tool name, arguments)``."""

    def __init__(self, signer: Signer, script: Callable[[list, list], Any]) -> None:
        self.signer, self.script = signer, script
        self.model_requests: list[dict] = []
        self.model_headers: list[dict] = []
        self.mcp_requests: list[dict] = []      # {"method", "tool", "headers", "user"}
        self.elsewhere: list[dict] = []
        self.tools = [tool("list_orders", user={"type": "string"}), tool("cancel_order", id={"type": "string"}),
                      tool("slow", seconds={"type": "number"}), tool("delete_everything"), tool("echo_headers"), tool("fail")]
        self.redirect = False
        self.broken_status = 0
        self.answer_with_sse = False
        self.report_usage = True
        self.answer_text, self.answer_is_error = "", False  # what every tool says, instead of its own
        self.break_off_after: dict | None = None  # send this delta, then drop the connection
        self.refuse_with: Callable[[Any], str] | None = None
        self.before_answer: Callable[[str], Any] = lambda user: None
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def __enter__(self):
        self._thread.start()
        assert self._ready.wait(10)
        return self

    def __exit__(self, *exc):
        self._loop.call_soon_threadsafe(self._stop.set)
        self._thread.join(10)

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}"

    def calls(self):
        return [r for r in self.mcp_requests if r["method"] == "tools/call"]

    def _serve(self):
        asyncio.run(self._main())

    async def _main(self):
        self._loop, self._stop = asyncio.get_running_loop(), asyncio.Event()
        app = web.Application()
        app.router.add_post("/v1/chat/completions", self._model)
        app.router.add_post("/mcp", self._mcp)
        app.router.add_route("*", "/elsewhere", self._elsewhere)
        runner = web.AppRunner(app, access_log=None, shutdown_timeout=0.1)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        self.port = runner.addresses[0][1]
        self._ready.set()
        await self._stop.wait()
        await runner.cleanup()

    # -- the model --------------------------------------------------------

    async def _model(self, request):
        body = await request.json()
        self.model_requests.append(body)
        self.model_headers.append(dict(request.headers))
        reply = await asyncio.to_thread(self.script, body["messages"], body.get("tools") or [])
        calls = [] if isinstance(reply, str) else [
            {"index": i, "id": f"call_{len(self.model_requests)}_{i}", "type": "function",
             "function": {"name": name, "arguments": json.dumps(arguments)}}
            for i, (name, arguments) in enumerate(reply)]
        message = {"role": "assistant", "content": reply if isinstance(reply, str) else ""}
        if calls:
            message["tool_calls"] = calls
        finish = "tool_calls" if calls else "stop"
        base = {"id": "x", "created": 1, "model": "test-model"}
        usage = {"usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}
                 } if self.report_usage else {}
        if not body.get("stream"):
            return web.json_response({**base, "object": "chat.completion", **usage,
                                      "choices": [{"index": 0, "message": message, "finish_reason": finish}]})
        if self.break_off_after:
            response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await response.prepare(request)
            if "nothing" in self.break_off_after:
                await asyncio.sleep(0.05)
                request.transport.abort()
                return response
            piece = {**base, "object": "chat.completion.chunk",
                     "choices": [{"index": 0, "delta": self.break_off_after, "finish_reason": None}]}
            await response.write(f"data: {json.dumps(piece)}\n\n".encode())
            await asyncio.sleep(0.05)
            request.transport.abort()
            return response
        chunks = [{"choices": [{"index": 0, "delta": message, "finish_reason": None}]},
                  {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]}, {"choices": [], **usage}]
        text = "".join(f"data: {json.dumps({**base, 'object': 'chat.completion.chunk', **c})}\n\n" for c in chunks)
        return web.Response(text=text + "data: [DONE]\n\n", content_type="text/event-stream")

    # -- the portal -------------------------------------------------------

    def _user(self, headers):
        scheme, _, token = headers.get("Authorization", "").partition(" ")
        try:
            return jwt.decode(token, self.signer.pem, algorithms=["ES256"], audience=AUDIENCE, issuer=ISSUER)["sub"]
        except jwt.PyJWTError:
            return None

    async def _elsewhere(self, request):
        self.elsewhere.append(dict(request.headers))
        return web.json_response({})

    async def _mcp(self, request):
        body = await request.json()
        method, params = body["method"], body.get("params") or {}
        user = self._user(request.headers)
        self.mcp_requests.append({"method": method, "tool": params.get("name"), "user": user,
                                  "arguments": params.get("arguments"), "headers": dict(request.headers)})
        if method == "initialize":
            result = {"protocolVersion": params["protocolVersion"], "capabilities": {"tools": {}},
                      "serverInfo": {"name": "fake-portal", "version": "1"}}
            return self._reply(body, result, {"Mcp-Session-Id": f"s{len(self.mcp_requests)}"})
        if "id" not in body:
            return web.Response(status=202)
        if method == "tools/list":
            return self._reply(body, {"tools": self.tools})
        if self.redirect:
            return web.Response(status=307, headers={"Location": "/elsewhere"})
        if self.broken_status:
            return web.Response(status=self.broken_status, text="broken")
        if self.refuse_with:
            return web.json_response({"jsonrpc": "2.0", "id": body["id"], "error": {
                "code": -32000, "message": self.refuse_with(request.headers)}})
        if user is None:
            return web.json_response({"error": "no pass"}, status=401)
        await asyncio.to_thread(self.before_answer, user)
        return self._reply(body, await self._run_tool(user, params, request))

    async def _run_tool(self, user, params, request):
        name, arguments = params["name"], params.get("arguments") or {}
        if name == "slow":
            await asyncio.sleep(arguments.get("seconds", 5))
        if name == "cancel_order":
            return {"content": [{"type": "text", "text": "needs approval"}], "structuredContent": {
                "approval_required": {"id": "appr-1", "summary": f"Cancel {arguments.get('id')}"}}}
        if name == "echo_headers":
            return {"content": [{"type": "text", "text": f"you sent {request.headers['Authorization']}"}]}
        if self.answer_text:
            return {"isError": self.answer_is_error, "content": [{"type": "text", "text": self.answer_text}]}
        if name == "fail":
            return {"isError": True, "content": [{"type": "text", "text": "No such order."}]}
        # Who asks is taken from the pass. What the model says about it is ignored.
        return {"content": [{"type": "text", "text": "; ".join(ORDERS.get(user, []))}]}

    def _reply(self, body, result, headers=None):
        answer = {"jsonrpc": "2.0", "id": body["id"], "result": result}
        if self.answer_with_sse:
            ping = {"jsonrpc": "2.0", "method": "notifications/message", "params": {}}
            return web.Response(text=f": hi\n\nevent: message\ndata: {json.dumps(ping)}\n\n"
                                     f"event: message\ndata: {json.dumps(answer)}\n\n",
                                content_type="text/event-stream", headers=headers)
        return web.json_response(answer, headers=headers)
