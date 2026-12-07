#!/usr/bin/env python3
"""Build the Multi-Function-Downloader launcher (loader) exe.

    python build/build_launcher.py            # single dist-launcher/Multi-Function-Downloader.exe

Produces the small exe that ships to users. It contains NO application code:
on first run it verifies the card key and downloads the encrypted bundle from
Cloudflare R2 (via the Worker), then loads the app. Build the bundle itself
with ``build/build_bundle.py`` and upload it per ``deploy/cloudflare/README.md``.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

BUILD = Path(__file__).resolve().parent
ROOT = BUILD.parent
DIST = ROOT / "dist-launcher"
WORK = BUILD / "pyinstaller-work-launcher"
SPEC = BUILD / "ol_launcher.spec"

sys.path.insert(0, str(BUILD))
sys.path.insert(0, str(ROOT))


def _prepare_core() -> Path | None:
    """Ensure ``_liccore.pyd`` exists and is present as ``oldl_boot/_liccore.pyd``."""
    import build_windows as bw

    pyd = bw.build_liccore()
    if pyd is None or not pyd.is_file():
        print("[warn] native license core unavailable; launcher verification "
              "falls back to the pure-Python core if present")
        return None
    target = ROOT / "oldl_boot" / "_liccore.pyd"
    shutil.copy2(pyd, target)
    print(f"[ok] {target.relative_to(ROOT)}")
    return target


def main(argv: list[str]) -> int:
    onefile = "--onefile" in argv or os.environ.get("OLDL_LAUNCHER_ONEFILE", "1") == "1"

    import build_windows as bw

    code = bw.generate_assets()
    if code:
        return code
    _prepare_core()

    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--distpath", str(DIST),
        "--workpath", str(WORK),
        str(SPEC),
    ]
    env = dict(os.environ)
    env["OLDL_LAUNCHER_ONEFILE"] = "1" if onefile else "0"
    print("[run ] " + " ".join(cmd) + ("" if not onefile else "  (onefile)"))
    proc = subprocess.run(cmd, cwd=str(ROOT), env=env)
    if proc.returncode != 0:
        return proc.returncode
    exe = DIST / "Multi-Function-Downloader.exe" if onefile else DIST / "Multi-Function-Downloader" / "Multi-Function-Downloader.exe"
    print(f"[done] {exe}" if exe.is_file() else f"[done] {DIST}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
