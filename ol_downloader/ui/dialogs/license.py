"""``ActivationDialog`` — card-key entry when the app is not yet unlocked.

Shown on first run and whenever the user asks to re-activate. On success it
calls the supplied ``gate.activate(token)``; failures (bad key, device cap
reached, suspended, no network) are shown verbatim so the user knows whether
to buy a key, free a device slot, or contact support.
"""

from __future__ import annotations

from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QLineEdit,
                               QPushButton, QVBoxLayout, QWidget)

from ...i18n import tr
from ..components import CaptionLabel, TitleLabel

__all__ = ["ActivationDialog"]


class ActivationDialog(QDialog):
    """Modal card-key prompt."""

    def __init__(self, gate, parent: QWidget | None = None, *, message: str = "") -> None:
        super().__init__(parent)
        self.gate = gate
        self.setWindowTitle(tr("license.window_title"))
        self.setModal(True)
        self.setMinimumWidth(460)
        self._initWidget(message)
        self._initLayout()
        self._initConnection()

    def _initWidget(self, message: str) -> None:
        self.heading = TitleLabel(tr("license.heading"), self)
        self.body = QLabel(tr("license.body"), self)
        self.body.setWordWrap(True)
        self.key_edit = QLineEdit(self)
        self.key_edit.setPlaceholderText(tr("license.key_placeholder"))
        self.key_edit.setText(str(self.gate.token or ""))
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Normal)
        self.status = CaptionLabel(message or "", self)
        self.status.setWordWrap(True)
        self.device_hint = CaptionLabel(
            tr("license.device_hint",
               name=self.gate_device_name(),
               max=self.gate_device_max()),
            self,
        )
        self.device_hint.setWordWrap(True)
        self.activate_button = QPushButton(tr("license.activate"), self)
        self.activate_button.setObjectName("primary")
        self.close_button = QPushButton(tr("common.close"), self)

    def gate_device_name(self) -> str:
        from ...platform import license as lic

        return lic.device_name()

    def gate_device_max(self) -> str:
        status = self.gate.status
        if status and status.max_devices:
            return str(status.max_devices)
        return "5"

    def _initLayout(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 18)
        root.setSpacing(10)
        root.addWidget(self.heading)
        root.addWidget(self.body)
        root.addWidget(self.key_edit)
        root.addWidget(self.device_hint)
        root.addWidget(self.status)
        footer = QHBoxLayout()
        footer.addStretch(1)
        footer.addWidget(self.close_button)
        footer.addWidget(self.activate_button)
        root.addLayout(footer)

    def _initConnection(self) -> None:
        self.activate_button.clicked.connect(self._on_activate)
        self.close_button.clicked.connect(self.reject)
        self.key_edit.returnPressed.connect(self._on_activate)

    def _on_activate(self) -> None:
        token = self.key_edit.text().strip()
        if not token:
            self.status.setText(tr("license.need_key"))
            return
        self.activate_button.setEnabled(False)
        self.status.setText(tr("license.activating"))
        # The network call blocks; the caller runs this dialog modally, so a
        # brief freeze is acceptable and far simpler than a worker thread.
        from ...platform.license import LicenseError

        try:
            status = self.gate.activate(token)
        except LicenseError as exc:
            self.status.setText(str(exc))
            self.activate_button.setEnabled(True)
            return
        except Exception as exc:  # noqa: BLE001 - never let the dialog die silently
            self.status.setText(tr("license.failed") + " " + str(exc))
            self.activate_button.setEnabled(True)
            return
        self.activate_button.setEnabled(True)
        if status.unlocked:
            self.accept()
        else:
            self.status.setText(status.message or tr("license.failed"))
