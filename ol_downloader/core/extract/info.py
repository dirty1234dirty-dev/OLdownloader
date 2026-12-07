"""``MediaInfo`` — a small, serializable subset of yt-dlp's ``info_dict``.

Why re-implement the schema instead of shipping yt-dlp's dicts?

* The schema is the *contract* between extractors and the task draft. Tying it
  to yt-dlp's live class (a very large moving target) would make
  our persistence format depend on a third party's key churn.
* ``docs/ARCHITECTURE_RESEARCH.md`` §9.5 fixes the contract explicitly:
  ``{id, title, ext, webpage_url, extractor, formats[], entries[], subtitles[],
  thumbnail, duration, http_headers}`` with
  ``Format{url, format_id, protocol, vcodec, acodec, width, height, tbr,
  fragments[]}``. That is the subset modelled here — nothing more, so a record
  written today still loads tomorrow.

Every class round-trips through :meth:`to_dict`/:meth:`from_dict` and unknown
keys in an incoming dict are ignored (forward compatibility, the same rule
``Task.from_dict`` applies to records from newer versions).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from typing import Any, Iterable

__all__ = [
    "Fragment",
    "Format",
    "SubtitleTrack",
    "MediaInfo",
]


def _clean(data: dict[str, Any], cls: type) -> dict[str, Any]:
    """Keep only the keys ``cls`` understands.

    Dictionaries come from disk, from yt-dlp or from hand-written JSON; a
    single stray key must never break ``from_dict``.
    """
    known = {f.name for f in fields(cls)}
    return {k: v for k, v in data.items() if k in known}


@dataclass(slots=True)
class Fragment:
    """One byte chunk of a fragmented format (HLS segment, DASH segment…)."""

    url: str = ""
    duration: float = 0.0
    #: yt-dlp style ``"<length>@<offset>"``; empty means "the whole resource".
    byterange: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Fragment":
        return cls(**_clean(data, cls))


@dataclass(slots=True)
class Format:
    """One downloadable rendition.

    Field names deliberately mirror yt-dlp's ``formats[]`` entries so an
    adapter can map them 1:1 without a translation table.
    """

    url: str = ""
    format_id: str = ""
    protocol: str = "https"
    #: yt-dlp vocabulary: ``"none"`` = stream absent, ``"unknown"`` = not
    #: probed. Generic extraction cannot know codecs, so it leaves "unknown".
    vcodec: str = "unknown"
    acodec: str = "unknown"
    width: int = 0
    height: int = 0
    #: Container extension yt-dlp reports (``mp4``/``m4a``/``webm``…). Used to
    #: pick the output container when a video-only and an audio-only stream
    #: have to be merged.
    ext: str = ""
    #: Total bitrate in kbit/s (yt-dlp ``tbr``), 0 when unknown.
    tbr: float = 0.0
    #: Total size in bytes when the extractor could state it, else 0.
    filesize: int = 0
    fragments: list[Fragment] = field(default_factory=list)

    @property
    def is_video_only(self) -> bool:
        return self.vcodec != "none" and self.acodec == "none"

    @property
    def is_audio_only(self) -> bool:
        return self.acodec != "none" and self.vcodec == "none"

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["fragments"] = [f.to_dict() for f in self.fragments]
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Format":
        raw = _clean(data, cls)
        raw["fragments"] = [Fragment.from_dict(f) for f in raw.get("fragments") or []]
        raw["width"] = int(raw.get("width") or 0)
        raw["height"] = int(raw.get("height") or 0)
        raw["tbr"] = float(raw.get("tbr") or 0.0)
        raw["filesize"] = int(raw.get("filesize") or 0)
        return cls(**raw)


@dataclass(slots=True)
class SubtitleTrack:
    """One subtitle/caption rendition (yt-dlp flattens its per-language lists)."""

    url: str = ""
    ext: str = "vtt"
    name: str = ""
    language: str = ""
    auto_generated: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SubtitleTrack":
        return cls(**_clean(data, cls))


@dataclass(slots=True)
class MediaInfo:
    """The extraction result — a playlist-shaped, JSON-safe ``info_dict`` subset.

    ``entries`` is what makes this recursive: a playlist extractor returns one
    :class:`MediaInfo` whose ``entries`` are child :class:`MediaInfo` objects,
    exactly like yt-dlp's ``_type: playlist`` dicts (§9.5 "entries[]").
    """

    id: str = ""
    title: str = ""
    ext: str = ""
    webpage_url: str = ""
    extractor: str = ""
    formats: list[Format] = field(default_factory=list)
    entries: list["MediaInfo"] = field(default_factory=list)
    subtitles: list[SubtitleTrack] = field(default_factory=list)
    thumbnail: str = ""
    duration: float = 0.0
    http_headers: dict[str, str] = field(default_factory=dict)

    # -- helpers ------------------------------------------------------------ #

    @property
    def is_playlist(self) -> bool:
        return bool(self.entries)

    @property
    def best_format(self) -> Format | None:
        """The format to fetch when only one can be fetched.

        Ranking is ``(both tracks, height, tbr, width)``, not plain
        ``(height, tbr)``: DASH sites advertise a 4K video-only rendition
        that outranks the muxed one on every one of those numbers, and
        "best" that lands on a silent file is not best. A format whose codecs
        are merely unknown (generic extraction) counts as complete, so the
        fallback path keeps its old behaviour.
        """
        if not self.formats:
            return None

        def rank(fmt: Format) -> tuple[int, int, float, int]:
            both = int(
                fmt.vcodec not in ("", "none") and fmt.acodec not in ("", "none")
            )
            return (both, fmt.height, fmt.tbr, fmt.width)

        return max(self.formats, key=rank)

    @property
    def source_url(self) -> str:
        """What the engine should actually fetch.

        A site extractor's whole point is to turn a *watch page* into a media
        URL: downloading ``https://www.bilibili.com/video/BV1...`` verbatim
        saves the HTML, not the video. When there is no usable format (a
        plain ``.mp4`` link that never needed parsing, or an extractor that
        found nothing) this falls back to ``webpage_url``, which is what the
        engine already knows how to download.
        """
        best = self.best_format
        if best is None or not best.url:
            return self.webpage_url or ""
        return best.url

    @property
    def has_muxed_format(self) -> bool:
        """True when some rendition already carries both tracks."""
        return any(
            f.url
            and f.vcodec not in ("", "none", "unknown")
            and f.acodec not in ("", "none", "unknown")
            for f in self.formats
        )

    @property
    def best_audio_format(self) -> Format | None:
        """The audio stream to attach to any video-only choice.

        Prefers AAC/MP4 (``m4a``) so the merge lands in an ``.mp4``; falls
        back to whatever audio exists (Opus/WebM → ``.mkv``).
        """
        audios = [
            f
            for f in self.formats
            if f.url and f.is_audio_only and f.protocol.startswith("http")
        ]
        if not audios:
            return None
        m4a = [f for f in audios if (f.ext or "").lower() in ("m4a", "mp4")]
        return max(m4a or audios, key=lambda f: f.tbr)

    @property
    def merge_pair(self) -> tuple[Format, Format] | None:
        """``(video_only, audio_only)`` to merge, when nothing muxed exists.

        Only *direct* HTTP renditions are considered: an HLS/DASH manifest URL
        is not a file the engine can fetch, and merging a manifest is ffmpeg's
        own job, not ours. Returns ``None`` when a muxed format is available
        (use it), or when only one side exists (nothing to merge with).
        """
        if self.has_muxed_format:
            return None
        direct = [
            f for f in self.formats if f.url and f.protocol.startswith("http")
        ]
        videos = [f for f in direct if f.is_video_only]
        audios = [f for f in direct if f.is_audio_only]
        if not videos or not audios:
            return None

        def best_video(pool: list[Format]) -> Format:
            return max(pool, key=lambda f: (f.height, f.tbr, f.width))

        def best_audio(pool: list[Format]) -> Format:
            return max(pool, key=lambda f: f.tbr)

        # Prefer an MP4-family pair (AVC/AV1 + AAC): the merge then copies
        # cleanly into a single ``.mp4``, which is what a user means by "the
        # video". Only fall back to VP9/Opus → ``.mkv`` when no such pair
        # exists, rather than handing back a Matroska file without being asked.
        mp4_videos = [
            f for f in videos if (f.ext or "").lower() in ("mp4", "m4v")
        ]
        m4a_audios = [
            f for f in audios if (f.ext or "").lower() in ("m4a", "mp4")
        ]
        if mp4_videos and m4a_audios:
            return best_video(mp4_videos), best_audio(m4a_audios)
        return best_video(videos), best_audio(audios)

    def add_format(self, fmt: Format) -> None:
        self.formats.append(fmt)

    # -- serialization ------------------------------------------------------ #

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "ext": self.ext,
            "webpage_url": self.webpage_url,
            "extractor": self.extractor,
            "formats": [f.to_dict() for f in self.formats],
            "entries": [e.to_dict() for e in self.entries],
            "subtitles": [s.to_dict() for s in self.subtitles],
            "thumbnail": self.thumbnail,
            "duration": self.duration,
            "http_headers": dict(self.http_headers),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MediaInfo":
        if not isinstance(data, dict):
            return cls()
        return cls(
            id=str(data.get("id") or ""),
            title=str(data.get("title") or ""),
            ext=str(data.get("ext") or ""),
            webpage_url=str(data.get("webpage_url") or ""),
            extractor=str(data.get("extractor") or ""),
            formats=[Format.from_dict(f) for f in data.get("formats") or []],
            entries=[MediaInfo.from_dict(e) for e in data.get("entries") or []],
            subtitles=[SubtitleTrack.from_dict(s) for s in data.get("subtitles") or []],
            thumbnail=str(data.get("thumbnail") or ""),
            duration=float(data.get("duration") or 0.0),
            http_headers={str(k): str(v) for k, v in (data.get("http_headers") or {}).items()},
        )

    @classmethod
    def from_entries(cls, entries: Iterable["MediaInfo"], **head: Any) -> "MediaInfo":
        """Build a playlist record from child entries (yt-dlp ``playlist_result``)."""
        info = cls(**head)
        info.entries = list(entries)
        return info
