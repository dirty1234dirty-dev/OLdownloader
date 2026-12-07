"""Fluent desktop shell built on PySide6.

Boundary rule (``docs/ARCHITECTURE_RESEARCH.md`` §9.6): everything in
``ol_downloader.ui`` may import ``core``/``platform``; nothing in ``core``
may import ``ui`` or PySide6. That is what keeps the engine runnable from the
CLI, the tests and a future Android host without dragging Qt along.

Typical use::

    from ol_downloader.ui import run_app
    raise SystemExit(run_app())
"""

from __future__ import annotations

from .app import run_app
from .window import MainWindow

__all__ = ["MainWindow", "run_app"]
