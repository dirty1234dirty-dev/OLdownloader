"""Card-key gate for the launcher.

A trimmed copy of the application's ``platform/license.py``: it must exist
*before* the application is downloaded, so it cannot import it. It reuses the
native verification core (``_liccore``) and the same HWID derivation, so a key
bound by the launcher is the same device binding the application sees.
"""

from __future__ import annotations

import hashlib
import json
import platform
import socket
import threading
import urllib.error
import urllib.request
import uuid

try:  # the native core ships inside the launcher as ``oldl_boot/_liccore.pyd``
    from . import _liccore as _core
except ImportError:  # pragma: no cover
    _core = None
from .config import LICENSE_SERVER, data_dir

__all__ = ["LicenseError", "Status", "device_hwid", "device_name", "activate", "check"]

TIMEOUT = 8.0

#: 瀏覽器 UA。Cloudflare 的 Browser Integrity Check 對非瀏覽器 UA 一律 403
#: （error code: 1010），所以驗卡/檢查請求也必須偽裝成瀏覽器。
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")

_lock = threading.Lock()
_hwid_cache: str | None = None


class LicenseError(Exception):
    """Raised for card failures the UI should show verbatim."""


class Status:
    def __init__(self, valid: bool, device_ok: bool = False, message: str = "",
                 product: str = "", max_devices: int = 0, bound_devices: int = 0,
                 token: str = "") -> None:
        self.valid = valid
        self.device_ok = device_ok
        self.message = message
        self.product = product
        self.max_devices = max_devices
        self.bound_devices = bound_devices
        self.token = token

    @property
    def unlocked(self) -> bool:
        return bool(self.valid and self.device_ok)


# -- device identity --------------------------------------------------------- #


def _machine_signature() -> str:
    parts = [socket.gethostname(), platform.system(), platform.machine(),
             str(uuid.getnode())]
    if platform.system() == "Windows":  # pragma: no cover - platform specific
        for env in ("COMPUTERNAME", "PROCESSOR_IDENTIFIER", "USERDOMAIN"):
            value = __import__("os").environ.get(env)
            if value:
                parts.append(value)
    return "|".join(parts)


def _load_salt() -> str:
    path = data_dir() / "device.id"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("salt"):
            return str(data["salt"])
    except (OSError, ValueError):
        pass
    salt = uuid.uuid4().hex + uuid.uuid4().hex
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"salt": salt}), encoding="utf-8")
    except OSError:
        pass
    return salt


def device_hwid() -> str:
    global _hwid_cache
    with _lock:
        if _hwid_cache:
            return _hwid_cache
        seed = _machine_signature() + "|" + _load_salt()
        _hwid_cache = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:32]
        return _hwid_cache


def device_name() -> str:
    try:
        host = socket.gethostname() or "unknown"
    except OSError:  # pragma: no cover
        host = "unknown"
    return f"{host} · {platform.system()}"[:120]


# -- server calls ------------------------------------------------------------ #


def _post(path: str, payload: dict, *, verify: bool = True) -> dict:
    import secrets

    nonce = secrets.token_hex(16)
    body = json.dumps({**payload, "nonce": nonce}).encode("utf-8")
    req = urllib.request.Request(
        LICENSE_SERVER.rstrip("/") + path, data=body, method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json",
                 # 必須用瀏覽器 UA：Cloudflare 的 Browser Integrity Check 會對
                 # 非瀏覽器 UA（含 "Python-urllib/3.x"、"Multi-Function Downloader-launcher/..."）
                 # 直接回 403 error code: 1010，使用者只會看到「伺服器回應 403」。
                 # fetcher.py 早就為同一原因改用瀏覽器 UA，這裡保持一致。
                 "User-Agent": _UA,
                 "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
                 "Cache-Control": "no-store"},
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:  # pragma: no cover - depends on server
        raise LicenseError(f"伺服器回應 {exc.code}") from exc
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise LicenseError("無法連線授權伺服器，請檢查網路後再試") from exc
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        raise LicenseError("授權伺服器回應格式錯誤") from exc
    if not isinstance(data, dict):
        raise LicenseError("授權伺服器回應格式錯誤")
    if verify:
        if _core is None:
            raise LicenseError("授權驗證模組遺失，請重新安裝")
        if str(data.get("nonce") or "") != nonce or not _core.verify(nonce, data):
            raise LicenseError("授權回應未通過驗證（可能遭竄改）")
    return data


def _status_from(data: dict, token: str) -> Status:
    return Status(
        bool(data.get("valid")), bool(data.get("device_ok")),
        str(data.get("message", "")), str(data.get("product", "")),
        int(data.get("max_devices", 0) or 0), int(data.get("bound_devices", 0) or 0),
        token,
    )


def activate(token: str) -> Status:
    data = _post("/api/oldl/activate", {
        "token": token.strip(), "hwid": device_hwid(), "device_name": device_name(),
    })
    return _status_from(data, token.strip())


def check(token: str) -> Status:
    data = _post("/api/oldl/check", {
        "token": token.strip(), "hwid": device_hwid(), "device_name": device_name(),
    })
    return _status_from(data, token.strip())
