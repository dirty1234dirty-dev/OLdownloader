"""PyInstaller entry point.

Thin on purpose: the GUI/CLI dispatch lives in ``ol_downloader.__main__`` so
that ``python -m ol_downloader`` and the packaged ``OLdownloader.exe`` behave
identically — including ``--data-dir`` and the "anything else means CLI" rule.
"""

from __future__ import annotations

import sys

from ol_downloader.__main__ import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
