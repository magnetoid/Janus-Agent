"""``web.extract_direct_fallback``: fetch a page directly when the extract
provider could not.

Extract providers (Firecrawl, Tavily, ...) can fail for reasons that have
nothing to do with the page: no credits left, a rate limit, an outage. With
the setting on, ``web_extract`` then fetches each such page itself and turns
its HTML into text. Pages that need JavaScript or block plain clients still
fail, and keep the provider's error.

The same guards as the providers apply: the address and every redirect must
be public, the website policy is checked before the request and on the final
address, and only text pages are read, up to a size cap.
"""

import logging
import re
from html import unescape
from typing import Any, Dict, List, Optional

import httpx

from tools.url_safety import async_is_safe_url
from tools.website_policy import check_website_access

logger = logging.getLogger(__name__)

MAX_BYTES = 2_000_000  # read at most this much of a page
MAX_CHARS = 100_000  # and return at most this much text
TIMEOUT = 20.0
MAX_REDIRECTS = 5
_TEXT_TYPES = ("text/html", "application/xhtml+xml", "text/plain")
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_BLANK_RUN_RE = re.compile(r"\n[ \t]*\n(?:[ \t]*\n)+")
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; JanusAgent/1.0; +https://github.com/magnetoid/Janus-Agent)",
    "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.1",
}

_TRANSPORT: Optional[httpx.AsyncBaseTransport] = None  # tests serve pages through this


class _Refused(Exception):
    """The page may not be fetched or read."""


async def _guard_request(request: httpx.Request) -> None:
    """Runs before every request, redirects included.

    A response hook would not do: httpx runs those before it attaches the
    redirect target (``next_request`` is still empty while following).
    """
    target = str(request.url)
    if not await async_is_safe_url(target):
        raise _Refused(f"private or internal address: {target}")
    if check_website_access(target):
        raise _Refused(f"blocked by the website policy: {target}")


def _to_text(body: str, content_type: str) -> str:
    if "html" in content_type:
        from tools.tool_output_compactor import _html_to_markdown

        body = _html_to_markdown(body)
    body = _BLANK_RUN_RE.sub("\n\n", body).strip()
    return body[:MAX_CHARS]


async def _read_text(response: httpx.Response) -> tuple:
    """``(content_type, text)`` of a text page, read up to MAX_BYTES."""
    if response.status_code >= 400:
        raise _Refused(f"HTTP {response.status_code}")
    content_type = response.headers.get("content-type", "").lower()
    if not content_type.startswith(_TEXT_TYPES):
        raise _Refused(f"not a text page ({content_type or 'no content type'})")
    raw = bytearray()
    async for chunk in response.aiter_bytes():
        raw.extend(chunk)
        if len(raw) >= MAX_BYTES:
            break
    return content_type, bytes(raw[:MAX_BYTES]).decode(response.encoding or "utf-8", errors="replace")


async def fetch_page(url: str) -> Dict[str, Any]:
    """The page's text as ``{url, title, content}``, or ``{url, error}``."""
    try:
        if not await async_is_safe_url(url):
            raise _Refused("private or internal address")
        if check_website_access(url):
            raise _Refused("blocked by the website policy")
        async with httpx.AsyncClient(
            timeout=TIMEOUT,
            follow_redirects=False,
            headers=_HEADERS,
            transport=_TRANSPORT,
            event_hooks={"request": [_guard_request]},
        ) as client:
            # Redirects are followed by hand: httpx reads a redirect's whole
            # body before following it, which would escape MAX_BYTES.
            target = url
            for _ in range(MAX_REDIRECTS + 1):
                async with client.stream("GET", target) as response:
                    location = response.headers.get("location")
                    if response.is_redirect and location:
                        target = str(response.url.join(location))
                        continue  # closed unread on leaving the block
                    content_type, body = await _read_text(response)
                    final_url = str(response.url)
                    break
            else:
                raise _Refused(f"more than {MAX_REDIRECTS} redirects")
    except (_Refused, httpx.HTTPError, ValueError) as exc:
        logger.info("Direct fetch of %s failed: %s", url, exc)
        return {"url": url, "error": str(exc)}

    match = _TITLE_RE.search(body) if "html" in content_type else None
    title = re.sub(r"\s+", " ", unescape(match.group(1))).strip() if match else ""
    return {"url": final_url, "title": title, "content": _to_text(body, content_type)}


def _worth_retrying(result: Dict[str, Any]) -> bool:
    return (
        bool(result.get("error"))
        and not result.get("content")
        and "blocked_by_policy" not in result
        and result.get("error") != "Interrupted"
        and bool(result.get("url"))
    )


async def fill_failed_pages(results: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Replace each page the provider failed on with a direct fetch, where that works."""
    from tools.interrupt import is_interrupted

    filled = []
    for result in results:
        if not _worth_retrying(result) or is_interrupted():
            filled.append(result)
            continue
        page = await fetch_page(result["url"])
        if page.get("error") or not page.get("content"):
            filled.append(result)
            continue
        reason = str(result["error"])[:200]
        filled.append({
            **page,
            "raw_content": page["content"],
            "note": f"Fetched directly because the extract service failed: {reason}",
        })
    return filled
