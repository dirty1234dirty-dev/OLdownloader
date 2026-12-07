"""Launcher configuration and paths.

Everything the launcher needs before the real application is downloaded:
where the card-key server lives, where the bundle Worker lives, and where the
decrypted application is cached.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

__all__ = [
    "LICENSE_SERVER",
    "BUNDLE_VERSION",
    "data_dir",
    "cache_dir",
    "load_state",
    "save_state",
]

#: Card-key / license server — also serves the encrypted application bundle
#: (``POST /api/oldl/bundle`` after the key, ``GET /api/oldl/bundle`` for the file).
LICENSE_SERVER = "https://olithm.eu.cc"

#: Must match the bundle the server serves. Bumping it changes the cache
#: directory (``data_dir()/bundle/<version>``), which is what forces an existing
#: installation to download the new bundle instead of reusing the cached one.
#: 2 = 2026-11-02 rebuild (licence requests now send a browser User-Agent so
#: Cloudflare's Browser Integrity Check no longer answers 403 error code 1010).
BUNDLE_VERSION = "2"


def data_dir() -> Path:
    """Same per-user directory the application uses (so HWID/salt line up)."""
    if os.name == "nt":
        root = os.environ.get("APPDATA") or str(Path.home())
        return Path(root) / "MultiFunctionDownloader"
    if os.uname().sysname == "Darwin":  # pragma: no cover - macOS
        return Path.home() / "Library" / "Application Support" / "Multi-Function Downloader"
    xdg = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(xdg) / "oldownloader"


def cache_dir() -> Path:
    return data_dir() / "bundle" / BUNDLE_VERSION


def load_state() -> dict:
    path = data_dir() / "launcher.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(state: dict) -> None:
    path = data_dir() / "launcher.json"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass
