# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the Multi-Function-Downloader LAUNCHER (loader) build.

Unlike ``ol_downloader.spec`` this deliberately excludes the whole
``ol_downloader`` package: the application is downloaded, decrypted and loaded
at runtime from the bundle. What ships here is only the launcher (``oldl_boot``)
plus the runtime it needs: PySide6, cryptography, and the native license core
(``_liccore.pyd``, mapped into ``oldl_boot``).

    python build/build_launcher.py            # onedir → dist/Multi-Function-Downloader/
    python build/build_launcher.py --onefile  # single dist/Multi-Function-Downloader.exe
"""

import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_all

BUILD = Path(SPECPATH).resolve()
ROOT = BUILD.parent

ONEFILE = os.environ.get("OLDL_LAUNCHER_ONEFILE", "1") == "1"


def _collect(name: str):
    try:
        return collect_all(name)
    except Exception:  # noqa: BLE001 - optional
        return [], [], []


# Only cryptography is collected eagerly; PySide6 is left to PyInstaller's own
# hook so it bundles just the widgets the launcher imports (collecting it all
# drags in WebEngine/Pdf and triples the exe).
cry_datas, cry_binaries, cry_hidden = _collect("cryptography")

ICON = BUILD / "ol_downloader.ico"
VERSION_FILE = BUILD / "version_info.txt"

#: The native verification core, shipped as ``oldl_boot/_liccore.pyd`` so the
#: launcher can verify license responses before the app exists.
_liccore = ROOT / "ol_downloader" / "platform" / "_liccore.pyd"
binaries = list(cry_binaries)
if _liccore.is_file():
    binaries.append((str(_liccore), "oldl_boot"))

a = Analysis(
    [str(BUILD / "entry_launcher.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=list(cry_datas),
    hiddenimports=["cryptography.hazmat.primitives.ciphers.aead"] + cry_hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # The whole point: no application code in the launcher.
    excludes=["ol_downloader", "tkinter",
              "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets",
              "PySide6.QtPdf", "PySide6.QtMultimedia", "PySide6.Qt3DCore"],
    noarchive=False,
)

pyz = PYZ(a.pure)

kwargs = dict(
    name="Multi-Function-Downloader",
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
    EXE(pyz, a.scripts, a.binaries, a.datas, [], exclude_binaries=False, **kwargs)
else:
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, **kwargs)
    COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="Multi-Function-Downloader")
