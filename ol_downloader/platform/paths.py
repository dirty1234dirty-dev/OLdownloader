"""Application paths.

Portable mode: if ``portable.flag`` sits next to the executable, everything is
written under ``./data`` instead of the per-user profile directory. This is the
convention Ghost-Downloader-3 and most Windows downloaders follow, and it makes
the packaged exe usable from a USB stick.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

__all__ = [
    "APP_DIR",
    "DATA_DIR",
    "CACHE_DIR",
    "LOG_DIR",
    "TASKS_FILE",
    "CONFIG_FILE",
    "is_frozen",
    "is_portable",
    "extension_dir",
    "export_extension",
    "sync_exported_extension",
    "set_data_dir",
]


def is_frozen() -> bool:
    """True when running from a PyInstaller/Nuitka bundle."""
    return bool(getattr(sys, "frozen", False))


def _base_dir() -> Path:
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def is_portable() -> bool:
    return (_base_dir() / "portable.flag").exists()


def extension_dir() -> Path:
    """The loadable MV3 extension directory (``extension/chrome``).

    Checked against ``sys._MEIPASS`` first: a bundled build drops its data
    files *inside* the bundle (``_internal/`` for onedir, a temp dir for
    onefile), not next to ``sys.executable``, so a packaged app that looked
    next to itself would show the user an empty folder. Falls back to the
    source tree, which is where an unpacked run finds it.
    """
    bundled = getattr(sys, "_MEIPASS", "")
    if bundled:
        candidate = Path(bundled) / "extension" / "chrome"
        if candidate.is_dir():
            return candidate
    # Package-root relative: works for the source tree AND for the launcher's
    # downloaded bundle (whose .pyc live under <cache>/ol_downloader/...).
    package_root = Path(__file__).resolve().parents[2]
    candidate = package_root / "extension" / "chrome"
    if candidate.is_dir():
        return candidate
    return _base_dir() / "extension" / "chrome"


def export_extension(destination: str | os.PathLike[str]) -> Path:
    """Copy the bundled MV3 extension under ``destination``.

    The extension is *inside* the bundle, so a user who wants to keep it — to
    load it unpacked, or hand it to another machine — has no way to reach the
    originals. This writes a real, self-contained copy they can point
    ``Load unpacked`` at.

    A fixed subfolder (``MFD-extension``) is created rather than
    dumping ``manifest.json`` and friends straight into the chosen directory:
    the picker is most often pointed at ``Downloads`` or a desktop, and a
    downloader should not litter either. Any previous copy at that path is
    replaced so a re-export never merges two versions.

    Returns the directory that now holds ``manifest.json``.
    """
    import shutil

    source = extension_dir()
    if not (source / "manifest.json").is_file():
        raise FileNotFoundError(f"bundled extension not found at {source}")

    target = Path(destination).expanduser() / "MFD-extension"
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(
        source,
        target,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".git"),
    )
    return target


def _tree_digest(root: Path) -> str:
    """Content digest of a directory, independent of timestamps."""
    import hashlib

    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if "__pycache__" in rel or rel.endswith(".pyc"):
            continue
        digest.update(rel.encode("utf-8"))
        digest.update(b"\0")
        try:
            digest.update(path.read_bytes())
        except OSError:
            digest.update(b"?")
        digest.update(b"\0")
    return digest.hexdigest()


def sync_exported_extension(destination: str | os.PathLike[str]) -> Path | None:
    """Refresh ``<destination>/MFD-extension`` when it is out of date.

    Chrome loads an unpacked extension *by path*, and it caches that copy. So
    once a user has exported the extension, every later app update leaves them
    running the old JavaScript until they manually re-export — the exact way a
    fixed bug keeps appearing to be unfixed. Comparing a content digest (not
    timestamps, which a zip/onefile extraction does not preserve) makes the
    refresh idempotent: an already-current copy is left untouched, so Chrome
    does not see a spurious change on every launch.

    Returns the refreshed path, or ``None`` when nothing needed doing. Never
    raises: a read-only destination must not stop the app from starting.
    """
    target = Path(destination).expanduser() / "MFD-extension"
    source = extension_dir()
    if not (source / "manifest.json").is_file():
        return None
    # Only refresh a copy the user already made. Creating one here would litter
    # the profile directory of everyone who never asked for the extension.
    if not target.is_dir():
        return None
    try:
        if _tree_digest(source) == _tree_digest(target):
            return None
        return export_extension(destination)
    except (OSError, FileNotFoundError):
        return None


def _default_data_dir() -> Path:
    if is_portable():
        return _base_dir() / "data"
    if hasattr(sys, "getandroidapilevel"):  # Android (Chaquopy-style)
        return Path(os.environ.get("ANDROID_DATA_DIR", "/data/data/com.oldownloader/files"))
    if sys.platform.startswith("win"):
        appdata = os.environ.get("APPDATA") or str(Path.home())
        return Path(appdata) / "MultiFunctionDownloader"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "MultiFunctionDownloader"
    xdg = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(xdg) / "oldownloader"


_DATA_DIR = _default_data_dir()


def set_data_dir(path: str | os.PathLike[str]) -> None:
    """Override the data directory (tests, ``--data-dir`` CLI flag)."""
    global _DATA_DIR, DATA_DIR, CACHE_DIR, LOG_DIR, TASKS_FILE, CONFIG_FILE
    _DATA_DIR = Path(path)
    DATA_DIR = _DATA_DIR
    CACHE_DIR = _DATA_DIR / "cache"
    LOG_DIR = _DATA_DIR / "logs"
    TASKS_FILE = _DATA_DIR / "tasks.jsonl"
    CONFIG_FILE = _DATA_DIR / "config.json"
    for d in (DATA_DIR, CACHE_DIR, LOG_DIR):
        d.mkdir(parents=True, exist_ok=True)


APP_DIR = _base_dir()
DATA_DIR = _DATA_DIR
CACHE_DIR = DATA_DIR / "cache"
LOG_DIR = DATA_DIR / "logs"
TASKS_FILE = DATA_DIR / "tasks.jsonl"
CONFIG_FILE = DATA_DIR / "config.json"

for _d in (DATA_DIR, CACHE_DIR, LOG_DIR):
    try:
        _d.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
