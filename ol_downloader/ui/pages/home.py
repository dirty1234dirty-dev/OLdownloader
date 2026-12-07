"""``HomePage`` — URL bar on top, the live task list below.

The page is a *view* over :class:`~ol_downloader.core.engine.service.TaskService`:
it never mutates a task itself, it asks the service to, and it never holds
engine state beyond the card widgets it currently displays. Card refresh is
push-driven (``TaskPage`` listens to the service), while the page only owns
*membership* and *order* of the cards — the two things a signal fan-out would
otherwise race over.

Localisation: every literal goes through ``tr``/``trn`` and :meth:`HomePage.retranslate`
re-applies the header, the filters, the empty state, the clear button and the
stats line, then hands off to each card. Toasts are the exception — they
auto-dismiss and are never shown twice, so they are translated once at emit
time and have nothing to re-apply on a locale switch.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QComboBox, QFrame, QHBoxLayout, QLabel,
                               QScrollArea, QVBoxLayout, QWidget)

from ...i18n import tr, trn
from ..components import (CaptionLabel, PrimaryPushButton, PushButton,
                          TitleLabel, UrlLineEdit, human_bytes, show_toast)
from ..dialogs.add_task import AddTaskDialog
from ..shortcuts import hinted
from ..cards import TaskCard

__all__ = ["HomePage"]

def _meter_speed(service: Any) -> float:
    """Aggregate bytes/s from the engine's ``SpeedMeter`` (a plain property)."""
    meter = getattr(service, "meter", None)
    if meter is None:
        return 0.0
    try:
        value = getattr(meter, "speed", 0.0)
        return float(value() if callable(value) else value)
    except Exception:  # noqa: BLE001 - a broken meter must not break the page
        return 0.0


#: ``filter key -> i18n key``; the label is re-read in ``retranslate()``.
#: Two entries borrow a ``status.*`` key: they say exactly what the card's
#: pill says, so that word is translated once, in ``common``.
FILTERS: tuple[tuple[str, str], ...] = (
    ("all", "home.filter.all"),
    ("active", "home.filter.active"),
    ("completed", "status.completed"),
    ("failed", "status.failed"),
)


def _matches(task: Any, key: str) -> bool:
    status = str(getattr(getattr(task, "status", None), "name", "") or "")
    if key == "all":
        return True
    if key == "active":
        return status in ("RUNNING", "WAITING", "PAUSED")
    if key == "completed":
        return status == "COMPLETED"
    if key == "failed":
        return status == "FAILED"
    return True


class HomePage(QWidget):
    """Paste-a-link bar + filterable list of :class:`TaskCard`."""

    #: Emitted after a dialog confirm so the shell can announce it too.
    added = Signal(int)

    def __init__(self, service: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.service = service
        self.cards: dict[str, TaskCard] = {}
        self._filter = "all"
        self._visible_count = 0
        #: Optional admission callback set by ``MainWindow``; returns False and
        #: prompts activation when the card key is missing/suspended.
        self.gate_check: Any = None

        self._initWidget()
        self._initLayout()
        self._initConnection()
        self._initData()

    # -- 4-phase init ------------------------------------------------------- #

    def _initWidget(self) -> None:
        self.heading = TitleLabel(tr("common.downloads"))
        self.stats = CaptionLabel("")

        self.filter_box = QComboBox()
        for key, label_key in FILTERS:
            self.filter_box.addItem(tr(label_key), key)
        self.clear_button = PushButton(tr("home.clear_completed"))
        self.clear_button.setToolTip(hinted(tr("home.clear_completed"), "clear_completed"))
        self.clear_button.setEnabled(False)

        self.url_edit = UrlLineEdit(tr("home.url.placeholder"))
        self.url_edit.setObjectName("bigUrl")
        self.add_button = PrimaryPushButton(tr("shell.add_download"))

        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.container = QWidget()
        self.list_layout = QVBoxLayout(self.container)
        self.list_layout.setContentsMargins(0, 0, 0, 8)
        self.list_layout.setSpacing(10)
        self.scroll.setWidget(self.container)

        self.empty = QLabel(self._empty_text())
        self.empty.setObjectName("empty")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setTextFormat(Qt.TextFormat.RichText)
        self.empty.setWordWrap(True)

    def _initLayout(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 12)
        root.setSpacing(14)

        # Title + live totals stack as one header block; the filters sit on the
        # title's baseline so the row stays one line even at a narrow width.
        header = QVBoxLayout()
        header.setSpacing(2)
        header.addWidget(self.heading)
        header.addWidget(self.stats)

        top = QHBoxLayout()
        top.setSpacing(10)
        top.addLayout(header, 1)
        top.addWidget(self.filter_box, 0, Qt.AlignmentFlag.AlignBottom)
        top.addWidget(self.clear_button, 0, Qt.AlignmentFlag.AlignBottom)
        root.addLayout(top)

        entry = QHBoxLayout()
        entry.setSpacing(8)
        entry.addWidget(self.url_edit, 1)
        entry.addWidget(self.add_button, 0)
        root.addLayout(entry)

        self.list_layout.addWidget(self.empty)
        root.addWidget(self.scroll, 1)

    def _initConnection(self) -> None:
        self.add_button.clicked.connect(lambda: self.open_dialog())
        self.url_edit.returnPressed.connect(self._submit_url)
        self.url_edit.batchPasted.connect(self._submit_batch)
        self.filter_box.currentIndexChanged.connect(self._on_filter)
        self.clear_button.clicked.connect(self._clear_completed)

        service = self.service
        service.taskAdded.connect(self._on_tasks_changed)
        service.taskRemoved.connect(self._on_task_removed)
        service.tasksChanged.connect(self._on_tasks_changed)
        service.taskProgressed.connect(self._on_progress)
        service.taskCompleted.connect(self._on_completed)
        service.taskFailed.connect(self._on_failed)

    def _initData(self) -> None:
        self._sync_cards()
        self._refresh_stats()

    def _empty_text(self) -> str:
        """Which empty state the list shows: nothing yet, or nothing matching."""
        return tr("home.empty.filtered") if self.cards else tr("home.empty.first")

    # -- add flow ------------------------------------------------------------ #

    def _submit_url(self) -> None:
        text = self.url_edit.text().strip()
        if not text:
            return
        self.open_dialog(url=text)

    def _submit_batch(self, urls: list[str]) -> None:
        self.open_dialog(urls=list(urls))

    def open_dialog(self, *, url: str = "", urls: list[str] | None = None) -> None:
        """Parse-before-confirm, then push the drafts into the service."""
        if self.gate_check is not None and not self.gate_check():
            return
        dialog = AddTaskDialog(self.service, self, url=url, urls=urls)
        if dialog.exec():
            count = len(dialog.added_tasks)
            if count:
                self.url_edit.clear()
                self.added.emit(count)
                # Toasts fade on their own and are never shown twice, so they
                # are translated here, at emit time — no retranslate() pass.
                show_toast(
                    self.window(),
                    trn("home.toast.added", count),
                    icon="check",
                )

    # -- service fan-out ------------------------------------------------------ #

    def _on_tasks_changed(self, *_args: Any) -> None:
        self._sync_cards()
        self._refresh_stats()

    def _on_task_removed(self, *_args: Any) -> None:
        self._sync_cards()
        self._refresh_stats()

    def _on_progress(self, *_args: Any) -> None:
        self._refresh_stats()

    def _on_completed(self, task: Any = None) -> None:
        fallback = tr("common.download")
        name = str(getattr(task, "name", "") or fallback) if task else fallback
        show_toast(self.window(), tr("home.toast.finished", name=name), icon="check")
        self._refresh_stats()

    def _on_failed(self, task: Any = None, error: str = "") -> None:
        fallback = tr("common.download")
        name = str(getattr(task, "name", "") or fallback) if task else fallback
        detail = str(error or "")
        text = tr("home.toast.failed", name=name)
        show_toast(self.window(), text + (f" — {detail}" if detail else ""),
                   icon="warning")
        self._refresh_stats()

    def _sync_cards(self) -> None:
        """Make the widget list match ``service.tasks()``, reusing cards."""
        tasks = list(self.service.tasks())
        known = {t.task_id for t in tasks}

        for task_id in [t for t in self.cards if t not in known]:
            card = self.cards.pop(task_id)
            self.list_layout.removeWidget(card)
            card.setParent(None)
            card.deleteLater()

        for index, task in enumerate(tasks):
            card = self.cards.get(task.task_id)
            if card is not None and getattr(card, "task", None) is not task:
                # The engine swapped the object (redownload) — rebuild.
                self.list_layout.removeWidget(card)
                card.setParent(None)
                card.deleteLater()
                card = None
                self.cards.pop(task.task_id, None)
            if card is None:
                card = TaskCard(task, self.service, self.container)
                self.cards[task.task_id] = card
                self.list_layout.insertWidget(index, card)
            elif self.list_layout.indexOf(card) != index:
                self.list_layout.removeWidget(card)
                self.list_layout.insertWidget(index, card)

        self._apply_filter()
        self.clear_button.setEnabled(
            any(_matches(t, "completed") for t in tasks)
        )

    def _apply_filter(self) -> None:
        visible = 0
        for task_id, card in self.cards.items():
            task = getattr(card, "task", None)
            keep = _matches(task, self._filter)
            card.setVisible(keep)
            if keep:
                visible += 1
        self._visible_count = visible
        self.empty.setVisible(visible == 0)
        # Always written, even while hidden: retranslate() must not leave a
        # concealed empty state holding the previous locale's sentence.
        self.empty.setText(self._empty_text())

    def _on_filter(self, index: int) -> None:
        self._filter = str(self.filter_box.itemData(index) or "all")
        self._apply_filter()

    def _clear_completed(self) -> None:
        removed = int(self.service.clear_completed())
        if removed:
            # Transient toast: translated at emit time only (see the docstring).
            show_toast(
                self.window(),
                trn("home.toast.cleared", removed),
                icon="check",
            )

    # -- stats ---------------------------------------------------------------- #

    def _refresh_stats(self) -> None:
        stats = self.service.stats()
        speed = _meter_speed(self.service)
        parts = [
            trn("plural.task", int(stats.get("total", 0))),
            trn("plural.running", int(stats.get("running", 0))),
            trn("plural.queued", int(stats.get("waiting", 0))),
            f"{human_bytes(speed)}/s",
        ]
        text = "  ·  ".join(parts)
        if self.stats.text() != text:
            self.stats.setText(text)

    # -- language ------------------------------------------------------------- #

    def retranslate(self) -> None:
        """Re-read every string after ``i18n.changed`` (``MainWindow`` calls this).

        Header, filters, entry row, empty state, clear button and stats line
        are rewritten in place — no rebuild, so the page keeps its scroll
        position — and then every card re-renders itself, which covers the
        pills, the tooltips and the detail lines.
        """
        self.heading.setText(tr("common.downloads"))
        self.clear_button.setText(tr("home.clear_completed"))
        self.clear_button.setToolTip(
            hinted(tr("home.clear_completed"), "clear_completed")
        )
        self.url_edit.setPlaceholderText(tr("home.url.placeholder"))
        self.add_button.setText(tr("shell.add_download"))
        for index, (_key, label_key) in enumerate(FILTERS):
            self.filter_box.setItemText(index, tr(label_key))
        # The empty-state sentence is rewritten whether or not it is on
        # screen, so a label that only becomes visible later (a filter that
        # empties the list) never shows the previous locale's wording.
        self.empty.setText(self._empty_text())
        self._apply_filter()
        self._refresh_stats()
        for card in self.cards.values():
            card.retranslate()
