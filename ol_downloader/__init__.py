"""Multi-Function Downloader — a cross-platform multi-protocol downloader.

The package is split into three layers:

``ol_downloader.core``
    Pure Python + asyncio. No Qt, no Android, no UI imports. This layer owns the
    task model, the download engine, protocol handlers and extractors.

``ol_downloader.ui``
    PySide6 desktop shell. Imports ``core``; ``core`` never imports ``ui``.

``ol_downloader.platform``
    Thin shims over OS differences (paths, ``pwrite``, notifications).

Architecture research and provenance live in ``docs/ARCHITECTURE_RESEARCH.md``.
"""

__version__ = "1.1.6"
APP_NAME = "Multi-Function Downloader"

__all__ = ["__version__", "APP_NAME"]
