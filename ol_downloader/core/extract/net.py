"""HTTP helpers shared by the site extractors.

``GenericExtractor`` owns its own fetch because the fallback has to survive
*any* failure; the site extractors here have different needs (JSON bodies,
custom headers such as Bilibili's ``Referer``, a byte cap sized for a page
rather than for a stream), so they share one client instead of three copies.

Everything degrades to ``None`` rather than raising: an extractor that cannot
reach its API must let the registry fall back to the generic path, not turn a
downloadable URL into a traceback.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlparse

import aiohttp

__all__ = ["DEFAULT_MAX_BYTES", "get_bytes", "get_json", "get_text", "host_of"]

#: Enough for any HTML page or API document, small enough that a hostile or
#: misconfigured endpoint cannot pin the extractor's memory.
DEFAULT_MAX_BYTES = 4 * 1024 * 1024


def _session_kwargs() -> dict[str, Any]:
    from ..config.cfg import config  # local import: keeps `extract` import-cheap

    timeout = aiohttp.ClientTimeout(total=float(config.timeout.value or 15.0))
    headers = {"User-Agent": str(config.user_agent.value or "")}
    headers.update(config.headers())
    return {
        "timeout": timeout,
        "headers": headers,
        "trust_env": bool(config.proxy.value),
    }


async def get_bytes(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    max_bytes: int = DEFAULT_MAX_BYTES,
    referer: str = "",
) -> tuple[int, bytes, str, str] | None:
    """``GET url`` → ``(status, body, content_type, final_url)`` or ``None``.

    Redirects are followed (every site extractor here sits behind at least
    one) and the *final* URL comes back with the body: ``b23.tv`` short links
    and TikTok's ``vm.``/``vt.`` links are worthless without it, because the
    ID needed by the API lives at the end of the chain.
    """
    from ..config.cfg import config

    kwargs = _session_kwargs()
    if headers:
        kwargs["headers"].update(headers)
    if referer:
        kwargs["headers"].setdefault("Referer", referer)
    proxy = config.proxy.value or None
    try:
        async with aiohttp.ClientSession(**kwargs) as session:
            async with session.get(url, allow_redirects=True, proxy=proxy) as resp:
                body = await resp.content.read(max_bytes)
                return (
                    resp.status,
                    body,
                    resp.headers.get("Content-Type", ""),
                    str(resp.url),
                )
    except Exception:  # noqa: BLE001 - unreachable host, bad scheme, timeout
        return None


async def get_text(url: str, **kwargs: Any) -> tuple[str, str] | None:
    """``GET url`` → ``(text, final_url)`` for a 2xx response, else ``None``."""
    result = await get_bytes(url, **kwargs)
    if result is None:
        return None
    status, body, _ctype, final_url = result
    if status >= 400:
        return None
    return body.decode("utf-8", "replace"), final_url


async def get_json(url: str, **kwargs: Any) -> Any | None:
    """``GET url`` and ``json.loads`` the body; ``None`` on anything else."""
    text_url = await get_text(url, **kwargs)
    if text_url is None:
        return None
    text, _final_url = text_url
    try:
        return json.loads(text)
    except ValueError:
        return None


def host_of(url: str) -> str:
    return (urlparse(url).hostname or "").lower()
