"""``python -m ol_downloader.cli`` — the package-local form of the CLI.

Separate from ``main.py`` on purpose: runpy executes a package's ``__main__``
module *in addition to* the imports the package already made, so putting the
guard in ``main.py`` would run it twice and warn.
"""

from __future__ import annotations

from .main import main

if __name__ == "__main__":
    raise SystemExit(main())
