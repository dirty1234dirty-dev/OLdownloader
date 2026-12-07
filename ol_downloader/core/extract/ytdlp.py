"""The optional yt-dlp extractor: hundreds of sites, only if yt-dlp is there.

Design decisions, all of which come back to *"yt-dlp must never become a
required dependency of the core"* (§10 of ``docs/ARCHITECTURE_RESEARCH.md``):

* **Registration is unconditional, routing is not.** :meth:`YtDlpExtractor.suitable`
  returns ``False`` when the package is missing, so the registry routes those
  URLs to :class:`~ol_downloader.core.extract.generic.GenericExtractor`
  exactly as if this class did not exist. Registering conditionally instead
  would make ``registry.list_all()`` depend on the machine, and a test that
  only passes when an optional wheel happens to be installed is a test that
  will fail in CI.
* **Delegation, never re-implementation.** yt-dlp's ``extract_info`` returns
  the dict our adapter already knows how to fold into :class:`MediaInfo`; we
  add no scraping of our own on top of it.
* **The host list is ours, not yt-dlp's.** Pulling every URL through yt-dlp
  would slow the common case (a plain ``.mp4`` link) and hide failures
  behind a third-party stack trace. Only hosts whose URLs are signed,
  manifested or otherwise unreachable by a plain GET are listed here.
"""

from __future__ import annotations

import asyncio
from typing import ClassVar

from . import yt_dlp_adapter
from .base import Extractor
from .generic import GenericExtractor
from .info import MediaInfo

__all__ = ["YtDlpExtractor", "YT_DLP_HOSTS"]


#: Hosts that need a real extractor: streaming manifests, signed URLs or
#: JS-rendered players. Everything else is left to the generic path.
YT_DLP_HOSTS: tuple[str, ...] = (
    r"(?:www\.)?youtube\.com",
    r"youtu\.be",
    r"(?:www\.)?youtube-nocookie\.com",
    r"(?:www\.)?vimeo\.com",
    r"player\.vimeo\.com",
    r"(?:www\.)?twitch\.tv",
    r"clips\.twitch\.tv",
    r"(?:www\.)?dailymotion\.com",
    r"(?:www\.)?soundcloud\.com",
    r"(?:www\.)?spotify\.com",
    r"(?:www\.)?archive\.org",
    r"(?:www\.)?reddit\.com",
    r"(?:www\.)?x\.com",
    r"(?:www\.)?twitter\.com",
    r"(?:www\.)?instagram\.com",
    r"(?:www\.)?facebook\.com",
    r"(?:www\.)?nicovideo\.jp",
)


class YtDlpExtractor(Extractor):
    """Delegate to yt-dlp when installed, otherwise step aside."""

    name = "yt-dlp"
    priority = 10

    # Built from the host list at import: one pattern per host keeps each
    # one readable and lets a missing ``^`` be spotted in review.
    valid_urls: ClassVar[list[str]] = [rf"^https?://{host}" for host in YT_DLP_HOSTS]

    @classmethod
    def suitable(cls, url: str) -> bool:
        """Claim the URL only when yt-dlp can actually service it.

        Overriding rather than setting ``priority`` alone: ``suitable`` is
        consulted before any work happens, so "not installed" must short
        circuit there instead of inside ``extract``.
        """
        if not yt_dlp_adapter.available():
            return False
        return super().suitable(url)

    async def extract(self, url: str) -> MediaInfo:
        """yt-dlp's answer, or the generic answer when yt-dlp has none.

        The fallback matters even with yt-dlp installed: it refuses plenty of
        URLs it nominally suits (age gates, region locks), and "raise" would
        turn a recoverable page into a failed task.

        The adapter is synchronous (yt-dlp has no async API), so it runs on a
        worker thread: a ten second handshake must not freeze the GUI's event
        loop, which is the same rule the rest of ``core.extract`` follows by
        being async in the first place.
        """
        try:
            info = await asyncio.to_thread(yt_dlp_adapter.extract, url)
        except Exception:  # noqa: BLE001 - third-party code must not escape
            info = None
        if info is None or (not info.formats and not info.entries):
            return await GenericExtractor().extract(url)
        return info
