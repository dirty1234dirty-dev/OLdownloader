"""``TaskProgressBar`` — the indeterminate/eterminate bar used by task cards.

``QProgressBar`` cannot do what a downloader needs: an animated sweep while
the transfer size is still unknown, a smooth fill once it is, and colours
that follow the light/dark palette without a style hint per repaint. So the
bar is painted manually — track + rounded fill + (when busy) a travelling
segment — and asks :mod:`ol_downloader.ui.theme` for its colours at paint
time, which makes it palette-aware for free.
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import (QColor, QLinearGradient, QPainter, QPainterPath,
                           QPen)
from PySide6.QtWidgets import QWidget

from .. import theme

__all__ = ["SpeedGraph", "TaskProgressBar"]


class TaskProgressBar(QWidget):
    """A 6px Fluent-style progress bar with an indeterminate mode."""

    def __init__(self, parent: QWidget | None = None, *, height: int = 6) -> None:
        super().__init__(parent)
        self._value = 0.0
        self._busy = False
        self._phase = 0
        self._height = int(height)
        self.setMinimumHeight(self._height)
        self.setMaximumHeight(self._height)
        self.setAccessibleName("progress")
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._tick)

    # -- public API -------------------------------------------------------- #

    def set_value(self, value: float) -> None:
        """Set completion (0..100). Non-finite input is clamped to 0."""
        try:
            value = float(value)
        except (TypeError, ValueError):
            value = 0.0
        if value != value:  # NaN
            value = 0.0
        clamped = max(0.0, min(100.0, value))
        if abs(clamped - self._value) < 1e-6:
            return
        self._value = clamped
        if not self._busy:
            self.update()

    def value(self) -> float:
        return self._value

    def set_busy(self, busy: bool) -> None:
        """Indeterminate mode: a segment sweeps across the track forever."""
        busy = bool(busy)
        if busy == self._busy:
            return
        self._busy = busy
        if busy:
            self._phase = 0
            self._timer.start()
        else:
            self._timer.stop()
        self.update()

    def is_busy(self) -> bool:
        return self._busy

    # -- animation --------------------------------------------------------- #

    def _tick(self) -> None:
        self._phase = (self._phase + 1) % 1000
        self.update()

    # -- painting ---------------------------------------------------------- #

    def paintEvent(self, event) -> None:  # noqa: D102 - Qt callback
        del event
        pal = theme.current()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(0, 0, self.width(), self.height())
        radius = rect.height() / 2.0

        # Track.
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(pal["track"]))
        painter.drawRoundedRect(rect, radius, radius)

        if self._busy:
            self._paint_busy(painter, rect, radius, pal)
            return

        width = rect.width() * (self._value / 100.0)
        if width <= 0.5:
            return
        fill = QRectF(rect.left(), rect.top(), width, rect.height())
        accent = QColor(pal["accent"])
        # A subtle vertical sheen keeps a long bar from looking flat.
        gradient = QLinearGradient(fill.topLeft(), fill.bottomLeft())
        gradient.setColorAt(0.0, accent.lighter(108))
        gradient.setColorAt(1.0, accent)
        painter.setBrush(gradient)
        painter.drawRoundedRect(fill, radius, radius)

    def _paint_busy(self, painter: QPainter, rect: QRectF, radius: float, pal: dict) -> None:
        seg = max(24.0, rect.width() * 0.28)
        span = rect.width() + seg
        # Phase is a 0..999 counter at 30 fps → a ~3.3 s sweep loop.
        t = (self._phase % 100) / 100.0
        left = rect.left() - seg + t * span
        clip = QRectF(rect.left(), rect.top(), rect.width(), rect.height())
        segment = QRectF(left, rect.top(), seg, rect.height())

        painter.save()
        painter.setClipRect(clip)
        accent = QColor(pal["accent"])
        gradient = QLinearGradient(segment.topLeft(), segment.topRight())
        gradient.setColorAt(0.0, accent)
        gradient.setColorAt(1.0, QColor(pal["accent_hover"]))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(gradient)
        painter.drawRoundedRect(segment, radius, radius)
        painter.restore()

        # Hairline outline so a busy bar reads even on a matching background.
        pen = QPen(QColor(pal["border"]))
        pen.setWidthF(1.0)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)


class SpeedGraph(QWidget):
    """Sparkline of recent throughput for the shell's status strip.

    The strip already shows the *current* number; this shows the shape — is
    the transfer ramping, plateaued, or stalling? That is the question a
    single scalar cannot answer, and answering it needs a picture, not a
    second number.

    Samples come from :meth:`SpeedMeter.history`, which keeps one value per
    second. The widget never polls: the window hands it a new list every tick
    and the widget repaints only when that list actually changed, so an idle
    window costs one list comparison per tick.
    """

    def __init__(self, parent: QWidget | None = None, *, width: int = 132,
                 height: int = 18) -> None:
        super().__init__(parent)
        self._values: list[float] = []
        self._shown: list[float] = []
        self.setFixedSize(width, height)
        self.setAccessibleName("throughput graph")

    def set_values(self, values: list[float]) -> None:
        """Replace the sample series. Repaints only if it differs."""
        try:
            cleaned = [max(0.0, float(v)) for v in values]
        except (TypeError, ValueError):
            return
        if cleaned == self._shown:
            return
        self._shown = cleaned
        self._values = cleaned
        self.update()

    def values(self) -> list[float]:
        return list(self._values)

    # -- painting ---------------------------------------------------------- #

    def paintEvent(self, event) -> None:  # noqa: D102 - Qt callback
        del event
        pal = theme.current()
        rect = QRectF(0, 0, self.width(), self.height())
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        values = self._values
        peak = max(values, default=0.0)
        baseline = rect.bottom() - 0.5

        if peak <= 0.0:
            # Nothing is moving: draw a flat line rather than an empty box,
            # so the strip still reads as a meter and not as a rendering bug.
            painter.setPen(QPen(QColor(pal["border"]), 1.4))
            painter.drawLine(QPointF(rect.left(), baseline),
                             QPointF(rect.right(), baseline))
            return

        count = len(values)
        usable = max(0.0, rect.height() - 1.0)
        span = float(max(1, count - 1))
        points: list[QPointF] = []
        for index, value in enumerate(values):
            x = rect.left() + (index / span) * rect.width()
            y = baseline - (value / peak) * usable
            points.append(QPointF(x, y))

        line = QPainterPath(points[0])
        for point in points[1:]:
            line.lineTo(point)

        area = QPainterPath(line)
        area.lineTo(points[-1].x(), baseline)
        area.lineTo(points[0].x(), baseline)
        area.closeSubpath()

        accent = QColor(pal["accent"])
        gradient = QLinearGradient(0, rect.top(), 0, rect.bottom())
        top = QColor(accent)
        top.setAlpha(140)
        bottom = QColor(accent)
        bottom.setAlpha(24)
        gradient.setColorAt(0.0, top)
        gradient.setColorAt(1.0, bottom)
        painter.fillPath(area, gradient)

        stroke = QPen(accent, 1.4)
        stroke.setCapStyle(Qt.PenCapStyle.RoundCap)
        stroke.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(stroke)
        painter.drawPath(line)
