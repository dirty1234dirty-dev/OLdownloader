"""Settings page — the same rows as ``SettingsDialog``, framed as a page."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QScrollArea, QVBoxLayout, QWidget

from ...i18n import tr
from ..components import CaptionLabel, TitleLabel
from ..dialogs.settings_sections import SettingCard, all_sections

__all__ = ["SettingsPage"]


class SettingsPage(QWidget):
    """Full-page settings: a scroll area over every bound section."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.sections: list[SettingCard] = []
        self._initWidget()
        self._initLayout()
        self._initConnection()
        self._initData()

    def _initWidget(self) -> None:
        self.heading = TitleLabel(tr("settings.title"))
        self.subtitle = CaptionLabel(tr("settings.page.subtitle"))
        self.subtitle.setWordWrap(True)

        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.body = QWidget()
        self.sections_layout = QVBoxLayout(self.body)
        self.sections_layout.setContentsMargins(0, 0, 8, 12)
        self.sections_layout.setSpacing(12)
        self.scroll.setWidget(self.body)

    def _initLayout(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 12)
        root.setSpacing(8)
        root.addWidget(self.heading)
        root.addWidget(self.subtitle)
        root.addWidget(self.scroll, 1)

    def _initConnection(self) -> None:
        # In the stack, so MainWindow.retranslate() cascades into
        # retranslate() below; the sections additionally listen to
        # i18n.changed themselves via SettingCard.
        pass

    def _initData(self) -> None:
        self.sections = all_sections(self.body)
        for section in self.sections:
            self.sections_layout.addWidget(section)
        self.sections_layout.addStretch(1)

    def retranslate(self) -> None:
        """Re-read the page's strings, then walk every section."""
        self.heading.setText(tr("settings.title"))
        self.subtitle.setText(tr("settings.page.subtitle"))
        for section in self.sections:
            section.retranslate()
