"""Download + decrypt the application bundle from the license server (VPS).

Protocol (served by faka's ``app/routers/bundle.py``)::

    POST {server}/api/oldl/bundle  {token, hwid}
        200 -> {"code":0, "key":"<hex32>", "sha256":"<hex>", "version":"1",
                "url":"<download url>"}
        otherwise -> {"code":1, "error":"..."}
    GET  <url>   -> the AES-256-GCM encrypted bundle (octet-stream)

The server only hands out the key and the file for a card bound to this device,
so a leaked URL alone is not enough to run the application.
"""

from __future__ import annotations

import json
import shutil
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote

from . import bundle
from .config import BUNDLE_VERSION

__all__ = ["BundleError", "is_installed", "fetch_and_install"]

TIMEOUT = 30.0

#: Some CDNs reject the default Python-urllib UA; a browser-like one is safer.
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")


class BundleError(Exception):
    """Raised when the bundle cannot be obtained or opened."""


def is_installed(dest: Path) -> bool:
    return (dest / "ol_downloader" / "__init__.pyc").is_file() and (
        dest / "ol_downloader" / "platform" / "_liccore.pyd"
    ).is_file()


def _post_json(url: str, payload: dict) -> dict:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url, data=body, method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json",
                 "User-Agent": _UA},
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            pass
        raise BundleError(f"取得授權失敗（{exc.code}）{detail[:160]}") from exc
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise BundleError("無法連線下載伺服器，請檢查網路後再試") from exc
    try:
        return json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        raise BundleError("下載伺服器回應格式錯誤") from exc


def _download(url: str, progress=None) -> bytes:
    req = urllib.request.Request(
        url, headers={"Accept": "application/octet-stream", "User-Agent": _UA})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            chunks: list[bytes] = []
            got = 0
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                chunks.append(chunk)
                got += len(chunk)
                if progress is not None:
                    progress(got, total)
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise BundleError("下載應用檔案失敗，請檢查網路後再試") from exc
    return b"".join(chunks)


def _ensure_core(dest: Path) -> None:
    """Drop the launcher's native core into the app tree so licensing works."""
    import oldl_boot

    src = Path(oldl_boot.__file__).with_name("_liccore.pyd")
    if not src.is_file():
        return
    target = dest / "ol_downloader" / "platform" / "_liccore.pyd"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, target)


def fetch_and_install(server: str, token: str, hwid: str, dest: Path,
                      progress=None) -> Path:
    """Fetch, decrypt and install the bundle; returns the install directory."""
    info = _post_json(
        server.rstrip("/") + "/api/oldl/bundle",
        {"token": token, "hwid": hwid, "ver": BUNDLE_VERSION},
    )
    if not isinstance(info, dict) or int(info.get("code", 1)) != 0 or not info.get("url"):
        raise BundleError(str(info.get("error") or "下載伺服器回應異常"))
    try:
        key = bytes.fromhex(str(info["key"]))
    except (KeyError, ValueError) as exc:
        raise BundleError("下載伺服器未提供有效金鑰") from exc

    url = str(info["url"])
    if "token=" not in url:
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}token={quote(token)}&hwid={quote(hwid)}"
    blob = _download(url, progress)
    plaintext = bundle.decrypt(key, blob)
    if not bundle.verify_sha256(plaintext, str(info.get("sha256") or "")):
        raise BundleError("應用檔案校驗失敗（可能損毀）")
    installed = bundle.install(plaintext, dest)
    _ensure_core(installed)
    return installed
