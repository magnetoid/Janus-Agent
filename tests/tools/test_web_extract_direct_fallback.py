"""``web.extract_direct_fallback``: when the extract provider fails for a page,
fetch the page directly and return its text.

The provider is faked; pages are served by ``httpx.MockTransport``. Nothing
leaves the machine.
"""
import asyncio
import json
from unittest.mock import patch

import httpx
import pytest

from tools import web_direct_fetch

PAGE = (
    "<html><head><title>The Journal</title><style>body{color:red}</style>"
    "<script>alert('x')</script></head><body><h1>Latest posts</h1>"
    "<p>First post about <a href='/a'>Odyssey</a>.</p></body></html>"
)
CREDITS = "Insufficient credits to perform this request."


class FakeProvider:
    name = "fake"
    display_name = "Fake"

    def __init__(self, results):
        self._results = results
        self.asked = []

    def supports_extract(self):
        return True

    def extract(self, urls, **kw):
        self.asked.extend(urls)
        return [dict(r) for r in self._results]


def serve(handler):
    return patch.object(web_direct_fetch, "_TRANSPORT", httpx.MockTransport(handler))


def run(provider, urls, *, flag=True, extra=()):
    from tools import web_tools

    with (
        patch.object(web_tools, "_get_extract_backend", return_value="fake"),
        patch.object(web_tools, "_ensure_web_plugins_loaded", lambda: None),
        patch("agent.web_search_registry.get_provider", return_value=provider),
        patch.object(web_tools, "async_is_safe_url", side_effect=_public_only),
        patch.object(web_direct_fetch, "async_is_safe_url", side_effect=_public_only),
        patch.object(web_tools, "_load_web_config", return_value={"extract_direct_fallback": flag}),
        patch.object(web_direct_fetch, "check_website_access", return_value=None),
    ):
        for p in extra:
            p.start()
        try:
            out = asyncio.run(web_tools.web_extract_tool(urls, use_llm_processing=False))
        finally:
            for p in extra:
                p.stop()
    return json.loads(out)


async def _public_only(url):
    return "127.0.0.1" not in url and "169.254" not in url


def failed(url, error=CREDITS):
    return {"url": url, "title": "", "content": "", "raw_content": "", "error": error}


def html_page(request):
    return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, text=PAGE)


def test_flag_off_keeps_the_provider_error():
    seen = []
    with serve(lambda r: seen.append(r) or html_page(r)):
        out = run(FakeProvider([failed("https://shop.example/journal/")]), ["https://shop.example/journal/"],
                  flag=False)
    assert seen == []
    assert out["results"][0]["error"] == CREDITS


def test_failed_page_is_fetched_directly():
    with serve(html_page):
        out = run(FakeProvider([failed("https://shop.example/journal/")]), ["https://shop.example/journal/"])
    r = out["results"][0]
    assert not r["error"]
    assert r["title"] == "The Journal"
    assert "Latest posts" in r["content"] and "Odyssey" in r["content"]
    assert "alert(" not in r["content"] and "color:red" not in r["content"]


def test_note_says_where_the_text_came_from():
    with serve(html_page):
        out = run(FakeProvider([failed("https://shop.example/journal/")]), ["https://shop.example/journal/"])
    assert "Insufficient credits" in out["results"][0]["note"]


def test_pages_the_provider_got_are_not_fetched_again():
    seen = []
    good = {"url": "https://shop.example/ok", "title": "Ok", "content": "fine", "raw_content": "fine"}
    with serve(lambda r: seen.append(str(r.url)) or html_page(r)):
        out = run(FakeProvider([good, failed("https://shop.example/bad")]),
                  ["https://shop.example/ok", "https://shop.example/bad"])
    assert seen == ["https://shop.example/bad"]
    assert "fine" in out["results"][0]["content"]


def test_policy_blocked_page_is_not_fetched():
    seen = []
    blocked = dict(failed("https://blocked.example/"), error="Blocked by policy",
                   blocked_by_policy={"host": "blocked.example", "rule": "x", "source": "y"})
    with serve(lambda r: seen.append(r) or html_page(r)):
        out = run(FakeProvider([blocked]), ["https://blocked.example/"])
    assert seen == []
    assert out["results"][0]["error"] == "Blocked by policy"


def test_redirect_to_a_private_address_is_refused():
    def handler(request):
        if request.url.host == "shop.example":
            return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data"})
        return httpx.Response(200, text="SECRET", headers={"content-type": "text/plain"})

    with serve(handler):
        out = run(FakeProvider([failed("https://shop.example/x")]), ["https://shop.example/x"])
    r = out["results"][0]
    assert "SECRET" not in json.dumps(r)
    assert CREDITS in r["error"]


def test_non_text_page_keeps_the_error():
    with serve(lambda r: httpx.Response(200, headers={"content-type": "application/pdf"}, content=b"%PDF-1.7")):
        out = run(FakeProvider([failed("https://shop.example/a.pdf")]), ["https://shop.example/a.pdf"])
    r = out["results"][0]
    assert "%PDF" not in json.dumps(r)
    assert CREDITS in r["error"]


def test_http_error_keeps_the_error():
    with serve(lambda r: httpx.Response(403, text="nope")):
        out = run(FakeProvider([failed("https://shop.example/x")]), ["https://shop.example/x"])
    assert CREDITS in out["results"][0]["error"]


def test_large_page_is_cut():
    big = "<html><body><p>" + ("word " * 500_000) + "</p></body></html>"
    with serve(lambda r: httpx.Response(200, headers={"content-type": "text/html"}, text=big)):
        out = run(FakeProvider([failed("https://shop.example/big")]), ["https://shop.example/big"])
    r = out["results"][0]
    assert not r["error"]
    assert len(r["content"]) < web_direct_fetch.MAX_CHARS + 2_000


def test_policy_check_runs_on_the_final_address():
    def handler(request):
        if request.url.host == "shop.example":
            return httpx.Response(301, headers={"location": "https://elsewhere.example/page"})
        return html_page(request)

    def policy(url):
        if "elsewhere.example" in url:
            return {"host": "elsewhere.example", "rule": "r", "source": "s", "message": "Blocked by policy"}
        return None

    with serve(handler):
        out = run(FakeProvider([failed("https://shop.example/x")]), ["https://shop.example/x"],
                  extra=(patch.object(web_direct_fetch, "check_website_access", side_effect=policy),))
    r = out["results"][0]
    assert "Latest posts" not in json.dumps(r)


def test_config_default_is_off():
    from janus_cli.config import DEFAULT_CONFIG

    assert DEFAULT_CONFIG["web"]["extract_direct_fallback"] is False


class _CountingStream(httpx.AsyncByteStream):
    """A redirect body far larger than the download cap, counting what is read."""

    def __init__(self):
        self.read = 0

    async def __aiter__(self):
        for _ in range(50):
            self.read += 1
            yield b"x" * 1_000_000


def test_redirect_body_is_not_read():
    body = _CountingStream()

    def handler(request):
        if request.url.path == "/old":
            return httpx.Response(302, headers={"location": "/new"}, stream=body)
        return html_page(request)

    with serve(handler):
        out = run(FakeProvider([failed("https://shop.example/old")]), ["https://shop.example/old"])
    assert "Latest posts" in out["results"][0]["content"]
    assert body.read <= 1


def test_too_many_redirects_keep_the_error():
    def handler(request):
        n = int(request.url.path.strip("/") or 0)
        return httpx.Response(302, headers={"location": f"/{n + 1}"})

    with serve(handler):
        out = run(FakeProvider([failed("https://shop.example/0")]), ["https://shop.example/0"])
    assert CREDITS in out["results"][0]["error"]
