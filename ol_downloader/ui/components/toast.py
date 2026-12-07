"""Transient toast notifications anchored to the bottom of a window.

Fluent's "in-app notification" is a card that fades in above the status bar
and disappears on its own. Qt gives no widget-level opacity, so the toast
pairs a ``QGraphicsOpacityEffect`` with ``QPropertyAnimation`` — the effect
is what makes the fade real, the animation is what makes it smooth.

Only one toast is shown at a time: a second :func:`show_toast` retires the
first rather than stacking a pile of cards the user cannot dismiss.
"""

from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, Qt, QTimer
from PySide6.QtWidgets import (QFrame, QGraphicsOpacityEffect, QHBoxLayout,
                               QLabel, QWidget)

from .. import theme
from .labels import CaptionLabel

__all__ = ["Toast", "show_toast", "dismiss_toasts"]

#: Milliseconds on screen before the fade-out starts.
DEFAULT_TIMEOUT = 3200
FADE_MS = 180
MARGIN = 16


class Toast(QFrame):
    """A self-dismissing card. Prefer :func:`show_toast` over constructing it."""

    def __init__(
        self,
        parent: QWidget,
        text: str,
        icon_name: str = "check",
        timeout: int = DEFAULT_TIMEOUT,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("toast")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)

        self._effect = QGraphicsOpacityEffect(self)
        self._effect.setOpacity(0.0)
        self.setGraphicsEffect(self._effect)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 9, 18, 9)
        layout.setSpacing(10)

        glyph = QLabel()
        glyph.setPixmap(theme.icon(icon_name, size=20).pixmap(18, 18))
        glyph.setFixedWidth(18)
        layout.addWidget(glyph)

        label = CaptionLabel(text)
        label.setWordWrap(False)
        layout.addWidget(label)

        self._in = QPropertyAnimation(self._effect, b"opacity", self)
        self._in.setDuration(FADE_MS)
        self._in.setStartValue(0.0)
        self._in.setEndValue(1.0)
        self._in.setEasingCurve(QEasingCurve.Type.OutCubic)

        self._out = QPropertyAnimation(self._effect, b"opacity", self)
        self._out.setDuration(FADE_MS)
        self._out.setStartValue(1.0)
        self._out.setEndValue(0.0)
        self._out.setEasingCurve(QEasingCurve.Type.InCubic)
        self._out.finished.connect(self.close)

        self._auto = QTimer(self)
        self._auto.setSingleShot(True)
        self._auto.setInterval(max(0, int(timeout)))
        self._auto.timeout.connect(self.dismiss)

        self.adjustSize()
        self._place()
        self.show()
        self._in.start()
        self._auto.start()

    # -- behaviour --------------------------------------------------------- #

    def _place(self) -> None:
        host = self.parentWidget()
        if host is None:
            return
        host_rect = host.rect()
        self.adjustSize()
        x = max(MARGIN, (host_rect.width() - self.width()) // 2)
        # Sit just above the status bar when the host has one.
        bottom = host_rect.height() - MARGIN
        try:  # QMainWindow.statusBar() exists only on QMainWindow
            bar = host.statusBar()  # type: ignore[attr-defined]
            if bar is not None and bar.isVisible():
                bottom -= bar.height()
        except Exception:  # noqa: BLE001 - plain QWidget parents are fine
            pass
        self.move(x, bottom - self.height())

    def resizeEvent(self, event) -> None:  # noqa: D102 - Qt callback
        super().resizeEvent(event)
        self._place()

    def dismiss(self) -> None:
        """Start the fade-out (idempotent)."""
        if self._out.state() == QPropertyAnimation.State.Running:
            return
        self._auto.stop()
        self._out.start()

    def mousePressEvent(self, event) -> None:  # noqa: D102 - click to dismiss
        self.dismiss()
        super().mousePressEvent(event)


def dismiss_toasts(parent: QWidget) -> int:
    """Close every toast currently hanging off ``parent``; return the count."""
    found = parent.findChildren(Toast)
    for toast in found:
        toast.dismiss()
    return len(found)


def show_toast(
    parent: QWidget,
    text: str,
    icon: str = "check",
    timeout: int = DEFAULT_TIMEOUT,
) -> Toast | None:
    """Show ``text`` above ``parent``'s status bar; ``None`` if there is no host."""
    if parent is None:
        return None
    dismiss_toasts(parent)
    return Toast(parent, text, icon, timeout)
