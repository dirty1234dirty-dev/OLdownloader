"""``GenericExtractor`` — yt-dlp's "generic" fallback ladder, in miniature.

yt-dlp's ``extractor/generic.py`` is a *ladder*: try the cheapest, most
specific signal first and stop when one yields media — direct URL, redirects,
OpenGraph ``og:video``, embedded ``ld+json`` VideoObject, HTML5 ``<video>``,
``<source>``, then bare links to media files (§2 of the architecture research:
"generic fallback extractor; a last-resort extractor that always runs after
specific ones"). This module implements that ladder with only the stdlib +
aiohttp, because the core may not depend on yt-dlp.

Contractual rule, stated once: **this extractor never raises**. Network
failure, malformed HTML, non-UTF-8 bodies and JSON errors all degrade to a
partial or empty :class:`MediaInfo`, so ``oldl parse`` can always print
something machine-readable.
"""

from __future__ import annotations

import json
import re
from html.parser import HTMLParser
from typing import Any, Iterable
from urllib.parse import unquote, urljoin, urlparse

import aiohttp

from .base import Extractor
from .info import Format, MediaInfo

__all__ = [
    "GenericExtractor",
    "DIRECT_MEDIA_EXTS",
    "PAGE_EXTS",
    "is_direct_media_url",
    "looks_like_page_url",
]

#: Extensions that mean "the URL *is* the media" (yt-dlp ``VIDEO_EXTENSIONS``
#: plus common audio/container types). Checked before any network I/O.
DIRECT_MEDIA_EXTS: frozenset[str] = frozenset(
    {
        "3gp", "3g2", "aac", "ac3", "avi", "flac", "flv", "m2ts", "m3u8", "m4a",
        "m4v", "mkv", "mov", "mp3", "mp4", "mpd", "mpeg", "mpg", "ogg", "ogv",
        "opus", "ts", "wav", "webm", "wmv",
    }
)

#: ``Content-Type`` prefixes that mean the response body *is* the media.
_MEDIA_CONTENT_TYPES = ("video/", "audio/", "application/ogg", "application/octet-stream")

#: How much of a page we are willing to buffer for sniffing. Well past any
#: real ``<head>``, small enough that a mis-typed URL cannot eat the disk.
MAX_PAGE_BYTES = 4 * 1024 * 1024

#: First read. Enough to settle "HTML or not" from the Content-Type and the
#: opening bytes, small enough that deciding "not" costs nothing.
PREFIX_BYTES = 8 * 1024

_EXT_FROM_CONTENT_TYPE = {
    "video/mp4": "mp4",
    "video/webm": "webm",
    "video/x-matroska": "mkv",
    "video/quicktime": "mov",
    "audio/mpeg": "mp3",
    "audio/mp4": "m4a",
    "audio/aac": "aac",
    "audio/ogg": "ogg",
    "audio/flac": "flac",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "application/vnd.apple.mpegurl": "m3u8",
    "application/x-mpegurl": "m3u8",
}


def _path_ext(url: str) -> str:
    """Lower-cased extension of the URL *path* (query/fragment stripped)."""
    path = unquote(urlparse(url).path)
    if "." not in path.rpartition("/")[-1]:
        return ""
    return path.rsplit(".", 1)[-1].lower()


def is_direct_media_url(url: str) -> bool:
    return _path_ext(url) in DIRECT_MEDIA_EXTS


#: Extensions that mean "this URL is a *page*, so sniff it". Everything else
#: with a visible extension is a file of some kind, and fetching four
#: megabytes of it only to discover it is not HTML would be the extractor
#: working against the user. Shared with :func:`ol_downloader.core.extract.resolve`.
PAGE_EXTS: frozenset[str] = frozenset(
    {"", "html", "htm", "xhtml", "php", "phtml", "asp", "aspx", "jsp", "cgi"}
)


def looks_like_page_url(url: str) -> bool:
    """True when parsing ``url`` is worth a request rather than a guess."""
    return _path_ext(url) in PAGE_EXTS


def _ext_for(url: str, content_type: str = "") -> str:
    return _path_ext(url) or _EXT_FROM_CONTENT_TYPE.get(content_type.split(";")[0].strip().lower(), "")


class _PageParser(HTMLParser):
    """Collects every media-bearing signal from one HTML page.

    A single pass rather than one regex per signal: ``HTMLParser`` tolerates
    broken markup (it is what browsers approximate) where regexes silently
    match across tag boundaries.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.video_src: list[str] = []
        self.source_src: list[str] = []
        self.links: list[str] = []
        self.meta: dict[str, str] = {}
        self.ldjson: list[str] = []
        self.title = ""
        self._in_title = False
        self._in_ld = False
        self._ld_buf: list[str] = []
        self._title_buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {k.lower(): (v or "") for k, v in attrs}
        if tag == "video":
            if values.get("src"):
                self.video_src.append(values["src"])
            poster = values.get("poster")
            if poster and "og:image" not in self.meta:
                self.meta["og:image"] = poster
        elif tag == "source":
            if values.get("src"):
                self.source_src.append(values["src"])
        elif tag == "a":
            if values.get("href"):
                self.links.append(values["href"])
        elif tag == "meta":
            key = (values.get("property") or values.get("name") or "").lower()
            content = values.get("content") or ""
            if key.startswith("og:") and content:
                self.meta.setdefault(key, content)
        elif tag == "title":
            self._in_title = True
            self._title_buf = []
        elif tag == "script" and values.get("type", "").lower() == "application/ld+json":
            self._in_ld = True
            self._ld_buf = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "title" and self._in_title:
            self._in_title = False
            self.title = "".join(self._title_buf).strip()
        elif tag == "script" and self._in_ld:
            self._in_ld = False
            text = "".join(self._ld_buf).strip()
            if text:
                self.ldjson.append(text)

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_buf.append(data)
        if self._in_ld:
            self._ld_buf.append(data)


def _iter_video_objects(payload: Any) -> Iterable[dict[str, Any]]:
    """Walk a parsed ``ld+json`` payload for ``VideoObject`` nodes.

    Schema.org lets ``@graph`` and lists wrap the real object, so this walks
    arbitrarily deep instead of assuming ``payload["@type"]``.
    """
    if isinstance(payload, dict):
        kind = str(payload.get("@type", "")).lower()
        if kind in {"videoobject", "audioobject", "mediaobject"}:
            yield payload
        for value in payload.values():
            yield from _iter_video_objects(value)
    elif isinstance(payload, list):
        for item in payload:
            yield from _iter_video_objects(item)


def _iso8601_duration(value: Any) -> float:
    """``"PT1H2M3.5S"`` → seconds. Returns 0 for anything unrecognised."""
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str):
        return 0.0
    match = re.fullmatch(
        r"P(?:(?P<days>[\d.]+)D)?T?(?:(?P<hours>[\d.]+)H)?"
        r"(?:(?P<minutes>[\d.]+)M)?(?:(?P<seconds>[\d.]+)S)?",
        value.strip(),
    )
    if not match:
        return 0.0
    parts = {k: float(v) for k, v in match.groupdict().items() if v}
    return (
        parts.get("days", 0) * 86400
        + parts.get("hours", 0) * 3600
        + parts.get("minutes", 0) * 60
        + parts.get("seconds", 0)
    )


class GenericExtractor(Extractor):
    """Last-resort extractor: direct URL → redirect → page sniffing."""

    name = "generic"
    #: Suits everything — the registry pins this class last, which is what
    #: makes it a *fallback* rather than a competitor.
    valid_urls = [r".*"]
    priority = -1000

    @classmethod
    def suitable(cls, url: str) -> bool:  # noqa: D102 - see base class
        return True

    # -- ladder ------------------------------------------------------------- #

    async def extract(self, url: str) -> MediaInfo:
        info = MediaInfo(webpage_url=url, extractor=self.name, id="", title="")
        try:
            ext = _path_ext(url)
            if ext in DIRECT_MEDIA_EXTS:
                return self._direct(info, url, ext)

            fetched = await self._fetch(url)
            if fetched is None:
                return info
            body, final_url, content_type = fetched
            info.webpage_url = final_url
            info.id = _stem(final_url)

            if not _looks_like_html(content_type, body):
                media_ext = _ext_for(final_url, content_type)
                if media_ext in DIRECT_MEDIA_EXTS or content_type.startswith(
                    _MEDIA_CONTENT_TYPES
                ):
                    return self._direct(info, final_url, media_ext or "bin")
                return info

            return self._sniff(info, body, final_url)
        except Exception:  # noqa: BLE001 - the fallback must never explode
            return info

    # -- rung helpers ------------------------------------------------------- #

    @staticmethod
    def _direct(info: MediaInfo, url: str, ext: str) -> MediaInfo:
        info.ext = ext
        info.title = info.title or _stem(url) or "download"
        info.add_format(
            Format(
                url=url,
                format_id="direct",
                protocol=urlparse(url).scheme or "https",
            )
        )
        return info

    def _sniff(self, info: MediaInfo, body: bytes, base_url: str) -> MediaInfo:
        parser = _PageParser()
        try:
            parser.feed(body.decode("utf-8", "replace"))
            parser.close()
        except Exception:  # noqa: BLE001 - tolerate pathological markup
            pass

        candidates: list[tuple[str, str]] = []  # (source tag, url)

        def offer(source: str, ref: str | None) -> None:
            if not ref:
                return
            ref = ref.strip()
            if not ref or ref.startswith(("javascript:", "data:", "#")):
                return
            candidates.append((source, urljoin(base_url, ref)))

        # Ladder order, cheapest/most specific first (yt-dlp generic.py).
        offer("og-video", parser.meta.get("og:video:secure_url"))
        offer("og-video", parser.meta.get("og:video:url"))
        offer("og-video", parser.meta.get("og:video"))
        for text in parser.ldjson:
            try:
                payload = json.loads(text)
            except ValueError:
                continue
            for obj in _iter_video_objects(payload):
                offer("ld-json", obj.get("contentUrl"))
                offer("ld-json", obj.get("embedUrl"))
                if not info.title:
                    info.title = str(obj.get("name") or "")
                if not info.thumbnail:
                    thumb = obj.get("thumbnailUrl")
                    if isinstance(thumb, list):
                        thumb = thumb[0] if thumb else ""
                    if isinstance(thumb, str):
                        info.thumbnail = thumb
                if not info.duration:
                    info.duration = _iso8601_duration(obj.get("duration"))
        for ref in parser.video_src:
            offer("video", ref)
        for ref in parser.source_src:
            offer("source", ref)
        for ref in parser.links:
            if is_direct_media_url(ref):
                offer("link", ref)

        seen: set[str] = set()
        for source, ref in candidates:
            if ref in seen:
                continue
            seen.add(ref)
            ext = _ext_for(ref)
            info.add_format(
                Format(
                    url=ref,
                    format_id=source if source not in {"video", "source", "link"} else f"{source}-{len(info.formats)}",
                    protocol=urlparse(ref).scheme or "https",
                )
            )
            if not info.ext and ext:
                info.ext = ext

        info.title = (
            info.title
            or parser.meta.get("og:title")
            or parser.title
            or _stem(base_url)
            or "download"
        )
        # Thumbnails come from meta tags and ld+json, which happily use
        # relative refs; every other URL in a MediaInfo is already absolute,
        # so resolve here rather than push the burden onto each consumer.
        thumb = info.thumbnail or parser.meta.get("og:image", "")
        info.thumbnail = urljoin(base_url, thumb) if thumb else ""
        if not info.ext and info.formats:
            info.ext = _ext_for(info.formats[0].url)
        return info

    # -- transport ---------------------------------------------------------- #

    async def _fetch(self, url: str) -> tuple[bytes, str, str] | None:
        """GET ``url`` following redirects. Returns ``None`` on any failure.

        Reads a small prefix before committing to the rest. Without that, a
        URL with no extension — which is what most signed CDN links look
        like — would be buffered up to :data:`MAX_PAGE_BYTES` just to be
        found non-HTML, i.e. the parser would stream four megabytes of video
        into RAM to decide it did not want it.
        """
        from ..config.cfg import config  # local import: keeps `extract` import-cheap

        timeout = aiohttp.ClientTimeout(total=float(config.timeout.value or 15.0))
        headers = {"User-Agent": str(config.user_agent.value or "")}
        headers.update(config.headers())
        try:
            async with aiohttp.ClientSession(
                timeout=timeout, headers=headers, trust_env=bool(config.proxy.value)
            ) as session:
                async with session.get(
                    url, allow_redirects=True, proxy=config.proxy.value or None
                ) as resp:
                    if resp.status >= 400:
                        return None
                    ctype = resp.headers.get("Content-Type", "")
                    head = await resp.content.read(PREFIX_BYTES)
                    if not _looks_like_html(ctype, head):
                        return head, str(resp.url), ctype
                    rest = await resp.content.read(max(0, MAX_PAGE_BYTES - len(head)))
                    return head + rest, str(resp.url), ctype
        except Exception:  # noqa: BLE001 - unreachable host, bad scheme, …
            return None


def _looks_like_html(content_type: str, body: bytes) -> bool:
    ctype = content_type.lower()
    if "html" in ctype or "xml" in ctype:
        return True
    if ctype.startswith(_MEDIA_CONTENT_TYPES) or "mpegurl" in ctype:
        return False
    # Unknown type: sniff the way browsers do.
    head = body[:512].lstrip().lower()
    return head.startswith((b"<!doctype html", b"<html", b"<?xml", b"<head", b"<body"))


def _stem(url: str) -> str:
    path = unquote(urlparse(url).path)
    name = path.rsplit("/", 1)[-1]
    if "." in name:
        name = name.rsplit(".", 1)[0]
    return name
