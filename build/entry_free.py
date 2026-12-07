"""PyInstaller entry point for the free/community build.

Identical to ``entry.py`` except that it marks this process as the free edition
before ``ol_downloader`` is imported, which compiles the card-key gate out
(``ol_downloader.platform.edition.FREE``). Nothing else changes: the window, the
engine, the CLI and the bridge are the same code.
"""

from __future__ import annotations

import os
import sys

os.environ["OLDL_FREE_EDITION"] = "1"

from ol_downloader.__main__ import main  # noqa: E402 - must follow the flag

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
