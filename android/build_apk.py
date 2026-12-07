#!/usr/bin/env python3
"""Build OLdownloader.apk without Gradle, Maven or any third-party module.

Pipeline (all tools are the ones already on this machine):

  1. ``aapt2 compile``   resources          -> out/res.zip
  2. ``aapt2 link``      manifest + res     -> out/base.apk + R.java
  3. ``javac``           sources (Java 8)   -> out/classes/
  4. ``jar``             classes            -> out/classes.jar
  5. ``d8``              class -> dex       -> out/dex/classes.dex
  6. zipfile            append dex         -> out/unsigned.apk
  7. ``zipalign -f 4``                      -> out/aligned.apk
  8. ``keytool``         debug keystore     -> oldebug.keystore (once, kept)
  9. ``apksigner sign``                     -> dist/OLdownloader.apk
 10. ``apksigner verify`` (always, loudly)

Every project path is passed to the tools *relative to this directory* so the
non-ASCII parent folder can never leak into an LLVM narrow argv.

Usage:
    python android/build_apk.py --check   # verify the toolchain only
    python android/build_apk.py           # full build
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent            # .../OLdownloader/android
SRC_DIR = ROOT / "app" / "src" / "main"
MANIFEST = SRC_DIR / "AndroidManifest.xml"
RES_DIR = SRC_DIR / "res"
JAVA_DIR = SRC_DIR / "java"
OUT_DIR = ROOT / "out"
DIST_DIR = ROOT / "dist"
APK_PATH = DIST_DIR / "OLdownloader.apk"

# Toolchain defaults; environment variables win when present.
DEFAULT_ANDROID_HOME = Path(
    r"C:\Users\dirty\AppData\Local\Temp\opencode\androidsdk")
DEFAULT_JAVA_HOME = Path(
    r"C:\Users\dirty\AppData\Local\Temp\opencode\envsetup\jdk-17.0.20.1+1")

MIN_SDK = "21"
TARGET_SDK = "34"
BUILD_TOOLS = "34.0.0"
PLATFORM = "android-34"


class Toolchain:
    """Resolved paths to every external tool the build needs."""

    def __init__(self) -> None:
        self.android_home = Path(
            os.environ.get("ANDROID_HOME") or DEFAULT_ANDROID_HOME)
        # JAVA_HOME 若指向 JRE（無 javac/jar）則改用內建 JDK17
        env_java = os.environ.get("JAVA_HOME")
        if env_java and (Path(env_java) / "bin" / ("javac.exe" if os.name == "nt" else "javac")).exists():
            self.java_home = Path(env_java)
        else:
            self.java_home = Path(DEFAULT_JAVA_HOME)
        win = os.name == "nt"
        exe = ".exe" if win else ""
        build_tools = self.android_home / "build-tools" / BUILD_TOOLS
        self.aapt2 = build_tools / ("aapt2" + exe)
        self.zipalign = build_tools / ("zipalign" + exe)
        self.apksigner = build_tools / ("apksigner.bat" if win else "apksigner")
        self.d8_jar = build_tools / "lib" / "d8.jar"
        self.android_jar = (
            self.android_home / "platforms" / PLATFORM / "android.jar")
        bin_dir = self.java_home / "bin"
        self.javac = bin_dir / ("javac" + exe)
        self.java = bin_dir / ("java" + exe)
        self.jar = bin_dir / ("jar" + exe)
        self.keytool = bin_dir / ("keytool" + exe)

    def missing(self) -> list:
        wanted = [
            ("aapt2", self.aapt2), ("zipalign", self.zipalign),
            ("apksigner", self.apksigner), ("d8.jar", self.d8_jar),
            ("android.jar", self.android_jar), ("javac", self.javac),
            ("java", self.java), ("jar", self.jar), ("keytool", self.keytool),
        ]
        return [name for name, path in wanted if not path.exists()]


def rel(path: Path) -> str:
    """Path relative to ROOT (ASCII-only, safe for every tool argv)."""
    return os.path.relpath(str(path), str(ROOT)).replace(os.sep, "/")


def emit(text: str) -> None:
    """Write to a possibly narrow console without ever crashing (GBK-safe)."""
    if not text:
        return
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    try:
        sys.stdout.write(text)
    except UnicodeEncodeError:
        sys.stdout.write(text.encode(encoding, "replace").decode(encoding))
    sys.stdout.flush()


def run(cmd: list, *, allow_failure: bool = False) -> subprocess.CompletedProcess:
    display = " ".join(str(c) for c in cmd)
    print("+ " + display)
    proc = subprocess.run(
        [str(c) for c in cmd],
        cwd=str(ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
    )
    if proc.stdout:
        emit(proc.stdout)
        if not proc.stdout.endswith("\n"):
            emit("\n")
    if proc.returncode != 0 and not allow_failure:
        raise SystemExit(
            "FAILED (exit %d): %s" % (proc.returncode, display))
    return proc


def signer_cmd(*args: str) -> list:
    """apksigner is a batch file on Windows; route it through cmd."""
    if os.name == "nt":
        return ["cmd", "/c", str(TOOLS.apksigner), *args]
    return [str(TOOLS.apksigner), *args]


# ---------------------------------------------------------------------- #
# --check
# ---------------------------------------------------------------------- #

def check_toolchain() -> int:
    print("OLdownloader toolchain check")
    print("  ANDROID_HOME = %s" % TOOLS.android_home)
    print("  JAVA_HOME    = %s" % TOOLS.java_home)
    missing = TOOLS.missing()
    for name, path in (
        ("aapt2", TOOLS.aapt2),
        ("zipalign", TOOLS.zipalign),
        ("apksigner", TOOLS.apksigner),
        ("d8.jar", TOOLS.d8_jar),
        ("android.jar", TOOLS.android_jar),
        ("javac", TOOLS.javac),
        ("java", TOOLS.java),
        ("jar", TOOLS.jar),
        ("keytool", TOOLS.keytool),
    ):
        state = "OK  " if path.exists() else "MISS"
        print("  [%s] %-12s %s" % (state, name, path))
    if missing:
        print("missing: %s" % ", ".join(missing))
        return 1

    print("versions:")
    run([str(TOOLS.aapt2), "version"], allow_failure=True)
    run([str(TOOLS.javac), "-version"], allow_failure=True)
    run([str(TOOLS.java), "-version"], allow_failure=True)
    run(signer_cmd("version"), allow_failure=True)
    print("toolchain check PASSED")
    return 0


# ---------------------------------------------------------------------- #
# build
# ---------------------------------------------------------------------- #

def append_dex(base_apk: Path, dex: Path, out_apk: Path) -> None:
    """Round-trip the linked APK and drop classes.dex in (pre-alignment)."""
    with zipfile.ZipFile(str(base_apk), "r") as zin, \
            zipfile.ZipFile(str(out_apk), "w") as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            new_info = zipfile.ZipInfo(info.filename, date_time=info.date_time)
            new_info.compress_type = info.compress_type
            new_info.external_attr = info.external_attr
            new_info.internal_attr = info.internal_attr
            new_info.create_system = info.create_system
            zout.writestr(new_info, data)
        dex_info = zipfile.ZipInfo("classes.dex", date_time=time.localtime()[:6])
        dex_info.compress_type = zipfile.ZIP_DEFLATED
        dex_info.external_attr = 0o644 << 16
        zout.writestr(dex_info, dex.read_bytes())


def ensure_keystore() -> Path:
    # Kept beside this script (not in out/) so rebuilds stay upgradeable.
    keystore = ROOT / "oldebug.keystore"
    if keystore.exists():
        return keystore
    print("== keystore: creating a local debug key")
    run([
        str(TOOLS.keytool), "-genkeypair",
        "-keystore", rel(keystore),
        "-alias", "ol",
        "-keyalg", "RSA", "-keysize", "2048",
        "-validity", "10000",
        "-storepass", "android", "-keypass", "android",
        "-dname", "CN=OLdownloader, O=OLdownloader, L=Local, S=Local, C=US",
    ])
    return keystore


def build(free: bool = False) -> None:
    missing = TOOLS.missing()
    if missing:
        raise SystemExit(
            "toolchain incomplete, run --check (missing: %s)"
            % ", ".join(missing))

    # ``--free`` flips ``License.FREE_BUILD`` in place for the duration of the
    # build (the constant is compile-time, so the dex carries no gate at all),
    # then restores the source so a checkout is never left dirty.
    license_java = JAVA_DIR / "com" / "oldownloader" / "app" / "License.java"
    original = license_java.read_text(encoding="utf-8")
    apk_path = APK_PATH
    if free:
        patched = original.replace(
            "public static final boolean FREE_BUILD = false;",
            "public static final boolean FREE_BUILD = true;")
        if patched == original:
            raise SystemExit("FREE_BUILD constant not found in %s" % license_java)
        license_java.write_text(patched, encoding="utf-8")
        apk_path = DIST_DIR / "OLdownloader-free.apk"
        print("== free edition: License.FREE_BUILD = true")

    try:
        _build(apk_path)
    finally:
        if free:
            license_java.write_text(original, encoding="utf-8")
            print("== free edition: License.java restored")


def _build(apk_path: Path) -> None:
    if OUT_DIR.exists():
        shutil.rmtree(str(OUT_DIR))
    for sub in ("gen", "classes", "dex"):
        (OUT_DIR / sub).mkdir(parents=True, exist_ok=True)
    DIST_DIR.mkdir(parents=True, exist_ok=True)

    res_zip = OUT_DIR / "res.zip"
    base_apk = OUT_DIR / "base.apk"
    unsigned = OUT_DIR / "unsigned.apk"
    aligned = OUT_DIR / "aligned.apk"

    print("== 1/10 aapt2 compile")
    run([
        str(TOOLS.aapt2), "compile",
        "--dir", rel(RES_DIR),
        "-o", rel(res_zip),
    ])

    print("== 2/10 aapt2 link")
    run([
        str(TOOLS.aapt2), "link",
        "-o", rel(base_apk),
        "-I", str(TOOLS.android_jar),
        "--manifest", rel(MANIFEST),
        "--java", rel(OUT_DIR / "gen"),
        "--min-sdk-version", MIN_SDK,
        "--target-sdk-version", TARGET_SDK,
        rel(res_zip),
    ])

    java_files = sorted(JAVA_DIR.rglob("*.java"))
    r_files = sorted((OUT_DIR / "gen").rglob("*.java"))
    if not java_files:
        raise SystemExit("no java sources under %s" % JAVA_DIR)
    print("== 3/10 javac (%d sources)" % len(java_files))
    run([
        str(TOOLS.javac),
        "-source", "8", "-target", "8",
        "-bootclasspath", str(TOOLS.android_jar),
        "-encoding", "UTF-8",
        "-d", rel(OUT_DIR / "classes"),
        *[rel(p) for p in java_files],
        *[rel(p) for p in r_files],
    ])

    print("== 4/10 jar")
    run([
        str(TOOLS.jar), "cf", rel(OUT_DIR / "classes.jar"),
        "-C", rel(OUT_DIR / "classes"), ".",
    ])

    print("== 5/10 d8")
    run([
        str(TOOLS.java), "-cp", str(TOOLS.d8_jar),
        "com.android.tools.r8.D8",
        "--release", "--min-api", MIN_SDK,
        "--lib", str(TOOLS.android_jar),
        "--output", rel(OUT_DIR / "dex"),
        rel(OUT_DIR / "classes.jar"),
    ])

    dex = OUT_DIR / "dex" / "classes.dex"
    if not dex.exists():
        raise SystemExit("d8 produced no classes.dex")
    print("== 6/10 append classes.dex")
    append_dex(base_apk, dex, unsigned)

    print("== 7/10 zipalign")
    run([str(TOOLS.zipalign), "-f", "4", rel(unsigned), rel(aligned)])

    print("== 8/10 keystore")
    keystore = ensure_keystore()

    print("== 9/10 apksigner sign")
    if apk_path.exists():
        apk_path.unlink()
    run(signer_cmd(
        "sign",
        "--ks", rel(keystore),
        "--ks-key-alias", "ol",
        "--ks-pass", "pass:android",
        "--key-pass", "pass:android",
        "--out", rel(apk_path),
        rel(aligned),
    ))

    print("== 10/10 apksigner verify")
    run(signer_cmd("verify", "--verbose", rel(apk_path)))

    size = apk_path.stat().st_size
    print("BUILD OK: %s (%d bytes)" % (apk_path, size))


TOOLS = Toolchain()


def main(argv: list) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true",
                        help="only verify that the toolchain is present")
    parser.add_argument("--free", action="store_true",
                        help="free/community edition (card-key gate compiled out)")
    args = parser.parse_args(argv)
    if args.check:
        return check_toolchain()
    build(free=args.free)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
