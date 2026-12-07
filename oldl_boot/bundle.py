"""Application-bundle decryption + install (launcher side).

The valuable part of Multi-Function Downloader (the whole ``ol_downloader`` package) is not
shipped inside the launcher exe. It is compiled to sourceless ``.pyc``, zipped,
and AES-256-GCM encrypted. The launcher downloads that blob from Cloudflare R2
(through a Worker that hands out the key only to a validated card key) and
decrypts + unpacks it here.

Blob layout::

    b"OLB1" + nonce(12) + AESGCM(ciphertext + tag)

AES-GCM authenticates the blob, so a corrupted or tampered download fails to
open instead of yielding garbage.
"""

from __future__ import annotations

import hashlib
import io
import os
import zipfile
from pathlib import Path

__all__ = ["MAGIC", "BUNDLE_VERSION", "decrypt", "verify_sha256", "install"]

MAGIC = b"OLB1"
#: Bump when the bundle layout/loader contract changes; the launcher checks it.
BUNDLE_VERSION = "1"


def decrypt(key: bytes, blob: bytes) -> bytes:
    """Return the plaintext zip bytes, or raise ``ValueError`` on failure."""
    if not blob.startswith(MAGIC):
        raise ValueError("不是有效的應用封包（檔頭錯誤）")
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = blob[len(MAGIC):len(MAGIC) + 12]
    ciphertext = blob[len(MAGIC) + 12:]
    try:
        return AESGCM(key).decrypt(nonce, ciphertext, None)
    except Exception as exc:  # noqa: BLE001 - surface a single, clear error
        raise ValueError("應用封包解密失敗（金鑰不正確或檔案損毀）") from exc


def verify_sha256(data: bytes, expected_hex: str) -> bool:
    if not expected_hex:
        return True
    return hashlib.sha256(data).hexdigest().lower() == expected_hex.lower()


def install(zip_bytes: bytes, dest: os.PathLike | str) -> Path:
    """Extract the bundle into ``dest`` (replacing any previous copy)."""
    target = Path(dest)
    if target.exists():
        _rmtree(target)
    target.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        zf.extractall(target)
    return target


def _rmtree(path: Path) -> None:
    import shutil

    shutil.rmtree(path, ignore_errors=True)
