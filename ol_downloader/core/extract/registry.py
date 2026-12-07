"""``ExtractorRegistry`` — ordered extractor routing with a generic fallback.

A hybrid of two references (§9.5 of ``docs/ARCHITECTURE_RESEARCH.md``):

* yt-dlp keeps an ordered extractor list where the first ``suitable()`` match
  wins, with ``generic.py`` as the always-last fallback;
* you-get routes by *priority* rather than list position alone.

We keep both: registrations are sorted by ``priority`` (descending, stable so
equal priorities preserve registration order) and ``GenericExtractor`` is
pinned to the end unconditionally, so a mis-prioritised site extractor can
never hide the fallback.

A module-level :data:`registry` singleton mirrors the protocol registry in
``core.protocols.base``; built-in extractors register themselves when
``core.extract`` is imported.
"""

from __future__ import annotations

from typing import Iterable, Iterator

from .base import Extractor
from .generic import GenericExtractor
from .info import MediaInfo

__all__ = ["ExtractorRegistry", "registry"]


class ExtractorRegistry:
    """Ordered list of extractor instances; first match wins, generic last."""

    def __init__(self, extractors: Iterable[Extractor] | None = None) -> None:
        self._extractors: list[Extractor] = []
        # The fallback is part of the contract, not an optional extra: an
        # empty registry must still answer `match()` for any URL.
        self.register(GenericExtractor())
        for extractor in extractors or ():
            self.register(extractor)

    # -- registration ------------------------------------------------------- #

    def register(self, extractor: Extractor | type[Extractor]) -> Extractor:
        """Add ``extractor`` (instance or class) and re-establish ordering."""
        if isinstance(extractor, type):
            extractor = extractor()
        # Replace a previous registration of the same extractor type so a
        # double import cannot produce duplicates (mirrors `register()` on the
        # protocol registry, which is idempotent by construction of imports).
        self._extractors = [e for e in self._extractors if type(e) is not type(extractor)]
        self._extractors.append(extractor)
        self._extractors.sort(key=self._order_key)
        return extractor

    def unregister(self, extractor: Extractor | type[Extractor]) -> None:
        target = extractor if not isinstance(extractor, type) else type(extractor)
        self._extractors = [
            e for e in self._extractors if e is not target and type(e) is not target
        ]

    @staticmethod
    def _order_key(extractor: Extractor) -> tuple[int, int]:
        """Sort key: priority descending, generic forced to the very end.

        The boolean second term is what guarantees "generic is ALWAYS last"
        even if someone registers it with a huge priority.
        """
        is_generic = isinstance(extractor, GenericExtractor)
        return (1 if is_generic else 0, -extractor.priority)

    # -- routing ------------------------------------------------------------ #

    def match(self, url: str) -> Extractor | None:
        """First extractor whose ``suitable()`` accepts ``url``.

        Falls through to :class:`GenericExtractor` because it suits every URL
        and sits last; ``None`` is therefore only reachable on an empty
        registry (or one whose generic entry was explicitly unregistered).
        """
        for extractor in self._extractors:
            try:
                if extractor.suitable(url):
                    return extractor
            except Exception:  # noqa: BLE001 - a broken pattern must not hide others
                continue
        return None

    async def extract(self, url: str) -> MediaInfo:
        """Route ``url`` and run the chosen extractor."""
        extractor = self.match(url)
        if extractor is None:
            return MediaInfo(webpage_url=url)
        return await extractor.extract(url)

    def list_all(self) -> list[Extractor]:
        """Registry contents in match order (generic last)."""
        return list(self._extractors)

    def clear(self) -> None:
        """Drop every extractor *including* the generic fallback."""
        self._extractors.clear()

    def restore_fallback(self) -> GenericExtractor:
        """Re-install :class:`GenericExtractor` after :meth:`clear` (tests)."""
        return self.register(GenericExtractor())  # type: ignore[return-value]

    def __len__(self) -> int:
        return len(self._extractors)

    def __iter__(self) -> Iterator[Extractor]:
        return iter(self._extractors)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        names = [type(e).__name__ for e in self._extractors]
        return f"<ExtractorRegistry {names}>"


#: Process-wide registry. Built-ins attach themselves from ``__init__``.
registry = ExtractorRegistry()
