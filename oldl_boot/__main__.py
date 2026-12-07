"""Launcher entry point.

Order of operations:

1. create the single ``QApplication`` (the app reuses it),
2. run the card-key gate + download the encrypted bundle (``BootWindow``),
3. install it, put it on ``sys.path`` and hand off to ``ol_downloader.ui.app``.

Nothing of ``ol_downloader`` is imported until step 3, and the launcher build
excludes it, so the shipped exe contains no application code.
"""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from .bootwindow import BootWindow


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)

    app = QApplication.instance()
    if app is None:
        app = QApplication([sys.argv[0]])
    app.setApplicationName("Multi-Function Downloader")
    app.setOrganizationName("Multi-Function Downloader")

    window = BootWindow()
    accepted = window.exec()
    if not accepted or window.install_dir is None:
        return 1
    return _launch_app(window.install_dir, args)


def _launch_app(install_dir: Path, args: list[str]) -> int:
    # The decrypted tree is a plain directory of .pyc; make it importable.
    entry = str(install_dir)
    if entry not in sys.path:
        sys.path.insert(0, entry)
    from ol_downloader.ui.app import run_app  # noqa: PLC0415 - deferred by design

    return run_app(args)


if __name__ == "__main__":
    raise SystemExit(main())
