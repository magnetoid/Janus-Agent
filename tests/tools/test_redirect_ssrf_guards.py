"""Redirects to private addresses are refused on every media download path.

Real httpx clients follow real redirects here (served by ``MockTransport``,
nothing leaves the machine). Earlier tests faked ``response.next_request``,
which httpx 0.28 leaves empty while it follows redirects, so the guards they
covered never fired.
"""
import asyncio
from pathlib import Path

import httpx
import pytest

import tools.url_safety as url_safety

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
METADATA = "http://169.254.169.254/latest/meta-data"


def _private(url: str) -> bool:
    return "169.254." in url or "127.0.0.1" in url or "localhost" in url


@pytest.fixture
def served(monkeypatch):
    """Serve ``https://cdn.example/...`` and record every address reached."""
    reached = []

    def handler(request):
        reached.append(str(request.url))
        if request.url.host == "cdn.example" and request.url.path == "/moved":
            return httpx.Response(302, headers={"location": METADATA})
        if request.url.host == "cdn.example" and request.url.path == "/relative":
            return httpx.Response(302, headers={"location": "/file.png"})
        return httpx.Response(200, content=PNG, headers={"content-type": "image/png"})

    real_client = httpx.AsyncClient

    def client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    async def async_safe(url):
        return not _private(url)

    monkeypatch.setattr(httpx, "AsyncClient", client)
    monkeypatch.setattr(url_safety, "is_safe_url", lambda url: not _private(url))
    monkeypatch.setattr(url_safety, "async_is_safe_url", async_safe)
    return reached


def _never_reached_metadata(reached):
    assert not any("169.254" in u for u in reached), reached


def test_redirect_target_reads_the_location_header():
    response = httpx.Response(302, headers={"location": "/next?a=1"},
                              request=httpx.Request("GET", "https://cdn.example/old"))
    assert url_safety.redirect_target(response) == "https://cdn.example/next?a=1"
    ok = httpx.Response(200, request=httpx.Request("GET", "https://cdn.example/old"))
    assert url_safety.redirect_target(ok) is None


def test_gateway_image_download_refuses_private_redirect(served, tmp_path, monkeypatch):
    from gateway.platforms import base

    monkeypatch.setattr(base, "IMAGE_CACHE_DIR", tmp_path / "img")
    with pytest.raises(ValueError, match="private/internal"):
        asyncio.run(base.cache_image_from_url("https://cdn.example/moved", retries=0))
    _never_reached_metadata(served)


def test_gateway_audio_download_refuses_private_redirect(served, tmp_path, monkeypatch):
    from gateway.platforms import base

    monkeypatch.setattr(base, "AUDIO_CACHE_DIR", tmp_path / "audio", raising=False)
    with pytest.raises(ValueError, match="private/internal"):
        asyncio.run(base.cache_audio_from_url("https://cdn.example/moved", retries=0))
    _never_reached_metadata(served)


def test_gateway_download_follows_public_redirect(served, tmp_path, monkeypatch):
    from gateway.platforms import base

    monkeypatch.setattr(base, "IMAGE_CACHE_DIR", tmp_path / "img")
    path = asyncio.run(base.cache_image_from_url("https://cdn.example/relative", retries=0))
    assert Path(path).read_bytes() == PNG


def test_vision_image_download_refuses_private_redirect(served, tmp_path, monkeypatch):
    from tools import vision_tools

    monkeypatch.setattr(vision_tools, "check_website_access", lambda url: None)
    with pytest.raises(Exception, match="private/internal"):
        asyncio.run(vision_tools._download_image("https://cdn.example/moved", tmp_path / "a.png",
                                                 max_retries=1))
    _never_reached_metadata(served)


def test_vision_video_download_refuses_private_redirect(served, tmp_path, monkeypatch):
    from tools import vision_tools

    monkeypatch.setattr(vision_tools, "check_website_access", lambda url: None)
    with pytest.raises(Exception, match="private/internal"):
        asyncio.run(vision_tools._download_video("https://cdn.example/moved", tmp_path / "a.mp4",
                                                 max_retries=1))
    _never_reached_metadata(served)


def test_qqbot_guard_refuses_private_redirect(served):
    from gateway.platforms.qqbot import _ssrf_redirect_guard

    async def go():
        async with httpx.AsyncClient(follow_redirects=True,
                                     event_hooks={"response": [_ssrf_redirect_guard]}) as client:
            await client.get("https://cdn.example/moved")

    with pytest.raises(ValueError, match="private/internal"):
        asyncio.run(go())
    _never_reached_metadata(served)
