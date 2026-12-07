"""Hand a path to the desktop shell.

Separated from the UI layer because the loopback bridge (``core/server``) has
to be able to answer an "open folder" action from the browser extension
without importing Qt — and because a headless ``oldl serve`` must fail the
same way the GUI does: by doing nothing, not by raising.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

__all__ = ["open_in_file_manager", "open_path"]

#: Seconds before we stop waiting on a launcher. ``xdg-open`` on a desktop
#: without a file manager can block for a long time; a download manager must
#: never let that stall its control socket.
_TIMEOUT = 5.0


def open_path(path: str) -> bool:
    """Open ``path`` with the OS default handler. Returns success."""
    if not path:
        return False
    try:
        if os.name == "nt":
            os.startfile(path)  # type: ignore[attr-defined]  # noqa: S606
            return True
        opener = "open" if sys.platform == "darwin" else "xdg-open"
        if shutil.which(opener) is None:
            return False
        subprocess.Popen(
            [opener, path],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True
    except Exception:  # noqa: BLE001 - a refused launch is not an error
        return False


def open_in_file_manager(path: str) -> bool:
    """Reveal ``path`` (or its parent) in the file manager.

    Prefers the platform's "select this file" verb so the user lands on the
    download rather than in a directory they then have to search.
    """
    if not path:
        return False
    target = path
    if os.path.isdir(path):
        folder, target = path, ""
    else:
        folder = os.path.dirname(path) or path
    try:
        if os.name == "nt":
            if target:
                subprocess.Popen(
                    ["explorer", "/select,", os.path.normpath(target)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            else:
                os.startfile(os.path.normpath(folder))  # type: ignore[attr-defined]  # noqa: S606
            return True
        if sys.platform == "darwin" and target:
            subprocess.Popen(
                ["open", "-R", target],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
    except Exception:  # noqa: BLE001
        return False
    return open_path(folder)
