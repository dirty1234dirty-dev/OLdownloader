"""``SettingsDialog`` — a modal wrapper around the shared settings sections.

Kept deliberately thin: the sections themselves live in
``settings_sections.py`` so :class:`ol_downloader.ui.pages.settings.SettingsPage`
can show exactly the same rows without a dialog. The dialog only decides
*framing* (scroll area + Close) — a choice the Fluent reference makes the
same way (settings is a page; the dialog form is for quick access).

Being transient (``MainWindow`` never stacks it), the dialog owns its
``i18n.changed`` connection instead of being cascaded: it connects on show
and disconnects in :meth:`done`.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QFrame, QHBoxLayout, QPushButton,
                               QScrollArea, QVBoxLayout, QWidget)

from ... import i18n
from ...i18n import tr
from ..components import TitleLabel
from .settings_sections import all_sections

__all__ = ["SettingsDialog"]


class SettingsDialog(QDialog):
    """Scrollable container for every settings section."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("settings.title"))
        self.setModal(True)
        self.setMinimumSize(680, 520)
        self._initWidget()
        self._initLayout()
        self._initConnection()
        self._initData()

    # -- 4-phase init ------------------------------------------------------- #

    def _initWidget(self) -> None:
        self.heading = TitleLabel(tr("settings.title"))
        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.body = QWidget()
        self.sections_layout = QVBoxLayout(self.body)
        self.sections_layout.setContentsMargins(0, 0, 8, 12)
        self.sections_layout.setSpacing(12)
        self.scroll.setWidget(self.body)

        self.close_button = QPushButton(tr("common.close"), self)
        self.close_button.setObjectName("primary")

    def _initLayout(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(10)
        root.addWidget(self.heading)
        root.addWidget(self.scroll, 1)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 4, 0, 0)
        footer.addStretch(1)
        footer.addWidget(self.close_button)
        root.addLayout(footer)

    def _initConnection(self) -> None:
        self.close_button.clicked.connect(self.accept)
        # A plain closure, not the bound method: core.signal.Signal resolves
        # a bound method afresh on every access and disconnects by identity,
        # so ``disconnect(self.retranslate)`` would silently match nothing.
        # ``weak=True`` keeps the signal from owning the dialog either.
        self._locale_hook = lambda: self.retranslate()
        i18n.changed.connect(self._locale_hook, weak=True)

    def _initData(self) -> None:
        self.sections = all_sections(self.body)
        for section in self.sections:
            self.sections_layout.addWidget(section)
        self.sections_layout.addStretch(1)

    # -- i18n --------------------------------------------------------------- #

    def retranslate(self) -> None:
        """Re-read this dialog's own strings.

        The sections render themselves — every ``SettingCard`` listens to
        ``i18n.changed`` on its own, so only the framing lives here.
        """
        self.setWindowTitle(tr("settings.title"))
        self.heading.setText(tr("settings.title"))
        self.close_button.setText(tr("common.close"))

    def showEvent(self, event) -> None:  # noqa: D102 - Qt callback
        # Re-arm for a dialog that is shown again after done(); connecting the
        # same closure twice is a no-op, so the first show is harmless.
        i18n.changed.connect(self._locale_hook, weak=True)
        super().showEvent(event)

    def done(self, result: int) -> None:  # noqa: D102 - Qt callback
        """Transient: drop the locale hook once the dialog closes."""
        i18n.changed.disconnect(self._locale_hook)
        super().done(result)
