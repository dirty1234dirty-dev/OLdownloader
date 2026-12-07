#!/usr/bin/env python3
"""Build the encrypted application bundle the launcher downloads.

Compiles the ``ol_downloader`` package to sourceless ``.pyc`` (so no readable
source leaves this machine), zips it, and AES-256-GCM encrypts it. Upload the
result to Cloudflare R2; the Worker returns the key only to a valid card key.

    OLDL_BUNDLE_KEY=<64 hex> python build/build_bundle.py
    python build/build_bundle.py --key <64 hex> [--out build/bundle/olapp.bin] \
        [--extra extension]

Prints the plaintext + blob SHA-256 so the same values can be pinned in the
Worker (``BUNDLE_SHA256`` / ``PLAIN_SHA256``) and used as a version tag.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import os
import py_compile
import sys
import zipfile
from pathlib import Path

BUILD = Path(__file__).resolve().parent
ROOT = BUILD.parent
PACKAGE = ROOT / "ol_downloader"
DEFAULT_OUT = BUILD / "bundle" / "olapp.bin"

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

MAGIC = b"OLB1"
BUNDLE_VERSION = "2"


def _key_from(value: str) -> bytes:
    value = (value or "").strip()
    if len(value) != 64:
        raise SystemExit("key must be 32 bytes of hex (64 chars)")
    try:
        return bytes.fromhex(value)
    except ValueError as exc:
        raise SystemExit(f"key is not valid hex: {exc}")


def _compile_tree(package: Path) -> dict[str, bytes]:
    """Compile every .py to a sourceless .pyc; return {arcname: bytes}."""
    files: dict[str, bytes] = {}
    for src in sorted(package.rglob("*.py")):
        rel = src.relative_to(package.parent)  # ol_downloader/...
        tmp = BUILD / "_bundle_tmp" / rel
        tmp.parent.mkdir(parents=True, exist_ok=True)
        py_compile.compile(
            str(src),
            cfile=str(tmp.with_suffix(".pyc")),
            doraise=True,
            optimize=2,
            invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH,
        )
        files[rel.with_suffix(".pyc").as_posix()] = tmp.with_suffix(".pyc").read_bytes()
    # Non-source data files inside the package (rare, but keep them).
    for extra in sorted(package.rglob("*")):
        if extra.is_file() and extra.suffix not in (".py", ".pyc"):
            rel = extra.relative_to(package.parent).as_posix()
            files[rel] = extra.read_bytes()
    return files


def _zip(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for name, data in files.items():
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, data)
    return buffer.getvalue()


def _encrypt(key: bytes, plaintext: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = os.urandom(12)
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, None)
    return MAGIC + nonce + ciphertext


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--key", default=os.environ.get("OLDL_BUNDLE_KEY", ""),
                        help="32-byte AES key as 64 hex chars (or OLDL_BUNDLE_KEY)")
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--extra", action="append", default=[],
                        help="extra top-level files/dirs to include (repeatable)")
    args = parser.parse_args(argv)

    key = _key_from(args.key)
    if not PACKAGE.is_dir():
        raise SystemExit(f"missing {PACKAGE}")

    files = _compile_tree(PACKAGE)
    for extra in args.extra:
        for path in sorted((ROOT / extra).rglob("*")):
            if path.is_file():
                files[path.relative_to(ROOT).as_posix()] = path.read_bytes()

    plaintext = _zip(files)
    blob = _encrypt(key, plaintext)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(blob)

    print(f"[ok] {out}  ({len(blob):,} bytes)")
    print(f"     files       : {len(files)}")
    print(f"     plain sha256: {hashlib.sha256(plaintext).hexdigest()}")
    print(f"     blob  sha256: {hashlib.sha256(blob).hexdigest()}")
    print(f"     bundle ver  : {BUNDLE_VERSION}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
