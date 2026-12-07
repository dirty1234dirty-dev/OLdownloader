"""``Extractor`` base class — yt-dlp's ``InfoExtractor`` shape, trimmed.

Modelled directly on yt-dlp ``extractor/common.py``:

* ``valid_urls`` is our ``_VALID_URL``: a list of regex strings. yt-dlp stores
  one big alternation string; a list is easier to compose per site and joins
  into the same thing at compile time.
* ``suitable(url)`` is the classmethod yt-dlp uses to route a URL to exactly
  one extractor. It compiles lazily and caches on the class, because
  ``suitable()`` runs for every URL the clipboard sniffer sees.
* ``priority`` orders the registry (higher wins). This is *not* a yt-dlp
  concept — yt-dlp relies on list order alone — but Ghost-Downloader-3's
  ``FeatureService`` ranks parsers this way and it keeps "site A beats site B"
  declarative instead of positional.
* ``extract()`` is **async** even though most extractors only scrape HTML.
  The whole core speaks ``aiohttp`` (aiohttp has no blocking API worth
  wrapping), so a synchronous contract would force every network extractor to
  invent a private event loop. Callers that are themselves synchronous use
  :func:`Extractor.extract_sync`.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any, ClassVar

from .info import MediaInfo

__all__ = ["Extractor"]


class Extractor:
    """Base class for every site extractor.

    Subclasses set ``valid_urls`` (or override :meth:`suitable`) and implement
    :meth:`extract`. Instantiation is cheap and stateless — all state lives on
    the instance during a single :meth:`extract` call, exactly like yt-dlp's
    per-call ``_WEBPAGE_TESTS``-free extractors.
    """

    #: Short machine name, used as ``MediaInfo.extractor`` (yt-dlp ``ie_key``).
    name: ClassVar[str] = ""
    #: Regex strings; any match means "I can handle this URL" (yt-dlp ``_VALID_URL``).
    valid_urls: ClassVar[list[str]] = []
    #: Registry order key; higher priority is consulted first.
    priority: ClassVar[int] = 0
    #: Set False for extractors that need cookies/login (yt-dlp ``working()``).
    working: ClassVar[bool] = True

    _compiled: ClassVar[tuple[re.Pattern[str], ...] | None] = None

    # -- matching ----------------------------------------------------------- #

    @classmethod
    def _patterns(cls) -> tuple[re.Pattern[str], ...]:
        """Compiled ``valid_urls``, cached per class (yt-dlp ``_VALID_URL_RE``).

        The cache key is the class itself, so a subclass that overrides
        ``valid_urls`` gets its own tuple — no stale inheritance.
        """
        cached = cls.__dict__.get("_compiled")
        if cached is None:
            # No re.VERBOSE: URL patterns routinely contain "#" fragments, and
            # in verbose mode "#" starts a comment that silently eats them.
            cached = tuple(re.compile(rx, re.IGNORECASE) for rx in cls.valid_urls)
            cls._compiled = cached
        return cached

    @classmethod
    def suitable(cls, url: str) -> bool:
        """True when this extractor claims ``url`` (yt-dlp ``suitable()``).

        Patterns are *searched*, not anchored, which is why site patterns
        should start with ``^`` when they must pin the host — the same
        convention yt-dlp's ``_VALID_URL`` follows.
        """
        if not cls.valid_urls:
            return False
        return any(rx.search(url) for rx in cls._patterns())

    # -- extraction --------------------------------------------------------- #

    async def extract(self, url: str) -> MediaInfo:
        """Resolve ``url`` into a :class:`MediaInfo`.

        Never raises for "not my URL" — the registry only routes URLs that
        :meth:`suitable` accepted. Failures *inside* an extraction should be
        turned into an empty/partial ``MediaInfo`` by the subclass when the
        failure is merely "no media here"; only genuinely broken input may
        raise.
        """
        raise NotImplementedError

    def extract_sync(self, url: str, *, timeout: float | None = None) -> MediaInfo:
        """Blocking wrapper for headless callers (CLI, tests).

        Refuses to run inside a live event loop rather than deadlock: Qt
        integrations must await :meth:`extract` instead.
        """
        if _in_running_loop():
            raise RuntimeError(
                "extract_sync() cannot run inside an event loop; await extract() instead"
            )
        return asyncio.run(asyncio.wait_for(self.extract(url), timeout))

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<{type(self).__name__} priority={self.priority}>"


def _in_running_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


_ = Any  # keep the typing import meaningful for type checkers
