"""``python -m ol_downloader`` — GUI by default, CLI when it sees a command.

The dispatch rule is deliberately conservative: the GUI launches only when
the command line is *empty* or carries nothing but ``--data-dir``. Any other
flag or word (``list``, ``add``, ``--help``, …) means someone wants the
headless CLI, and PySide6 is never imported on that path — the CLI must keep
running on a bare Python install.

``main`` is a plain function so the packaged exe (``build/entry.py``) and
``python -m ol_downloader`` share one dispatch instead of drifting apart.

A separate module (rather than a ``console_scripts`` entry point alone) so the
package is runnable from a checkout with no installation step, which is how
the tests invoke it.
"""

from __future__ import annotations

import sys
from typing import Sequence


def _wants_gui(argv: Sequence[str]) -> bool:
    """True when ``argv`` asks for nothing but an optional ``--data-dir``."""
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg == "--data-dir":
            index += 2
            continue
        if arg.startswith("--data-dir="):
            index += 1
            continue
        return False
    return True


def main(argv: Sequence[str] | None = None) -> int:
    """Run the GUI or the CLI, whichever ``argv`` asks for. Returns the exit code."""
    args = [str(a) for a in (list(sys.argv[1:]) if argv is None else list(argv))]
    if _wants_gui(args):
        from .ui.app import run_app

        return run_app(args)

    from .cli.main import main as cli_main

    return cli_main(args)


if __name__ == "__main__":
    raise SystemExit(main())
