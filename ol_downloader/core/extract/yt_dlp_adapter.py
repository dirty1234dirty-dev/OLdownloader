"""Optional bridge: run yt-dlp in *library mode* and map ``info_dict`` → ``MediaInfo``.

Policy (§9.5 and §10 of the architecture research):

* Wrapping it gives us yt-dlp's extraction strategy without its code living
  here — but it must never become a *required* dependency of the core. Every import here is lazy and every entry point degrades to
  ``None`` when yt-dlp is missing or explodes.
* Library mode is preferred over a subprocess: no process-spawning on
  Android, no JSON-marshalling boundary, and exceptions stay typed.

The pure conversion function :func:`info_dict_to_media_info` has no yt-dlp
import at all, so it is unit-testable with hand-written dicts (that is how
``tests/test_extract.py`` covers it).
"""

from __future__ import annotations

from typing import Any

from .info import Format, Fragment, MediaInfo, SubtitleTrack

__all__ = [
    "available",
    "info_dict_to_media_info",
    "extract_info",
    "extract",
]

_YT_DLP_PROBED: bool | None = None


def available() -> bool:
    """True when the ``yt_dlp`` package can be imported (cached)."""
    global _YT_DLP_PROBED
    if _YT_DLP_PROBED is None:
        import importlib.util

        # Probe with find_spec rather than a real import: merely locating the
        # module tells us it is installed without paying its import cost (or
        # running its side effects) on every other startup.
        try:
            _YT_DLP_PROBED = importlib.util.find_spec("yt_dlp") is not None
        except Exception:  # noqa: BLE001 - broken install, missing parent pkg
            _YT_DLP_PROBED = False
    return _YT_DLP_PROBED


# --------------------------------------------------------------------------- #
# Pure conversion (no yt-dlp import)
# --------------------------------------------------------------------------- #


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def info_dict_to_media_info(data: dict[str, Any]) -> MediaInfo:
    """Map one yt-dlp ``info_dict`` onto :class:`MediaInfo`.

    Only the documented subset travels across (§9.5): unknown yt-dlp keys are
    dropped rather than round-tripped, which is what keeps our persisted
    format independent of yt-dlp's churn.
    """
    raw = _as_dict(data)
    info = MediaInfo(
        id=str(raw.get("id") or ""),
        title=str(raw.get("title") or ""),
        ext=str(raw.get("ext") or ""),
        webpage_url=str(raw.get("webpage_url") or raw.get("original_url") or ""),
        extractor=str(raw.get("extractor_key") or raw.get("extractor") or ""),
        thumbnail=str(raw.get("thumbnail") or ""),
        duration=float(raw.get("duration") or 0.0),
        http_headers={str(k): str(v) for k, v in _as_dict(raw.get("http_headers")).items()},
    )

    for entry in raw.get("formats") or []:
        fmt = _as_dict(entry)
        if not fmt.get("url") and not fmt.get("fragments"):
            continue
        protocol = str(fmt.get("protocol") or "https")
        format_id = str(fmt.get("format_id") or "")
        # Storyboards and thumbnails arrive as ``mhtml`` "formats". They are
        # images, not media, and left in they sit in the quality list looking
        # downloadable — the user picks "sb0" and gets a JPEG-like sprite.
        if protocol == "mhtml" or format_id.startswith("sb"):
            continue
        info.formats.append(
            Format(
                url=str(fmt.get("url") or ""),
                format_id=format_id,
                protocol=protocol,
                vcodec=str(fmt.get("vcodec") or "unknown"),
                acodec=str(fmt.get("acodec") or "unknown"),
                width=int(fmt.get("width") or 0),
                height=int(fmt.get("height") or 0),
                ext=str(fmt.get("ext") or ""),
                tbr=float(fmt.get("tbr") or 0.0),
                filesize=int(fmt.get("filesize") or fmt.get("filesize_approx") or 0),
                fragments=[
                    Fragment(
                        url=str(_as_dict(f).get("url") or ""),
                        duration=float(_as_dict(f).get("duration") or 0.0),
                        byterange=str(_as_dict(f).get("byterange") or ""),
                    )
                    for f in fmt.get("fragments") or []
                ],
            )
        )

    for entry in raw.get("entries") or []:
        if isinstance(entry, dict):
            info.entries.append(info_dict_to_media_info(entry))

    subtitles = raw.get("subtitles") or {}
    if isinstance(subtitles, dict):
        for language, tracks in subtitles.items():
            for track in tracks or []:
                t = _as_dict(track)
                if not t.get("url"):
                    continue
                info.subtitles.append(
                    SubtitleTrack(
                        url=str(t.get("url")),
                        ext=str(t.get("ext") or "vtt"),
                        name=str(t.get("name") or ""),
                        language=str(language),
                        auto_generated=bool(t.get("auto_generated")),
                    )
                )
    return info


# --------------------------------------------------------------------------- #
# yt-dlp entry points (degrade to None)
# --------------------------------------------------------------------------- #


def extract_info(url: str, **opts: Any) -> dict[str, Any] | None:
    """Run ``yt_dlp.extract_info`` and return the raw dict, or ``None``.

    Any yt-dlp exception is swallowed: this adapter's callers treat ``None``
    as "yt-dlp could not help", never as a crash.
    """
    if not available():
        return None
    try:
        from yt_dlp import YoutubeDL

        options: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            # A downloader task is one URL -> one file, so a watch link that
            # also names a playlist must resolve the *video*, not the list.
            # (The extension additionally warns when the page is a pure
            # playlist, which has no video to resolve.)
            "noplaylist": True,
            "socket_timeout": 15,
        }
        options.update(opts)
        with YoutubeDL(options) as ydl:  # type: ignore[no-any-return]
            info = ydl.extract_info(url, download=False)
        return info if isinstance(info, dict) else None
    except Exception:  # noqa: BLE001 - yt-dlp raises a zoo of error types
        return None


def extract(url: str, **opts: Any) -> MediaInfo | None:
    """``url`` → :class:`MediaInfo` via yt-dlp, or ``None`` if unavailable.

    Returning ``None`` (rather than an empty ``MediaInfo``) is deliberate: the
    caller must be able to tell "yt-dlp is not installed" from "yt-dlp found
    nothing" — only :class:`GenericExtractor` promises never to fail.
    """
    raw = extract_info(url, **opts)
    if raw is None:
        return None
    return info_dict_to_media_info(raw)
