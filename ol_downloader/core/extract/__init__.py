"""Extraction layer — yt-dlp-shaped metadata without the yt-dlp dependency.

Public surface (see ``docs/ARCHITECTURE_RESEARCH.md`` §9.5):

>>> from ol_downloader.core.extract import registry
>>> info = await registry.extract(url)     # -> MediaInfo

Importing this package installs the :class:`GenericExtractor` fallback into
the singleton :data:`registry` and registers the site extractors above it;
third-party extractors attach the same way (``registry.register(MySite())``).

Registration happens here rather than inside each module so that importing
``core.extract.bilibili`` on its own cannot produce a half-populated registry
— the same reason ``core.protocols`` owns ``load()``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .base import Extractor
from .bilibili import BilibiliExtractor
from .generic import (
    DIRECT_MEDIA_EXTS,
    PAGE_EXTS,
    GenericExtractor,
    is_direct_media_url,
    looks_like_page_url,
)
from .info import Format, Fragment, MediaInfo, SubtitleTrack
from .registry import ExtractorRegistry, registry
from .tiktok import TikTokExtractor
from .ytdlp import YtDlpExtractor

__all__ = [
    "Extractor",
    "ExtractorRegistry",
    "registry",
    "GenericExtractor",
    "BilibiliExtractor",
    "TikTokExtractor",
    "YtDlpExtractor",
    "MediaInfo",
    "Format",
    "Fragment",
    "SubtitleTrack",
    "DIRECT_MEDIA_EXTS",
    "PAGE_EXTS",
    "is_direct_media_url",
    "looks_like_page_url",
    "Plan",
    "source_from",
    "source_from_plan",
    "resolve",
    "resolve_plan",
]

# Site extractors above, generic last — `register` re-sorts by priority and
# pins GenericExtractor to the end regardless, so this order is documentation
# rather than behaviour.
registry.register(YtDlpExtractor())
registry.register(BilibiliExtractor())
registry.register(TikTokExtractor())


def source_from(info: MediaInfo | None, url: str) -> tuple[str, dict[str, str]]:
    """``(fetch_url, request_headers)`` implied by an extraction result.

    Kept as the two-value shape most callers want; :func:`source_from_plan`
    additionally reports the separate audio stream a merge would need.
    """
    plan = source_from_plan(info, url)
    return plan.url, plan.headers


@dataclass(slots=True)
class Plan:
    """Everything a caller needs to turn a URL into a download.

    ``audio_url`` is set only when the best rendition is video-only and a
    matching audio-only stream exists — the case current YouTube makes
    unavoidable. The engine downloads ``url`` as usual and, if it can find
    ffmpeg, merges ``audio_url`` back in.
    """

    url: str
    headers: dict[str, str] = field(default_factory=dict)
    audio_url: str = ""
    audio_headers: dict[str, str] = field(default_factory=dict)
    filename: str = ""


_ILLEGAL_NAME_CHARS = '<>:"/\\|?*'


def _safe_name(title: str, limit: int = 150) -> str:
    """A filesystem-safe stem. Empty titles pass through as ``""``."""
    cleaned = "".join(
        "_" if char in _ILLEGAL_NAME_CHARS or ord(char) < 32 else char
        for char in str(title or "")
    )
    return cleaned.strip(" .")[:limit].rstrip(" .")


def _container_ext(video: Format, audio: Format) -> str:
    """Output container for a merge: ``mp4`` when both sides are MP4-family."""
    v = (video.ext or "mp4").lower()
    a = (audio.ext or "m4a").lower()
    if v in ("mp4", "m4v") and a in ("m4a", "mp4"):
        return "mp4"
    return "mkv"


def source_from_plan(info: MediaInfo | None, url: str,
                     format_id: str = "") -> Plan:
    """The full download plan for a parsed URL.

    Nothing usable in ``info`` (no formats, or the extractor handed back the
    page itself) leaves ``url`` alone, so a plain ``.mp4`` link and a parse
    that found nothing behave exactly as they did before.

    ``format_id`` pins the rendition the user picked in the add dialog. It is
    resolved against ``info.formats``; an unknown or empty id falls back to
    :attr:`MediaInfo.best_format`, so a stale choice (the site changed its
    formats between parse and confirm) downloads the best stream instead of
    failing.
    """
    if info is None:
        return Plan(url=url)
    headers = dict(info.http_headers or {})
    chosen = _format_by_id(info, format_id)
    best = chosen or info.best_format
    if best is None or not best.url:
        return Plan(url=url, headers=headers)
    source = best.url
    if source != url:
        headers.setdefault("Referer", info.webpage_url or url)

    title = _safe_name(info.title)
    if best.is_video_only:
        # An explicit pick must survive the merge: ``merge_pair`` chooses its
        # own video, which would silently discard the rendition the user asked
        # for. Pair the chosen video with the best audio instead.
        if chosen is not None:
            audio = info.best_audio_format
            if audio is not None and audio.url:
                ext = _container_ext(chosen, audio)
                return Plan(
                    url=chosen.url,
                    headers=headers,
                    audio_url=audio.url,
                    audio_headers=dict(headers),
                    filename=f"{title}.{ext}" if title else "",
                )
        pair = info.merge_pair
        if pair is not None:
            video, audio = pair
            ext = _container_ext(video, audio)
            return Plan(
                url=video.url,
                headers=headers,
                audio_url=audio.url,
                audio_headers=dict(headers),
                filename=f"{title}.{ext}" if title else "",
            )
    ext = (best.ext or info.ext or "").lower()
    return Plan(
        url=source,
        headers=headers,
        filename=f"{title}.{ext}" if (title and ext) else "",
    )


def _format_by_id(info: MediaInfo, format_id: str) -> Format | None:
    """The format whose ``format_id`` matches, or ``None`` when absent."""
    wanted = str(format_id or "").strip()
    if not wanted:
        return None
    for fmt in info.formats:
        if fmt.format_id == wanted and fmt.url:
            return fmt
    return None


async def resolve_plan(url: str) -> Plan:
    """:func:`source_from_plan` after running the registry.

    Direct media links skip extraction entirely (they are already the
    answer), and so does anything with an extension that is neither media
    nor a page: ``report.pdf`` is a file, and fetching it to look for an
    ``og:video`` tag would be a request with no possible useful reply.
    """
    if not looks_like_page_url(url):
        return Plan(url=url)
    try:
        info = await registry.extract(url)
    except Exception:  # noqa: BLE001 - a failed parse must not fail the add
        return Plan(url=url)
    return source_from_plan(info, url)


async def resolve(url: str, **extract_kwargs: Any) -> tuple[str, dict[str, str]]:
    """Backwards-compatible two-value form of :func:`resolve_plan`."""
    plan = await resolve_plan(url)
    return plan.url, plan.headers
