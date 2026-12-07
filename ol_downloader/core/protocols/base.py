"""Protocol handler base + registry.

Follows two references at once:

* Ghost-Downloader-3 ``FeatureService``: ordered parsers, first ``match()``
  wins, plus a *passive* match used for clipboard/sniffer suggestions that do
  not commit to creating a task.
* you-get ``url_to_module``: a domain/scheme → module mapping that lets a
  protocol live in its own file (and, later, its own feature pack).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence
from urllib.parse import urlparse

__all__ = [
    "Capabilities",
    "ProbeResult",
    "ProtocolHandler",
    "ProtocolRegistry",
    "registry",
]


@dataclass(frozen=True, slots=True)
class Capabilities:
    """What a protocol can do — drives which UI affordances appear."""

    supports_range: bool = True
    supports_pause: bool = True
    supports_seed: bool = False
    multi_file: bool = False
    requires_runtime: bool = False  # e.g. FFmpeg for HLS fMP4


@dataclass(slots=True)
class ProbeResult:
    """Everything learned *before* the first byte is written."""

    url: str
    final_url: str = ""
    file_name: str = ""
    size: int = 0
    supports_range: bool = False
    etag: str = ""
    last_modified: str = ""
    content_type: str = ""
    #: For multi-file protocols: explicit fragment/segment list.
    segments: list["Segment"] = field(default_factory=list)
    headers: dict[str, str] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)

    def validators(self) -> dict[str, str]:
        """Headers that tell us whether a resumed file is still valid."""
        out: dict[str, str] = {}
        if self.etag:
            out["If-Range"] = self.etag
        elif self.last_modified:
            out["If-Range"] = self.last_modified
        return out


@dataclass(slots=True)
class Segment:
    """One contiguous byte range (HTTP) or one media fragment (HLS)."""

    index: int
    start: int = 0
    end: int = -1  # inclusive; -1 == until EOF
    url: str = ""
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def length(self) -> int:
        return 0 if self.end < 0 else self.end - self.start + 1


class ProtocolHandler:
    """Base class for a download protocol.

    Subclasses declare ``schemes`` and ``priority``; the registry picks the
    highest-priority handler whose ``match()`` returns True.
    """

    scheme: tuple[str, ...] = ()
    priority: int = 0
    name: str = ""
    capabilities: Capabilities = Capabilities()

    #: Compiled patterns for passive matching (clipboard suggestions).
    passive_patterns: tuple[str, ...] = ()

    def match(self, url: str) -> bool:
        parsed = urlparse(url)
        scheme = (parsed.scheme or "").lower()
        if scheme in self.scheme:
            return True
        return False

    def match_passive(self, url: str) -> bool:
        """Cheap check used by the sniffer/clipboard — must not raise."""
        if self.match(url):
            return True
        for pattern in self.passive_patterns:
            if re.search(pattern, url, re.IGNORECASE):
                return True
        return False

    async def probe(self, url: str, options: Any) -> ProbeResult:  # pragma: no cover
        raise NotImplementedError

    def build_steps(self, probe: ProbeResult, task: Any) -> list[Any]:  # pragma: no cover
        raise NotImplementedError

    def __repr__(self) -> str:  # pragma: no cover
        return f"<{type(self).__name__} schemes={self.scheme} priority={self.priority}>"


class ProtocolRegistry:
    """Ordered handler list. First match wins; generic handlers sort last."""

    def __init__(self) -> None:
        self._handlers: list[ProtocolHandler] = []

    def register(self, handler: ProtocolHandler) -> ProtocolHandler:
        self._handlers.append(handler)
        self._handlers.sort(key=lambda h: -h.priority)
        return handler

    def unregister(self, handler: ProtocolHandler | type) -> None:
        self._handlers = [
            h for h in self._handlers if h is not handler and type(h) is not handler
        ]

    @property
    def handlers(self) -> Sequence[ProtocolHandler]:
        return tuple(self._handlers)

    def match(self, url: str) -> ProtocolHandler | None:
        for handler in self._handlers:
            try:
                if handler.match(url):
                    return handler
            except Exception:  # noqa: BLE001 - a broken handler must not hide others
                continue
        return None

    def match_passive(self, url: str) -> ProtocolHandler | None:
        for handler in self._handlers:
            try:
                if handler.match_passive(url):
                    return handler
            except Exception:  # noqa: BLE001
                continue
        return None

    def by_scheme(self, scheme: str) -> ProtocolHandler | None:
        for handler in self._handlers:
            if scheme in handler.scheme:
                return handler
        return None

    def schemes(self) -> Iterable[str]:
        for handler in self._handlers:
            yield from handler.scheme

    def clear(self) -> None:
        self._handlers.clear()


#: Process-wide registry, populated by ``ol_downloader.core.protocols.load()``.
registry = ProtocolRegistry()
