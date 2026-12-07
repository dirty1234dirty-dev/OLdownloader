"""Locate an ``ffmpeg`` binary.

Merging a video-only stream with its audio-only counterpart is the one job
the engine cannot do itself, and it is exactly the job current YouTube makes
unavoidable (there is no muxed progressive rendition any more). So the Windows
build ships an ffmpeg binary, and this module is the single place that decides
which one to use:

1. ``ffmpeg_path`` from Settings, when the user points at their own build;
2. the one bundled with the app (``<bundle>/ffmpeg/ffmpeg.exe``);
3. whatever is on ``PATH``.

Returning ``""`` means "no ffmpeg": callers must degrade to the merge-less
result rather than fail, because a video-only download is still a download.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

__all__ = ["ffmpeg_path", "has_ffmpeg"]


def _exe_name() -> str:
    return "ffmpeg.exe" if os.name == "nt" else "ffmpeg"


def _bundled() -> str:
    """The binary shipped inside the bundle, if this build carries one."""
    name = _exe_name()
    roots: list[Path] = []
    # ``_MEIPASS`` is the ``_internal`` directory for an onedir build and the
    # temporary extraction dir for a onefile build — the only two places the
    # data actually lands.
    meipass = getattr(sys, "_MEIPASS", "")
    if meipass:
        roots.append(Path(meipass))
    roots.append(Path(sys.executable).resolve().parent)
    # A source checkout: ``build/ffmpeg/ffmpeg.exe`` (what the build script
    # populates), so a developer run merges too.
    roots.append(Path(__file__).resolve().parents[2] / "build")
    for root in roots:
        candidate = root / "ffmpeg" / name
        if candidate.is_file():
            return str(candidate)
    return ""


def ffmpeg_path() -> str:
    """Best available ffmpeg, or ``""``."""
    from ..core.config.cfg import config  # local: keeps import order cheap

    configured = str(config.get("ffmpeg_path") or "").strip()
    if configured and Path(configured).is_file():
        return configured
    return _bundled() or (shutil.which("ffmpeg") or "")


def has_ffmpeg() -> bool:
    return bool(ffmpeg_path())
