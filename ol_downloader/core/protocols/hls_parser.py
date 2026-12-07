"""A small, self-contained HLS (M3U8) parser.

Why hand-roll it instead of depending on the ``m3u8`` package? The project's
core dependency budget is *stdlib + aiohttp only* (§9.1), and HLS grammar is
small, stable (RFC 8216) and completely specified by two line formats —
``#EXT*`` tags and bare URIs. What must be right, and therefore what this
parser guarantees:

* **MASTER playlists**: ``#EXT-X-STREAM-INF`` variants with
  ``BANDWIDTH``/``AVERAGE-BANDWIDTH``/``RESOLUTION``/``CODECS``/``FRAME-RATE``
  plus ``#EXT-X-MEDIA`` renditions.
* **MEDIA playlists**: ``#EXTINF`` durations/titles, ``#EXT-X-BYTERANGE``
  (including the implicit-offset form), ``#EXT-X-KEY`` (METHOD/URI/IV/KEYFORMAT),
  ``#EXT-X-MAP`` init sections, ``#EXT-X-MEDIA-SEQUENCE``, discontinuities and
  ``#EXT-X-ENDLIST``.
* Relative URIs are resolved against ``base_url`` at parse time, so consumers
  never have to remember which playlist a segment came from.

The parser never raises on malformed input: unknown tags are skipped and a
broken line simply produces no segment. Callers (``m3u8.probe``) decide what
"no segments" means.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin

__all__ = [
    "ByteRange",
    "EncryptionKey",
    "InitSection",
    "Segment",
    "VariantStream",
    "Media",
    "Playlist",
    "parse_attribute_list",
    "parse_byte_range",
    "parse",
    "select_variant",
    "looks_like_playlist",
]

#: ``KEY="value, with commas"`` / ``KEY=0x1F`` / ``KEY=1280`` — the attribute
#: list grammar from RFC 8216 §4.2. Quoted values may contain commas, which
#: kills the naive ``split(",")`` approach.
_ATTR_RE = re.compile(r'([A-Za-z0-9\-]+)=("(?:[^"]*)"|[^,]*)')

_BYTERANGE_RE = re.compile(r"^(\d+)(?:@(\d+))?$")

_PLAYLIST_CONTENT_TYPES = (
    "application/vnd.apple.mpegurl",
    "application/x-mpegurl",
    "audio/mpegurl",
    "audio/x-mpegurl",
    "application/mpegurl",
)


@dataclass(slots=True)
class ByteRange:
    """``#EXT-X-BYTERANGE: <n>[@<o>]`` with the offset already resolved.

    RFC 8216: when ``@o`` is omitted the range continues where the previous
    segment's range ended, so :func:`parse` fills ``offset`` in during the
    pass — consumers always see an int.
    """

    length: int
    offset: int | None = None

    @property
    def end(self) -> int:
        """Inclusive last byte (matches ``Segment.end`` conventions)."""
        return (self.offset or 0) + self.length - 1


@dataclass(slots=True)
class EncryptionKey:
    """One ``#EXT-X-KEY`` state. ``METHOD=NONE`` clears it (``None`` upstream)."""

    method: str = "AES-128"
    uri: str = ""
    #: Raw attribute text, e.g. ``"0x00000000000000000000000000000001"``.
    #: Kept as text because the *default* IV is the segment sequence number,
    #: which only ``m3u8.py`` (which knows the segment) can compute.
    iv: str = ""
    keyformat: str = "identity"


@dataclass(slots=True)
class InitSection:
    """``#EXT-X-MAP`` — the initialization section prepended to the output."""

    uri: str = ""
    byterange: ByteRange | None = None


@dataclass(slots=True)
class Segment:
    """One media segment with its key/init state resolved at parse time."""

    uri: str = ""
    duration: float = 0.0
    title: str = ""
    byte_range: ByteRange | None = None
    key: EncryptionKey | None = None
    init: InitSection | None = None
    #: Media sequence number (``EXT-X-MEDIA-SEQUENCE`` + index) — the IV input.
    sequence: int = 0
    discontinuity: bool = False


@dataclass(slots=True)
class VariantStream:
    """One ``#EXT-X-STREAM-INF`` rendition of a master playlist."""

    uri: str = ""
    bandwidth: int = 0
    average_bandwidth: int = 0
    width: int = 0
    height: int = 0
    codecs: str = ""
    name: str = ""
    frame_rate: float = 0.0
    audio: str = ""

    @property
    def resolution(self) -> str:
        return f"{self.width}x{self.height}" if self.width and self.height else ""


@dataclass(slots=True)
class Media:
    """One ``#EXT-X-MEDIA`` rendition (audio track, subtitles…)."""

    type: str = ""
    group_id: str = ""
    name: str = ""
    language: str = ""
    uri: str = ""
    default: bool = False
    autoselect: bool = False


@dataclass(slots=True)
class Playlist:
    """Result of parsing one M3U8 document."""

    is_master: bool = False
    variants: list[VariantStream] = field(default_factory=list)
    media: list[Media] = field(default_factory=list)
    segments: list[Segment] = field(default_factory=list)
    init: InitSection | None = None
    target_duration: float = 0.0
    media_sequence: int = 0
    version: int = 0
    endlist: bool = False
    total_duration: float = 0.0
    url: str = ""

    @property
    def is_media(self) -> bool:
        return bool(self.segments)


# --------------------------------------------------------------------------- #
# Primitive parsers
# --------------------------------------------------------------------------- #


def parse_attribute_list(line: str) -> dict[str, str]:
    """Parse an RFC 8216 attribute list into a plain dict.

    Values keep their quotes stripped; keys are upper-cased because spec
    keywords are case-insensitive while being written uppercase in practice.
    """
    out: dict[str, str] = {}
    for match in _ATTR_RE.finditer(line):
        key = match.group(1).upper()
        value = match.group(2)
        if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
            value = value[1:-1]
        out[key] = value
    return out


def parse_byte_range(text: str, previous_end: int = 0) -> ByteRange | None:
    """Parse ``"<n>[@<o>]"``. ``previous_end`` feeds the implicit-offset form."""
    match = _BYTERANGE_RE.match(text.strip())
    if not match:
        return None
    length = int(match.group(1))
    offset = int(match.group(2)) if match.group(2) is not None else previous_end
    return ByteRange(length=length, offset=offset)


def looks_like_playlist(text: str, content_type: str = "") -> bool:
    """True when the response is an HLS playlist (content type or body)."""
    ctype = content_type.lower()
    if any(t in ctype for t in _PLAYLIST_CONTENT_TYPES):
        return True
    return text.lstrip().lstrip("﻿").startswith("#EXTM3U")


# --------------------------------------------------------------------------- #
# Playlist parser
# --------------------------------------------------------------------------- #


def parse(text: str, base_url: str = "") -> Playlist:
    """Parse an M3U8 document into a :class:`Playlist`.

    ``base_url`` is the URL the document was fetched from — every relative
    reference (segment, variant, key, init) is resolved against it here, once.
    """
    playlist = Playlist(url=base_url)
    if not text:
        return playlist

    current_key: EncryptionKey | None = None
    current_map: InitSection | None = None
    pending_variant: VariantStream | None = None
    pending_duration = 0.0
    pending_title = ""
    pending_range: str | None = None
    pending_discontinuity = False
    sequence = 0
    previous_range_end = 0
    has_previous_range = False
    sequence_seeded = False

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if not line.startswith("#"):
            if pending_variant is not None:
                pending_variant.uri = urljoin(base_url, line)
                playlist.variants.append(pending_variant)
                playlist.is_master = True
                pending_variant = None
                continue
            playlist.segments.append(
                _finish_segment(
                    uri=urljoin(base_url, line),
                    duration=pending_duration,
                    title=pending_title,
                    range_text=pending_range,
                    key=current_key,
                    init=current_map,
                    sequence=sequence,
                    discontinuity=pending_discontinuity,
                    previous_end=previous_range_end,
                    has_previous=has_previous_range,
                )
            )
            segment = playlist.segments[-1]
            if segment.byte_range is not None:
                previous_range_end = segment.byte_range.offset + segment.byte_range.length
                has_previous_range = True
            else:
                previous_range_end = 0
                has_previous_range = False
            sequence += 1
            pending_duration = 0.0
            pending_title = ""
            pending_range = None
            pending_discontinuity = False
            continue

        tag, sep, value = line[1:].partition(":")
        tag = tag.upper()
        value = value if sep else ""

        if tag == "EXT-X-STREAM-INF":
            pending_variant = _variant_from_attributes(value)
            playlist.is_master = True
        elif tag == "EXT-X-MEDIA":
            playlist.media.append(_media_from_attributes(value, base_url))
        elif tag == "EXTINF":
            duration_text, _, title = value.partition(",")
            try:
                pending_duration = float(duration_text.strip() or 0.0)
            except ValueError:
                pending_duration = 0.0
            pending_title = title.strip()
        elif tag == "EXT-X-BYTERANGE":
            pending_range = value.strip()
        elif tag == "EXT-X-KEY":
            current_key = _key_from_attributes(value, base_url)
        elif tag == "EXT-X-MAP":
            current_map = _map_from_attributes(value, base_url)
            if playlist.init is None:
                playlist.init = current_map
        elif tag == "EXT-X-MEDIA-SEQUENCE":
            try:
                playlist.media_sequence = int(value.strip() or 0)
            except ValueError:
                playlist.media_sequence = 0
            if not sequence_seeded and not playlist.segments:
                sequence = playlist.media_sequence
            sequence_seeded = True
        elif tag == "EXT-X-TARGETDURATION":
            try:
                playlist.target_duration = float(value.strip() or 0.0)
            except ValueError:
                playlist.target_duration = 0.0
        elif tag == "EXT-X-VERSION":
            try:
                playlist.version = int(value.strip() or 0)
            except ValueError:
                playlist.version = 0
        elif tag == "EXT-X-ENDLIST":
            playlist.endlist = True
        elif tag == "EXT-X-DISCONTINUITY":
            pending_discontinuity = True
        # Unknown tags are ignored on purpose: the spec allows future tags and
        # a downloader must not choke on them (yt-dlp/m3u8.py behave the same).

    playlist.total_duration = sum(s.duration for s in playlist.segments)
    return playlist


def _finish_segment(
    *,
    uri: str,
    duration: float,
    title: str,
    range_text: str | None,
    key: EncryptionKey | None,
    init: InitSection | None,
    sequence: int,
    discontinuity: bool,
    previous_end: int,
    has_previous: bool,
) -> Segment:
    byte_range = None
    if range_text:
        byte_range = parse_byte_range(range_text, previous_end if has_previous else 0)
        if byte_range is None and has_previous:
            byte_range = parse_byte_range(range_text, 0)
    return Segment(
        uri=uri,
        duration=duration,
        title=title,
        byte_range=byte_range,
        key=key,
        init=init,
        sequence=sequence,
        discontinuity=discontinuity,
    )


def _variant_from_attributes(value: str) -> VariantStream:
    attrs = parse_attribute_list(value)
    width = height = 0
    resolution = attrs.get("RESOLUTION", "")
    if "x" in resolution.lower():
        left, _, right = resolution.lower().partition("x")
        width, height = _int(left), _int(right)
    return VariantStream(
        bandwidth=_int(attrs.get("BANDWIDTH", "0")),
        average_bandwidth=_int(attrs.get("AVERAGE-BANDWIDTH", "0")),
        width=width,
        height=height,
        codecs=attrs.get("CODECS", ""),
        name=attrs.get("NAME", ""),
        frame_rate=_float(attrs.get("FRAME-RATE", "0")),
        audio=attrs.get("AUDIO", ""),
    )


def _media_from_attributes(value: str, base_url: str) -> Media:
    attrs = parse_attribute_list(value)
    uri = attrs.get("URI", "")
    return Media(
        type=attrs.get("TYPE", "").upper(),
        group_id=attrs.get("GROUP-ID", ""),
        name=attrs.get("NAME", ""),
        language=attrs.get("LANGUAGE", ""),
        uri=urljoin(base_url, uri) if uri else "",
        default=attrs.get("DEFAULT", "").upper() == "YES",
        autoselect=attrs.get("AUTOSELECT", "").upper() == "YES",
    )


def _key_from_attributes(value: str, base_url: str) -> EncryptionKey | None:
    attrs = parse_attribute_list(value)
    method = attrs.get("METHOD", "NONE").upper()
    if method == "NONE":
        return None
    uri = attrs.get("URI", "")
    return EncryptionKey(
        method=method,
        uri=urljoin(base_url, uri) if uri else "",
        iv=attrs.get("IV", ""),
        keyformat=attrs.get("KEYFORMAT", "identity"),
    )


def _map_from_attributes(value: str, base_url: str) -> InitSection | None:
    attrs = parse_attribute_list(value)
    uri = attrs.get("URI", "")
    if not uri:
        return None
    byte_range = None
    if attrs.get("BYTERANGE"):
        byte_range = parse_byte_range(attrs["BYTERANGE"], 0)
    return InitSection(uri=urljoin(base_url, uri), byterange=byte_range)


def _int(text: str) -> int:
    try:
        return int(float(text))
    except (TypeError, ValueError):
        return 0


def _float(text: str) -> float:
    try:
        return float(text)
    except (TypeError, ValueError):
        return 0.0


# --------------------------------------------------------------------------- #
# Variant selection
# --------------------------------------------------------------------------- #


def select_variant(
    playlist: Playlist, bandwidth: int | None = None, *, height: int | None = None
) -> VariantStream | None:
    """Pick one variant: an exact ``bandwidth`` hint, else the closest *lower*
    bandwidth, else the highest available.

    The hint comes from ``?bandwidth=`` / ``#<n>`` on the master URL — a
    hand-edited address bar is cheaper than a quality picker (gd3 lets users
    pin a feature the same way). ``height`` is the resolution-flavoured
    equivalent, checked first when given.
    """
    variants = playlist.variants
    if not variants:
        return None

    if height is not None:
        exact = [v for v in variants if v.height == height]
        if exact:
            return max(exact, key=lambda v: v.bandwidth)

    if bandwidth is not None:
        exact = [v for v in variants if v.bandwidth == bandwidth]
        if exact:
            return exact[0]
        lower = [v for v in variants if v.bandwidth < bandwidth]
        if lower:
            return max(lower, key=lambda v: v.bandwidth)

    return max(variants, key=lambda v: v.bandwidth)


_ = Any  # keep the typing import meaningful for type checkers
