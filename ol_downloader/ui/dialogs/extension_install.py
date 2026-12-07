"""``ExtensionInstallDialog`` — the "install the extension" walkthrough.

A packaged build carries the extension inside itself (``_internal/extension``
for onedir, a temporary unpack directory for onefile), which means the folder a
user can see is either invisible or deleted on exit. Telling someone to "load
extension/chrome unpacked" therefore only works for a source checkout.

This dialog closes that gap the way upstream Ghost-Downloader-3 does: it copies
the bundled extension to a stable per-user location, then walks through the
three clicks the browser actually needs. Nothing is installed silently — a
browser only accepts an unpacked extension when a human confirms it.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QHBoxLayout, QLabel,
                               QMessageBox, QPushButton, QVBoxLayout, QWidget)

from ...i18n import tr
from ...platform import paths
from .. import theme
from ..components import BodyLabel, CaptionLabel, TitleLabel

__all__ = ["ExtensionInstallDialog", "install_extension_copy"]


def install_extension_copy() -> Path:
    """Copy the bundled extension to a stable folder and return it.

    ``<data dir>/extension`` survives an app upgrade and is readable by the
    browser, which a onefile build's temp directory is not.
    """
    return paths.export_extension(paths.DATA_DIR)


class ExtensionInstallDialog(QDialog):
    """Steps + the folder path, with one button that does the copy."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("settings.browser.install.title"))
        self.setModal(True)
        self.setMinimumWidth(520)
        self._target: Path | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(12)

        layout.addWidget(TitleLabel(tr("settings.browser.install.title")))

        intro = BodyLabel(tr("settings.browser.install.intro"))
        intro.setWordWrap(True)
        layout.addWidget(intro)

        self._path_label = CaptionLabel("")
        self._path_label.setWordWrap(True)
        self._path_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        layout.addWidget(self._path_label)

        steps_title = CaptionLabel(tr("settings.browser.install.steps"))
        layout.addWidget(steps_title)

        for number, key in (
            (1, "settings.browser.install.step1"),
            (2, "settings.browser.install.step2"),
            (3, "settings.browser.install.step3"),
            (4, "settings.browser.install.step4"),
        ):
            row = QHBoxLayout()
            row.setSpacing(8)
            badge = QLabel(str(number))
            badge.setFixedSize(18, 18)
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            badge.setStyleSheet(
                f"background:{theme.current()['accent']};"
                f"color:{theme.current()['accent_text']};"
                "border-radius:9px;font-size:11px;font-weight:600;"
            )
            row.addWidget(badge, 0, Qt.AlignmentFlag.AlignTop)
            text = BodyLabel(tr(key, url="chrome://extensions"))
            text.setWordWrap(True)
            row.addWidget(text, 1)
            layout.addLayout(row)

        hint = CaptionLabel(tr("settings.browser.install.note"))
        hint.setWordWrap(True)
        layout.addWidget(hint)

        buttons = QDialogButtonBox(self)
        self._copy_button = QPushButton(tr("settings.browser.install.copy"))
        self._copy_button.setObjectName("primary")
        self._copy_button.clicked.connect(self._copy)
        self._open_button = QPushButton(tr("settings.browser.install.open"))
        self._open_button.clicked.connect(self._open_extensions_page)
        buttons.addButton(self._copy_button, QDialogButtonBox.ButtonRole.ActionRole)
        buttons.addButton(self._open_button, QDialogButtonBox.ButtonRole.ActionRole)
        buttons.addButton(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._copy()

    # -- actions ------------------------------------------------------------ #

    def _copy(self) -> None:
        try:
            self._target = install_extension_copy()
        except Exception as exc:  # noqa: BLE001 - report, never crash the dialog
            self._path_label.setText(tr("settings.browser.export.failed", error=str(exc)))
            self._copy_button.setEnabled(False)
            return
        self._path_label.setText(str(self._target))

    def _open_extensions_page(self) -> None:
        from ...platform.shell import open_path

        # ``os.startfile`` refuses a scheme URL on Windows, so this is best
        # effort: whichever browser claims the scheme opens the right page, and
        # a failure leaves the path above for the user to open by hand.
        if not open_path("chrome://extensions") and not open_path("edge://extensions"):
            QMessageBox.information(
                self,
                tr("settings.browser.install.title"),
                tr("settings.browser.install.no_browser"),
            )

    def target(self) -> Path | None:
        return self._target
