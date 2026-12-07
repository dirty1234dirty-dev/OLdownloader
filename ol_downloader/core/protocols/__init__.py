"""Protocol package: import this to populate ``registry``.

``http`` and ``m3u8`` each register a handler *at module import* (the same
trick Ghost-Downloader-3's ``FeatureService`` uses to keep discovery
declarative). Importing them here — and nowhere else — means:

* ``from ol_downloader.core.protocols import registry`` always sees a fully
  populated registry;
* importing ``ol_downloader.core.protocols.m3u8`` alone still registers
  ``http`` first, because ``m3u8`` imports ``http`` for its session helpers —
  so the "M3U8 must not break HTTP registration" invariant holds on every
  code path.

:func:`load` is the explicit, idempotent entry point used by the CLI and by
apps: call it once during boot, then treat ``registry`` as read-only.
"""

from __future__ import annotations

from typing import Any

from .base import (
    Capabilities,
    ProbeResult,
    ProtocolHandler,
    ProtocolRegistry,
    Segment,
    registry,
)
from .http import HttpProtocolHandler, HttpTask
from .m3u8 import M3U8ProtocolHandler, M3U8Task

__all__ = [
    "Capabilities",
    "ProbeResult",
    "ProtocolHandler",
    "ProtocolRegistry",
    "Segment",
    "registry",
    "load",
    "handler_for",
    "create_task",
    "HttpProtocolHandler",
    "HttpTask",
    "M3U8ProtocolHandler",
    "M3U8Task",
]

#: Which ``Task`` subclass implements each handler. Keyed by class rather than
#: instance so the mapping survives handler re-registration, and kept here
#: (not on the handlers) because ``http.py`` ships without knowing about the
#: classes that come after it — adding a protocol means adding one line.
TASK_CLASSES: dict[type[ProtocolHandler], type[Any]] = {
    HttpProtocolHandler: HttpTask,
    M3U8ProtocolHandler: M3U8Task,
}


def load() -> ProtocolRegistry:
    """Import every built-in protocol module; return the live registry.

    Idempotent: Python's module cache means the handlers register exactly
    once no matter how often this is called.
    """
    import importlib

    for name in ("http", "m3u8"):
        importlib.import_module(f"{__name__}.{name}")

    return registry


def handler_for(url: str) -> ProtocolHandler | None:
    """Highest-priority handler claiming ``url`` (after :func:`load`)."""
    load()
    return registry.match(url)


def create_task(url: str, options: Any, *, name: str = "", task_id: str = "") -> Any:
    """Build the ``Task`` subclass that owns ``url``.

    Falls back to ``HttpTask`` when no handler claims the URL — HTTP is the
    terminal handler of the registry, so this only fires for a cleared
    registry, where "plain download" is the sane default.
    """
    load()
    handler = registry.match(url)
    task_cls = TASK_CLASSES.get(type(handler), HttpTask)
    label = name or options.file_name or "download"
    if task_id:
        return task_cls(label, options, task_id=task_id)
    return task_cls(label, options)
