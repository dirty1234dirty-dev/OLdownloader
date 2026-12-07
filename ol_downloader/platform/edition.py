"""Build edition flag.

Two editions ship from one tree:

* **Free / community** — published on GitHub Releases; the card-key gate is
  compiled out, so the app runs without any activation.
* **Commercial** — the default build, which enforces the card key.

The choice is made by the build driver (``build/entry_free.py`` sets
``OLDL_FREE_EDITION=1`` before the package is imported), so a plain source
checkout (where enforcement is already dormant) and the commercial build are
unchanged by this module.
"""

from __future__ import annotations

import os

__all__ = ["FREE"]

#: True in the free/community build. Read once at import; the flag is fixed for
#: the life of the process.
FREE = os.environ.get("OLDL_FREE_EDITION", "") == "1"
