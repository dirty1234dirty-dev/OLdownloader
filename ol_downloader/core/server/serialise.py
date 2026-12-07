"""JSON shapes the bridge exposes to the extension and the web console.

Deliberately a separate module from ``bridge``: the wire format is the part
that must stay compatible with an *already-installed* extension, so it is
easier to review (and to test) on its own than buried in route handlers.
"""

from __future__ import annotations

from typing import Any

from ..extract.info import Format, MediaInfo

__all__ = [
    "media_info_to_dict",
    "format_label",
    "pick_format",
    "merge_container",
    "quality_rows",
    "audio_rows",
]


def media_info_to_dict(info: MediaInfo | None) -> dict[str, Any]:
    """``MediaInfo`` → the payload ``POST /api/v1/parse`` returns.

    Adds two derived fields the console needs but the extractor layer has no
    business computing: a human format label and a flag for whether anything
    was found at all.
    """
    if info is None:
        return {
            "found": False,
            "formats": [],
            "entries": [],
            "title": "",
            "best": None,
            "merge": None,
            "qualities": [],
            "audios": [],
        }
    data = info.to_dict() if isinstance(info, MediaInfo) else dict(info or {})
    formats = data.get("formats") or []
    data["found"] = bool(formats)
    data["format_labels"] = [format_label(f) for f in formats]
    # The one format the app itself would pick, so the extension can mark it
    # instead of making the user guess which row is the playable one.
    data["best"] = pick_format(info)
    data["merge"] = _merge_hint(info)
    # The lists the popup actually renders: clean video qualities (each one
    # already carries the audio it must be joined with) and, separately, the
    # audio-only streams. Without this the popup showed the raw yt-dlp dump —
    # "1080p · video only", "128kbps · audio only" — which reads as a menu of
    # broken options rather than a quality picker.
    data["qualities"] = quality_rows(info)
    data["audios"] = audio_rows(info)
    return data


def _video_rank(fmt: Format) -> tuple[int, float, int]:
    """Ranking for one height: MP4-family first, then bitrate, then width."""
    return (
        1 if (fmt.ext or "").lower() in ("mp4", "m4v") else 0,
        fmt.tbr,
        fmt.width,
    )


def quality_rows(info: Any) -> list[dict[str, Any]]:
    """Video choices: one row per height (plus any already-muxed rendition).

    A video-only row carries ``audio_url`` so choosing it downloads the pair
    and muxes to one file, instead of a silent track. Rows are ordered best
    quality first.
    """
    if not isinstance(info, MediaInfo):
        return []
    audio = info.best_audio_format
    rows: list[dict[str, Any]] = []

    # Already-muxed renditions (Bilibili progressive, TikTok) are complete.
    for fmt in info.formats:
        if not fmt.url:
            continue
        if fmt.is_video_only or fmt.is_audio_only:
            continue
        if fmt.vcodec in ("", "unknown") or fmt.acodec in ("", "unknown"):
            continue
        rows.append(
            {
                "label": f"{fmt.height}p" if fmt.height else format_label(fmt),
                "video_url": fmt.url,
                "audio_url": "",
                "ext": fmt.ext or "mp4",
                "format_id": fmt.format_id,
                "filesize": fmt.filesize,
            }
        )

    # One row per height, best codec at that height.
    by_height: dict[int, Format] = {}
    for fmt in info.formats:
        if not fmt.url or not fmt.is_video_only:
            continue
        if not fmt.protocol.startswith("http"):
            continue
        current = by_height.get(fmt.height)
        if current is None or _video_rank(fmt) > _video_rank(current):
            by_height[fmt.height] = fmt
    for height, fmt in sorted(by_height.items(), reverse=True):
        rows.append(
            {
                "label": f"{height}p" if height else format_label(fmt),
                "video_url": fmt.url,
                "audio_url": audio.url if audio else "",
                "ext": (
                    merge_container(fmt.ext, audio.ext)
                    if audio
                    else (fmt.ext or "mp4")
                ),
                "format_id": fmt.format_id,
                "filesize": fmt.filesize,
                "muxed": bool(audio),
            }
        )
    return rows


def audio_rows(info: Any) -> list[dict[str, Any]]:
    """Audio-only choices, best bitrate first, de-duplicated by (ext, tbr)."""
    if not isinstance(info, MediaInfo):
        return []
    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, float]] = set()
    for fmt in info.formats:
        if not fmt.url or not fmt.is_audio_only:
            continue
        if not fmt.protocol.startswith("http"):
            continue
        key = ((fmt.ext or "").lower(), round(fmt.tbr, 1))
        if key in seen:
            continue
        seen.add(key)
        rows.append(
            {
                "label": _audio_label(fmt),
                "audio_url": fmt.url,
                "ext": fmt.ext or "m4a",
                "format_id": fmt.format_id,
                "filesize": fmt.filesize,
                "tbr": fmt.tbr,
            }
        )
    rows.sort(key=lambda row: row.get("tbr", 0.0), reverse=True)
    return rows


def _audio_label(fmt: Format) -> str:
    """``"129 kbps · m4a"`` — the Audio section is already audio, so the
    generic ``format_label``'s "audio only" suffix would just be noise."""
    ext = (fmt.ext or "m4a").lower()
    if fmt.tbr:
        return f"{fmt.tbr:g}kbps · {ext}"
    return ext


def _merge_hint(info: Any) -> dict[str, Any] | None:
    """The video+audio pair to merge, when no muxed rendition exists.

    Surfaced separately from ``formats`` because it is one *choice* spanning
    two streams: the extension renders a single "video + audio" row for it,
    and the create-task call sends both URLs.
    """
    if not isinstance(info, MediaInfo):
        return None
    pair = info.merge_pair
    if pair is None:
        return None
    video, audio = pair
    return {
        "video_url": video.url,
        "audio_url": audio.url,
        "label": format_label(video),
        "video_ext": video.ext or "mp4",
        "audio_ext": audio.ext or "m4a",
        # The container the pair can be copied into: ``mp4`` only when both
        # sides are MP4-family, else ``mkv`` (which accepts anything). The
        # extension recomputes this for a row the user picks instead.
        "ext": merge_container(video.ext, audio.ext),
    }


def merge_container(video_ext: str, audio_ext: str) -> str:
    """``mp4`` when both sides are MP4-family, else ``mkv``."""
    video = (video_ext or "mp4").lower()
    audio = (audio_ext or "m4a").lower()
    if video in ("mp4", "m4v") and audio in ("m4a", "mp4"):
        return "mp4"
    return "mkv"


def format_label(fmt: dict[str, Any] | Format) -> str:
    """``"1920x1080 · 2500kbps"`` style label for a format row.

    Falls back to the format id when nothing is known — showing ``--`` in a
    list the user has to choose from is worse than showing an opaque id they
    can at least match against the URL.

    A missing track is named explicitly: on YouTube almost every rendition is
    video-only, and a user who picks the 4K row without being told it has no
    soundtrack has been set up to fail.
    """
    get = fmt.get if isinstance(fmt, dict) else lambda k, d=None: getattr(fmt, k, d)
    width = int(get("width") or 0)
    height = int(get("height") or 0)
    tbr = float(get("tbr") or 0.0)
    fmt_id = str(get("format_id") or "")
    vcodec = str(get("vcodec") or "")
    acodec = str(get("acodec") or "")
    parts: list[str] = []
    if width and height:
        parts.append(f"{width}x{height}")
    elif height:
        parts.append(f"{height}p")
    if tbr:
        parts.append(f"{tbr:g}kbps")
    if not parts and fmt_id:
        parts = [fmt_id]
    if not parts:
        parts = ["direct"]
    if acodec == "none" and vcodec not in ("", "none"):
        parts.append("video only")
    elif vcodec == "none" and acodec not in ("", "none"):
        parts.append("audio only")
    return " · ".join(parts)


def pick_format(info: MediaInfo | dict[str, Any]) -> dict[str, Any] | None:
    """Best single-file format: audio+video first, then highest bitrate.

    Deliberately *not* "best video + best audio" — merging two streams needs
    ffmpeg, and an automatic choice must not silently require an external
    binary the user may not have. DASH sites (Bilibili, YouTube) report their
    video-only renditions at far higher bitrates than the muxed one, so a
    plain ``max(tbr)`` would confidently pick a file with no sound. Ranking
    "has both tracks" first is the difference between a playable download and
    a silent one.
    """
    formats = getattr(info, "formats", None)
    if formats is None and isinstance(info, dict):
        formats = info.get("formats") or []
    usable = [
        f for f in (formats or [])
        if (f.get("url") if isinstance(f, dict) else getattr(f, "url", ""))
    ]
    if not usable:
        return None

    def key(fmt: Any) -> tuple[int, float, int]:
        if isinstance(fmt, dict):
            vcodec = str(fmt.get("vcodec") or "")
            acodec = str(fmt.get("acodec") or "")
            tbr = float(fmt.get("tbr") or 0.0)
            height = int(fmt.get("height") or 0)
        else:
            vcodec = str(getattr(fmt, "vcodec", "") or "")
            acodec = str(getattr(fmt, "acodec", "") or "")
            tbr = float(getattr(fmt, "tbr", 0.0) or 0.0)
            height = int(getattr(fmt, "height", 0) or 0)
        both = int(vcodec not in ("", "none") and acodec not in ("", "none"))
        return (both, tbr, height)

    best = max(usable, key=key)
    return best if isinstance(best, dict) else best.to_dict()
