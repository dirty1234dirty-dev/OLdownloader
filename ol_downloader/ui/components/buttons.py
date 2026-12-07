"""Button vocabulary.

Each class is a thin semantic wrapper around a QSS selector, because Qt's
``QPushButton`` alone cannot express "accent" vs "subtle" without either a
subclass or a dynamic property — and a subclass is what the four-phase init
convention expects anyway.

======================  ====================================================
``PushButton``          standard, bordered, hover-lit
``PrimaryPushButton``   accent fill (``QPushButton#primary``)
``ToolButton``          chrome-less button for toolbars and card actions
``IconButton``          fixed 26×26 ``ToolButton`` carrying an SVG glyph
======================  ====================================================
"""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QPushButton, QSizePolicy, QToolButton, QWidget

from .. import theme

__all__ = ["IconButton", "PrimaryPushButton", "PushButton", "ToolButton"]


class PushButton(QPushButton):
    """Standard bordered button."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)


class PrimaryPushButton(PushButton):
    """Accent-filled call to action (``Add``, ``Confirm``…)."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setObjectName("primary")


class ToolButton(QToolButton):
    """Flat toolbar/card button that only shows chrome on hover."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setText(text)
        self.setAutoRaise(True)
        self.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_icon(self, icon_name: str) -> None:
        self.setIcon(theme.icon(icon_name))


class IconButton(QToolButton):
    """26×26 icon-only button used on task cards and in the title bar.

    ``variant="danger"`` tints the hover state red (see the stylesheet), which
    is how the delete affordance reads as destructive without a label.
    """

    def __init__(
        self,
        icon_name: str,
        tooltip: str = "",
        parent: QWidget | None = None,
        *,
        variant: str = "",
        size: int = 26,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("iconButton")
        self._icon_name = icon_name
        self.setFixedSize(size, size)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.setAutoRaise(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.set_icon(icon_name)
        if tooltip:
            self.setToolTip(tooltip)
        if variant:
            self.setProperty("variant", variant)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    @property
    def icon_name(self) -> str:
        return self._icon_name

    def set_icon(self, icon_name: str) -> None:
        """(Re)load a glyph — called again on theme change to recolour it."""
        self._icon_name = icon_name
        self.setIcon(theme.icon(icon_name))
        self.setIconSize(QSize(16, 16))

    def set_variant(self, variant: str) -> None:
        if self.property("variant") != variant:
            self.setProperty("variant", variant)
            style = self.style()
            if style is not None:
                style.unpolish(self)
                style.polish(self)
