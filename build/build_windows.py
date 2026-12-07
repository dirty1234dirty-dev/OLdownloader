#!/usr/bin/env python3
"""Windows build driver: generate assets, validate the tree, run PyInstaller.

    python build/build_windows.py            # assets + PyInstaller → dist/
    python build/build_windows.py --check    # validate only (exit 0/1)
    python build/build_windows.py --assets-only

Why generate the assets here instead of committing binaries:

* **the .ico must match the app icon**, and the app icon is drawn from the
  same embedded SVG the toolbar uses (``theme`` → ``_ICONS["app"]``). A
  committed .ico silently rots the first time the glyph is edited;
* **the version resource must match ``ol_downloader.__version__``**, which is
  one edit away from being wrong in a hand-maintained ``.rc`` file.

``--check`` is the pre-flight: it proves PySide6/PyInstaller are present, the
spec still points at files that exist, the generated icon and version resource
parse, the bundled browser extension is present and loadable, pyflakes is
clean, and the seven test modules are all there — without paying for a full
build.
"""

from __future__ import annotations

import argparse
import ast
import os
import shutil
import struct
import subprocess
import sys
import sysconfig
from pathlib import Path
from typing import Callable

BUILD = Path(__file__).resolve().parent
ROOT = BUILD.parent

SPEC = BUILD / "ol_downloader.spec"
ENTRY = BUILD / "entry.py"
ICON = BUILD / "ol_downloader.ico"
VERSION_FILE = BUILD / "version_info.txt"
FFMPEG = BUILD / "ffmpeg"
DIST = ROOT / "dist"
WORK = BUILD / "pyinstaller-work"

# ``python build/build_windows.py`` puts build/ first on sys.path, not the
# repo root, so ``import ol_downloader`` needs the root added explicitly.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

#: The exe icon is accent-filled rather than theme-tinted: it has to read on
#: both a light taskbar and a dark one, so it may not follow the palette.
ICON_TINT = "#005fb8"
ICON_SIZES = (16, 24, 32, 48, 64, 128, 256)

TEST_FILES = (
    "test_engine.py",
    "test_extract.py",
    "test_m3u8.py",
    "test_cli.py",
    "test_server.py",
    "test_extension.py",
    "test_ui_headless.py",
    "test_license.py",
)

VERSION_TEMPLATE = """VSVersionInfo(
  ffi=FixedFileInfo(
    filevers=({major}, {minor}, {patch}, 0),
    prodvers=({major}, {minor}, {patch}, 0),
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0),
  ),
  kids=[
    StringFileInfo([
      StringTable(
        '040904B0',
        [
          StringStruct('CompanyName', 'Orbit Logic'),
          StringStruct('FileDescription', 'Multi-Function-Downloader download manager'),
          StringStruct('FileVersion', '{version}.0'),
          StringStruct('InternalName', 'Multi-Function-Downloader'),
          StringStruct('LegalCopyright', 'Copyright (C) 2026 Orbit Logic'),
          StringStruct('OriginalFilename', 'Multi-Function-Downloader.exe'),
          StringStruct('ProductName', 'Multi-Function-Downloader'),
          StringStruct('ProductVersion', '{version}.0'),
        ]
      )
    ]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])]),
  ]
)
"""


# --------------------------------------------------------------------------- #
# Assets
# --------------------------------------------------------------------------- #


def headless_app():
    """A ``QApplication`` that never touches a real display."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        app = QApplication([sys.argv[0]])
    return app


def _png_bytes(size: int) -> bytes:
    """Render the app glyph at ``size`` and encode it as PNG."""
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtGui import QImage

    from ol_downloader.ui import theme

    # ``theme`` caches one QIcon per (name, tint) regardless of size, so the
    # cache must go or every frame would reuse the first size rendered.
    theme._ICON_CACHE.clear()  # noqa: SLF001 - build script, private by design
    glyph = theme.icon("app", color=ICON_TINT, size=size)
    pixmap = glyph.pixmap(size, size)
    image = pixmap.toImage().convertToFormat(QImage.Format.Format_ARGB32)
    if image.width() != size or image.height() != size:
        image = image.scaled(size, size)
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buffer, "PNG"):
        raise RuntimeError(f"could not encode the {size}px icon as PNG")
    return bytes(buffer.data())


def write_ico(path: Path, sizes: tuple[int, ...] = ICON_SIZES) -> Path:
    """Write a multi-size ICO made of PNG frames (Vista+ accepts PNG payloads)."""
    headless_app()
    frames: list[tuple[int, bytes]] = [(size, _png_bytes(size)) for size in sizes]

    header = struct.pack("<HHH", 0, 1, len(frames))
    offset = 6 + 16 * len(frames)
    entries = []
    for size, payload in frames:
        dimension = 0 if size >= 256 else size
        entries.append(
            struct.pack(
                "<BBBBHHII", dimension, dimension, 0, 0, 1, 32, len(payload), offset
            )
        )
        offset += len(payload)
    path.write_bytes(header + b"".join(entries) + b"".join(p for _s, p in frames))
    return path


def validate_ico(path: Path) -> int:
    """Parse the ICO back; returns the frame count (raises on corruption)."""
    data = path.read_bytes()
    reserved, image_type, count = struct.unpack_from("<HHH", data, 0)
    if reserved != 0 or image_type != 1 or count < 1:
        raise ValueError(f"{path.name}: not an ICO (reserved={reserved}, type={image_type})")
    for index in range(count):
        base = 6 + 16 * index
        _w, _h, _cc, _res, _planes, _bpp, size, offset = struct.unpack_from(
            "<BBBBHHII", data, base
        )
        if offset + size > len(data):
            raise ValueError(f"{path.name}: frame {index} runs past EOF")
        if data[offset: offset + 8] != b"\x89PNG\r\n\x1a\n":
            raise ValueError(f"{path.name}: frame {index} is not a PNG")
    return int(count)


def version_text() -> str:
    from ol_downloader import __version__

    major, minor, patch = (list(map(int, str(__version__).split("."))) + [0, 0, 0])[:3]
    return VERSION_TEMPLATE.format(
        major=major, minor=minor, patch=patch, version=str(__version__)
    )


def write_version_file(path: Path) -> Path:
    text = version_text()
    ast.parse(text)  # PyInstaller evaluates this as Python — prove it parses
    path.write_text(text, encoding="utf-8")
    return path


def write_ffmpeg() -> Path | None:
    """Stage the static ffmpeg the spec bundles under ``ffmpeg/``.

    Copied (not referenced in place) so the build asset is a stable
    ``build/ffmpeg/ffmpeg.exe`` that the spec can name and ``ffmpeg_path()``
    finds during a source run. Skipped with a warning when imageio-ffmpeg is
    absent — the app still builds, it just cannot merge YouTube video+audio.
    """
    target = FFMPEG / "ffmpeg.exe"
    try:
        import imageio_ffmpeg
    except ImportError:
        print("[warn] imageio-ffmpeg not installed; no ffmpeg will be bundled")
        return target if target.is_file() else None
    source = Path(imageio_ffmpeg.get_ffmpeg_exe())
    if not source.is_file():
        raise FileNotFoundError(source)
    FFMPEG.mkdir(parents=True, exist_ok=True)
    if not target.is_file() or target.stat().st_size != source.stat().st_size:
        shutil.copy2(source, target)
    return target


def generate_assets() -> int:
    try:
        write_version_file(VERSION_FILE)
        write_ico(ICON)
        ffmpeg = write_ffmpeg()
    except Exception as exc:  # noqa: BLE001 - report, never traceback at the user
        print(f"[FAIL] assets: {exc}")
        return 1
    print(f"[ok] {ICON.relative_to(ROOT)} ({len(ICON_SIZES)} frames)")
    print(f"[ok] {VERSION_FILE.relative_to(ROOT)}")
    if ffmpeg is not None and ffmpeg.is_file():
        size = ffmpeg.stat().st_size / 1024 / 1024
        print(f"[ok] {ffmpeg.relative_to(ROOT)} ({size:.1f} MB)")
    return 0


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #


def _check(label: str, fn: Callable[[], str]) -> bool:
    try:
        detail = fn() or "ok"
    except Exception as exc:  # noqa: BLE001
        print(f"[FAIL] {label}: {exc}")
        return False
    print(f"[ok]   {label}: {detail}")
    return True


def _module_version(name: str) -> str:
    module = __import__(name)
    return str(getattr(module, "__version__", "?"))


def _check_yt_dlp() -> str:
    """yt-dlp is embedded, so a build host without it ships a broken YouTube."""
    import yt_dlp

    version = getattr(getattr(yt_dlp, "version", None), "__version__", "")
    if not version:
        raise ValueError("yt_dlp.version.__version__ is missing")
    return f"{version} (embedded)"


def _check_ffmpeg() -> str:
    """The merge step needs a binary; the build stages one from this wheel."""
    import imageio_ffmpeg

    exe = Path(imageio_ffmpeg.get_ffmpeg_exe())
    if not exe.is_file():
        raise FileNotFoundError(exe)
    return f"{exe.name} ({exe.stat().st_size / 1024 / 1024:.1f} MB, bundled)"


def _check_spec() -> str:
    text = SPEC.read_text(encoding="utf-8")
    if "entry.py" not in text:
        raise ValueError("spec no longer references entry.py")
    ast.parse(text)
    if not ENTRY.is_file():
        raise ValueError(f"missing {ENTRY.relative_to(ROOT)}")
    return f"{SPEC.relative_to(ROOT)} parses, entry.py present"


def _check_pyflakes() -> str:
    proc = subprocess.run(
        [sys.executable, "-m", "pyflakes", "ol_downloader"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=180,
    )
    if proc.returncode != 0:
        raise ValueError(proc.stdout.strip() or proc.stderr.strip() or "pyflakes failed")
    return "ol_downloader/ is clean"


def _check_tests() -> str:
    missing = [name for name in TEST_FILES if not (ROOT / "tests" / name).is_file()]
    if missing:
        raise ValueError(f"missing {', '.join(missing)}")
    return f"{len(TEST_FILES)} test modules present"


def _check_dispatch() -> str:
    from ol_downloader.__main__ import _wants_gui

    assert _wants_gui([])
    assert _wants_gui(["--data-dir", "x"])
    assert _wants_gui(["--data-dir=x"])
    assert not _wants_gui(["list"])
    assert not _wants_gui(["--help"])
    return "GUI/CLI dispatch rules hold"


def _check_icons() -> str:
    if not ICON.is_file():
        raise ValueError("icon missing — run --assets-only first")
    frames = validate_ico(ICON)
    return f"{frames} PNG frames"


def _check_version_file() -> str:
    if not VERSION_FILE.is_file():
        raise ValueError("version resource missing — run --assets-only first")
    ast.parse(VERSION_FILE.read_text(encoding="utf-8"))
    return "parses as the Python structure PyInstaller expects"


def _check_ui_imports() -> str:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    headless_app()
    from ol_downloader.ui import run_app
    from ol_downloader.ui.window import MainWindow

    return f"{MainWindow.__name__} + {run_app.__name__} import offscreen"


def _check_extension() -> str:
    """The extension ships inside the bundle, so the build must not miss it."""
    import json

    ext = ROOT / "extension" / "chrome"
    manifest = ext / "manifest.json"
    if not manifest.is_file():
        raise ValueError(f"missing {manifest.relative_to(ROOT)}")
    data = json.loads(manifest.read_text(encoding="utf-8"))
    if data.get("manifest_version") != 3:
        raise ValueError("extension manifest is not MV3")
    for key in ("background", "action", "content_scripts"):
        if key not in data:
            raise ValueError(f"extension manifest has no {key}")
    locales = sorted(p for p in (ext / "_locales").iterdir() if p.is_dir())
    if len(locales) < 2:
        raise ValueError("expected more than one locale")
    counts = {
        len(json.loads((p / "messages.json").read_text(encoding="utf-8")))
        for p in locales
    }
    if len(counts) != 1:
        raise ValueError(f"locales disagree on key count: {sorted(counts)}")

    # Every file the manifest names must exist, or Chrome refuses the whole
    # extension at load time — and the packaged app is the first place a user
    # would discover that, with no source tree to compare against.
    referenced: set[str] = set()
    for block in data.get("content_scripts", []):
        referenced.update(block.get("js", []))
        referenced.update(block.get("css", []))
    for block in data.get("web_accessible_resources", []):
        referenced.update(block.get("resources", []))
    referenced.add(data["background"]["service_worker"])
    referenced.add(data["action"]["default_popup"])
    referenced.update(data.get("icons", {}).values())
    referenced.update(data["action"].get("default_icon", {}).values())
    missing = sorted(name for name in referenced if not (ext / name).is_file())
    if missing:
        raise ValueError(f"manifest references missing files: {missing}")

    return f"MV3, {len(locales)} locales x {counts.pop()} messages, {len(referenced)} files"


def check() -> int:
    """Pre-flight validation. Returns 0 when everything a build needs is true."""
    results = [
        _check("python", lambda: sys.version.split()[0]),
        _check("PySide6", lambda: _module_version("PySide6")),
        _check("PyInstaller", lambda: _module_version("PyInstaller")),
        _check("yt-dlp", _check_yt_dlp),
        _check("ffmpeg", _check_ffmpeg),
        _check("spec", _check_spec),
        _check("icon", _check_icons),
        _check("version resource", _check_version_file),
        _check("extension", _check_extension),
        _check("dispatch", _check_dispatch),
        _check("ui imports", _check_ui_imports),
        _check("pyflakes", _check_pyflakes),
        _check("tests", _check_tests),
    ]
    passed = sum(results)
    print(f"\n{passed}/{len(results)} checks passed")
    return 0 if all(results) else 1


# --------------------------------------------------------------------------- #
# Build
# --------------------------------------------------------------------------- #


def build_liccore() -> Path | None:
    """Compile the license core to a native ``_liccore.pyd`` (Windows + gcc).

    The verification key and the HMAC check then ship as a compiled extension
    instead of readable bytecode. Skips cleanly (with a warning) when gcc is
    absent — the build still works, it just stays pure Python.
    """
    if os.name != "nt":
        return None
    src = BUILD / "liccore" / "_liccore.c"
    target = ROOT / "ol_downloader" / "platform" / "_liccore.pyd"
    if not src.is_file():
        print(f"[warn] {src.relative_to(ROOT)} missing; license core stays pure Python")
        return None
    if target.is_file() and target.stat().st_mtime >= src.stat().st_mtime:
        print(f"[ok] {target.relative_to(ROOT)} (up to date)")
        return target
    gcc = shutil.which("gcc")
    if gcc is None:
        print("[warn] gcc not found; license core stays pure Python")
        return None
    include = sysconfig.get_paths()["include"]
    libs = str(Path(sys.base_prefix) / "libs")
    libname = f"python{sys.version_info.major}{sys.version_info.minor}"
    cmd = [
        gcc, "-shared", "-O2",
        "-I", include,
        "-o", str(target),
        str(src),
        "-L", libs, f"-l{libname}", "-lbcrypt",
    ]
    print("[run ] gcc _liccore.c -> " + target.relative_to(ROOT).as_posix())
    proc = subprocess.run(
        cmd, cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        encoding="utf-8", errors="replace",
    )
    if proc.returncode != 0 or not target.is_file():
        print(proc.stdout or "")
        print("[warn] license-core compile failed; stays pure Python")
        return None
    print(f"[ok] {target.relative_to(ROOT)} ({target.stat().st_size} bytes)")
    return target


def build(*, onefile: bool = False, free: bool = False) -> int:
    code = generate_assets()
    if code:
        return code
    # The free build carries no card key: skip compiling the native core and
    # hide the readable pure-Python core so neither the key nor the check ships.
    if not free:
        build_liccore()
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--distpath",
        str(DIST),
        "--workpath",
        str(WORK),
        str(SPEC),
    ]
    env = dict(os.environ)
    env["OLDL_ONEFILE"] = "1" if onefile else "0"
    name = "Multi-Function-Downloader"
    if free:
        env["OLDL_ENTRY"] = str(BUILD / "entry_free.py")
        name = "Multi-Function-Downloader-Free"
        env["OLDL_NAME"] = name
    print("[run ] " + " ".join(cmd)
          + ("  (onefile)" if onefile else "")
          + ("  (free edition)" if free else ""))

    # Hide the pure-Python core while PyInstaller runs so the commercial build
    # bundles the compiled .pyd, not the readable source (which holds the HMAC
    # key). The free build hides it too — it never reaches the gate, and the key
    # has no business being in a key-free binary. Restored afterwards.
    pure = ROOT / "ol_downloader" / "platform" / "_liccore.py"
    pyd = ROOT / "ol_downloader" / "platform" / "_liccore.pyd"
    hidden = pure.with_name("_liccore.py.native-hide")
    moved = False
    if pure.is_file() and (free or pyd.is_file()):
        pure.replace(hidden)
        moved = True
    try:
        proc = subprocess.run(cmd, cwd=str(ROOT), env=env)
    finally:
        if moved:
            hidden.replace(pure)
    if proc.returncode != 0:
        return proc.returncode
    exe = (DIST / f"{name}.exe" if onefile
           else DIST / name / f"{name}.exe")
    print(f"[done] {exe}" if exe.is_file() else f"[done] dist/ (looked for {exe})")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build Multi-Function-Downloader for Windows")
    parser.add_argument("--check", action="store_true", help="validate and exit")
    parser.add_argument(
        "--assets-only", action="store_true", help="generate .ico + version file"
    )
    parser.add_argument(
        "--onefile",
        action="store_true",
        help="emit a single dist/Multi-Function-Downloader.exe instead of an onedir bundle",
    )
    parser.add_argument(
        "--free",
        action="store_true",
        help="build the free/community edition (card-key gate compiled out)",
    )
    args = parser.parse_args(argv)
    if args.check:
        return check()
    if args.assets_only:
        return generate_assets()
    return build(onefile=args.onefile, free=args.free)


if __name__ == "__main__":
    raise SystemExit(main())
