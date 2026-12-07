"""Naming rules.

Ported idea from Bili23-Downloader: the *rendered* name is snapshotted when the
task is created, so later edits to the template never rename a file that is
already on disk.
"""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass
from typing import Any, Mapping
from urllib.parse import unquote, urlparse

__all__ = [
    "NameRule",
    "render_name",
    "sanitize_name",
    "guess_file_name",
    "category_for_extension",
]

#: Windows/macOS folder names — must survive the same ``_ILLEGAL`` sweep as
#: filenames, so the lookups here are all plain ASCII.
_EXTENSION_CATEGORIES: dict[str, str] = {
    # video
    "mp4": "Video", "m4v": "Video", "mkv": "Video", "webm": "Video",
    "avi": "Video", "mov": "Video", "flv": "Video", "wmv": "Video",
    "mpg": "Video", "mpeg": "Video", "ts": "Video", "m2ts": "Video",
    "3gp": "Video", "ogv": "Video", "vob": "Video", "rm": "Video",
    "rmvb": "Video", "m3u8": "Video", "mpd": "Video",
    # audio
    "mp3": "Audio", "m4a": "Audio", "aac": "Audio", "flac": "Audio",
    "ogg": "Audio", "opus": "Audio", "wav": "Audio", "wma": "Audio",
    "ape": "Audio", "alac": "Audio", "ac3": "Audio", "amr": "Audio",
    # archives
    "zip": "Archive", "rar": "Archive", "7z": "Archive", "tar": "Archive",
    "gz": "Archive", "bz2": "Archive", "xz": "Archive", "zst": "Archive",
    # images
    "jpg": "Image", "jpeg": "Image", "png": "Image", "gif": "Image",
    "webp": "Image", "svg": "Image", "bmp": "Image", "tif": "Image",
    "tiff": "Image", "heic": "Image", "avif": "Image", "ico": "Image",
    # documents
    "pdf": "Document", "epub": "Document", "doc": "Document",
    "docx": "Document", "xls": "Document", "xlsx": "Document",
    "ppt": "Document", "pptx": "Document", "txt": "Document",
    "csv": "Document", "md": "Document", "srt": "Document",
    "ass": "Document", "vtt": "Document",
}


def category_for_extension(ext: str) -> str:
    """``"mp4"`` → ``"Video"``; anything unrecognised → ``"Other"``.

    Mirrors IDM/Free Download Manager's "group by type" folders without
    hard-coding a single language: the folder names are deliberately the same
    in every UI locale, because renaming them after files are already filed
    there would strand the earlier downloads.
    """
    return _EXTENSION_CATEGORIES.get(ext.lower().lstrip("."), "Other")

#: Characters Windows, macOS and Linux all reject in a filename.
_ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def sanitize_name(name: str, *, replacement: str = "_", max_len: int = 200) -> str:
    """Make ``name`` safe on every supported filesystem."""
    name = _ILLEGAL.sub(replacement, name)
    name = name.strip(" .")
    if not name:
        name = "untitled"
    stem, dot, ext = name.rpartition(".")
    if dot and stem.upper() in _RESERVED:
        name = replacement + name
    if len(name) > max_len:
        root, dot, ext = name.rpartition(".")
        if dot and len(ext) <= 12:
            name = root[: max_len - len(ext) - 1] + "." + ext
        else:
            name = name[:max_len]
    return name


@dataclass(frozen=True, slots=True)
class NameRule:
    """Template used to derive the on-disk name.

    ``template`` supports ``{title}``, ``{ext}``, ``{id}``, ``{index}``,
    ``{date}`` and ``{ extractor }``.
    """

    template: str = "{title}.{ext}"

    def render(self, context: Mapping[str, Any]) -> str:
        return render_name(self.template, context)


def render_name(template: str, context: Mapping[str, Any]) -> str:
    """Render a template, tolerating missing keys (unlike ``str.format``)."""
    values = {k: ("" if v is None else str(v)) for k, v in context.items()}
    values.setdefault("date", time.strftime("%Y%m%d"))
    try:
        rendered = template.format(**values)
    except (KeyError, IndexError, ValueError):
        rendered = template
    # ``{title}`` may itself contain an extension; avoid ``foo.mp4.mp4``.
    if rendered.count(".") > 1 and values.get("ext"):
        tail = "." + values["ext"]
        if rendered.endswith(tail + tail):
            rendered = rendered[: -len(tail)]
    return sanitize_name(rendered)


def guess_file_name(url: str, content_disposition: str = "") -> str:
    """Best-effort filename from ``Content-Disposition`` then the URL path."""
    if content_disposition:
        match = re.search(
            r"filename\*\s*=\s*UTF-8''([^;]+)|filename\s*=\s*\"?([^\";]+)\"?",
            content_disposition,
            re.IGNORECASE,
        )
        if match:
            raw = match.group(1) or match.group(2) or ""
            candidate = unquote(raw.strip())
            if candidate:
                return sanitize_name(candidate)

    path = unquote(urlparse(url).path)
    name = os.path.basename(path)
    if name and name not in (".", "/"):
        return sanitize_name(name)
    return "download"
