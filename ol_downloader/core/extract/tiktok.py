"""TikTok extractor — read the hydration payload the player itself uses.

TikTokDownloader reaches TikTok through a signed web API; that works until
the signing scheme changes, and it needs a private device fingerprint to stay
current. The page's own hydration JSON is the smaller bet: the player must be
able to read it to render, so it cannot be removed without TikTok rebuilding
their front end.

Three shapes are in the wild, and all three are handled because a downloader
that only understands the one it was written against breaks silently on the
next deploy:

1. ``__UNIVERSAL_DATA_FOR_REHYDRATION__`` — current desktop layout;
2. ``_ROUTER_DATA`` — the previous router payload;
3. ``SIGI_STATE`` — the oldest of the three, still served to some clients.

Every one of them bottoms out at an ``itemStruct`` with a ``video.playAddr``,
which is all we take.
"""

from __future__ import annotations

import json
import re
from typing import Any, ClassVar
from urllib.parse import urlparse

from .base import Extractor
from .generic import GenericExtractor
from .info import Format, MediaInfo
from .net import get_bytes, get_text

__all__ = ["TikTokExtractor"]

#: Desktop UA, sent explicitly: TikTok serves the hydration script to a
#: browser-looking client and a stripped shell to anything else.
_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
_HEADERS = {"User-Agent": _UA, "Accept": "text/html,application/xhtml+xml"}

_SCRIPT_ID = re.compile(
    r'<script[^>]+id="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>',
    re.DOTALL | re.IGNORECASE,
)
_ROUTER = re.compile(r"window\._ROUTER_DATA\s*=\s*(.*?)</script>", re.DOTALL)
_SIGI = re.compile(r'<script[^>]+id="SIGI_STATE"[^>]*>(.*?)</script>', re.DOTALL | re.IGNORECASE)


def _script_json(pattern: re.Pattern[str], html: str) -> dict[str, Any]:
    match = pattern.search(html)
    if not match:
        return {}
    raw = match.group(1).strip().rstrip(";").strip()
    try:
        payload = json.loads(raw)
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _dig(payload: Any, *path: str) -> Any:
    """Follow ``path`` through nested dicts; ``None`` on the first miss."""
    node = payload
    for key in path:
        if not isinstance(node, dict):
            return None
        node = node.get(key)
    return node


def _urls(value: Any) -> list[str]:
    """Whatever shape ``playAddr`` is in today, produce plain URL strings."""
    if isinstance(value, str):
        return [value] if value.startswith("http") else []
    if isinstance(value, dict):
        out: list[str] = []
        for key in ("url_list", "urlList", "UrlList", "urls"):
            for item in value.get(key) or []:
                out.extend(_urls(item))
        url = value.get("url") or value.get("Url")
        if isinstance(url, str) and url.startswith("http"):
            out.append(url)
        return out
    if isinstance(value, list):
        out = []
        for item in value:
            out.extend(_urls(item))
        return out
    return []


def _item_struct(payload: dict[str, Any]) -> dict[str, Any]:
    """Locate the ``itemStruct`` under whichever wrapper this build uses."""
    found = _dig(payload, "__DEFAULT_SCOPE__", "webapp.video-detail", "itemInfo", "itemStruct")
    if isinstance(found, dict):
        return found
    found = _dig(payload, "default", "VideoDetail", "itemStruct")
    if isinstance(found, dict):
        return found
    found = _dig(payload, "ItemModule")
    if isinstance(found, dict):
        for value in found.values():
            if isinstance(value, dict):
                return value
    # Last resort: the first dict anywhere in the tree that carries both a
    # `video` block and a `desc` — a couple of A/B variants skip the wrapper.
    stack = [payload]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            if isinstance(node.get("video"), dict) and node.get("desc"):
                return node
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return {}


def _stream_urls(item: dict[str, Any]) -> list[str]:
    video = item.get("video") or {}
    found: list[str] = []
    found.extend(_urls(video.get("playAddr")))
    found.extend(_urls(video.get("downloadAddr")))
    for info in video.get("bitrateInfo") or []:
        if isinstance(info, dict):
            found.extend(_urls(info.get("PlayAddr") or info.get("playAddr")))
    # De-duplicate while keeping order: the same URI routinely appears under
    # playAddr and inside the first bitrate tier.
    seen: set[str] = set()
    out: list[str] = []
    for url in found:
        if url not in seen:
            seen.add(url)
            out.append(url)
    return out


class TikTokExtractor(Extractor):
    """``tiktok.com/@user/video/…`` plus the ``vm.``/``vt.`` short links."""

    name = "tiktok"
    priority = 40

    valid_urls: ClassVar[list[str]] = [
        r"^https?://(?:www\.|m\.|vm\.|vt\.)?tiktok\.com/",
        r"^https?://(?:www\.)?tiktokv\.com/",
        r"^https?://(?:www\.)?douyin\.com/",
    ]

    async def extract(self, url: str) -> MediaInfo:
        info = MediaInfo(webpage_url=url, extractor=self.name)

        target = url
        if urlparse(url).netloc.startswith(("vm.", "vt.", "www.tiktok.com/t/")):
            resolved = await get_bytes(url, headers=_HEADERS)
            if resolved is None:
                return await GenericExtractor().extract(url)
            target = resolved[3]
            info.webpage_url = target

        page = await get_text(target, headers=_HEADERS)
        if page is None:
            return await GenericExtractor().extract(url)
        html, final_url = page
        info.webpage_url = final_url

        payload = (
            _script_json(_SCRIPT_ID, html)
            or _script_json(_SIGI, html)
            or _script_json(_ROUTER, html)
        )
        item = _item_struct(payload)
        if not item:
            # A consent wall or a login interstitial: the generic extractor
            # will at least find og:video, which is more than we can say.
            return await GenericExtractor().extract(url)

        info.id = str(item.get("id") or "") or final_url.rstrip("/").rsplit("/", 1)[-1]
        info.title = str(item.get("desc") or "").strip() or info.id
        duration_ms = _dig(item, "video", "duration")
        try:
            info.duration = float(duration_ms) / 1000.0
        except (TypeError, ValueError):
            info.duration = 0.0
        info.thumbnail = (
            str(_dig(item, "video", "cover") or "")
            or str(_dig(item, "video", "originCover") or "")
            or str(item.get("cover") or "")
        )

        urls = _stream_urls(item)
        if not urls:
            return await GenericExtractor().extract(url)

        for index, stream in enumerate(urls):
            info.add_format(
                Format(
                    url=stream,
                    # TikTok serves progressive MP4: one file, both tracks.
                    format_id=f"progressive-{index}",
                    protocol="https",
                    ext="mp4",
                    vcodec="avc1",
                    acodec="mp4a.40.2",
                )
            )
        info.ext = "mp4"
        info.http_headers = {"Referer": "https://www.tiktok.com/"}
        return info
