"""Bilibili extractor — the API path Bili23-Downloader uses, in 120 lines.

Why an official API rather than parsing the watch page:

* the page is a Next.js shell; its ``__INITIAL_STATE__`` moves between
  releases, while ``api.bilibili.com`` is the contract the site's own player
  consumes;
* the API already answers with the exact shape we want (title, cover,
  duration, stream URLs), so there is no ambiguity about which of six JSON
  blobs holds the media;
* Bili23-Downloader reaches the same endpoints, so this is a known-good
  route rather than an experiment.

Two things are deliberately *not* attempted:

* **login / higher qualities.** ``qn`` above 720 needs an authenticated
  ``SESSDATA``; without one the API returns the best it will serve, which is
  what an anonymous user would get in a browser anyway.
* **multi-page uploads.** A multi-part upload is exposed as ``entries`` (one
  child per ``pages`` entry, each carrying its own ``?p=N`` URL) so the
  browser extension can list the parts. The *download* still resolves the
  page named in ``?p=N`` — the engine is one URL → one file.
"""

from __future__ import annotations

import re
from typing import Any, ClassVar
from urllib.parse import parse_qs, urlparse

from .base import Extractor
from .generic import GenericExtractor
from .info import Format, MediaInfo
from .net import get_json

__all__ = ["BilibiliExtractor"]

_API = "https://api.bilibili.com"

#: The watch page's ``Referer`` is not decoration: the CDN refuses stream
#: requests without it, and a download that 403s after the first segment is
#: worse than one that never started.
_HEADERS = {
    "Referer": "https://www.bilibili.com/",
    "Origin": "https://www.bilibili.com",
    "Accept": "application/json, text/plain, */*",
}

#: ``fnval`` is a bitfield: 1 = progressive MP4 (muxed audio+video), 4048 =
#: the full DASH/HDR/4K set. We ask for the progressive one first because a
#: single muxed file downloads correctly with no ffmpeg; the DASH request is
#: the fallback for videos that no longer offer one.
_FNVAL_PROGRESSIVE = 1
_FNVAL_DASH = 4048


def _pick_ids(url: str) -> tuple[str, int]:
    """``(bvid | aid, page)`` from a watch URL, or ``("", 0)``."""
    parsed = urlparse(url)
    path = parsed.path
    bvid = re.search(r"/video/(BV[0-9A-Za-z]{10})", path, re.IGNORECASE)
    if bvid:
        return bvid.group(1), _page_number(parsed)
    aid = re.search(r"/video/av(\d+)", path, re.IGNORECASE)
    if aid:
        return "av" + aid.group(1), _page_number(parsed)
    return "", 0


def _page_number(parsed: Any) -> int:
    try:
        page = int((parse_qs(parsed.query).get("p") or ["1"])[0])
    except (TypeError, ValueError):
        return 1
    return max(1, page)


def _play_url(view: dict[str, Any], page: int, fnval: int) -> str | None:
    """``playurl`` for one page of a video.

    ``cid`` identifies the *page* (a multi-part upload is several ``cid``s
    under one ``bvid``), so it has to come from ``pages`` rather than from
    the URL — which is also why ``?p=`` is resolved here and not by string
    surgery on the watch link.
    """
    if view.get("bvid"):
        who = f"bvid={view['bvid']}"
    elif view.get("aid"):
        who = f"aid={int(view['aid'])}"
    else:
        return None
    pages = view.get("pages") or []
    if not pages:
        return None
    index = min(max(page, 1), len(pages)) - 1
    cid = int(pages[index].get("cid") or 0)
    if not cid:
        return None
    return f"{_API}/x/player/playurl?{who}&cid={cid}&fnval={fnval}&qn=127&fourk=1"


def _from_durl(data: dict[str, Any]) -> list[Format]:
    """Progressive (muxed) renditions: one URL, audio and video together."""
    out: list[Format] = []
    for order, item in enumerate(data.get("durl") or []):
        url = str(item.get("url") or "")
        if not url:
            continue
        size = float(item.get("size") or 0)
        length_ms = float(item.get("length") or 0)
        out.append(
            Format(
                url=url,
                format_id=f"progressive-{order}",
                protocol="https",
                ext="mp4",
                # Declared, not guessed: these are muxed MP4s, and saying so
                # is what lets pick_format() prefer them over DASH video-only.
                vcodec="avc1",
                acodec="mp4a.40.2",
                tbr=(size * 8.0 / length_ms) if length_ms else 0.0,
                width=int(data.get("width") or 0),
                height=int(data.get("height") or 0),
            )
        )
    return out


def _from_dash(data: dict[str, Any]) -> list[Format]:
    """DASH renditions, video and audio kept apart.

    They are *not* merged here: merging needs ffmpeg, and silently handing
    back a video file with no soundtrack would be a feature that looks like
    it works and does not. :func:`pick_format` prefers a format carrying both
    tracks, so a muxed option is chosen whenever the API offered one.
    """
    dash = data.get("dash") or {}
    out: list[Format] = []
    for index, item in enumerate(dash.get("video") or []):
        url = str(item.get("baseUrl") or item.get("base_url") or "")
        if not url:
            continue
        out.append(
            Format(
                url=url,
                format_id=f"video-{item.get('id', index)}",
                protocol="https",
                ext="mp4",
                vcodec=str(item.get("codecs") or "avc1"),
                acodec="none",
                width=int(item.get("width") or 0),
                height=int(item.get("height") or 0),
                tbr=float(item.get("bandwidth") or 0) / 1000.0,
            )
        )
    for index, item in enumerate(dash.get("audio") or []):
        url = str(item.get("baseUrl") or item.get("base_url") or "")
        if not url:
            continue
        out.append(
            Format(
                url=url,
                format_id=f"audio-{item.get('id', index)}",
                protocol="https",
                ext="m4a",
                vcodec="none",
                acodec=str(item.get("codecs") or "mp4a.40.2"),
                tbr=float(item.get("bandwidth") or 0) / 1000.0,
            )
        )
    return out


def _part_entries(data: dict[str, Any], bvid: str) -> list[MediaInfo]:
    """One child record per ``pages`` entry, for the parts list in the UI.

    Only produced when there is more than one page: a single-page upload is
    not a list, and pretending it is would put a one-item "Parts" section in
    the extension for every ordinary video.
    """
    pages = data.get("pages") or []
    if len(pages) < 2:
        return []
    owner = bvid or str(data.get("bvid") or "") or f"av{data.get('aid') or ''}"
    out: list[MediaInfo] = []
    for index, page in enumerate(pages):
        number = int(page.get("page") or index + 1)
        out.append(
            MediaInfo(
                id=f"{owner}-p{number}",
                title=str(page.get("part") or f"P{number}"),
                webpage_url=f"https://www.bilibili.com/video/{owner}?p={number}",
                extractor="bilibili",
                duration=float(page.get("duration") or 0) or 0.0,
            )
        )
    return out


class BilibiliExtractor(Extractor):
    """``bilibili.com/video/BV…`` and ``b23.tv`` short links."""

    name = "bilibili"
    priority = 40

    valid_urls: ClassVar[list[str]] = [
        r"^https?://(?:www\.|m\.)?bilibili\.com/video/(?:BV[0-9A-Za-z]{10}|av\d+)",
        r"^https?://(?:www\.|m\.)?bilibili\.com/bangumi/play/(?:ep|ss)\d+",
        r"^https?://b23\.tv/[0-9A-Za-z]+",
        r"^https?://(?:www\.)?bilibili\.com/\d+",
    ]

    async def extract(self, url: str) -> MediaInfo:
        info = MediaInfo(webpage_url=url, extractor=self.name)
        target = url
        if "b23.tv" in urlparse(url).netloc:
            from .net import get_bytes

            resolved = await get_bytes(url, headers=_HEADERS)
            if resolved is None:
                return await GenericExtractor().extract(url)
            target = resolved[3]
            info.webpage_url = target

        bvid, page = _pick_ids(target)
        if not bvid:
            return await GenericExtractor().extract(url)

        view = await get_json(
            f"{_API}/x/web-interface/view?{'bvid=' + bvid if bvid.startswith('BV') else 'aid=' + bvid[2:]}",
            headers=_HEADERS,
        )
        data = (view or {}).get("data")
        if not isinstance(data, dict) or data.get("bvid") is None and data.get("aid") is None:
            return await GenericExtractor().extract(url)

        info.id = str(data.get("bvid") or data.get("aid") or bvid)
        pages = data.get("pages") or []
        index = min(max(page, 1), len(pages)) - 1 if pages else 0
        part = str(pages[index].get("part") or "") if pages else ""
        info.title = str(data.get("title") or "") or info.id
        if part and part != info.title and len(pages) > 1:
            info.title = f"{info.title} - P{index + 1} {part}"
        info.duration = float(data.get("duration") or 0) or float(
            (pages[index].get("duration") if pages else 0) or 0
        )
        info.thumbnail = str(data.get("pic") or "")
        info.entries = _part_entries(data, str(data.get("bvid") or bvid))

        play = _play_url(data, page, _FNVAL_PROGRESSIVE)
        payload = await get_json(play, headers=_HEADERS) if play else None
        play_data = ((payload or {}).get("data")) or {}
        formats = _from_durl(play_data)

        if not formats:
            # No progressive MP4 for this video: fall back to the DASH set.
            dash_url = _play_url(data, page, _FNVAL_DASH)
            dash_payload = await get_json(dash_url, headers=_HEADERS) if dash_url else None
            formats = _from_dash(((dash_payload or {}).get("data")) or {})

        if not formats:
            return await GenericExtractor().extract(url)

        for fmt in formats:
            info.add_format(fmt)
        info.ext = "mp4"
        # The CDN refuses stream requests without a watch-page Referer;
        # carrying it here is what makes the download survive past byte 0.
        # User-Agent is deliberately absent: config.user_agent already supplies
        # one, and two sources for the same header is how they drift apart.
        info.http_headers = {"Referer": info.webpage_url or url}
        return info
