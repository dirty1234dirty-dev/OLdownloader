"""``MainWindow`` — the frameless Fluent shell.

Layout, top to bottom::

    ┌──────────────────────────────────────────────────────┐
    │ title bar  [icon] OLdownloader   [+]      [_][□][×]  │
    ├────────┬─────────────────────────────────────────────┤
    │  nav   │                                             │
    │  rail  │   QStackedWidget: Home | Settings | About   │
    │  64/200│                                             │
    ├────────┴─────────────────────────────────────────────┤
    │ status strip: 12.4 MB/s  ·  3 running  ·  12 total   │
    └──────────────────────────────────────────────────────┘

Two ownership rules matter here:

* The window owns **one** timer. It drives ``service.emit_progress()`` (the
  engine has no scheduler for the UI's eyes) *and* repaints the status strip.
  Two timers would let speed and progress drift apart.
* The window never mutates a task — it asks :class:`TaskService`, exactly
  like every other view object.

Frameless means we reimplement the four things the OS window border used to
give us: dragging, double-click maximize, the caption buttons and edge
resizing (``QWindow.startSystemResize`` — the compositor does the work, so
there is no manual repaint loop).
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import traceback
from typing import Any

from PySide6.QtCore import (QEvent, QEasingCurve, QPoint, QRect, QSize, Qt,
                            QTimer, QVariantAnimation, Signal)
from PySide6.QtGui import (QCloseEvent, QCursor, QGuiApplication, QKeySequence,
                            QMouseEvent, QShortcut)
from PySide6.QtWidgets import (QCheckBox, QFrame, QHBoxLayout, QLabel,
                               QMainWindow, QMenu, QMessageBox, QPushButton,
                               QStackedWidget, QSystemTrayIcon, QVBoxLayout,
                               QWidget)

from . import theme
from .. import i18n
from ..core.config.cfg import config
from ..i18n import tr, trn
from .components import (ValueLabel, CaptionLabel, SpeedGraph, ToolButton,
                          dismiss_toasts, human_bytes, icon_label)
from .pages import AboutPage, HomePage, SettingsPage
from .shortcuts import SHORTCUTS, hinted as _hinted

__all__ = ["MainWindow", "NAV_COLLAPSED", "NAV_EXPANDED"]

NAV_COLLAPSED = 64
NAV_EXPANDED = 200
#: Width of the dead zone that turns a press into an edge-resize.
BORDER = 6
TICK_MS = 100


class _Root(QWidget):
    """Central widget that reports edge hits to its shell."""

    def __init__(self, shell: "MainWindow") -> None:
        super().__init__(shell)
        self._shell = shell
        self.setMouseTracking(True)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: D102
        if event.button() == Qt.MouseButton.LeftButton:
            edges = self._shell.edges_at(event.position().toPoint())
            if edges and self._shell.begin_resize(edges):
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: D102
        if event.buttons() & Qt.MouseButton.LeftButton:
            # One resize per press. Re-arming on every move would call
            # startSystemResize dozens of times per drag on backends where it
            # returns asynchronously, and each call is a fresh compositor grab.
            if not self._shell.resizing:
                edges = self._shell.edges_at(event.position().toPoint())
                if edges and self._shell.begin_resize(edges):
                    event.accept()
                    return
        else:
            self._shell.update_cursor(
                self._shell.edges_at(event.position().toPoint())
            )
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: D102
        self._shell.resizing = False
        # The press may have gone to the compositor, so this widget's own move
        # events stopped arriving mid-drag; re-derive the cursor from the real
        # pointer instead of trusting the stale edge hit.
        self._shell.force_cursor_sync()
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event: QEvent) -> None:  # noqa: D102
        self._shell.update_cursor(Qt.Edges())
        super().leaveEvent(event)


class _TitleBar(QFrame):
    """Drag surface: events reach it when a child label ignores them."""

    def __init__(self, shell: "MainWindow") -> None:
        super().__init__(shell)
        self._shell = shell
        self.setObjectName("titleBar")
        self.setFixedHeight(44)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: D102
        if event.button() == Qt.MouseButton.LeftButton:
            self._shell.begin_drag(event.globalPosition().toPoint())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: D102
        if self._shell.dragging and (
            event.buttons() & Qt.MouseButton.LeftButton
        ):
            self._shell.drag_to(event.globalPosition().toPoint())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: D102
        self._shell.end_drag()
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: D102
        if event.button() == Qt.MouseButton.LeftButton:
            self._shell.toggle_maximized()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class MainWindow(QMainWindow):
    """Frameless application window: title bar, nav rail, page stack, tray."""

    #: Number of downloads a dialog confirmed (the shell may echo it).
    added = Signal(int)
    #: Emitted from the periodic license worker thread; delivers the refresh
    #: back onto the GUI thread (Qt auto-queues cross-thread signal emits).
    _licenseChecked = Signal()

    def __init__(self, service: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.service = service
        self.closed = False
        self._force_quit = False
        self._maximized = False
        self._normal_geometry = QRect()
        self._nav_expanded = False
        self._nav_anim: QVariantAnimation | None = None
        self._drag_origin: QPoint | None = None
        self.resizing = False
        #: Last edge set handed to ``update_cursor``, so the 100 ms sync timer
        #: does not re-polish the widget every tick. ``None`` means "forget the
        #: cache and repaint", which is what a drag release needs.
        self._cursor_edges: Qt.Edges | None = Qt.Edges()
        self.tray: QSystemTrayIcon | None = None
        self._tray_menu: QMenu | None = None
        self._tray_actions: tuple[Any, ...] = ()
        #: Read by :func:`ol_downloader.ui.app.run_app` after ``show()``.
        self.start_hidden = False
        #: The loopback bridge host, if :func:`ol_downloader.ui.app.run_app`
        #: started one. Typed ``Any`` because ``core`` must not import Qt —
        #: the attribute is set from the outside, never constructed here.
        self.bridge: Any = None
        #: The card-key gate, set by ``run_app`` (typed Any for the same
        #: reason as ``bridge``). When ``None`` the app is ungated (tests).
        self.gate: Any = None
        #: Whether the status strip currently shows a license-lock message, so
        #: unlocking can clear it. A flag, not a string match on the previous
        #: text: the lock reason differs every time, so "starts with the empty
        #: reason" never matched and the strip stayed locked after re-activation.
        self._hint_locked = False

        self._initWidget()
        self._initLayout()
        self._initConnection()
        self._initData()

    # -- 4-phase init ------------------------------------------------------- #

    def _initWidget(self) -> None:
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.setWindowTitle("OLdownloader")
        self.setWindowIcon(theme.icon("app"))
        self.setMinimumSize(900, 620)
        self.resize(1180, 780)

        # -- title bar ------------------------------------------------------ #
        self.dragging = False
        self.title_bar = _TitleBar(self)

        self.brand_icon = icon_label("app", 18, self.title_bar)
        self.brand_label = QLabel("OLdownloader", self.title_bar)
        self.add_button = ToolButton(parent=self.title_bar)
        self.add_button.setObjectName("titleBarAdd")
        self.add_button.set_icon("add")
        self.add_button.setIconSize(QSize(16, 16))
        self.add_button.setToolTip(_hinted(tr("shell.add_download"), "add"))

        self.btn_min = self._window_button(
            "minimize", "min", tr("shell.window.minimize")
        )
        self.btn_max = self._window_button(
            "maximize", "max", tr("shell.window.maximize")
        )
        self.btn_close = self._window_button(
            "close", "close", tr("shell.window.close")
        )

        # -- nav rail ------------------------------------------------------- #
        self.nav = QFrame(self)
        self.nav.setObjectName("navRail")
        self.nav.setFixedWidth(NAV_COLLAPSED)

        self.nav_toggle = ToolButton(parent=self.nav)
        self.nav_toggle.setObjectName("iconButton")
        self.nav_toggle.set_icon("menu")
        self.nav_toggle.setIconSize(QSize(16, 16))
        self.nav_toggle.setCheckable(True)
        self.nav_toggle.setToolTip(tr("shell.nav.expand"))

        self.nav_home = self._nav_button("home", tr("shell.nav.home"), "home")
        self.nav_settings = self._nav_button(
            "settings", tr("shell.nav.settings"), "settings"
        )
        self.nav_about = self._nav_button("info", tr("shell.nav.about"), "about")
        self.nav_buttons = [self.nav_home, self.nav_settings, self.nav_about]
        # Keys, not text: the rail swaps icon-only for icon+label on every
        # expand, so it re-reads through tr() instead of caching a string.
        self.nav_keys = ["shell.nav.home", "shell.nav.settings", "shell.nav.about"]
        self.nav_labels = [tr(k) for k in self.nav_keys]

        # -- stack ---------------------------------------------------------- #
        self.stack = QStackedWidget(self)
        self.home = HomePage(self.service)
        self.settings = SettingsPage()
        self.about = AboutPage()
        self.stack.addWidget(self.home)
        self.stack.addWidget(self.settings)
        self.stack.addWidget(self.about)

        # -- status strip ---------------------------------------------------- #
        self.status_strip = QFrame(self)
        self.status_strip.setObjectName("statusStrip")
        self.speed_icon = icon_label("speed", 14, self.status_strip)
        self.speed_label = ValueLabel("0 B/s", self.status_strip)
        self.speed_graph = SpeedGraph(self.status_strip)
        self.counts_label = CaptionLabel(
            trn("plural.total", 0), self.status_strip
        )
        self.hint_label = CaptionLabel(tr("shell.status.idle"), self.status_strip)

        self._root = _Root(self)
        self.setCentralWidget(self._root)

        # Full-window lock layer (hidden until the gate reports locked). A child
        # of the window rather than the central widget so it also covers the
        # title bar; raised above everything and re-sized in resizeEvent.
        self._lock_layer = self._build_lock_layer()

        self._timer = QTimer(self)
        self._timer.setInterval(TICK_MS)

    def _initLayout(self) -> None:
        title_layout = QHBoxLayout(self.title_bar)
        title_layout.setContentsMargins(14, 0, 6, 0)
        title_layout.setSpacing(8)
        title_layout.addWidget(self.brand_icon)
        title_layout.addWidget(self.brand_label)
        title_layout.addStretch(1)
        title_layout.addWidget(self.add_button)
        title_layout.addSpacing(6)
        title_layout.addWidget(self.btn_min)
        title_layout.addWidget(self.btn_max)
        title_layout.addWidget(self.btn_close)

        nav_layout = QVBoxLayout(self.nav)
        nav_layout.setContentsMargins(8, 10, 8, 10)
        nav_layout.setSpacing(6)
        nav_layout.addWidget(self.nav_toggle, 0, Qt.AlignmentFlag.AlignLeft)
        nav_layout.addSpacing(4)
        for button in self.nav_buttons:
            nav_layout.addWidget(button)
        nav_layout.addStretch(1)

        status_layout = QHBoxLayout(self.status_strip)
        status_layout.setContentsMargins(16, 4, 16, 4)
        status_layout.setSpacing(8)
        status_layout.addWidget(self.speed_icon)
        status_layout.addWidget(self.speed_label)
        status_layout.addSpacing(6)
        status_layout.addWidget(self.speed_graph)
        status_layout.addSpacing(6)
        status_layout.addWidget(self.counts_label)
        status_layout.addStretch(1)
        status_layout.addWidget(self.hint_label)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(self.nav)
        body.addWidget(self.stack, 1)

        root_layout = QVBoxLayout(self._root)
        root_layout.setContentsMargins(BORDER, BORDER, BORDER, BORDER)
        root_layout.setSpacing(0)
        root_layout.addWidget(self.title_bar)
        root_layout.addLayout(body, 1)
        root_layout.addWidget(self.status_strip)

    def _initConnection(self) -> None:
        self.btn_min.clicked.connect(self.showMinimized)
        self.btn_max.clicked.connect(self.toggle_maximized)
        self.btn_close.clicked.connect(self.close)
        self.add_button.clicked.connect(self.add_from_title)

        self.nav_toggle.toggled.connect(self.set_nav_expanded)
        for index, button in enumerate(self.nav_buttons):
            button.clicked.connect(lambda _c=False, i=index: self.navigate(i))

        self._timer.timeout.connect(self.tick)

        self.home.added.connect(self.added.emit)
        # Let the home page consult the gate before opening the add dialog, so
        # a locked app prompts activation instead of building a task the
        # engine would then reject.
        self.home.gate_check = self._license_ok
        self._licenseChecked.connect(self._on_license_checked)
        self.hint_label.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hint_label.mousePressEvent = self._on_hint_clicked  # type: ignore[method-assign]

        config.changed.connect(self.on_config_changed)
        i18n.changed.connect(self.retranslate)
        self.service.taskCompleted.connect(self.on_task_completed)

        self._init_shortcuts()

        # The window drives the whole engine: one timer, one place.
        self._timer.start()

    def _init_shortcuts(self) -> None:
        """Bind every accelerator in one table.

        Shortcuts live on the window, not on the pages, for the same reason
        the timer does: the shell is the only object that outlives a page
        switch, so a shortcut registered on ``HomePage`` would go dead the
        moment the user opened Settings. Targets are looked up by name from
        :data:`ol_downloader.ui.shortcuts.SHORTCUTS` at bind time, so adding a
        binding there is the whole change — no second list to keep in step.
        """
        self._shortcuts: list[QShortcut] = []
        for sequence, _hint_key, target in SHORTCUTS:
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
            shortcut.activated.connect(getattr(self, target))
            self._shortcuts.append(shortcut)

    def goto_home(self) -> None:
        self.navigate(0)

    def goto_settings(self) -> None:
        self.navigate(1)

    def goto_about(self) -> None:
        self.navigate(2)

    def focus_url_bar(self) -> None:
        """Land on Home with the caret in the paste-a-link box, selected."""
        self.navigate(0)
        self.home.url_edit.setFocus()
        self.home.url_edit.selectAll()

    def clear_completed(self) -> None:
        """``Ctrl+Shift+C``: the same action as Home's clear-completed button."""
        self.navigate(0)
        self.home._clear_completed()

    def _initData(self) -> None:
        self.navigate(0)
        self.apply_runtime_settings()
        self.start_hidden = bool(config.get("start_minimized"))
        self._init_tray()
        self._init_license_watch()
        self._on_license_checked()
        self.update_status()

    # -- helpers used during construction ----------------------------------- #

    def _window_button(self, icon_name: str, role: str, tooltip: str) -> ToolButton:
        button = ToolButton(parent=self.title_bar)
        button.setObjectName("windowControl")
        button.setProperty("role", role)
        button.set_icon(icon_name)
        button.setIconSize(QSize(14, 14))
        button.setToolTip(tooltip)
        return button

    def _nav_button(self, icon_name: str, label: str, hint: str = "") -> ToolButton:
        button = ToolButton(parent=self.nav)
        button.setObjectName("navButton")
        button.set_icon(icon_name)
        button.setIconSize(QSize(17, 17))
        button.setCheckable(True)
        button.setToolTip(_hinted(label, hint))
        return button

    # -- navigation ---------------------------------------------------------- #

    def navigate(self, index: int) -> None:
        """Switch page and keep the rail's checked state in step."""
        index = max(0, min(index, self.stack.count() - 1))
        self.stack.setCurrentIndex(index)
        for i, button in enumerate(self.nav_buttons):
            button.setChecked(i == index)

    def set_nav_expanded(self, expanded: bool) -> None:
        """Animate the rail 64 ↔ 200 px and swap icon-only for icon+label."""
        self._nav_expanded = bool(expanded)
        target = NAV_EXPANDED if self._nav_expanded else NAV_COLLAPSED
        for button, label in zip(self.nav_buttons, self.nav_labels):
            button.setText(label if self._nav_expanded else "")
        self.nav_toggle.set_icon("chevron" if self._nav_expanded else "menu")
        self.nav_toggle.setToolTip(
            tr("shell.nav.collapse") if self._nav_expanded else tr("shell.nav.expand")
        )

        if self._nav_anim is not None:
            self._nav_anim.stop()
        animation = QVariantAnimation(self)
        animation.setStartValue(self.nav.width())
        animation.setEndValue(target)
        animation.setDuration(180)
        animation.setEasingCurve(QEasingCurve.Type.InOutCubic)
        animation.valueChanged.connect(
            lambda value: self.nav.setFixedWidth(int(value))
        )
        animation.finished.connect(lambda: self.nav.setFixedWidth(target))
        self._nav_anim = animation
        animation.start()

    # -- window chrome -------------------------------------------------------- #

    def edges_at(self, pos: QPoint) -> Qt.Edges:
        """Which window edges (if any) ``pos`` — in root coordinates — hits."""
        edges = Qt.Edges()
        rect = self._root.rect()
        if pos.x() <= BORDER:
            edges |= Qt.Edges.LeftEdge
        elif pos.x() >= rect.width() - BORDER:
            edges |= Qt.Edges.RightEdge
        if pos.y() <= BORDER:
            edges |= Qt.Edges.TopEdge
        elif pos.y() >= rect.height() - BORDER:
            edges |= Qt.Edges.BottomEdge
        return edges

    def begin_resize(self, edges: Qt.Edges) -> bool:
        """Hand the drag to the platform compositor (no manual repaint)."""
        if not edges or self.resizing:
            return False
        handle = self.windowHandle()
        if handle is None:
            return False
        self.resizing = True
        started = bool(handle.startSystemResize(edges))
        if not started:
            self.resizing = False
        return started

    def update_cursor(self, edges: Qt.Edges) -> None:
        mapping = {
            Qt.Edges.TopEdge | Qt.Edges.LeftEdge: Qt.CursorShape.SizeFDiagCursor,
            Qt.Edges.BottomEdge | Qt.Edges.RightEdge: Qt.CursorShape.SizeFDiagCursor,
            Qt.Edges.TopEdge | Qt.Edges.RightEdge: Qt.CursorShape.SizeBDiagCursor,
            Qt.Edges.BottomEdge | Qt.Edges.LeftEdge: Qt.CursorShape.SizeBDiagCursor,
            Qt.Edges.TopEdge: Qt.CursorShape.SizeVerCursor,
            Qt.Edges.BottomEdge: Qt.CursorShape.SizeVerCursor,
            Qt.Edges.LeftEdge: Qt.CursorShape.SizeHorCursor,
            Qt.Edges.RightEdge: Qt.CursorShape.SizeHorCursor,
        }
        if edges == self._cursor_edges:
            return
        self._cursor_edges = edges
        self._root.setCursor(mapping.get(edges, Qt.CursorShape.ArrowCursor))

    def _sync_cursor(self) -> None:
        """Re-derive the edge cursor from the real pointer position.

        ``_Root`` only sees move events on the 6px strip the layout leaves free.
        The moment the pointer crosses into the title bar or a page it stops
        receiving them, so a resize cursor painted on the strip would stay
        painted — through a drag, through a release, and until the pointer left
        the window entirely. That is the "cursor still shows the drag arrow"
        symptom, and no child-side handler can fix it because children without
        mouse tracking never report a move at all. Polling the global pointer is
        the only signal that survives every child widget.
        """
        if not self.isVisible() or self.isMinimized():
            return
        held = QGuiApplication.mouseButtons() & Qt.MouseButton.LeftButton
        # A release that lands outside the window (or inside the compositor's
        # nested resize loop) can leave these flags set forever, which would
        # make the title bar swallow every later click as a drag and lock the
        # edges out of resizing.
        if not held:
            if self.dragging:
                self.end_drag()
            if self.resizing:
                self.resizing = False
        # A held button means the compositor (or our own title-bar drag) owns
        # the cursor right now; overwriting it mid-drag is what made the cursor
        # stick in the first place.
        if held:
            return
        pos = self._root.mapFromGlobal(QCursor.pos())
        if self._root.rect().contains(pos):
            self.update_cursor(self.edges_at(pos))
        else:
            self.update_cursor(Qt.Edges())

    def force_cursor_sync(self) -> None:
        """Reset the cached edge set, then re-derive it immediately.

        A release ends a drag that may have started on an edge, so the cached
        set is stale even when the pointer has not moved a pixel. Dropping the
        cache first makes :meth:`_sync_cursor`'s no-op guard harmless.
        """
        self._cursor_edges = None
        self._sync_cursor()

    def toggle_maximized(self) -> None:
        """Maximize to the *available* geometry — a frameless window otherwise
        swallows the taskbar, which is the classic frameless bug."""
        if self._maximized:
            if not self._normal_geometry.isEmpty():
                self.setGeometry(self._normal_geometry)
            self._maximized = False
            self.btn_max.set_icon("maximize")
            self.btn_max.setToolTip(tr("shell.window.maximize"))
            return
        self._normal_geometry = QRect(self.geometry())
        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen is not None:
            self.setGeometry(screen.availableGeometry())
        self._maximized = True
        self.btn_max.set_icon("restore")
        self.btn_max.setToolTip(tr("shell.window.restore"))

    def add_from_title(self) -> None:
        """The title-bar ``+`` always lands on the page that can act on it."""
        self.navigate(0)
        if not self._license_ok():
            return
        self.home.open_dialog()

    # -- license gate -------------------------------------------------------- #

    def _license_ok(self) -> bool:
        """True when downloads are permitted; otherwise prompt activation."""
        gate = self.gate
        if gate is None or getattr(gate, "unlocked", True):
            return True
        self.maybe_prompt_activation(force=True)
        return bool(gate.unlocked)

    def maybe_prompt_activation(self, *, force: bool = False) -> None:
        """Offer the activation dialog when locked (on boot and on demand).

        ``force=True`` (the Settings "enter/change card key" button, the status
        strip click) opens the dialog even when the app is already unlocked, so
        a user can switch or re-enter a key. Without it, an already-unlocked
        app would return here and the button would look dead.
        """
        gate = self.gate
        if gate is None:
            return
        if not force and getattr(gate, "unlocked", True):
            return
        status = getattr(gate, "status", None)
        message = ""
        if status is not None:
            message = str(getattr(status, "message", "") or "")
        from .dialogs import ActivationDialog

        dialog = ActivationDialog(gate, self, message=message)
        dialog.exec()
        self._on_license_checked()

    def reactivate(self) -> None:
        """Public entry point for the Settings page / status strip."""
        self.maybe_prompt_activation(force=True)

    # -- periodic re-validation + lock layer -------------------------------- #

    def _init_license_watch(self) -> None:
        """Re-validate the card key on a timer; lock the app when it fails.

        A signed, one-shot check cannot be forged (see ``platform.license``),
        but a *stale* valid state could be kept forever if the key is later
        suspended. Re-checking every interval and covering the whole window on
        failure closes that window: a suspended/forged key locks the app — UI
        and all — not just the add-download path.
        """
        self._license_timer = QTimer(self)
        self._license_timer.setInterval(5 * 60 * 1000)  # 5 minutes
        self._license_timer.timeout.connect(self._license_heartbeat)
        self._license_timer.start()

    def _license_heartbeat(self) -> None:
        gate = self.gate
        if gate is None or self.closed:
            return
        if not getattr(gate, "enabled", False):
            self._set_lock_layer(False)
            return
        # refresh() blocks on the network; keep the UI thread free.
        threading.Thread(target=self._license_probe, daemon=True).start()

    def _license_probe(self) -> None:
        gate = self.gate
        try:
            if gate is not None:
                gate.refresh()
        except Exception:  # noqa: BLE001 - a probe must never crash the app
            pass
        self._licenseChecked.emit()

    def _on_license_checked(self) -> None:
        """Slot: apply the latest gate state to the status strip and overlay."""
        gate = self.gate
        if gate is None:
            self._set_lock_layer(False)
            return
        locked = not getattr(gate, "unlocked", True)
        status = getattr(gate, "status", None)
        message = ""
        if status is not None:
            message = str(getattr(status, "message", "") or "")
        self._set_lock_layer(locked, message)
        self.update_status()

    def _set_lock_layer(self, locked: bool, message: str = "") -> None:
        layer = getattr(self, "_lock_layer", None)
        if layer is None:
            return
        if not locked:
            layer.setVisible(False)
            self.nav.setEnabled(True)
            self.stack.setEnabled(True)
            return
        self._lock_message.setText(tr("license.lock.message", reason=message or tr("license.locked")))
        self.nav.setEnabled(False)
        self.stack.setEnabled(False)
        layer.setGeometry(self.rect())
        layer.setVisible(True)
        layer.raise_()

    def _lock_reactivate(self) -> None:
        self.maybe_prompt_activation(force=True)

    def _build_lock_layer(self) -> QWidget:
        """The full-window lock overlay: a raised panel with one action.

        Kept as its own top-level child so it also covers the title bar; while
        visible it swallows input and the nav/stack behind it are disabled.
        """
        layer = QFrame(self)
        layer.setObjectName("lockOverlay")
        layer.setVisible(False)
        layer.setStyleSheet(
            "#lockOverlay{background:rgba(10,12,18,0.86);}"
            "#lockPanel{background:#171a22;border:1px solid #2b3140;border-radius:16px;}"
            "#lockTitle{font-size:20px;font-weight:800;color:#ffffff;}"
            "#lockMessage{color:#c3cad9;}"
        )
        outer = QVBoxLayout(layer)
        outer.setContentsMargins(32, 32, 32, 32)
        outer.addStretch(1)

        panel = QFrame(layer)
        panel.setObjectName("lockPanel")
        panel.setMaximumWidth(460)
        box = QVBoxLayout(panel)
        box.setContentsMargins(30, 26, 30, 26)
        box.setSpacing(12)

        title = QLabel(tr("license.lock.title"), panel)
        title.setObjectName("lockTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lock_title = title
        self._lock_message = QLabel("", panel)
        self._lock_message.setObjectName("lockMessage")
        self._lock_message.setWordWrap(True)
        self._lock_message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        button = QPushButton(tr("license.lock.reactivate"), panel)
        button.setObjectName("primary")
        button.clicked.connect(self._lock_reactivate)
        self._lock_button = button

        box.addWidget(title)
        box.addWidget(self._lock_message)
        box.addWidget(button, 0, Qt.AlignmentFlag.AlignCenter)
        outer.addWidget(panel, 0, Qt.AlignmentFlag.AlignCenter)
        outer.addStretch(1)
        return layer

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        layer = getattr(self, "_lock_layer", None)
        if layer is not None and layer.isVisible():
            layer.setGeometry(self.rect())

    def _on_hint_clicked(self, event: Any = None) -> None:
        """Clicking the status hint reopens activation when locked."""
        if self.gate is not None and not getattr(self.gate, "unlocked", True):
            self.maybe_prompt_activation(force=True)

    # -- drag / double-click (title bar) -------------------------------------- #

    def begin_drag(self, mouse: QPoint) -> None:
        self.dragging = True
        self._drag_origin = mouse - self.frameGeometry().topLeft()

    def drag_to(self, mouse: QPoint) -> None:
        if self._drag_origin is None:
            return
        if self._maximized:
            self._restore_for_drag(mouse)
        self.move(mouse - self._drag_origin)

    def end_drag(self) -> None:
        self.dragging = False
        self._drag_origin = None

    def _restore_for_drag(self, mouse: QPoint) -> None:
        """Un-maximize on drag, keeping the pointer over the same *fraction*
        of the window so the title bar does not jump out from under the mouse."""
        before = self.frameGeometry().size()
        relative = mouse - self.frameGeometry().topLeft()
        self.toggle_maximized()
        after = self.frameGeometry().size()
        scale_x = after.width() / max(1, before.width())
        scale_y = after.height() / max(1, before.height())
        self._drag_origin = QPoint(
            int(relative.x() * scale_x), int(relative.y() * scale_y)
        )

    # -- tray ------------------------------------------------------------------ #

    def _init_tray(self) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = None
            return
        tray = QSystemTrayIcon(self)
        tray.setIcon(theme.icon("app"))
        tray.setToolTip("OLdownloader")

        menu = QMenu()
        add = menu.addAction(theme.icon("add", size=16), tr("shell.add_download"))
        toggle = menu.addAction(tr("shell.tray.show_hide"))
        menu.addSeparator()
        quit_action = menu.addAction(tr("shell.tray.quit"))
        tray.setContextMenu(menu)

        add.triggered.connect(self.add_from_title)
        toggle.triggered.connect(self.toggle_visibility)
        quit_action.triggered.connect(self.quit)
        tray.activated.connect(self._on_tray_activated)
        tray.show()
        self.tray = tray
        # Held so retranslate() can rewrite the labels in place instead of
        # rebuilding the menu (a rebuilt menu would drop its position).
        self._tray_menu = menu
        self._tray_actions = (add, toggle, quit_action)

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.toggle_visibility()

    def toggle_visibility(self) -> None:
        if self.isHidden():
            self.show()
            self.raise_()
            self.activateWindow()
        elif self.isMinimized():
            self.showNormal()
            self.raise_()
            self.activateWindow()
        else:
            self.hide()

    def on_task_completed(self, task: Any = None) -> None:
        if bool(config.get("notify_on_complete")) and self.tray is not None:
            name = str(getattr(task, "name", "") or tr("common.download")) if task else tr("common.download")
            self.tray.showMessage(
                tr("shell.notify.finished"),
                name,
                QSystemTrayIcon.MessageIcon.Information,
                3000,
            )
        if bool(config.get("sound_on_complete")):
            self._play_completion_sound()

    def _play_completion_sound(self) -> None:
        """Sound on completion — stdlib only, and silent on any failure.

        QtMultimedia would drag in a codec stack that is not bundled with the
        exe, so this uses what the OS already provides: ``winsound`` on
        Windows, ``osascript`` on macOS, and the terminal BEL elsewhere. A
        headless or audio-less machine must never turn a finished download
        into an exception.
        """
        try:
            if os.name == "nt":
                import winsound

                winsound.MessageBeep(winsound.MB_ICONASTERISK)
                return
            if sys.platform == "darwin":
                subprocess.run(
                    ["osascript", "-e", "beep"],
                    check=False,
                    timeout=2,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                return
            sys.stderr.write("\a")
            sys.stderr.flush()
        except Exception:  # noqa: BLE001 - a missing sound must not be an error
            pass

    def quit(self) -> None:
        """Tray/menu quit: skip the close-to-tray courtesy."""
        self._force_quit = True
        self.close()

    # -- config → engine -------------------------------------------------------- #

    def apply_runtime_settings(self) -> None:
        """Push the two settings that affect a *running* engine."""
        try:
            self.service.set_max_concurrent(int(config.get("max_task_num") or 1))
            limit = float(config.get("speed_limit") or 0.0)
            meter = getattr(self.service, "meter", None)
            if meter is not None:
                meter.set_limit(limit)
        except Exception:  # noqa: BLE001 - never let a setting kill the UI
            traceback.print_exc()

    def on_config_changed(self, key: str, value: Any) -> None:
        if key in ("max_task_num", "speed_limit"):
            self.apply_runtime_settings()

    # -- language ------------------------------------------------------------- #

    def retranslate(self) -> None:
        """Re-read every string after ``i18n.changed``.

        Widgets are updated in place rather than rebuilt: a live language
        switch must keep the current page, the nav animation state, the open
        cards and any dialog the user is typing into.
        """
        self.add_button.setToolTip(_hinted(tr("shell.add_download"), "add"))
        self.btn_min.setToolTip(tr("shell.window.minimize"))
        self.btn_max.setToolTip(
            tr("shell.window.restore") if self._maximized else tr("shell.window.maximize")
        )
        self.btn_close.setToolTip(tr("shell.window.close"))

        self.nav_keys = ["shell.nav.home", "shell.nav.settings", "shell.nav.about"]
        self.nav_labels = [tr(key) for key in self.nav_keys]
        nav_hint_keys = ("home", "settings", "about")
        for button, label, hint_key in zip(
            self.nav_buttons, self.nav_labels, nav_hint_keys
        ):
            button.setText(label if self._nav_expanded else "")
            button.setToolTip(_hinted(label, hint_key))
        self.nav_toggle.setToolTip(
            tr("shell.nav.collapse") if self._nav_expanded else tr("shell.nav.expand")
        )

        self.hint_label.setText(tr("shell.status.idle"))
        self.update_status()

        if self.tray is not None:
            self.tray.setToolTip("OLdownloader")
            if self._tray_actions:
                add, toggle, quit_action = self._tray_actions
                add.setText(tr("shell.add_download"))
                toggle.setText(tr("shell.tray.show_hide"))
                quit_action.setText(tr("shell.tray.quit"))

        for page in (self.home, self.settings, self.about):
            hook = getattr(page, "retranslate", None)
            if callable(hook):
                try:
                    hook()
                except Exception:  # noqa: BLE001 - one stale label, not a dead UI
                    traceback.print_exc()

    # -- ticking ---------------------------------------------------------------- #

    def tick(self) -> None:
        if self.closed:
            return
        try:
            self.service.emit_progress()
        except Exception:  # noqa: BLE001 - a broken engine must not kill the shell
            traceback.print_exc()
        self.update_status()
        # Same timer as the status strip: one 100 ms cadence for the shell.
        self._sync_cursor()

    def update_status(self) -> None:
        try:
            stats = self.service.stats()
            meter = getattr(self.service, "meter", None)
            if meter is None:
                speed = 0.0
            else:
                raw = getattr(meter, "speed", 0.0)
                speed = float(raw() if callable(raw) else raw)
        except Exception:  # noqa: BLE001
            return
        speed_text = f"{human_bytes(speed)}/s"
        if self.speed_label.text() != speed_text:
            self.speed_label.setText(speed_text)
        if meter is not None:
            history = getattr(meter, "history", None)
            if callable(history):
                self.speed_graph.set_values(history())
        total = int(stats.get("total", 0))
        running = int(stats.get("running", 0))
        counts = "  ·  ".join(
            (
                trn("plural.running", running),
                trn("plural.queued", int(stats.get("waiting", 0))),
                trn("plural.total", total),
                tr("shell.status.max", n=int(stats.get("max", 0))),
            )
        )
        if self.counts_label.text() != counts:
            self.counts_label.setText(counts)
        # Card-key status: the strip doubles as the lock indicator. When
        # locked it shows why (suspended / not activated / no network) and
        # clicking it reopens the activation dialog.
        gate = self.gate
        if gate is not None and not getattr(gate, "unlocked", True):
            status = getattr(gate, "status", None)
            msg = ""
            if status is not None:
                msg = str(getattr(status, "message", "") or "")
            if not msg:
                msg = tr("license.locked")
            self.hint_label.setText(tr("license.locked_hint", reason=msg))
            self._hint_locked = True
        elif self._hint_locked:
            # Re-activated: clear the stale lock message, whatever it said.
            self.hint_label.setText(tr("shell.status.idle"))
            self._hint_locked = False

    # -- lifecycle ---------------------------------------------------------------- #

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - Qt API
        """Closing the window: quit fully, or keep running in the tray.

        Mirrors Ghost-Downloader-3: the ``close_mode`` setting is one of
        ``ask`` / ``background`` / ``quit``. With ``ask`` (the default) the user
        is prompted each time — the same choice carries a "remember" box. When
        there is no tray the only honest option is a full quit.
        """
        if self.closed or self._force_quit:
            event.accept()
            self.shutdown()
            return

        can_background = self.tray is not None and self.tray.isVisible()
        mode = str(config.get("close_mode") or "ask")
        if not can_background:
            mode = "quit"
        elif mode == "ask":
            mode = self._ask_close_mode()

        if mode == "quit":
            event.accept()
            self.shutdown()
            return
        # Keep the process alive in the tray.
        event.ignore()
        self.hide()

    def _ask_close_mode(self) -> str:
        """Prompt quit-vs-background. Returns ``"quit"`` or ``"background"``.

        Dismissing the prompt (its X / Esc) counts as "keep running", matching
        Ghost-Downloader-3, so an accidental close never kills a download.
        """
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(tr("shell.close.title"))
        box.setText(tr("shell.close.body"))
        quit_button = box.addButton(tr("shell.close.quit"), QMessageBox.ButtonRole.AcceptRole)
        background_button = box.addButton(
            tr("shell.close.background"), QMessageBox.ButtonRole.RejectRole
        )
        box.setDefaultButton(background_button)
        remember = QCheckBox(tr("shell.close.remember"), box)
        box.setCheckBox(remember)
        box.exec()

        mode = "quit" if box.clickedButton() is quit_button else "background"
        if remember.isChecked():
            try:
                config.set("close_mode", mode)
            except Exception:  # noqa: BLE001 - a write failure must not block close
                pass
        return mode

    def shutdown(self) -> None:
        """Persist and stop the engine exactly once, whatever closed us."""
        if self.closed:
            return
        self.closed = True
        self._timer.stop()
        if self._nav_anim is not None:
            self._nav_anim.stop()
        dismiss_toasts(self)
        if self.tray is not None:
            self.tray.hide()
        # The bridge must close while the engine loop is still running:
        # service.close() stops the loop, after which the socket could only be
        # abandoned. Wait for it so the port is free before we return.
        bridge = self.bridge
        if bridge is not None:
            try:
                bridge.stop(wait=2.0)
            except Exception:  # noqa: BLE001 - teardown must not raise into Qt
                traceback.print_exc()
            self.bridge = None
        try:
            self.service.close()
        except Exception:  # noqa: BLE001 - still let Qt finish tearing down
            traceback.print_exc()
