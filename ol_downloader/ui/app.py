"""``run_app`` — boot sequence for the GUI.

Order is not arbitrary; each step exists because a later one depends on it:

1. **``--data-dir`` first.** ``platform.paths`` computes ``TASKS_FILE`` and
   ``CONFIG_FILE`` at import time, so the override must land before
   ``paths`` is imported — the rule the CLI documents too.
2. **Config before theme**, because the theme mode lives in config.
3. **DPI policy before ``QApplication``** — Qt reads it once, at construction.
4. **Dispatcher before ``startup()``**, so the first engine signal is already
   marshalled onto the Qt event loop instead of landing on a worker thread.
5. **``startup()`` before the window**, so the first paint shows restored
   tasks rather than an empty list that fills in a moment later.

Everything after ``app.exec()`` is teardown: the window's ``shutdown()``
closes the engine exactly once, and the ``finally`` block covers construction
failures that happen before a window exists.
"""

from __future__ import annotations

import sys
from typing import Any

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication

from . import theme

__all__ = ["run_app", "split_data_dir"]


class _QtPoster(QObject):
    """Marshals callables from any thread onto the GUI thread.

    ``LoopRunner.post`` is called from the engine's own thread — for instance
    when the browser bridge adds a task. The obvious dispatcher,
    ``QTimer.singleShot(0, thunk)``, silently does nothing there: a single-shot
    timer is bound to the *calling* thread's event loop, and the engine thread
    has none, so the callback never runs. The task then downloads (the GUI's
    own timer keeps the speed readout moving) while never appearing in the list.

    A queued signal has no such problem: emitting it from the engine thread
    hands the slot to the GUI thread's event loop, which is the documented Qt
    way to cross a thread boundary.
    """

    posted = Signal(object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.posted.connect(self._run, Qt.ConnectionType.QueuedConnection)

    def _run(self, thunk: Any) -> None:
        try:
            thunk()
        except Exception:  # noqa: BLE001 - a bad callback must not kill the app
            import traceback

            traceback.print_exc()


def _qt_dispatcher(app: QApplication) -> Any:
    """A ``LoopRunner`` dispatcher that lands on ``app``'s (GUI) thread."""
    poster = _QtPoster(app)
    app._ol_poster = poster  # type: ignore[attr-defined]  # keep it alive
    return poster.posted.emit


def split_data_dir(argv: list[str]) -> tuple[str | None, list[str]]:
    """Pull ``--data-dir [path]`` / ``--data-dir=path`` out of ``argv``.

    Returns ``(data_dir, rest)``. ``rest`` is what is left for anyone who
    wants to see the other flags; the GUI itself consumes none of them.
    """
    data_dir: str | None = None
    rest: list[str] = []
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg == "--data-dir" and index + 1 < len(argv):
            data_dir = argv[index + 1]
            index += 2
            continue
        if arg.startswith("--data-dir="):
            data_dir = arg.split("=", 1)[1]
            index += 1
            continue
        rest.append(arg)
        index += 1
    return data_dir, rest


def _retheme(app: QApplication, key: str, value: Any) -> None:
    if key == "theme":
        theme.apply_theme(app, str(value))


def run_app(argv: list[str] | None = None) -> int:
    """Create the QApplication, boot the engine, run the window.

    ``argv`` defaults to ``sys.argv[1:]``; only ``--data-dir`` is honoured.
    Returns the Qt exit code (0 on a clean quit).
    """
    raw = [str(a) for a in (list(sys.argv[1:]) if argv is None else list(argv))]
    data_dir, _rest = split_data_dir(raw)

    # 1. Paths before anything reads them.
    from ..platform import paths

    if data_dir:
        paths.set_data_dir(data_dir)

    # Keep an already-exported unpacked extension in step with this build.
    # Chrome loads it by path and caches the files, so without this a user who
    # exported once keeps running that version's JavaScript forever and every
    # extension fix looks like it did nothing.
    paths.sync_exported_extension(paths.DATA_DIR)

    from ..core.config.cfg import config

    config.path = str(paths.CONFIG_FILE)
    config.load()

    # 2b. Language before any widget exists: every string below is resolved
    #     through ol_downloader.i18n, so the locale has to be live first.
    from .. import i18n

    i18n.bind_config(config)

    # 2. DPI rounding must precede QApplication.
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )

    app = QApplication.instance()
    if app is None:
        app = QApplication([sys.argv[0]])
    app.setApplicationName("OLdownloader")
    app.setOrganizationName("OLdownloader")
    app.setQuitOnLastWindowClosed(True)
    app.setFont(theme.app_font())

    # 3. Theme before the window exists, so nothing is born unstyled.
    theme.apply_theme(app, config.get("theme"))
    config.changed.connect(lambda key, value, _app=app: _retheme(_app, key, value))

    # 4. Engine with the Qt dispatcher already installed.
    from ..core.engine.runner import LoopRunner
    from ..core.engine.service import TaskService
    from ..core.engine.store import TaskStore
    from ..platform.license import LicenseGate

    # Card-key license gate. Built before the engine so the guard is in place
    # for the very first add (including one arriving over the bridge). The
    # online check is best-effort at boot; a failure simply leaves it locked
    # and the window offers the activation dialog.
    gate = LicenseGate(config)
    gate.refresh()

    runner = LoopRunner()
    runner.set_dispatcher(_qt_dispatcher(app))
    store = TaskStore(str(paths.TASKS_FILE))
    service = TaskService(
        store,
        runner=runner,
        max_task_num=int(config.get("max_task_num") or 3),
        guard=gate.admit,
    )
    service.startup()

    # 4b. Loopback bridge for the browser extension and the web console.
    #     Started *after* the engine so the very first extension request hits
    #     a queue that already holds the restored tasks, and *before* the
    #     window so Settings can report a real URL instead of "starting".
    from ..core.server import BridgeHost

    bridge = BridgeHost(runner, service=service, config=config)
    bridge.start(on_ready=lambda host: None)

    # 5. Window last, so the first frame shows restored tasks.
    from .window import MainWindow

    window: MainWindow | None = None
    try:
        window = MainWindow(service)
        window.bridge = bridge
        window.gate = gate
        window.show()
        window.maybe_prompt_activation()
        if window.start_hidden:
            if window.tray is not None:
                window.hide()
            else:
                window.showMinimized()
        return int(app.exec())
    finally:
        if window is None:
            # Nothing constructed a window (an exception during MainWindow),
            # so the loop is still alive: close the socket before the service
            # tears the loop down underneath it.
            bridge.stop(wait=2.0)
            service.close()
        else:
            window.shutdown()
