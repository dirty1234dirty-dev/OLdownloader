"""Typed configuration with JSON persistence.

Ghost-Downloader-3 uses Qt's ``QConfig``/``ConfigItem``; the core must not
depend on Qt, so we ship a small equivalent: declarative items with a type, a
default, a validator, and change notification.

Feature packs inject their own keys with the same ``pack_<Class>_<attr>``
naming gd3 uses, so one flat JSON file holds everything.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import threading
from typing import Any, Callable, Generic, Iterable, TypeVar

from ...platform.fs import atomic_write_bytes
from ..signal import Signal

__all__ = ["ConfigItem", "Config", "config", "ConfigItem_descriptors"]

T = TypeVar("T")


def _license_enforced_default() -> bool:
    """Card-key enforcement defaults on for a packaged build, off in a checkout.

    The free/community build is packaged too, but it compiles the gate out
    (``platform.edition.FREE``), so its default is ``False`` as well.
    """
    import sys

    from ...platform.edition import FREE

    return (not FREE) and bool(getattr(sys, "frozen", False))


#: Captured once at import: the default for ``license_enabled``.
_LICENSE_ENFORCED = _license_enforced_default()


class ConfigItem(Generic[T]):
    """One settings entry. Acts as a descriptor when declared on ``Config``."""

    def __init__(
        self,
        default: T,
        *,
        validator: Callable[[T], bool] | None = None,
        description: str = "",
        choices: Iterable[T] | None = None,
    ) -> None:
        self.default = default
        self.value: T = default
        self.validator = validator
        self.description = description
        self.choices = tuple(choices) if choices is not None else None
        self.name = ""
        self._owner_name = ""

    def __set_name__(self, owner: type, name: str) -> None:
        self.name = name
        self._owner_name = owner.__name__

    def __get__(self, instance: Any, owner: type | None = None) -> "ConfigItem[T]":
        return self

    def __set__(self, instance: Any, value: T) -> None:
        self.set(value)

    def set(self, value: T) -> None:
        coerced = self._coerce(value)
        if self.validator is not None and not self.validator(coerced):
            raise ValueError(f"invalid value for {self.name!r}: {value!r}")
        if self.choices is not None and coerced not in self.choices:
            raise ValueError(f"{value!r} not in {self.choices!r} for {self.name!r}")
        if coerced == self.value:
            return
        self.value = coerced
        if instance_owner is not None:  # pragma: no cover - set below
            instance_owner._notify(self.name, coerced)

    def _coerce(self, value: Any) -> T:
        current = self.value
        if isinstance(current, bool):
            if isinstance(value, str):
                return value.strip().lower() in {"1", "true", "yes", "on"}  # type: ignore[return-value]
            return bool(value)  # type: ignore[return-value]
        if isinstance(current, int) and not isinstance(current, bool):
            try:
                return int(value)  # type: ignore[return-value]
            except (TypeError, ValueError):
                return current  # type: ignore[return-value]
        if isinstance(current, float):
            try:
                return float(value)  # type: ignore[return-value]
            except (TypeError, ValueError):
                return current  # type: ignore[return-value]
        return value  # type: ignore[return-value]

    def reset(self) -> None:
        self.value = self.default

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "value": self.value,
            "default": self.default,
            "description": self.description,
            "choices": list(self.choices) if self.choices else None,
        }


# Set by Config while it is notifying; a tiny bit of context rather than a
# global, because ConfigItem is a plain descriptor.
instance_owner: "Config | None" = None


class Config:
    """Base class. Declare :class:`ConfigItem` attributes; call ``load()``."""

    changed = Signal()  # (key, value)

    def __init__(self, path: str | os.PathLike[str] | None = None) -> None:
        self.path = str(path) if path else ""
        self._lock = threading.RLock()
        self._items = self._collect()
        self._batch: dict[str, Any] | None = None

    # -- introspection ------------------------------------------------------ #

    def _collect(self) -> dict[str, ConfigItem[Any]]:
        items: dict[str, ConfigItem[Any]] = {}
        for klass in reversed(type(self).__mro__):
            for name, attr in vars(klass).items():
                if isinstance(attr, ConfigItem):
                    attr.name = name
                    items[name] = attr
        return items

    @property
    def items(self) -> dict[str, ConfigItem[Any]]:
        return dict(self._items)

    def keys(self) -> list[str]:
        return list(self._items)

    def get(self, key: str, default: Any = None) -> Any:
        item = self._items.get(key)
        return item.value if item is not None else default

    def set(self, key: str, value: Any) -> bool:
        item = self._items.get(key)
        if item is None:
            return False
        global instance_owner
        previous = instance_owner
        instance_owner = self
        try:
            item.set(value)
        finally:
            instance_owner = previous
        self.save()
        return True

    def _notify(self, key: str, value: Any) -> None:
        if self._batch is not None:
            self._batch[key] = value
            return
        self.changed.emit(key, value)

    # -- persistence -------------------------------------------------------- #

    def load(self) -> None:
        if not self.path or not os.path.exists(self.path):
            return
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        global instance_owner
        previous = instance_owner
        instance_owner = self
        self._batch = {}
        try:
            for key, raw in data.items():
                item = self._items.get(key)
                if item is None:
                    continue  # unknown key: a pack that is no longer installed
                try:
                    item.value = item._coerce(raw)
                except Exception:  # noqa: BLE001
                    continue
        finally:
            self._batch = None
            instance_owner = previous

    def save(self) -> None:
        if not self.path:
            return
        with self._lock:
            data = {name: item.value for name, item in self._items.items()}
            try:
                payload = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)
                atomic_write_bytes(self.path, payload.encode("utf-8"))
            except OSError:
                pass

    def reset(self) -> None:
        for item in self._items.values():
            item.reset()
        self.save()

    def to_dict(self) -> dict[str, Any]:
        return {name: item.value for name, item in self._items.items()}


class DownloadConfig(Config):
    """All Multi-Function Downloader settings in one flat namespace."""

    # -- downloads ---------------------------------------------------------- #
    max_task_num = ConfigItem(3, validator=lambda v: 1 <= v <= 64, description="Concurrent tasks")
    subworker_count = ConfigItem(64, validator=lambda v: 1 <= v <= 64, description="Connections per task")
    chunk_size = ConfigItem(262144, validator=lambda v: 4096 <= v <= 8 * 1024 * 1024)
    max_retries = ConfigItem(8, validator=lambda v: 0 <= v <= 100)
    timeout = ConfigItem(15.0, validator=lambda v: 1.0 <= v <= 300.0)
    speed_limit = ConfigItem(0.0, validator=lambda v: v >= 0, description="Bytes/s, 0 = unlimited")
    verify_ssl = ConfigItem(True)
    resume_enabled = ConfigItem(True)
    auto_start = ConfigItem(True)

    # -- output ------------------------------------------------------------- #
    download_folder = ConfigItem("", description="Empty = system Downloads dir")
    #: Opt-in. The key shipped defaulted to ``True``, but it was never read, so
    #: turning it on silently would have moved every new download into a
    #: subfolder compared to what the released build actually did.
    category_by_extension = ConfigItem(False)
    keep_original_time = ConfigItem(False)
    name_template = ConfigItem("{title}.{ext}")
    conflict_policy = ConfigItem("rename", choices=("rename", "overwrite", "ask"))

    # -- network ------------------------------------------------------------ #
    user_agent = ConfigItem(
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    )
    proxy = ConfigItem("")
    referer = ConfigItem("")
    extra_headers = ConfigItem({})  # type: ignore[assignment]

    # -- behaviour ---------------------------------------------------------- #
    start_minimized = ConfigItem(False)
    #: What the window's close button does: ``ask`` (prompt each time, GD3-style),
    #: ``background`` (hide to the tray, keep running) or ``quit`` (fully exit).
    close_mode = ConfigItem("ask", choices=("ask", "background", "quit"))
    notify_on_complete = ConfigItem(True)
    sound_on_complete = ConfigItem(True)
    theme = ConfigItem("system", choices=("system", "light", "dark"))
    language = ConfigItem(
        "auto", choices=("auto", "zh_CN", "zh_TW", "en_US", "ru_RU")
    )

    # -- external tools ----------------------------------------------------- #
    # ffmpeg is optional: it is only spawned when a site hands back separate
    # video and audio streams that must be muxed. Everything else in this file
    # is self-contained — there is deliberately no aria2 RPC block, because an
    # RPC client that was never written must not be advertised as a setting.
    ffmpeg_path = ConfigItem("")

    # -- card-key license ---------------------------------------------------- #
    # The commercial gate (see platform/license.py + the `faka` backend).
    # Enforcement is on in a packaged build and dormant in a source checkout,
    # so development and the test suite never need a live server; a shipped
    # exe leaves it on and must reach ``license_server``.
    license_enabled = ConfigItem(_LICENSE_ENFORCED)
    license_server = ConfigItem("https://olithm.eu.cc")
    license_key = ConfigItem("")

    # -- browser bridge ------------------------------------------------------ #
    # Loopback only. The extension cannot read the filesystem, so it has to be
    # told where to connect: it probes ``bridge_port`` and the next
    # ``BRIDGE_PORT_SPAN`` ports (see core/server/bridge.py) and pairs with
    # ``pair_code()`` once, then keeps ``bridge_token``.
    bridge_enabled = ConfigItem(True)
    bridge_port = ConfigItem(9876, validator=lambda v: 0 <= v <= 65535)
    bridge_token = ConfigItem("")

    def resolved_folder(self) -> str:
        """``download_folder`` with a sane per-OS default."""
        folder = (self.download_folder.value or "").strip()
        if folder:
            return folder
        from pathlib import Path

        home = Path.home()
        if os.name == "nt":
            base = os.environ.get("USERPROFILE") or str(home)
            for candidate in (Path(base) / "Downloads", Path(base) / "Desktop"):
                if candidate.exists():
                    return str(candidate)
            return str(Path(base) / "Downloads")
        return str(home / "Downloads")

    def headers(self) -> dict[str, str]:
        out = dict(self.extra_headers.value or {})
        if self.referer.value:
            out.setdefault("Referer", self.referer.value)
        return out

    def task_options(self, url: str = "", **overrides: Any) -> Any:
        """Build a :class:`TaskOptions` snapshot from the current settings.

        There used to be three hand-written ``TaskOptions(...)`` call sites
        (CLI add, GUI add, GUI parse), each of which had drifted: the CLI
        silently ignored ``max_task_num``/``speed_limit`` and none of the three
        carried the output-related settings. Building the snapshot in one place
        makes "set in Settings" and "honoured by the engine" the same statement.
        """
        from ..model.task import TaskOptions

        base: dict[str, Any] = {
            "url": url,
            "output_folder": self.resolved_folder(),
            "headers": tuple(self.headers().items()),
            "user_agent": str(self.user_agent.value),
            "proxy": str(self.proxy.value),
            "referer": str(self.referer.value),
            "subworker_count": int(self.subworker_count.value),
            "max_retries": int(self.max_retries.value),
            "timeout": float(self.timeout.value),
            "verify_ssl": bool(self.verify_ssl.value),
            "chunk_size": int(self.chunk_size.value),
            "name_template": str(self.name_template.value),
            "conflict_policy": str(self.conflict_policy.value),
            "category_by_extension": bool(self.category_by_extension.value),
            "keep_original_time": bool(self.keep_original_time.value),
            "resume_enabled": bool(self.resume_enabled.value),
            "start_immediately": bool(self.auto_start.value),
        }
        base.update(overrides)
        return TaskOptions(**base)

    # -- browser bridge secrets --------------------------------------------- #

    def ensure_bridge_token(self) -> str:
        """Return the long-lived bridge token, minting it on first use.

        Persisted rather than regenerated per start so the extension pairs
        *once*; a token that changed on every launch would mean re-entering a
        code every time the app opens.
        """
        token = str(self.bridge_token.value or "").strip()
        if token:
            return token
        token = secrets.token_urlsafe(24)
        self.bridge_token.value = token
        self.save()
        return token

    def pair_code(self) -> str:
        """Six digits derived from the token, stable for as long as it is.

        Deriving (instead of storing) means there is one secret, not two to
        fall out of sync. Six digits is 10^6 — brute-forceable in principle, so
        ``/api/v1/pair`` also rate-limits failures; see ``core/server/bridge``.
        """
        token = self.ensure_bridge_token()
        digest = hashlib.sha256(("oldownl-pair:" + token).encode("utf-8")).digest()
        return f"{int.from_bytes(digest[:4], 'big') % 1_000_000:06d}"


#: Process-wide configuration instance.
config = DownloadConfig()
ConfigItem_descriptors = ConfigItem  # explicit re-export for ``from ... import``
