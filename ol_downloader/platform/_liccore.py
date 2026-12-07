"""License verification core — compiled to a native extension by Nuitka.

This module is deliberately tiny and dependency-free: the HMAC key that
authenticates the card-management interface's responses, plus the canonical
form the signature is computed over. Compiling it to a native ``.pyd`` (see
``build/build_windows.py``) means those secrets do not ship as readable
bytecode, so a casual ``pyinstxtractor`` + decompile cannot recover the key or
edit the check. The plain source is used for development and the test suite
only; a packaged build bundles the ``.pyd`` and not this file.

The canonical layout MUST match the backend (``app/interfaces/oldl.py``) and
the Android client (``License.java``) byte for byte.
"""

from __future__ import annotations

import hashlib
import hmac

__all__ = ["canonical", "sign", "verify"]

#: Response-signing key, XOR'd (0x5A). Identical to the backend's
#: ``configs.license_sign_key`` and the Android client's embedded key.
_SIGN_KEY = bytes(
    b ^ 0x5A
    for b in bytes.fromhex(
        "6f712ea11a9df8e9fc02191516697bab3a0966e3a5b428d177ea15c2b2bf0ed7"
    )
)


def canonical(nonce: str, data: dict) -> str:
    """The exact string signed by both sides. Field order/format is fixed."""
    return "|".join([
        str(nonce),
        str(data.get("code", "")),
        "1" if data.get("valid") else "0",
        "1" if data.get("device_ok") else "0",
        str(int(data.get("max_devices") or 0)),
        str(int(data.get("bound_devices") or 0)),
        str(data.get("message", "") or ""),
        str(data.get("product", "") or ""),
        str(data.get("device_name", "") or ""),
    ])


def sign(nonce: str, data: dict) -> str:
    """HMAC-SHA256 of the canonical response, hex-encoded."""
    return hmac.new(
        _SIGN_KEY, canonical(nonce, data).encode("utf-8"), hashlib.sha256
    ).hexdigest()


def verify(nonce: str, data: dict) -> bool:
    """True when ``data['sig']`` authenticates this response for ``nonce``."""
    provided = str(data.get("sig") or "")
    if not provided:
        return False
    return hmac.compare_digest(sign(nonce, data), provided)
