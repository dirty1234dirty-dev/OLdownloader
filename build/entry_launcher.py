"""PyInstaller entry point for the launcher build.

Kept separate from ``ol_downloader`` on purpose: the launcher must not bundle
the application (which is downloaded after activation), so this module imports
only ``oldl_boot``.
"""

import sys

from oldl_boot.__main__ import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
