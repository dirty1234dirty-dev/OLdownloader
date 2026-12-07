"""Headless front-end (``oldl``).

``main`` is re-exported so callers can do ``from ol_downloader.cli import
main`` without knowing the module layout. Nothing here imports Qt: the CLI is
the proof that ``core`` stands alone.

``python -m ol_downloader.cli`` and ``python -m ol_downloader`` are the two
runnable entry points; ``.main`` itself stays import-only so that runpy never
executes it under two names.
"""

from __future__ import annotations

from .main import EXIT_ERROR, EXIT_OK, EXIT_USAGE, build_parser, main

__all__ = ["main", "build_parser", "EXIT_OK", "EXIT_ERROR", "EXIT_USAGE"]
