"""``TaskCard`` — one row of the task list.

The card is *stateless about the engine*: it holds a ``Task`` and a
``TaskService``, connects to the service's signals, and re-renders. It never
mutates a task directly — every action goes through a service verb
(``start``/``pause``/``redownload``/``delete``), which is the whole point of
the closed verb table in ``docs/ARCHITECTURE_RESEARCH.md`` §1.

Rendering rules worth knowing:

* the name is elided with ``QFontMetrics.elidedText`` so a 200-character URL
  cannot stretch the layout; double-clicking it opens the containing folder
  (gd3's card does the same, and it is the single most-used card action);
* the ETA line tolerates ``inf``/``0`` speeds — a downloader that divides by
  a fresh speed sample *will* produce both;
* progress updates arrive via ``taskProgressed`` at 10 Hz, so ``refresh()``
  stays cheap: two string builds and a repaint, no relayout;
* every visible string is read through ``tr``/``trn`` at render time, so the
  tick cannot paint last locale's wording — :meth:`TaskCard.retranslate` is
  just one more :meth:`refresh`. Toasts are the exception: they fade and are
  never shown twice, so they are translated once, when they are emitted.
"""

from __future__ import annotations

import os
from typing import Any

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QFont, QFontMetrics, QGuiApplication
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QSizePolicy,
                               QVBoxLayout, QWidget)

from ...i18n import tr
from .. import theme
from ..components import (IconButton, PillLabel, TaskProgressBar, ValueLabel,
                          human_bytes, human_eta, human_percent, show_toast)

__all__ = ["TaskCard"]


def _status_name(task: Any) -> str:
    try:
        return str(task.status.name)
    except Exception:  # noqa: BLE001 - a half-built task still deserves a chip
        return "WAITING"


def _safe_float(value: Any, fallback: float) -> float:
    """``float()`` that treats ``inf``/``nan``/``None``/garbage as ``fallback``."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return fallback
    if number != number or number in (float("inf"), float("-inf")):
        return fallback
    return number


class _NameClicks(QObject):
    """Event filter turning a double-click on the elided name into "open folder".

    A ``QLabel`` swallows mouse events, so the card itself never sees them —
    filtering is the documented way to react without subclassing the label.
    """

    def __init__(self, card: "TaskCard") -> None:
        super().__init__(card)
        self._card = card

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.MouseButtonDblClick:
            self._card.open_folder()
            return True
        return super().eventFilter(watched, event)


class TaskCard(QFrame):
    """Visual row for a single ``Task``."""

    def __init__(self, task: Any, service: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.task = task
        self.service = service
        self.setObjectName("card")
        # QSS ``QFrame#card:hover`` only repaints if the widget reports hover.
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self._initWidget()
        self._initLayout()
        self._initConnection()
        self._initData()

    # -- 4-phase init ------------------------------------------------------- #

    def _initWidget(self) -> None:
        self.name_label = QLabel()
        self.name_label.setObjectName("cardName")
        self.name_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        font = self.name_label.font()
        font.setPointSize(11)
        font.setWeight(QFont.Weight.DemiBold)
        self.name_label.setFont(font)

        self.pill = PillLabel(parent=self)
        self.bar = TaskProgressBar(self, height=6)
        self.detail = ValueLabel(parent=self)

        self.btn_toggle = IconButton("play", parent=self)
        self.btn_retry = IconButton("retry", tr("common.redownload"), parent=self)
        self.btn_folder = IconButton("folder", tr("common.open_folder"), parent=self)
        self.btn_copy = IconButton("copy", tr("card.copy_link"), parent=self)
        self.btn_delete = IconButton("delete", tr("card.cancel_remove"), parent=self,
                                     variant="danger")

    def _initLayout(self) -> None:
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(8)
        head.addWidget(self.name_label, 1)
        head.addWidget(self.pill, 0, Qt.AlignmentFlag.AlignTop)

        foot = QHBoxLayout()
        foot.setContentsMargins(0, 0, 0, 0)
        foot.setSpacing(4)
        self.detail.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        foot.addWidget(self.detail, 1)
        for button in (self.btn_toggle, self.btn_retry, self.btn_folder,
                       self.btn_copy, self.btn_delete):
            foot.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(15, 12, 15, 12)
        layout.setSpacing(8)
        layout.addLayout(head)
        layout.addWidget(self.bar)
        layout.addLayout(foot)

    def _initConnection(self) -> None:
        service = self.service
        service.taskProgressed.connect(self._on_progress)
        service.taskStarted.connect(self._on_state)
        service.taskPaused.connect(self._on_state)
        service.taskCompleted.connect(self._on_state)
        service.taskFailed.connect(self._on_state)
        service.tasksChanged.connect(self._on_tasks_changed)

        self.btn_toggle.clicked.connect(self._toggle)
        self.btn_retry.clicked.connect(self._retry)
        self.btn_delete.clicked.connect(self._remove)
        self.btn_folder.clicked.connect(self.open_folder)
        self.btn_copy.clicked.connect(self.copy_url)

        self._filter = _NameClicks(self)
        self.name_label.installEventFilter(self._filter)
        theme.on_change(self._restyle)

    def _initData(self) -> None:
        self.refresh()

    # -- slots -------------------------------------------------------------- #

    def _owns(self, task: Any) -> bool:
        return task is self.task or getattr(task, "task_id", None) == self.task.task_id

    def _on_progress(self, task: Any) -> None:
        if self._owns(task):
            self.refresh()

    def _on_state(self, task: Any, *args: Any) -> None:
        del args
        if self._owns(task):
            self.refresh()

    def _on_tasks_changed(self) -> None:
        self.refresh()

    # -- actions ------------------------------------------------------------ #

    def _toggle(self) -> None:
        if _status_name(self.task) == "RUNNING":
            self.service.pause(self.task.task_id)
        else:
            self.service.start(self.task.task_id)
        QTimer.singleShot(0, self.refresh)

    def _retry(self) -> None:
        self.service.redownload(self.task.task_id)
        QTimer.singleShot(0, self.refresh)

    def _remove(self) -> None:
        self.service.delete(self.task.task_id, remove_files=False)

    def folder(self) -> str:
        """Directory that contains (or will contain) the output file."""
        output = str(getattr(self.task, "output_path", "") or "")
        if output:
            if os.path.isfile(output):
                return os.path.dirname(output)
            base, ext = os.path.splitext(output)
            if not ext or os.path.isdir(output):
                return output
            return os.path.dirname(output) or output
        options = getattr(self.task, "options", None)
        return str(getattr(options, "output_folder", "") or "")

    def open_folder(self) -> None:
        target = self.folder()
        if not target:
            return
        try:
            os.makedirs(target, exist_ok=True)
        except OSError:
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(target))

    def copy_url(self) -> None:
        text = str(getattr(self.task.options, "url", "") or "")
        if not text:
            return
        QGuiApplication.clipboard().setText(text)
        # Transient toast: translated at emit time, never retranslated.
        show_toast(self.window(), tr("common.copied"), "copy")

    def _restyle(self, palette: dict) -> None:
        del palette
        for button in (self.btn_toggle, self.btn_retry, self.btn_delete,
                       self.btn_folder, self.btn_copy):
            button.set_icon(button.icon_name)
        self.refresh()

    # -- rendering ---------------------------------------------------------- #

    def retranslate(self) -> None:
        """Re-read every string after ``i18n.changed``.

        One :meth:`refresh` covers everything the card shows — the status
        pill, the tooltips, the button labels and the detail line — because
        ``_render()`` pulls each of them from ``tr()``/``trn()`` fresh.
        """
        self.refresh()

    def refresh(self) -> None:
        try:
            self._render()
        except RuntimeError:
            # shiboken: the C++ widget was destroyed while this Python wrapper
            # is still referenced (a queued signal or a test kept it alive).
            # Repainting a dead widget is pointless; raising is not an option.
            return

    def _render(self) -> None:
        task = self.task
        status = _status_name(task)
        raw_name = str(task.name or "")

        # Name, elided in the middle so both ends stay readable.
        elided = self._elide(raw_name)
        if self.name_label.text() != elided:
            self.name_label.setText(elided)
        if self.name_label.toolTip() != raw_name:
            self.name_label.setToolTip(raw_name)

        # Status chip.
        self.pill.set_status(status)
        self._sync_state_border(status)

        # Progress: indeterminate while the total size is still unknown.
        progress = _safe_float(getattr(task, "progress", 0.0), 0.0)
        total = int(_safe_float(getattr(task, "file_size", 0), 0) or 0)
        self.bar.set_busy(status == "RUNNING" and total <= 0)
        self.bar.set_value(progress)

        # Detail line: received / total · speed · ETA · percent (or the error).
        detail = self._detail_text(status, progress, total)
        if self.detail.text() != detail:
            self.detail.setText(detail)
            self.detail.setToolTip(detail)

        self._sync_actions(status)

    def _sync_state_border(self, status: str) -> None:
        """Colour the card's left edge by state.

        A list of ten downloads is scanned, not read: the chip says the state,
        but the edge lets the eye find the failed one without reading anything.
        Qt only re-resolves the QSS attribute selector when the property is
        re-polished, so this sets it only when it actually changed.
        """
        wanted = status.lower() if status.lower() in (
            "running", "paused", "completed", "failed", "waiting",
        ) else "waiting"
        if self.property("state") == wanted:
            return
        self.setProperty("state", wanted)
        style = self.style()
        style.unpolish(self)
        style.polish(self)

    def _detail_text(self, status: str, progress: float, total: int) -> str:
        task = self.task
        if status == "FAILED":
            error = getattr(task, "error", None)
            return str(getattr(error, "message", "") or "") or tr("card.detail.failed")

        received = int(_safe_float(getattr(task, "received", 0), 0) or 0)
        speed = _safe_float(getattr(task, "speed", 0.0), 0.0)

        head = (f"{human_bytes(received)} / {human_bytes(total)}"
                if total > 0 else human_bytes(received))
        parts = [head, f"{human_bytes(speed)}/s"]

        remaining = total - received
        if status == "COMPLETED":
            parts.append(tr("card.detail.done"))
        elif status == "RUNNING" and speed > 0 and remaining > 0:
            parts.append(human_eta(remaining / speed))
        elif status == "PAUSED":
            parts.append(tr("card.detail.paused"))
        elif status == "WAITING":
            parts.append(tr("card.detail.waiting"))
        else:
            parts.append("--:--")

        parts.append(human_percent(progress))
        return "  ·  ".join(parts)

    def _sync_actions(self, status: str) -> None:
        running = status == "RUNNING"
        self.btn_toggle.set_icon("pause" if running else "play")
        self._action_label(self.btn_toggle,
                           "common.pause" if running else "card.start_resume")
        self._action_label(self.btn_retry, "common.redownload")
        self._action_label(self.btn_folder, "common.open_folder")
        self._action_label(self.btn_copy, "card.copy_link")
        self._action_label(self.btn_delete, "card.cancel_remove")
        self.btn_toggle.setEnabled(status in ("RUNNING", "PAUSED", "WAITING", "FAILED"))
        self.btn_retry.setEnabled(status in ("COMPLETED", "FAILED", "PAUSED"))
        self.btn_folder.setEnabled(bool(self.folder()))
        self.btn_copy.setEnabled(bool(getattr(self.task.options, "url", "")))

    def _action_label(self, button: IconButton, key: str) -> None:
        """Put the current locale's text on an action button's label + tooltip.

        Reads ``tr()`` on every call — the ~10 Hz tick must never paint last
        locale's wording — but writes only when the text really changed, so a
        tick costs a handful of string comparisons and no repaint.
        """
        text = tr(key)
        if button.toolTip() != text:
            button.setToolTip(text)
        if button.text() != text:
            button.setText(text)

    def _elide(self, text: str) -> str:
        width = self.name_label.width()
        if width <= 24:
            # Not laid out yet: elide against a sane default rather than
            # flashing the full string and re-truncating on the first paint.
            width = 420
        metrics = QFontMetrics(self.name_label.font())
        return metrics.elidedText(text, Qt.TextElideMode.ElideMiddle, width)

    # -- Qt callbacks ------------------------------------------------------- #

    def resizeEvent(self, event) -> None:  # noqa: D102
        super().resizeEvent(event)
        elided = self._elide(str(self.task.name or ""))
        if self.name_label.text() != elided:
            self.name_label.setText(elided)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: D102
        if event.button() == Qt.MouseButton.LeftButton:
            self.open_folder()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<TaskCard {self.task.task_id[:8]} {_status_name(self.task)}>"
