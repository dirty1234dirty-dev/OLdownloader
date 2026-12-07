# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the Multi-Function-Downloader Windows build.

Run it through the wrapper, which generates the assets this spec expects::

    python build/build_windows.py            # assets + PyInstaller
    python build/build_windows.py --check    # validate without building

Layout notes:

* **onedir** by default: a Qt app pays the onefile unpack tax on *every*
  launch, and the platform-plugin DLLs are happier next to the exe.
  Pass ``--onefile`` to ``build/build_windows.py`` (or set ``OLDL_ONEFILE=1``)
  to emit a single self-contained ``dist/Multi-Function-Downloader.exe`` instead — useful
  for handing the app to someone else, at the cost of a slower first launch.
* **windowed** (``console=False``): the GUI is the product; the CLI is a
  separate code path that PyInstaller does not bundle unless asked.
* ``aiohttp`` is collected in full (it ships optional C accelerators that
  static analysis can miss), and ``cryptography`` is collected *if present* —
  it is an optional dependency for HLS AES-128 decryption, so a machine
  without it must still build.
* ``yt_dlp`` is collected in full when installed; it is what makes YouTube and
  the other manifest-backed hosts work out of the box
  instead of degrading to the generic extractor. Absent from the build host,
  the collection silently produces nothing.
"""

import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_all

BUILD = Path(SPECPATH).resolve()
ROOT = BUILD.parent

# Driven by ``build/build_windows.py --onefile``.
ONEFILE = os.environ.get("OLDL_ONEFILE", "") == "1"
# ``build/build_windows.py --free`` swaps in the free-edition entry script and
# renames the artifact so it is not confused with the commercial build.
ENTRY = os.environ.get("OLDL_ENTRY", "") or str(BUILD / "entry.py")
APP_NAME = os.environ.get("OLDL_NAME", "") or "Multi-Function-Downloader"


def _collect(name: str) -> tuple[list, list, list]:
    """``collect_all`` that degrades to nothing when a package is absent."""
    try:
        return collect_all(name)
    except Exception:  # noqa: BLE001 - optional dependency
        return [], [], []


def _extension() -> list:
    """Ship the browser extension so a packaged app can hand it to the user.

    Whole-directory data: the extension is a folder Chrome loads as a unit,
    and ``ol_downloader.platform.paths.extension_dir`` looks for it under
    ``extension/chrome`` in the bundle.

    Tool scratch directories are pruned: a security scanner writes
    ``.mimosa/`` inside the extension folder, and shipping those records would
    bloat the exe with files Chrome does not need and a user should not get.
    """
    ext = ROOT / "extension"
    if not ext.is_dir():
        return []
    scratch = {".mimosa", "__pycache__", ".git"}
    kept = [
        str(path)
        for path in ext.rglob("*")
        if path.is_file() and not (scratch & set(path.relative_to(ext).parts))
    ]
    datas = [(path, str(Path("extension") / Path(path).relative_to(ext).parent))
             for path in kept]
    return datas


def _ffmpeg() -> list:
    """Ship the static ffmpeg the merge step needs.

    ``build/build_windows.py`` stages it as ``build/ffmpeg/ffmpeg.exe`` (from
    the imageio-ffmpeg wheel — a prebuilt static binary). ``ol_downloader.platform.ffmpeg``
    looks for it under ``ffmpeg/`` in the bundle.
    """
    exe = BUILD / "ffmpeg" / "ffmpeg.exe"
    if exe.is_file():
        return [(str(exe), "ffmpeg")]
    return []


aio_datas, aio_binaries, aio_hidden = collect_all("aiohttp")
cry_datas, cry_binaries, cry_hidden = _collect("cryptography")
yt_datas, yt_binaries, yt_hidden = _collect("yt_dlp")
cffi_datas, cffi_binaries, cffi_hidden = _collect("curl_cffi")


def _cffi_libs() -> list:
    """curl_cffi 的原生 DLL 放在 site-packages/curl_cffi.libs（delvewheel 佈局），
    collect_all 不一定會收進去，這裡明確帶上。"""
    try:
        import curl_cffi
    except Exception:
        return []
    libs = Path(curl_cffi.__file__).parent.parent / "curl_cffi.libs"
    if libs.is_dir():
        return [(str(f), ".") for f in libs.iterdir() if f.is_file()]
    return []

ICON = BUILD / "ol_downloader.ico"
VERSION_FILE = BUILD / "version_info.txt"

a = Analysis(
    [ENTRY],
    pathex=[str(ROOT)],
    binaries=aio_binaries + cry_binaries + yt_binaries + cffi_binaries + _cffi_libs(),
    datas=aio_datas + cry_datas + yt_datas + cffi_datas + _extension() + _ffmpeg(),
    # QtSvg is imported lazily inside a try/except in theme.py — name it so
    # the SVG icon engine is bundled even though static analysis alone might
    # treat it as optional.
    hiddenimports=["PySide6.QtSvg"] + aio_hidden + cry_hidden + yt_hidden + cffi_hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter"],
    noarchive=False,
)

pyz = PYZ(a.pure)

_exe_kwargs = dict(
    name=APP_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=str(ICON) if ICON.is_file() else None,
    version=str(VERSION_FILE) if VERSION_FILE.is_file() else None,
)

if ONEFILE:
    # One self-contained exe: the bootloader unpacks to %TEMP% on launch.
    EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.datas,
        [],
        exclude_binaries=False,
        **_exe_kwargs,
    )
else:
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        **_exe_kwargs,
    )

    COLLECT(
        exe,
        a.binaries,
        a.datas,
        strip=False,
        upx=False,
        name=APP_NAME,
    )
