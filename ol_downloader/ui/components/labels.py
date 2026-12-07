"""Label vocabulary: titles, captions, values and status pills.

Five classes rather than one ``QLabel`` with flags, because the four-phase
widget init convention (``_initWidget/_initLayout/_initConnection``) reads
best when a label's *role* is in its constructor — the same reason
Ghost-Downloader-3's view layer ships a ``CaptionLabel`` per usage.

Colour comes from QSS (``QLabel#title``, ``QLabel[tone=...]``) so every label
re-themes itself when :func:`ol_downloader.ui.theme.apply_theme` runs.

Localisation covers only what a label *says* — the status pill reads its text
from the ``status.*`` keys. The ``human_*`` formatters below are deliberately
locale-free: byte units, clock times and percentages are international, and
``tests/test_ui_headless.py`` pins their output.
"""

from __future__ import annotations

import math
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QLabel, QWidget

from ...i18n import tr
from .. import theme

__all__ = [
    "BodyLabel",
    "CaptionLabel",
    "PillLabel",
    "TitleLabel",
    "ValueLabel",
    "human_eta",
    "human_percent",
    "human_bytes",
    "icon_label",
]


# --------------------------------------------------------------------------- #
# Formatters — shared by cards, the status bar and dialogs
# --------------------------------------------------------------------------- #


def human_bytes(count: float | int | None) -> str:
    """``1536 -> '1.5 KB'``. Non-finite/unknown sizes render as ``--``."""
    try:
        value = float(count or 0)
    except (TypeError, ValueError):
        return "--"
    if math.isnan(value) or math.isinf(value) or value < 0:
        return "--"
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if value < 1024 or unit == "PB":
            return f"{int(value)} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} PB"  # pragma: no cover - unreachable


def human_eta(seconds: float | None) -> str:
    """``93 -> '01:33'``.

    A downloader's ETA is *undefined* far more often than it is defined: the
    size is unknown, the speed is zero, or the division produced ``inf`` or
    ``nan``. Every one of those becomes ``--:--`` instead of a crash or a
    baffling ``-1:-1``.
    """
    try:
        value = float(seconds)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return "--:--"
    if math.isnan(value) or math.isinf(value) or value <= 0:
        return "--:--"
    total = int(min(value, 100 * 3600))  # beyond that, precision is noise
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours:d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def human_percent(value: float | None) -> str:
    try:
        number = float(value or 0)
    except (TypeError, ValueError):
        return "0.0%"
    if math.isnan(number) or math.isinf(number):
        return "0.0%"
    return f"{max(0.0, min(100.0, number)):.1f}%"


# --------------------------------------------------------------------------- #
# Labels
# --------------------------------------------------------------------------- #


class _RoleLabel(QLabel):
    """Shared plumbing: set the objectName QSS keys off."""

    role = ""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        if self.role:
            self.setObjectName(self.role)
        self.setText(text)


class TitleLabel(_RoleLabel):
    """Section/page heading (20px, semibold)."""

    role = "title"

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        font = QFont(self.font())
        font.setPointSize(14)
        font.setWeight(QFont.Weight.DemiBold)
        self.setFont(font)


class CaptionLabel(_RoleLabel):
    """Secondary line under a title (12px, muted)."""

    role = "caption"

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        font = QFont(self.font())
        font.setPointSize(9)
        self.setFont(font)
        self.setWordWrap(False)


class BodyLabel(_RoleLabel):
    """Default body copy."""

    role = "body"


class ValueLabel(_RoleLabel):
    """Monospaced figures — speeds, byte counts, ids."""

    role = "value"

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        font = QFont("Cascadia Mono, Consolas, monospace")
        font.setStyleHint(QFont.StyleHint.Monospace)
        font.setPointSize(9)
        self.setFont(font)


def icon_label(name: str, size: int = 20, parent: QWidget | None = None) -> QLabel:
    """A fixed-size label carrying one themed SVG glyph."""
    label = QLabel(parent)
    label.setPixmap(theme.icon(name).pixmap(size, size))
    label.setFixedSize(size, size)
    label.setScaledContents(False)
    return label


class PillLabel(QLabel):
    """Rounded status chip.

    Colour is carried by the dynamic ``tone`` property so QSS owns the
    palette: ``QLabel[tone="running"]`` in the stylesheet, ``setProperty``
    here. Repolishing after the change is the documented Qt way to get a
    property selector to re-evaluate.
    """

    #: ``TaskStatus`` name → tone. Matches ``theme.STATUS_TONES``.
    TONES = {
        "WAITING": "neutral",
        "QUEUED": "neutral",
        "RUNNING": "info",
        "PAUSED": "warning",
        "COMPLETED": "success",
        "FAILED": "danger",
        "INVALID": "danger",
    }

    def __init__(self, text: str = "", parent: QWidget | None = None, *, tone: str = "neutral") -> None:
        super().__init__(parent)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        font = QFont(self.font())
        font.setPointSize(8)
        font.setWeight(QFont.Weight.DemiBold)
        self.setFont(font)
        self.set_tone(tone)
        self.setText(text)

    # -- tone -------------------------------------------------------------- #

    def set_tone(self, tone: str) -> None:
        if self.property("tone") == tone:
            return
        self.setProperty("tone", tone)
        style = self.style()
        if style is not None:
            style.unpolish(self)
            style.polish(self)
        self.update()

    def set_status(self, status: Any) -> None:
        """Accept a ``TaskStatus`` (or its name) and colour accordingly.

        The word is read from the ``status.*`` keys on every call, so the
        card's next ``refresh()`` picks up a locale switch for free; a status
        the catalogue does not know keeps the raw, title-cased name.
        """
        name = getattr(status, "name", str(status)).upper()
        self.set_tone(self.TONES.get(name, "neutral"))
        key = f"status.{name.lower()}"
        text = tr(key)
        if text == key:  # not in the catalogue — fall back to the name itself
            text = name.title() if name.isupper() else str(name)
        self.setText(text)

    def tone(self) -> str:
        return str(self.property("tone") or "neutral")
