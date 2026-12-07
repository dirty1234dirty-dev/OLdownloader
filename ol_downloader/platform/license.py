"""Card-key licensing and per-device binding (client side).

The commercial gate for Multi-Function Downloader: the app is usable only while a card key
sold through the Orbit Logic shop is valid *and* this machine is one of the
devices bound to it (default cap: five). Validation is always online; the
server is the single source of truth (see ``faka`` — ``/api/oldl/*``).

Design notes
------------
* **HWID is derived, not stored raw.** A random salt is kept in ``device.id``;
  the fingerprint is ``sha256(machine_signature + salt)``. Copying the app
  folder (and thus the salt) to another PC still produces a different HWID,
  because the machine signature changes — so "binding" cannot be bypassed by
  copying files.
* **Always online.** There is no offline grace window: a failed check (no
  network, server down, invalid key) means *locked*. The saved state is only
  used to render the last known message, never to grant access.
* **stdlib only** (``urllib``), so the Android build and a bare Python install
  work without extra dependencies. No Qt import here.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import secrets
import socket
import threading
import time
import urllib.error
import urllib.request
import uuid
from typing import Any

from . import paths
from .edition import FREE as _FREE
from .fs import read_json, write_json

__all__ = [
    "LicenseError",
    "LicenseStatus",
    "LicenseGate",
    "device_hwid",
    "device_name",
    "load_state",
    "save_state",
    "activate",
    "check",
    "report",
    "STATE_FILE",
    "DEVICE_FILE",
]

#: How long the network call may take before it counts as "cannot reach".
TIMEOUT = 8.0

#: 每次「解析／新增下載」最多沿用幾秒前的線上驗卡結果。設 0 就是每次解析都
#: 重新向伺服器確認（卡號被刪除或被停權時，下一次解析立刻就會被擋下）。
ADMIT_TTL = 0.0

#: Browser User-Agent. The licence server sits behind Cloudflare, whose Browser
#: Integrity Check answers non-browser agents with ``403 error code: 1010``.
#: Python's default ``Python-urllib/3.x`` is blocked outright, so every request
#: must look like a browser or activation fails with "伺服器回應 403".
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")

#: The card-management interface this build ships pointed at. A config written
#: by an older build can still hold a retired host; those are normalised away so
#: activation does not silently fail against a dead endpoint.
DEFAULT_SERVER = "https://olithm.eu.cc"

#: Hosts that no longer answer. ``140.238.37.50.sslip.io`` is the sslip.io alias
#: for the same machine, but no certificate covers it: the TLS handshake is
#: rejected outright (``TLSV1_ALERT_INTERNAL_ERROR``), so a config still holding
#: it fails with "cannot reach the licence server" no matter the network.
_DEAD_SERVERS = {
    "https://olpan-faka.onrender.com",
    "http://olpan-faka.onrender.com",
    "https://140.238.37.50.sslip.io",
    "http://140.238.37.50.sslip.io",
}

#: The verification core (canonical form + HMAC key + check). A packaged Windows
#: build ships the compiled ``_liccore.pyd`` so the key never appears in readable
#: bytecode; everywhere else the pure-Python ``_liccore.py`` is used. If neither
#: is present the gate fails closed (see :func:`_response_signature`).
try:  # pragma: no cover - the import outcome is environment dependent
    from . import _liccore as _core
except ImportError:  # pragma: no cover
    _core = None


def _response_signature(nonce: str, data: dict) -> str:
    """Sign a response the way the backend does (delegated to the native core)."""
    if _core is None:
        raise LicenseError("授權驗證模組遺失，請重新安裝")
    return _core.sign(nonce, data)

STATE_FILE = paths.DATA_DIR / "license.json"
DEVICE_FILE = paths.DATA_DIR / "device.id"

_lock = threading.Lock()
_hwid_cache: str | None = None


class LicenseError(Exception):
    """Raised for card/licensing failures the UI should surface verbatim."""


class LicenseStatus:
    """The result of a check/activation, plus the local card key used."""

    def __init__(
        self,
        valid: bool,
        message: str = "",
        *,
        device_ok: bool = False,
        bound_devices: int = 0,
        max_devices: int = 0,
        product: str = "",
        token: str = "",
        checked_at: str = "",
    ) -> None:
        self.valid = valid
        self.message = message
        self.device_ok = device_ok
        self.bound_devices = bound_devices
        self.max_devices = max_devices
        self.product = product
        self.token = token
        self.checked_at = checked_at

    @property
    def unlocked(self) -> bool:
        """Access requires both a valid key and a bound device."""
        return bool(self.valid and self.device_ok)

    def to_dict(self) -> dict:
        return {
            "valid": self.valid,
            "message": self.message,
            "device_ok": self.device_ok,
            "bound_devices": self.bound_devices,
            "max_devices": self.max_devices,
            "product": self.product,
            "token": self.token,
            "checked_at": self.checked_at,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "LicenseStatus":
        return cls(
            bool(d.get("valid")),
            str(d.get("message", "")),
            device_ok=bool(d.get("device_ok")),
            bound_devices=int(d.get("bound_devices", 0) or 0),
            max_devices=int(d.get("max_devices", 0) or 0),
            product=str(d.get("product", "")),
            token=str(d.get("token", "")),
            checked_at=str(d.get("checked_at", "")),
        )


# --------------------------------------------------------------------------- #
# Device identity
# --------------------------------------------------------------------------- #


def _machine_signature() -> str:
    """Best-effort stable machine signature (HWID seed)."""
    parts = [
        socket.gethostname(),
        platform.system(),
        platform.machine(),
        str(uuid.getnode()),  # MAC address (0 if unavailable)
    ]
    # A few more Windows-only identifiers when available.
    if os.name == "nt":  # pragma: no cover - platform specific
        for env in ("COMPUTERNAME", "PROCESSOR_IDENTIFIER", "USERDOMAIN"):
            value = os.environ.get(env)
            if value:
                parts.append(value)
    return "|".join(parts)


def _load_salt() -> str:
    """The persisted random salt, minted on first run."""
    data = read_json(str(DEVICE_FILE), None)
    if isinstance(data, dict) and data.get("salt"):
        return str(data["salt"])
    salt = uuid.uuid4().hex + uuid.uuid4().hex
    try:
        write_json(str(DEVICE_FILE), {"salt": salt})
    except OSError:
        pass
    return salt


def device_hwid() -> str:
    """Stable per-machine HWID (cached for the process)."""
    global _hwid_cache
    with _lock:
        if _hwid_cache:
            return _hwid_cache
        seed = _machine_signature() + "|" + _load_salt()
        _hwid_cache = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:32]
        return _hwid_cache


def device_name() -> str:
    """Human-readable device name shown in the admin backend."""
    try:
        host = socket.gethostname() or "unknown"
    except OSError:  # pragma: no cover
        host = "unknown"
    return f"{host} · {platform.system()}"[:120]


# --------------------------------------------------------------------------- #
# Local state
# --------------------------------------------------------------------------- #


def load_state() -> LicenseStatus | None:
    data = read_json(str(STATE_FILE), None)
    if isinstance(data, dict):
        return LicenseStatus.from_dict(data)
    return None


def save_state(status: LicenseStatus) -> None:
    try:
        write_json(str(STATE_FILE), status.to_dict())
    except OSError:
        pass


# --------------------------------------------------------------------------- #
# Server calls
# --------------------------------------------------------------------------- #


def _post(server: str, path: str, payload: dict, *, verify: bool = True) -> dict:
    url = server.rstrip("/") + path
    nonce = secrets.token_hex(16)
    payload = {**payload, "nonce": nonce}
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json",
                 "User-Agent": _UA,
                 "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
                 "Cache-Control": "no-store"},
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:  # pragma: no cover - depends on server
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")
        except Exception:
            pass
        raise LicenseError(f"伺服器回應 {exc.code}：{detail[:200]}") from exc
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        # "cannot connect" covers several very different faults, and the user
        # cannot act on any of them by editing an address — so the diagnosis is
        # phrased as "retry" versus "your clock/network is the problem" and the
        # endpoint itself is never echoed back into the UI.
        reason = getattr(exc, "reason", exc)
        text = str(reason)
        if "CERTIFICATE_VERIFY_FAILED" in text or "certificate" in text.lower():
            hint = "安全連線驗證失敗，請確認系統時間正確後再試"
        elif "ALERT_INTERNAL_ERROR" in text or "handshake" in text.lower():
            hint = "安全連線遭中斷，請稍後再試或改用其他網路"
        elif isinstance(reason, socket.gaierror) or "Name or service not known" in text \
                or "getaddrinfo" in text:
            hint = "目前無法解析授權服務，請檢查網路連線"
        elif "timed out" in text.lower() or isinstance(reason, TimeoutError):
            hint = "連線逾時，請稍後再試"
        else:
            hint = "無法連線授權伺服器，請檢查網路後再試"
        raise LicenseError(hint) from exc
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        raise LicenseError("授權伺服器回應格式錯誤") from exc
    if not isinstance(data, dict):
        raise LicenseError("授權伺服器回應格式錯誤")
    if verify:
        # Signed, nonce-bound response: an intercepted/tampered or replayed reply
        # cannot carry a valid signature without the key, so it is rejected here.
        if _core is None:
            raise LicenseError("授權驗證模組遺失，請重新安裝")
        got_nonce = str(data.get("nonce") or "")
        if got_nonce != nonce or not _core.verify(nonce, data):
            raise LicenseError("授權回應未通過驗證（可能遭竄改）")
    return data


def activate(server: str, token: str, *, app: str = "oldl") -> LicenseStatus:
    """Bind this device to ``token`` (creating the binding if a slot is free)."""
    token = (token or "").strip()
    if not token:
        raise LicenseError("請輸入卡號")
    data = _post(server, "/api/oldl/activate", {
        "token": token,
        "hwid": device_hwid(),
        "device_name": device_name(),
        "app": app,
    })
    status = LicenseStatus(
        bool(data.get("valid")),
        str(data.get("message", "")),
        device_ok=bool(data.get("device_ok")),
        bound_devices=int(data.get("bound_devices", 0) or 0),
        max_devices=int(data.get("max_devices", 0) or 0),
        product=str(data.get("product", "")),
        token=token,
        checked_at=_now(),
    )
    save_state(status)
    return status


def check(server: str, token: str, *, app: str = "oldl") -> LicenseStatus:
    """Re-validate the saved key online. Locked on any failure."""
    token = (token or "").strip()
    if not token:
        raise LicenseError("尚未輸入卡號")
    data = _post(server, "/api/oldl/check", {
        "token": token,
        "hwid": device_hwid(),
        "device_name": device_name(),
        "app": app,
    })
    status = LicenseStatus(
        bool(data.get("valid")),
        str(data.get("message", "")),
        device_ok=bool(data.get("device_ok")),
        bound_devices=int(data.get("bound_devices", 0) or 0),
        max_devices=int(data.get("max_devices", 0) or 0),
        product=str(data.get("product", "")),
        token=token,
        checked_at=_now(),
    )
    save_state(status)
    return status


def report(server: str, token: str, event: str, message: str = "") -> None:
    """Best-effort report to the backend (never raises into the caller)."""
    try:
        _post(server, "/api/oldl/report", {
            "token": token,
            "hwid": device_hwid(),
            "event": event,
            "message": message[:400],
        }, verify=False)
    except Exception:  # noqa: BLE001 - reporting must never break the app
        pass


def _now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()


class LicenseGate:
    """Holds the live licensing state and enforces it.

    Instantiated once (GUI, CLI and ``serve`` share the same object through
    ``TaskService.guard``). ``refresh()`` re-checks online; ``admit()`` is the
    cheap admission test the engine calls on every add.

    Semantics, per the product decision: **always online**. If the check
    cannot reach the server, the gate stays locked — a cached "valid" from an
    earlier run never authorises a download.
    """

    def __init__(self, config: Any) -> None:
        self.config = config
        self._status: LicenseStatus | None = None
        self._reachable = True
        #: ``time.monotonic()`` of the last successful online re-check. 0 means
        #: "never checked", so the first admission always goes online.
        self._checked_at = 0.0
        self._normalize_server()

    # -- config ------------------------------------------------------------- #

    def _normalize_server(self) -> None:
        """Rewrite an empty or retired server to the current default."""
        raw = str(self.config.get("license_server") or "").strip().rstrip("/")
        if raw and raw not in _DEAD_SERVERS:
            return
        try:
            self.config.set("license_server", DEFAULT_SERVER)
        except Exception:  # noqa: BLE001 - a read-only config must not break boot
            pass

    @property
    def server(self) -> str:
        raw = str(self.config.get("license_server") or "").strip().rstrip("/")
        if not raw or raw in _DEAD_SERVERS:
            return DEFAULT_SERVER
        return raw

    @property
    def token(self) -> str:
        return str(self.config.get("license_key") or "").strip()

    @property
    def enabled(self) -> bool:
        # The free/community build runs without any card key — nothing to check.
        if _FREE:
            return False
        # A packaged (commercial) build always enforces the gate: the Settings
        # kill-switch is a source/self-build affordance, and a stale
        # ``license_enabled=false`` left in the config must not silently
        # disable licensing in a shipped exe.
        if paths.is_frozen():
            return True
        return bool(self.config.get("license_enabled"))

    # -- state -------------------------------------------------------------- #

    @property
    def status(self) -> LicenseStatus | None:
        return self._status

    @property
    def reachable(self) -> bool:
        return self._reachable

    @property
    def unlocked(self) -> bool:
        if not self.enabled:
            return True
        return bool(self._status and self._status.unlocked)

    # -- operations --------------------------------------------------------- #

    def refresh(self) -> LicenseStatus:
        """Re-check online. Never raises; a failure becomes a locked status."""
        if not self.enabled:
            self._status = LicenseStatus(True, "授權已停用", device_ok=True)
            self._reachable = True
            return self._status
        server = self.server
        if not server:
            self._status = LicenseStatus(False, "尚未設定授權伺服器", token=self.token)
            self._reachable = False
            return self._status
        if not self.token:
            self._status = LicenseStatus(False, "請輸入卡號以啟用", token="")
            self._reachable = True
            return self._status
        try:
            self._status = check(server, self.token)
            self._reachable = True
            self._checked_at = time.monotonic()
            if not self._status.unlocked:
                # Let the operator see a device that is asking but not allowed
                # (suspended key, or a new device past the cap).
                report(server, self.token, "locked", self._status.message)
        except LicenseError as exc:
            # Cannot reach the server (or it answered badly): stay locked.
            self._reachable = False
            prev = load_state()
            msg = str(exc)
            self._status = LicenseStatus(
                False, msg, token=self.token,
                product=prev.product if prev else "",
                bound_devices=prev.bound_devices if prev else 0,
                max_devices=prev.max_devices if prev else 0,
            )
        return self._status

    def activate(self, token: str) -> LicenseStatus:
        """Bind this device to ``token``. Raises :class:`LicenseError` on failure.

        A successful activation is kept even if it reports invalid (e.g. a
        suspended key), so the reason is shown rather than swallowed.
        """
        if not self.enabled:
            raise LicenseError("授權功能已停用")
        server = self.server
        if not server:
            raise LicenseError("尚未設定授權伺服器")
        status = activate(server, token)
        # Adopt the key only when it is actually valid: a typo or an invalid
        # card must not clobber a working key and lock the user out.
        if status.valid:
            self.config.set("license_key", token.strip())
        self._status = status
        self._reachable = True
        return status

    def admit(self, task: Any = None) -> tuple[bool, str]:
        """Admission test for ``TaskService.guard`` — called on every parse.

        The card is re-verified online at least once per :data:`ADMIT_TTL`
        seconds. A cached "valid" is deliberately short-lived: a card that was
        deleted or suspended must be refused at the next parse, not only at the
        next application start.
        """
        if not self.enabled:
            return True, ""
        status = self._status
        stale = status is None or (time.monotonic() - self._checked_at) > ADMIT_TTL
        if stale:
            status = self.refresh()
        if status is None:
            return False, "尚未啟用"
        if not status.valid:
            return False, status.message or "卡號無效"
        if not status.device_ok:
            return False, status.message or "此裝置尚未綁定"
        return True, ""

