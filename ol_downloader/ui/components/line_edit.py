"""Line edits: a styled ``LineEdit`` with a clear button, and ``UrlLineEdit``.

``UrlLineEdit`` is the input the whole "add a URL" flow hangs off, so it does
two extra jobs:

* shows a green/red dot while the user types (immediate feedback beats an
  error dialog after the request is already in flight);
* handles multi-line pastes — one URL per line is how people actually copy
  batches out of a text file — by emitting :attr:`UrlLineEdit.batchPasted`
  and collapsing the field back to its first line, so the single-line field
  is never left holding a blob it cannot submit.

Paste detection rides on ``textChanged`` rather than overriding
``insertFromMimeData``: PySide6 does not expose that protected virtual to
Python, so an override would never be called — and Qt 6 keeps the newlines
when it pastes, which makes ``textChanged`` a faithful signal anyway.
"""

from __future__ import annotations

from urllib.parse import urlparse

from PySide6.QtCore import QRect, Qt, Signal
from PySide6.QtWidgets import QLabel, QLineEdit, QToolButton, QWidget

from ...i18n import tr

__all__ = ["LineEdit", "UrlLineEdit", "is_valid_url"]

#: Schemes the engine can actually download. ``magnet``/``ed2k`` are listed
#: so a future handler does not need a UI change.
_URL_SCHEMES = ("http", "https", "ftp", "ftps", "magnet", "ed2k", "file")


def is_valid_url(text: str) -> bool:
    """Cheap syntactic check — no network, safe on every keystroke."""
    candidate = (text or "").strip()
    if not candidate:
        return False
    parsed = urlparse(candidate)
    scheme = (parsed.scheme or "").lower()
    if scheme == "magnet":
        return bool(candidate.startswith("magnet:?"))
    if scheme not in _URL_SCHEMES:
        return False
    if scheme == "file":
        return bool(parsed.path)
    return bool(parsed.netloc)


class LineEdit(QLineEdit):
    """``QLineEdit`` with a placeholder and an inline clear button.

    The button is built here rather than via ``setClearButtonEnabled`` so it
    can carry the Fluent hover affordance and an embedded SVG glyph.
    """

    def __init__(self, placeholder: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("lineEdit")
        if placeholder:
            self.setPlaceholderText(placeholder)

        self._clear = QToolButton(self)
        self._clear.setObjectName("clearButton")
        self._clear.setCursor(Qt.CursorShape.PointingHandCursor)
        self._clear.setAutoRaise(True)
        self._clear.setFixedSize(22, 22)
        self._clear.clicked.connect(self.clear)
        self._clear.hide()

        self.textChanged.connect(self._sync_clear)
        self._sync_clear(self.text())

    def _sync_clear(self, text: str) -> None:
        self._clear.setVisible(bool(text))
        self._relayout()

    def resizeEvent(self, event) -> None:  # noqa: D102 - Qt callback
        super().resizeEvent(event)
        self._relayout()

    def _relayout(self) -> None:
        margin = 6
        box = self.rect().adjusted(margin, 0, -margin, 0)
        side = min(box.height(), 24)
        self._clear.setGeometry(
            QRect(box.right() - side + 1, (box.height() - side) // 2, side, side)
        )
        self._clear.raise_()

    def set_error(self, error: bool) -> None:
        """Red border via the ``state`` property (see the stylesheet)."""
        state = "error" if error else ""
        if self.property("state") != state:
            self.setProperty("state", state)
            style = self.style()
            if style is not None:
                style.unpolish(self)
                style.polish(self)


class UrlLineEdit(LineEdit):
    """Single-line URL field with a validity dot and batch-paste detection."""

    #: Emitted when a paste carries more than one line: ``(urls,)``.
    batchPasted = Signal(list)

    def __init__(self, placeholder: str = "", parent: QWidget | None = None) -> None:
        # An empty placeholder means "use the standard hint". ``tr`` is called
        # per instance rather than written as a default argument: defaults are
        # evaluated once at import and would freeze the locale that happened
        # to be active when this module first loaded.
        super().__init__(placeholder or tr("component.url.placeholder"), parent)
        self.setObjectName("urlEdit")
        self._extra: list[str] = []
        self._collapsing = False

        self._dot = QLabel(self)
        self._dot.setObjectName("statusDot")
        self._dot.setFixedSize(8, 8)
        self._dot.setProperty("state", "idle")
        self._dot.setToolTip("")
        self._dot.hide()

        self.textChanged.connect(self._on_text)
        self._on_text(self.text())

    # -- validity ---------------------------------------------------------- #

    @staticmethod
    def urls_in(text: str) -> list[str]:
        """Split a pasted blob into trimmed, non-empty URL lines."""
        out: list[str] = []
        for line in (text or "").splitlines():
            item = line.strip()
            if item:
                out.append(item)
        return out

    def is_valid(self) -> bool:
        return is_valid_url(self.text().strip())

    def extra_urls(self) -> list[str]:
        """URLs from the last multi-line paste beyond the first line."""
        return list(self._extra)

    def _on_text(self, text: str) -> None:
        stripped = text.strip()
        valid = is_valid_url(stripped)
        state = "idle" if not stripped else ("ok" if valid else "bad")
        if self._dot.property("state") != state:
            self._dot.setProperty("state", state)
            self._dot.update()
        self._dot.setVisible(state != "idle")
        self.set_error(bool(stripped) and not valid)
        self._relayout()
        if not self._collapsing:
            self._detect_batch(text)

    # -- paste handling ---------------------------------------------------- #

    def _detect_batch(self, text: str) -> None:
        """Emit ``batchPasted`` for a multi-line paste, then collapse the field.

        ``splitlines`` (via :meth:`urls_in`) is the whole newline test: it
        handles LF, CRLF and CR, so no literal newline has to appear here.
        """
        lines = self.urls_in(text)
        if len(lines) < 2:
            self._extra = []
            return
        # Collapse first: the signal's receiver switches the dialog into batch
        # mode, and the field it leaves behind should still be submittable.
        self._collapsing = True
        try:
            self.setText(lines[0])
        finally:
            self._collapsing = False
        self._extra = list(lines[1:])
        self.batchPasted.emit(list(lines))

    # -- geometry ---------------------------------------------------------- #

    def resizeEvent(self, event) -> None:  # noqa: D102 - Qt callback
        super().resizeEvent(event)
        self._relayout()

    def _relayout(self) -> None:
        super()._relayout()
        dot = getattr(self, "_dot", None)
        if dot is None:
            return  # base __init__ runs before the subclass builds its dot
        side = 8
        x = self.rect().right() - self._clear.width() - side - 10
        dot.setGeometry(x, (self.rect().height() - side) // 2, side, side)
        dot.raise_()
