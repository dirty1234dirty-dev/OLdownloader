"""The launcher window: card-key prompt + bundle download progress.

Small and self-contained — it must not depend on the (downloaded) application.
Runs the card-key check and the bundle download on a worker thread so the UI
stays responsive, then accepts once the app is installed and ready to launch.
"""

from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (QApplication, QDialog, QLabel, QLineEdit,
                               QProgressBar, QPushButton, QVBoxLayout)

from . import config, fetcher, gate

__all__ = ["BootWindow"]


class BootWindow(QDialog):
    """Modal launcher dialog. ``install_dir`` is set before it accepts."""

    _progress = Signal(int, int)
    _finished = Signal(object)  # Path on success, Exception on failure

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.install_dir: Path | None = None
        self.setWindowTitle("Multi-Function Downloader")
        self.setMinimumWidth(440)
        self.setModal(True)
        self._build()
        self._progress.connect(self._on_progress)
        self._finished.connect(self._on_finished)

    # -- UI ------------------------------------------------------------------ #

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(10)

        title = QLabel("Multi-Function Downloader 授權", self)
        title.setStyleSheet("font-size:18px;font-weight:800;")
        root.addWidget(title)

        self.status = QLabel("請輸入你的授權卡號。", self)
        self.status.setWordWrap(True)
        self.status.setStyleSheet("color:#8b93a6;")
        root.addWidget(self.status)

        self.key = QLineEdit(self)
        self.key.setPlaceholderText("XXXX-XXXX-XXXX-XXXX")
        self.key.setText(str(config.load_state().get("license_key") or ""))
        root.addWidget(self.key)

        self.bar = QProgressBar(self)
        self.bar.setVisible(False)
        root.addWidget(self.bar)

        self.action = QPushButton("啟用並開始", self)
        self.action.setDefault(True)
        self.action.clicked.connect(self._start)
        self.key.returnPressed.connect(self._start)
        root.addWidget(self.action)

        self.quit_btn = QPushButton("取消", self)
        self.quit_btn.clicked.connect(self.reject)
        root.addWidget(self.quit_btn)

    # -- flow ---------------------------------------------------------------- #

    def _start(self) -> None:
        token = self.key.text().strip()
        if not token:
            self.status.setText("請輸入卡號。")
            return
        self.action.setEnabled(False)
        self.key.setEnabled(False)
        self.status.setText("正在驗證卡號…")
        threading.Thread(target=self._work, args=(token,), daemon=True).start()

    def _work(self, token: str) -> None:
        try:
            status = gate.activate(token)
            if not status.unlocked:
                self._finished.emit(RuntimeError(status.message or "啟用失敗"))
                return
            dest = config.cache_dir()
            if not fetcher.is_installed(dest):
                self._progress.emit(0, 0)
                fetcher.fetch_and_install(
                    config.LICENSE_SERVER, token, gate.device_hwid(), dest,
                    progress=lambda got, total: self._progress.emit(got, total),
                )
            state = config.load_state()
            state["license_key"] = token
            config.save_state(state)
            self._finished.emit(dest)
        except Exception as exc:  # noqa: BLE001 - every failure re-enables the form
            self._finished.emit(exc)

    # -- slots --------------------------------------------------------------- #

    def _on_progress(self, got: int, total: int) -> None:
        self.bar.setVisible(True)
        if total > 0:
            self.bar.setRange(0, total)
            self.bar.setValue(got)
            self.status.setText(f"下載應用檔案… {got * 100 // total}%")
        else:
            self.bar.setRange(0, 0)
            self.status.setText("下載應用檔案…")

    def _on_finished(self, result: object) -> None:
        if isinstance(result, Path):
            self.install_dir = result
            self.accept()
            return
        self.status.setText(str(result))
        self.action.setEnabled(True)
        self.key.setEnabled(True)
        self.bar.setVisible(False)


def _selftest_root() -> QApplication:  # pragma: no cover - manual helper
    return QApplication.instance() or QApplication(["oldl_boot"])
