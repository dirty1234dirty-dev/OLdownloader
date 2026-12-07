"""About page — version and the product introduction."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QScrollArea, QVBoxLayout, QWidget

from ..dialogs.about import AboutBody

__all__ = ["AboutPage"]


class AboutPage(QWidget):
    """Scrollable host for the shared :class:`AboutBody`."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._initWidget()
        self._initLayout()
        self._initConnection()
        self._initData()

    def _initWidget(self) -> None:
        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.body = AboutBody()
        self.scroll.setWidget(self.body)

    def _initLayout(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 12)
        root.addWidget(self.scroll, 1)

    def _initConnection(self) -> None:
        pass

    def _initData(self) -> None:
        pass

    def retranslate(self) -> None:
        """Cascaded from ``MainWindow.retranslate``; the body owns the text."""
        self.body.retranslate()
