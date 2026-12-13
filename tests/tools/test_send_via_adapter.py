"""How send_message reaches plugin platforms: the plugin's standalone sender, or
the connection of the gateway running in this process.

Apart from test_send_message_tool.py, which is skipped without the optional
Telegram package and so never runs in CI.
"""

import asyncio
from types import SimpleNamespace

import pytest


# ── _send_via_adapter standalone fallback ────────────────────────────────


class _FakePlatform:
    """Stand-in for the gateway.config.Platform enum.  Holds the .value
    attribute consulted by ``_send_via_adapter`` for registry lookups."""

    def __init__(self, value):
        self.value = value


class TestSendViaAdapterStandaloneFallback:
    """Coverage for the out-of-process plugin-platform send path.

    When the gateway runner is not in this process (e.g. ``janus cron``
    runs separately from ``janus gateway``), ``_send_via_adapter`` should
    fall through to the plugin's ``standalone_sender_fn`` registered on
    its ``PlatformEntry``.  Without the hook, the existing error string
    is returned (with a more helpful tail).
    """

    @staticmethod
    def _make_entry(send_fn):
        from gateway.platform_registry import PlatformEntry

        return PlatformEntry(
            name="fakeplatform",
            label="Fake",
            adapter_factory=lambda cfg: None,
            check_fn=lambda: True,
            standalone_sender_fn=send_fn,
        )

    @pytest.mark.asyncio
    async def test_standalone_sender_fn_called_when_no_adapter(self, monkeypatch):
        """Registry has hook, runner ref returns None: the hook is awaited."""
        from tools.send_message_tool import _send_via_adapter
        from gateway.platform_registry import platform_registry

        recorded = {}

        async def fake_send(pconfig, chat_id, message, **kwargs):
            recorded["pconfig"] = pconfig
            recorded["chat_id"] = chat_id
            recorded["message"] = message
            recorded["kwargs"] = kwargs
            return {"success": True, "message_id": "msg-42"}

        platform_registry.register(self._make_entry(fake_send))
        try:
            monkeypatch.setattr("gateway.runner._gateway_runner_ref", lambda: None)

            pconfig = SimpleNamespace(extra={})
            result = await _send_via_adapter(
                _FakePlatform("fakeplatform"),
                pconfig,
                "room/123",
                "hello cron",
            )
        finally:
            platform_registry.unregister("fakeplatform")

        assert result == {"success": True, "message_id": "msg-42"}
        assert recorded["chat_id"] == "room/123"
        assert recorded["message"] == "hello cron"
        assert recorded["pconfig"] is pconfig

    @pytest.mark.asyncio
    async def test_standalone_sender_fn_kwargs_forwarded(self, monkeypatch):
        """thread_id, media_files, and force_document all reach the hook."""
        from tools.send_message_tool import _send_via_adapter
        from gateway.platform_registry import platform_registry

        recorded = {}

        async def fake_send(pconfig, chat_id, message, *, thread_id=None,
                            media_files=None, force_document=False):
            recorded["thread_id"] = thread_id
            recorded["media_files"] = media_files
            recorded["force_document"] = force_document
            return {"success": True, "message_id": "x"}

        platform_registry.register(self._make_entry(fake_send))
        try:
            monkeypatch.setattr("gateway.runner._gateway_runner_ref", lambda: None)

            await _send_via_adapter(
                _FakePlatform("fakeplatform"),
                SimpleNamespace(extra={}),
                "chat-1",
                "hi",
                thread_id="thread-7",
                media_files=["/tmp/a.png"],
                force_document=True,
            )
        finally:
            platform_registry.unregister("fakeplatform")

        assert recorded["thread_id"] == "thread-7"
        assert recorded["media_files"] == ["/tmp/a.png"]
        assert recorded["force_document"] is True

    @pytest.mark.asyncio
    async def test_standalone_sender_fn_absent_returns_helpful_error(self, monkeypatch):
        """Registry entry has no hook: the fall-through error explains both
        options (gateway-running and standalone hook)."""
        from tools.send_message_tool import _send_via_adapter
        from gateway.platform_registry import platform_registry

        platform_registry.register(self._make_entry(None))
        try:
            monkeypatch.setattr("gateway.runner._gateway_runner_ref", lambda: None)

            result = await _send_via_adapter(
                _FakePlatform("fakeplatform"),
                SimpleNamespace(extra={}),
                "chat-1",
                "hi",
            )
        finally:
            platform_registry.unregister("fakeplatform")

        assert "error" in result
        assert "fakeplatform" in result["error"]
        assert "standalone_sender_fn" in result["error"]

    @pytest.mark.asyncio
    async def test_standalone_sender_fn_raises_is_caught_and_formatted(self, monkeypatch):
        """Hook raises: error dict has 'Plugin standalone send failed: ...'"""
        from tools.send_message_tool import _send_via_adapter
        from gateway.platform_registry import platform_registry

        async def boom(pconfig, chat_id, message, **kwargs):
            raise ValueError("boom!")

        platform_registry.register(self._make_entry(boom))
        try:
            monkeypatch.setattr("gateway.runner._gateway_runner_ref", lambda: None)

            result = await _send_via_adapter(
                _FakePlatform("fakeplatform"),
                SimpleNamespace(extra={}),
                "chat-1",
                "hi",
            )
        finally:
            platform_registry.unregister("fakeplatform")

        assert result == {"error": "Plugin standalone send failed: boom!"}

    @pytest.mark.asyncio
    async def test_standalone_sender_fn_return_shape_passed_through(self, monkeypatch):
        """Hook returns success dict: passed through unchanged."""
        from tools.send_message_tool import _send_via_adapter
        from gateway.platform_registry import platform_registry

        async def fake_send(pconfig, chat_id, message, **kwargs):
            return {"success": True, "message_id": "abc-123", "extra_field": "preserved"}

        platform_registry.register(self._make_entry(fake_send))
        try:
            monkeypatch.setattr("gateway.runner._gateway_runner_ref", lambda: None)

            result = await _send_via_adapter(
                _FakePlatform("fakeplatform"),
                SimpleNamespace(extra={}),
                "chat-1",
                "hi",
            )
        finally:
            platform_registry.unregister("fakeplatform")

        assert result["success"] is True
        assert result["message_id"] == "abc-123"
        assert result["extra_field"] == "preserved"


# ── _send_via_adapter through the running gateway ────────────────────────


class _LoopBoundAdapter:
    """Like a real client: usable only on the event loop it was connected on."""

    def __init__(self, loop, reply=None):
        self.loop, self.reply, self.sent = loop, reply, []

    async def send(self, chat_id, content, reply_to=None, metadata=None):
        if asyncio.get_running_loop() is not self.loop:
            raise RuntimeError("attached to a different loop")
        self.sent.append((chat_id, content, metadata))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply or SimpleNamespace(success=True, message_id="live-1")


@pytest.fixture
def gateway():
    """A real GatewayRunner whose event loop runs in another thread, as in production."""
    import threading

    from gateway.runner import GatewayRunner

    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    runner = GatewayRunner()
    runner._gateway_loop = loop
    yield runner
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)
    loop.close()


class TestSendViaRunningGateway:
    platform = _FakePlatform("fakeplatform")

    def send(self, **kwargs):
        """As the tool does it: from a thread that has no loop of its own."""
        from model_tools import _run_async
        from tools.send_message_tool import _send_via_adapter

        return _run_async(_send_via_adapter(self.platform, SimpleNamespace(extra={}), "room/1", "hello", **kwargs))

    @pytest.fixture
    def standalone(self):
        """Register a standalone sender for the platform and return what it sent."""
        from gateway.platform_registry import platform_registry

        sent = []

        async def send(pconfig, chat_id, message, **kwargs):
            sent.append(message)
            return {"success": True, "message_id": "standalone-1"}

        platform_registry.register(TestSendViaAdapterStandaloneFallback._make_entry(send))
        yield sent
        platform_registry.unregister("fakeplatform")

    def test_platform_without_standalone_sender_uses_the_live_connection(self, gateway):
        adapter = gateway.adapters[self.platform] = _LoopBoundAdapter(gateway._gateway_loop)

        assert self.send(thread_id="t1") == {"success": True, "message_id": "live-1"}
        assert adapter.sent == [("room/1", "hello", {"thread_id": "t1"})]

    def test_standalone_sender_goes_first(self, gateway, standalone):
        """A live send can be taken for the answer of a turn that is still running."""
        adapter = gateway.adapters[self.platform] = _LoopBoundAdapter(gateway._gateway_loop)

        assert self.send()["message_id"] == "standalone-1"
        assert standalone == ["hello"] and adapter.sent == []

    @pytest.mark.parametrize("reply", [
        SimpleNamespace(success=False, message_id=None, error="room is closed"),
        RuntimeError("room is closed"),
    ], ids=["refused", "raised"])
    def test_failed_live_send_says_why(self, gateway, reply):
        gateway.adapters[self.platform] = _LoopBoundAdapter(gateway._gateway_loop, reply)

        assert "room is closed" in self.send()["error"]

    def test_live_send_that_hangs_gives_up(self, gateway, monkeypatch):
        class Stuck(_LoopBoundAdapter):
            async def send(self, chat_id, content, reply_to=None, metadata=None):
                await asyncio.sleep(3600)

        monkeypatch.setattr("tools.send_message_tool._LIVE_SEND_TIMEOUT_S", 0.2)
        gateway.adapters[self.platform] = Stuck(gateway._gateway_loop)

        assert "may have been delivered" in self.send()["error"]

    def test_gateway_that_is_not_running_yet_is_not_used(self, gateway):
        adapter = gateway.adapters[self.platform] = _LoopBoundAdapter(gateway._gateway_loop)
        gateway._gateway_loop = None

        assert "No live adapter" in self.send()["error"]
        assert adapter.sent == []

    def test_old_import_path_sees_the_running_gateway(self, gateway):
        from gateway.run import _gateway_runner_ref

        assert _gateway_runner_ref() is gateway
