"""A silent Anthropic stream is really dropped and retried, not just reported.

Runs against a local HTTP server: what matters is whether a read blocked on a
dead socket wakes up, and a mocked client cannot show that.
"""

import http.server
import json
import threading
from types import SimpleNamespace

import pytest

pytest.importorskip("anthropic")

from run_agent import AIAgent

START = {
    "type": "message_start",
    "message": {
        "id": "m", "type": "message", "role": "assistant", "model": "m", "content": [],
        "stop_reason": None, "stop_sequence": None,
        "usage": {"input_tokens": 1, "output_tokens": 1},
    },
}


def _block(block, delta):
    return [
        {"type": "content_block_start", "index": 0, "content_block": block},
        {"type": "content_block_delta", "index": 0, "delta": delta},
    ]


def _text(text):
    return _block({"type": "text", "text": ""}, {"type": "text_delta", "text": text})


TOOL = _block(
    {"type": "tool_use", "id": "t", "name": "terminal", "input": {}},
    {"type": "input_json_delta", "partial_json": '{"comm'},
)
END = [
    {"type": "content_block_stop", "index": 0},
    {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
     "usage": {"output_tokens": 2}},
    {"type": "message_stop"},
]
ANSWER = [START, *_text("hello"), *END]


@pytest.fixture
def provider():
    """A server that plays ``script[n]`` for request n, then goes silent unless it ended.

    ``None`` means not even the response headers arrive; an int is an HTTP error.
    """
    state = SimpleNamespace(script=[], requests=0, url="")
    finished = threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["content-length"]))
            events = state.script[min(state.requests, len(state.script) - 1)]
            state.requests += 1
            if isinstance(events, int):
                self.send_response(events)
                self.end_headers()
                return
            if events is not None:
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.end_headers()
                self.wfile.write(b": ping\n\n")
                for event in events:
                    self.wfile.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())
                self.wfile.flush()
            if not events or events[-1]["type"] != "message_stop":
                finished.wait(30)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state.url = f"http://127.0.0.1:{server.server_port}"
    yield state
    finished.set()
    server.shutdown()
    server.server_close()


@pytest.fixture
def stream(provider, monkeypatch):
    """Run one streaming call; returns (response, text shown to the user)."""
    monkeypatch.setenv("JANUS_STREAM_STALE_TIMEOUT", "1")
    agent = AIAgent(
        api_key="test", base_url=provider.url, provider="custom", model="m",
        api_mode="anthropic_messages", quiet_mode=True, skip_context_files=True,
        skip_memory=True, enabled_toolsets=[],
    )
    shown = []
    agent.stream_delta_callback = lambda text: shown.append(text or "")

    def run():
        # Without a working reconnect the call would wait on the server forever.
        give_up = threading.Timer(20, lambda: setattr(agent, "_interrupt_requested", True))
        give_up.start()
        try:
            response = agent._interruptible_streaming_api_call(
                {"model": "m", "max_tokens": 50, "messages": [{"role": "user", "content": "hi"}]}
            )
        finally:
            give_up.cancel()
        return response, "".join(shown)

    return run


@pytest.mark.parametrize(
    "silent_after", [None, [], [START], [START, *TOOL]],
    ids=["no_headers", "only_pings", "message_started", "mid_tool_call"],
)
def test_silent_stream_is_retried_on_a_new_connection(provider, stream, silent_after):
    provider.script = [silent_after, ANSWER]

    response, shown = stream()

    assert provider.requests == 2
    assert response.content[0].text == "hello"
    assert response.stop_reason == "end_turn"
    assert shown.endswith("hello")


def test_silence_after_text_is_a_cut_off_answer_not_a_finished_one(provider, stream):
    """The user already saw the text, so it is continued rather than sent again."""
    provider.script = [[START, *_text("hel")], ANSWER]

    response, shown = stream()

    assert provider.requests == 1
    assert shown == "hel"
    assert response.choices[0].finish_reason == "length"


def test_refusal_after_a_reconnect_is_not_retried_as_a_dropped_connection(provider, stream):
    """The new connection works; its 401 belongs to the main loop's recovery."""
    import anthropic

    provider.script = [None, 401]

    with pytest.raises(anthropic.AuthenticationError):
        stream()

    assert provider.requests == 2
