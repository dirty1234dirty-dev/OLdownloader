"""Settings sections shared by the dialog and the page.

Both :class:`ol_downloader.ui.dialogs.settings.SettingsDialog` and
:class:`ol_downloader.ui.pages.settings.SettingsPage` need the *same* rows,
so the rows live here and the two shells only decide how to frame them
(scrolling dialog vs. full page).

Binding rule: widgets write through ``config.set(key, value)`` (which
persists and emits ``config.changed``) and listen for ``config.changed`` to
reflect external writes. ``ConfigItem.set`` short-circuits when the value is
unchanged, so the round-trip cannot loop.

Text rule: every literal is an i18n key rendered through ``tr`` at the moment
it is applied. The base class stores a closure for each label, hint, tooltip,
suffix and combo item it writes and re-runs those closures from
:meth:`SettingCard.retranslate` when ``i18n.changed`` fires — a live language
switch updates the widgets in place instead of rebuilding them, so scroll
position, focus and in-progress edits survive.
"""

from __future__ import annotations

import traceback
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox,
                               QDoubleSpinBox, QFileDialog, QFrame,
                               QHBoxLayout, QLabel, QLineEdit, QMessageBox,
                               QPushButton, QSizePolicy, QSpinBox,
                               QVBoxLayout, QWidget)

from ... import i18n
from ...core.config.cfg import config
from ...i18n import tr
from ..components import (CaptionLabel, LineEdit, PushButton, TitleLabel,
                          show_toast)

__all__ = [
    "AppearanceSection",
    "BehaviourSection",
    "BrowserSection",
    "DownloadsSection",
    "LicenseSection",
    "NetworkSection",
    "OutputSection",
    "SettingCard",
    "ToolsSection",
    "all_sections",
    "section_classes",
]


# --------------------------------------------------------------------------- #
# Container
# --------------------------------------------------------------------------- #


class SettingCard(QFrame):
    """A titled block of bound rows.

    Subclasses declare rows in ``__init__``; the base class owns the
    ``config.changed`` plumbing so a subclass is only layout, and the
    ``i18n.changed`` plumbing so a subclass never caches a translated string.

    ``title``, ``subtitle`` and every ``label``/``hint``/``text`` argument
    below are i18n *keys* — they go through :func:`tr` on first render and
    again on every :meth:`retranslate`.
    """

    #: i18n key of the heading; overridden by each section.
    title = ""

    def __init__(self, parent: QWidget | None = None, *, title: str = "",
                 subtitle: str = "") -> None:
        super().__init__(parent)
        self.setObjectName("card")
        self._fields: dict[str, list[tuple[Any, Callable[[Any], None]]]] = {}
        self._text_hooks: list[Callable[[], None]] = []
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(16, 14, 16, 14)
        self._layout.setSpacing(10)

        self._title_key = title or self.title
        self._subtitle_key = subtitle
        self._heading: TitleLabel | None = (
            TitleLabel(tr(self._title_key)) if self._title_key else None
        )
        self._caption: CaptionLabel | None = None
        if self._heading is not None:
            self._layout.addWidget(self._heading)
        if self._subtitle_key:
            self._caption = CaptionLabel(tr(self._subtitle_key))
            self._caption.setWordWrap(True)
            self._layout.addWidget(self._caption)

        config.changed.connect(self._on_config_changed)
        # A bound method is held weakly by core.signal.Signal: when the card
        # dies with its layout the connection drops on its own.
        i18n.changed.connect(self.retranslate)

    # -- rows --------------------------------------------------------------- #

    def add_row(self, label: str, widget: QWidget, hint: str = "") -> QWidget:
        """``label [·····] widget`` with an optional caption underneath.

        ``label`` and ``hint`` are i18n keys.
        """
        row = QWidget(self)
        box = QHBoxLayout(row)
        box.setContentsMargins(0, 2, 0, 2)
        box.setSpacing(12)

        text = QLabel("", row)
        text.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.track_text(lambda: text.setText(tr(label)))
        left = QVBoxLayout()
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(1)
        left.addWidget(text)
        if hint:
            caption = CaptionLabel(tr(hint), row)
            caption.setWordWrap(True)
            self.track_text(lambda: caption.setText(tr(hint)))
            left.addWidget(caption)
        box.addLayout(left, 1)

        box.addWidget(widget, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
        self._layout.addWidget(row)
        return row

    def add_check(self, text: str, key: str, hint: str = "") -> QCheckBox:
        """A bound checkbox. ``text``/``hint`` are i18n keys, ``key`` config."""
        box = QCheckBox(tr(text), self)
        self.track_text(lambda: box.setText(tr(text)))
        if hint:
            box.setToolTip(tr(hint))
            self.track_text(lambda: box.setToolTip(tr(hint)))
        self.bind_check(box, key)
        holder = QWidget(self)
        lay = QVBoxLayout(holder)
        lay.setContentsMargins(0, 2, 0, 2)
        lay.setSpacing(1)
        lay.addWidget(box)
        if hint:
            caption = CaptionLabel(tr(hint), holder)
            caption.setWordWrap(True)
            self.track_text(lambda: caption.setText(tr(hint)))
            lay.addWidget(caption)
        self._layout.addWidget(holder)
        return box

    def stretch(self) -> None:
        self._layout.addStretch(1)

    # -- text that lives outside add_row/add_check -------------------------- #

    def track_text(self, apply: Callable[[], None]) -> None:
        """Run ``apply`` now and again after every locale switch.

        ``apply`` must call ``tr``/``trn`` itself: a closure that captured a
        translated string would only re-assert the old language.
        """
        self._text_hooks.append(apply)
        apply()

    def bind_suffix(self, spin: QSpinBox | QDoubleSpinBox, key: str) -> None:
        """A spin-box suffix is translatable text too (``unit.*`` keys)."""
        self.track_text(lambda: spin.setSuffix(tr(key)))

    def bind_placeholder(self, edit: QLineEdit, key: str) -> None:
        """A placeholder that is prose rather than an example value."""
        self.track_text(lambda: edit.setPlaceholderText(tr(key)))

    def bind_combo_items(self, combo: QComboBox,
                         items: list[tuple[str, Any]]) -> None:
        """Fill ``combo`` from ``(i18n key, data)`` pairs, and refill on switch."""
        self.track_text(
            lambda: self._rebuild_combo(combo, [(tr(key), data) for key, data in items])
        )

    def bind_combo_texts(self, combo: QComboBox,
                         build: Callable[[], list[tuple[str, Any]]]) -> None:
        """Like :meth:`bind_combo_items` for text computed at refresh time."""
        self.track_text(lambda: self._rebuild_combo(combo, build()))

    def _rebuild_combo(self, combo: QComboBox,
                       pairs: list[tuple[str, Any]]) -> None:
        """Rewrite the entries while keeping the current index and its data.

        With the shape unchanged only the texts are rewritten, so a live
        switch never disturbs a combo the user has open — the Language row in
        particular must not reset its own selection mid-choice. A full refill
        happens only when the item set itself changed, and even then the
        selection is restored by ``itemData``.
        """
        shape_matches = combo.count() == len(pairs) and all(
            combo.itemData(i) == data for i, (_, data) in enumerate(pairs)
        )
        current = combo.itemData(combo.currentIndex())
        combo.blockSignals(True)
        try:
            if shape_matches:
                for index, (text, _data) in enumerate(pairs):
                    combo.setItemText(index, text)
            else:
                combo.clear()
                for text, data in pairs:
                    combo.addItem(text, data)
            index = combo.findData(current) if current is not None else -1
            if index >= 0 and index != combo.currentIndex():
                combo.setCurrentIndex(index)
        finally:
            combo.blockSignals(False)

    # -- binding ------------------------------------------------------------ #

    def track(self, key: str, apply: Callable[[Any], None]) -> None:
        self._fields.setdefault(key, []).append((None, apply))
        apply(config.get(key))

    def bind_check(self, box: QCheckBox, key: str) -> None:
        box.setChecked(bool(config.get(key)))
        box.toggled.connect(lambda on, k=key: config.set(k, bool(on)))
        self.track(key, lambda value, b=box: b.setChecked(bool(value)))

    def bind_line(self, edit: QLineEdit, key: str) -> None:
        edit.setText(str(config.get(key) or ""))
        edit.editingFinished.connect(
            lambda e=edit, k=key: config.set(k, e.text())
        )
        self.track(key, lambda value, e=edit: e.setText(str(value or "")))

    def bind_spin(self, spin: QSpinBox, key: str) -> None:
        spin.setValue(int(config.get(key)))
        spin.valueChanged.connect(lambda v, k=key: config.set(k, int(v)))
        self.track(key, lambda value, s=spin: s.setValue(int(value)))

    def bind_double(self, spin: QDoubleSpinBox, key: str) -> None:
        spin.setValue(float(config.get(key)))
        spin.valueChanged.connect(lambda v, k=key: config.set(k, float(v)))
        self.track(key, lambda value, s=spin: s.setValue(float(value)))

    def bind_spin_bytes(self, spin: QSpinBox, key: str) -> None:
        """Kilobyte-spinner over a byte-valued setting.

        ``chunk_size`` is stored in bytes (what the engine reads) but nobody
        thinks in bytes when choosing a read buffer, so the widget works in KB
        and the binding does the conversion in both directions.
        """
        spin.setValue(max(1, int(config.get(key) or 0) // 1024))
        spin.valueChanged.connect(lambda v, k=key: config.set(k, int(v) * 1024))

        def from_config(value: Any, s: QSpinBox = spin) -> None:
            s.blockSignals(True)
            s.setValue(max(1, int(value or 0) // 1024))
            s.blockSignals(False)

        self.track(key, from_config)

    def bind_combo(self, combo: QComboBox, key: str) -> None:
        current = str(config.get(key) or "")

        def to_widget(value: Any, c=combo) -> None:
            wanted = str(value or "")
            index = c.findData(wanted)
            if index < 0:
                index = c.findText(wanted)
            if index >= 0 and c.currentIndex() != index:
                c.blockSignals(True)
                c.setCurrentIndex(index)
                c.blockSignals(False)

        def on_change(index: int, c=combo, k=key) -> None:
            data = c.itemData(index)
            config.set(k, data if data is not None else c.itemText(index))

        to_widget(current)
        combo.currentIndexChanged.connect(on_change)
        self.track(key, to_widget)

    # -- external changes ---------------------------------------------------- #

    def _on_config_changed(self, key: str, value: Any) -> None:
        entries = self._fields.get(key)
        if not entries:
            return
        for _, apply in entries:
            try:
                apply(value)
            except RuntimeError as exc:
                # The page was torn down while the config kept changing; the hook
                # must go away with its widgets instead of failing on every change.
                if "already deleted" in str(exc):
                    self._fields.pop(key, None)
                    return
                traceback.print_exc()
            except Exception:  # noqa: BLE001 - one bad widget, not a dead dialog
                traceback.print_exc()

    # -- locale changes ------------------------------------------------------ #

    def retranslate(self) -> None:
        """Re-render the title, the subtitle and every tracked text.

        Each hook re-reads ``tr`` now, so no translated string is ever held
        between two locale switches.
        """
        try:
            if self._heading is not None:
                self._heading.setText(tr(self._title_key))
            if self._caption is not None:
                self._caption.setText(tr(self._subtitle_key))
        except RuntimeError:  # C++ side already gone — nothing left to update
            return
        for apply in self._text_hooks:
            try:
                apply()
            except RuntimeError:  # a deleted widget, not a stale string
                continue
            except Exception:  # noqa: BLE001 - one stale label, not a dead card
                traceback.print_exc()


# --------------------------------------------------------------------------- #
# Sections
# --------------------------------------------------------------------------- #


def _spin(low: int, high: int) -> QSpinBox:
    box = QSpinBox()
    box.setRange(low, high)
    return box


class DownloadsSection(SettingCard):
    title = "settings.downloads.title"

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, subtitle="settings.downloads.subtitle")

        concurrent = _spin(1, 64)
        self.add_row("settings.downloads.concurrent", concurrent,
                     "settings.downloads.concurrent.hint")
        self.bind_spin(concurrent, "max_task_num")

        connections = _spin(1, 64)
        self.bind_spin(connections, "subworker_count")
        # The unit sits *beside* the box rather than as a spin-box suffix, so
        # the only editable text is the number.
        conn_row = QWidget()
        conn_line = QHBoxLayout(conn_row)
        conn_line.setContentsMargins(0, 0, 0, 0)
        conn_line.setSpacing(6)
        conn_line.addWidget(connections, 0)
        conn_unit = CaptionLabel("", conn_row)
        self.track_text(lambda: conn_unit.setText(tr("unit.connections")))
        conn_line.addWidget(conn_unit, 0)
        self.add_row("settings.downloads.connections", conn_row,
                     "settings.downloads.connections.hint")

        retries = _spin(0, 100)
        self.add_row("settings.downloads.retries", retries,
                     "settings.downloads.retries.hint")
        self.bind_spin(retries, "max_retries")

        chunk_kb = QSpinBox()
        chunk_kb.setRange(4, 8192)
        chunk_kb.setSingleStep(64)
        chunk_kb.setSuffix(" KB")
        self.add_row("settings.downloads.chunk_size", chunk_kb,
                     "settings.downloads.chunk_size.hint")
        self.bind_spin_bytes(chunk_kb, "chunk_size")

        self.add_check("settings.downloads.auto_start", "auto_start")
        self.add_check("settings.downloads.resume", "resume_enabled",
                       "settings.downloads.resume.hint")
        self.stretch()


class NetworkSection(SettingCard):
    title = "settings.network.title"

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)

        agent = LineEdit("User-Agent")
        agent.setMinimumWidth(320)
        agent.setObjectName("inlineEdit")
        self.add_row("settings.network.user_agent", agent)
        self.bind_line(agent, "user_agent")

        proxy = LineEdit(tr("settings.network.proxy.placeholder"))
        proxy.setMinimumWidth(320)
        proxy.setObjectName("inlineEdit")
        self.add_row("settings.network.proxy", proxy)
        self.bind_placeholder(proxy, "settings.network.proxy.placeholder")
        self.bind_line(proxy, "proxy")

        referer = LineEdit("https://example.com/")
        referer.setMinimumWidth(320)
        referer.setObjectName("inlineEdit")
        self.add_row("settings.network.referer", referer)
        self.bind_line(referer, "referer")

        timeout = QDoubleSpinBox()
        timeout.setRange(1.0, 300.0)
        timeout.setDecimals(0)
        self.bind_suffix(timeout, "unit.seconds")
        self.add_row("settings.network.timeout", timeout)
        self.bind_double(timeout, "timeout")

        self.add_check("settings.network.verify_tls", "verify_ssl")
        self._speed = SpeedLimitInput(self)
        self.add_row("settings.network.speed_limit", self._speed,
                     "settings.network.speed_limit.hint")
        self.stretch()


class SpeedLimitInput(QWidget):
    """Bytes/s stored in config, edited in human units (KB/s · MB/s)."""

    UNITS = (("KB/s", 1024.0), ("MB/s", 1024.0 * 1024.0))

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._busy = False
        self._initWidget()
        self._initLayout()
        self._initConnection()
        self._initData()

    def _initWidget(self) -> None:
        self.amount = QDoubleSpinBox()
        self.amount.setRange(0.0, 1_048_576.0)
        self.amount.setDecimals(1)
        self.amount.setSingleStep(0.5)
        self.unit = QComboBox()
        for label, _factor in self.UNITS:
            self.unit.addItem(label)

    def _initLayout(self) -> None:
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(self.amount)
        layout.addWidget(self.unit)

    def _initConnection(self) -> None:
        self.amount.valueChanged.connect(self._push)
        self.unit.currentIndexChanged.connect(lambda _i: self._push())
        config.changed.connect(self._on_config_changed)

    def _initData(self) -> None:
        self.show_value(float(config.get("speed_limit") or 0.0))

    # -- conversion ---------------------------------------------------------- #

    @property
    def factor(self) -> float:
        return self.UNITS[max(0, self.unit.currentIndex())][1]

    def _push(self) -> None:
        if self._busy:
            return
        config.set("speed_limit", round(self.amount.value() * self.factor, 3))

    def show_value(self, bytes_per_second: float) -> None:
        self._busy = True
        try:
            if bytes_per_second >= self.UNITS[1][1] and self.unit.currentIndex() != 1:
                self.unit.setCurrentIndex(1)
            elif bytes_per_second < self.UNITS[1][1] and bytes_per_second > 0 and self.unit.currentIndex() != 0:
                self.unit.setCurrentIndex(0)
            self.amount.setValue(round(bytes_per_second / self.factor, 1))
        finally:
            self._busy = False

    def _on_config_changed(self, key: str, value: Any) -> None:
        if key == "speed_limit":
            self.show_value(float(value or 0.0))


class OutputSection(SettingCard):
    title = "settings.output.title"

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)

        self.folder_edit = QLineEdit(self)
        self.folder_edit.setObjectName("inlineEdit")
        self.folder_edit.setMinimumWidth(240)
        self.folder_edit.setPlaceholderText(str(config.resolved_folder()))
        self.browse_button = QPushButton(tr("common.browse"), self)
        self.track_text(
            lambda: self.browse_button.setText(tr("common.browse"))
        )
        self.browse_button.clicked.connect(self._browse)
        self.use_default = QCheckBox(tr("settings.output.use_default"), self)
        self.track_text(
            lambda: self.use_default.setText(tr("settings.output.use_default"))
        )
        self.use_default.toggled.connect(self._toggle_default)

        # One row for the whole destination: [path] [Browse] [✓ default].
        # The toggle belongs next to the field it overrides — on its own line
        # above, it read as an unrelated option, and the hint below it
        # ("leave empty or tick the box") pointed at a row that was no longer
        # the one being described.
        holder = QWidget(self)
        line = QHBoxLayout(holder)
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(8)
        line.addWidget(self.folder_edit, 1)
        line.addWidget(self.browse_button, 0)
        line.addWidget(self.use_default, 0)
        self.add_row("settings.output.folder", holder,
                     "settings.output.folder.hint")
        self._sync_folder(str(config.get("download_folder") or ""))
        self.folder_edit.editingFinished.connect(
            lambda: config.set("download_folder", self.folder_edit.text().strip())
        )
        self.track("download_folder",
                   lambda value: self._sync_folder(str(value or "")))

        template = QLineEdit()
        template.setObjectName("inlineEdit")
        template.setMinimumWidth(260)
        self.add_row("settings.output.template", template,
                     "settings.output.template.hint")
        self.bind_line(template, "name_template")

        policy = QComboBox()
        self.bind_combo_items(policy, [
            ("settings.output.conflict.keep", "rename"),
            ("settings.output.conflict.overwrite", "overwrite"),
            ("settings.output.conflict.ask", "ask"),
        ])
        self.add_row("settings.output.conflict", policy)
        self.bind_combo(policy, "conflict_policy")

        self.add_check("settings.output.category", "category_by_extension")
        self.add_check("settings.output.keep_time", "keep_original_time")
        self.stretch()

    # -- folder helpers ------------------------------------------------------ #

    def _sync_folder(self, value: str) -> None:
        if self.folder_edit.text() != value:
            self.folder_edit.setText(value)
        use_default = not value
        self.use_default.blockSignals(True)
        self.use_default.setChecked(use_default)
        self.use_default.blockSignals(False)
        # The path box and Browse are meaningless while the default is in
        # force, so grey them out instead of leaving an empty editable field
        # that silently does nothing.
        self.folder_edit.setEnabled(not use_default)
        self.browse_button.setEnabled(not use_default)

    def _toggle_default(self, on: bool) -> None:
        self.folder_edit.setEnabled(not on)
        self.browse_button.setEnabled(not on)
        if on:
            config.set("download_folder", "")
            self.folder_edit.clear()
        else:
            config.set("download_folder", config.resolved_folder())
            self.folder_edit.setText(config.resolved_folder())

    def _browse(self) -> None:
        start = self.folder_edit.text() or config.resolved_folder()
        chosen = QFileDialog.getExistingDirectory(
            self, tr("settings.output.folder_dialog"), start
        )
        if chosen:
            config.set("download_folder", chosen)


class BehaviourSection(SettingCard):
    title = "settings.behaviour.title"

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        close_mode = QComboBox()
        self.bind_combo_items(close_mode, [
            ("settings.behaviour.close_mode.ask", "ask"),
            ("settings.behaviour.close_mode.background", "background"),
            ("settings.behaviour.close_mode.quit", "quit"),
        ])
        self.add_row("settings.behaviour.close_mode", close_mode)
        self.bind_combo(close_mode, "close_mode")
        self.add_check("settings.behaviour.notify", "notify_on_complete")
        self.add_check("settings.behaviour.sound", "sound_on_complete")
        self.add_check("settings.behaviour.start_minimized", "start_minimized")
        self.stretch()


class AppearanceSection(SettingCard):
    title = "settings.appearance.title"

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        theme_box = QComboBox()
        self.bind_combo_items(theme_box, [
            ("settings.theme.system", "system"),
            ("settings.theme.light", "light"),
            ("settings.theme.dark", "dark"),
        ])
        self.add_row("settings.appearance.theme", theme_box,
                     "settings.appearance.theme.hint")
        self.bind_combo(theme_box, "theme")

        language = QComboBox()
        # Native names from i18n.LOCALES, never translated: whatever locale
        # the UI is in, a user must always find their own language here.
        self.bind_combo_texts(language, self._language_items)
        self.add_row("settings.appearance.language", language)
        self.bind_combo(language, "language")
        self.stretch()

    @staticmethod
    def _language_items() -> list[tuple[str, Any]]:
        return [(tr("settings.language.auto"), "auto")] + [
            (i18n.locale_name(tag), tag) for tag in i18n.LOCALES
        ]


class ToolsSection(SettingCard):
    title = "settings.tools.title"

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent,
                         subtitle="settings.tools.subtitle")

        path = LineEdit("ffmpeg")
        path.setMinimumWidth(320)
        path.setObjectName("inlineEdit")
        # Show the binary the app would actually use (bundled by default), so
        # "leave empty for the built-in" is a concrete path, not a claim.
        from ...platform.ffmpeg import ffmpeg_path

        path.setPlaceholderText(ffmpeg_path() or "ffmpeg")
        pick = QPushButton(tr("common.browse"), self)
        self.track_text(lambda: pick.setText(tr("common.browse")))
        pick.clicked.connect(lambda: self._pick_file(path))
        holder = QWidget(self)
        line = QHBoxLayout(holder)
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(6)
        line.addWidget(path, 1)
        line.addWidget(pick, 0)
        self.add_row("settings.tools.ffmpeg", holder, "settings.tools.ffmpeg.hint")
        self.bind_line(path, "ffmpeg_path")
        self.stretch()

    @staticmethod
    def _pick_file(edit: QLineEdit) -> None:
        chosen, _ = QFileDialog.getOpenFileName(
            edit, tr("settings.tools.locate_ffmpeg"), edit.text()
        )
        if chosen:
            edit.setText(chosen)
            config.set("ffmpeg_path", chosen)


def _bridge_of(widget: QWidget | None) -> Any:
    """Find the :class:`~ol_downloader.core.server.BridgeHost` for ``widget``.

    Two shapes have to work: the settings *page* (a child of ``MainWindow``,
    which owns the host) and the settings *dialog* (a top-level window that is
    usually constructed without a parent, so there is no chain to climb). The
    walk handles the first, the top-level scan the second.
    """
    node = widget
    while node is not None:
        host = getattr(node, "bridge", None)
        if host is not None:
            return host
        node = node.parentWidget()
    app = QApplication.instance()
    if app is not None:
        for top in app.topLevelWidgets():
            host = getattr(top, "bridge", None)
            if host is not None:
                return host
    return None


class BrowserSection(SettingCard):
    """Pairing, port and console — the surface the extension talks to.

    Live by design: the code, the URL and the status line are refreshed from
    the running host rather than read once at construction, because a bridge
    can come up (or go down) while this card is on screen. A one-second poll
    instead of a signal keeps ``core`` free of any notion of "a settings
    page exists".
    """

    title = "settings.browser.title"

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, subtitle="settings.browser.subtitle")

        self.add_check("settings.browser.enabled", "bridge_enabled",
                       "settings.browser.enabled.hint")

        port = _spin(1024, 65535)
        self.add_row("settings.browser.port", port, "settings.browser.port.hint")
        self.bind_spin(port, "bridge_port")

        self._code = LineEdit()
        self._code.setObjectName("inlineEdit")
        self._code.setReadOnly(True)
        self._code.setMinimumWidth(240)
        # The code is six digits read off one screen and typed into another, so
        # it gets a copy button rather than a select-all-then-Ctrl+C ritual.
        self._code_copy = QPushButton(tr("settings.browser.code.copy"), self)
        self.track_text(lambda: self._code_copy.setText(
            tr("settings.browser.code.copy")))
        self._code_copy.clicked.connect(self._copy_code)
        code_holder = QWidget(self)
        code_line = QHBoxLayout(code_holder)
        code_line.setContentsMargins(0, 0, 0, 0)
        code_line.setSpacing(6)
        code_line.addWidget(self._code, 1)
        code_line.addWidget(self._code_copy, 0)
        self.add_row("settings.browser.code", code_holder,
                     "settings.browser.code.hint")

        self._url = LineEdit()
        self._url.setObjectName("inlineEdit")
        self._url.setReadOnly(True)
        self._url.setMinimumWidth(320)
        self._open = QPushButton(tr("settings.browser.open"), self)
        self.track_text(lambda: self._open.setText(tr("settings.browser.open")))
        self._open.clicked.connect(self._open_console)
        holder = QWidget(self)
        line = QHBoxLayout(holder)
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(6)
        line.addWidget(self._url, 1)
        line.addWidget(self._open, 0)
        self.add_row("settings.browser.console", holder,
                     "settings.browser.console.hint")

        self._status = CaptionLabel("", self)
        self._status.setWordWrap(True)
        self._layout.addWidget(self._status)
        self._install = CaptionLabel("", self)
        self._install.setWordWrap(True)
        self._layout.addWidget(self._install)
        self.track_text(lambda: self._install.setText(tr("settings.browser.install")))

        # The extension ships *inside* the bundle for a frozen build, so its
        # location is not something a user could guess: give them the folder
        # rather than instructions to find it — and a copy, since the bundled
        # one may live in a read-only or temporary directory.
        self._open_extension = QPushButton(tr("settings.browser.extension"), self)
        self.track_text(
            lambda: self._open_extension.setText(tr("settings.browser.extension"))
        )
        self._open_extension.clicked.connect(self._open_extension_folder)

        self._export_extension = QPushButton(tr("settings.browser.export"), self)
        self.track_text(
            lambda: self._export_extension.setText(tr("settings.browser.export"))
        )
        self._export_extension.clicked.connect(self._export_extension_to)

        # The guided install: copies the bundled extension to a permanent folder
        # and walks through the three browser clicks. A packaged build's own copy
        # lives inside the bundle (or a temp dir), which is not somewhere the
        # user can point "Load unpacked" at.
        self._install_extension = QPushButton(tr("settings.browser.install.button"), self)
        self._install_extension.setObjectName("primary")
        self.track_text(
            lambda: self._install_extension.setText(tr("settings.browser.install.button"))
        )
        self._install_extension.clicked.connect(self._open_install_dialog)

        extension_row = QWidget(self)
        extension_line = QHBoxLayout(extension_row)
        extension_line.setContentsMargins(0, 0, 0, 0)
        extension_line.setSpacing(6)
        extension_line.addWidget(self._install_extension, 0)
        extension_line.addWidget(self._open_extension, 0)
        extension_line.addWidget(self._export_extension, 0)
        extension_line.addStretch(1)
        self._layout.addWidget(extension_row)
        self._state = "disabled"
        self._detail = ""
        self.track_text(self._write_status)

        # Port/enable edits are debounced: QSpinBox emits per step, and a
        # rebinding on every arrow click would flap the extension.
        self._rebind = QTimer(self)
        self._rebind.setSingleShot(True)
        self._rebind.setInterval(400)
        self._rebind.timeout.connect(self._apply_bridge_change)

        self._poll = QTimer(self)
        self._poll.setInterval(1000)
        self._poll.timeout.connect(self._refresh)
        self._poll.start()

        self._refresh()
        self.stretch()

    # -- state --------------------------------------------------------------- #

    def _refresh(self) -> None:
        host = _bridge_of(self)
        if host is None or not host.enabled:
            self._state, self._detail = "disabled", ""
        elif host.running:
            self._state, self._detail = "running", host.url
        elif host.error:
            self._state, self._detail = "failed", host.error
        else:
            self._state, self._detail = "starting", ""

        code = "" if host is None else str(host.pair_code or "")
        url = "" if not (host is not None and host.running) else host.url
        if self._code.text() != code:
            self._code.setText(code)
        if self._url.text() != url:
            self._url.setText(url)
        # Nothing to copy while the bridge is down or has not minted a code yet.
        self._code_copy.setEnabled(bool(code))
        self._write_status()

    def _copy_code(self) -> None:
        text = self._code.text().strip()
        if not text:
            return
        QGuiApplication.clipboard().setText(text)
        show_toast(self.window(), tr("common.copied"), "copy")

    def _write_status(self) -> None:
        key = f"settings.browser.status.{self._state}"
        if self._detail and self._state == "running":
            text = tr(key, url=self._detail)
        elif self._detail:
            text = tr(key, error=self._detail)
        else:
            text = tr(key)
        self._status.setText(text)

    def _open_console(self) -> None:
        from ...platform.shell import open_path

        host = _bridge_of(self)
        url = host.url if (host is not None and host.running) else self._url.text()
        if url:
            open_path(url.rstrip("/") + "/")

    def _open_extension_folder(self) -> None:
        """Reveal the bundled extension so it can be loaded unpacked."""
        from ...platform.paths import extension_dir
        from ...platform.shell import open_in_file_manager

        open_in_file_manager(str(extension_dir()))

    def _open_install_dialog(self) -> None:
        """Copy the extension somewhere permanent and show the install steps."""
        from .extension_install import ExtensionInstallDialog

        dialog = ExtensionInstallDialog(self.window())
        dialog.exec()

    def _export_extension_to(self) -> None:
        """Copy the bundled extension into a directory the user picks.

        The bundled copy is the only source — a onefile build unpacks it into
        a temporary directory that is deleted on exit — so "write me a real
        copy somewhere I choose" is the only way a user can keep it, inspect
        it or hand it to another machine.
        """
        from ...platform.paths import export_extension

        chosen = QFileDialog.getExistingDirectory(
            self, tr("settings.browser.export.dialog"), str(Path.home())
        )
        if not chosen:
            return
        try:
            target = export_extension(chosen)
        except Exception as exc:  # noqa: BLE001 - report, never crash the page
            QMessageBox.warning(
                self,
                tr("settings.browser.title"),
                tr("settings.browser.export.failed", error=str(exc)),
            )
            return
        QMessageBox.information(
            self,
            tr("settings.browser.title"),
            tr("settings.browser.export.done", path=str(target)),
        )

    # -- bridge reacts to its own settings ----------------------------------- #

    def _on_config_changed(self, key: str, value: Any) -> None:
        super()._on_config_changed(key, value)
        if key in ("bridge_enabled", "bridge_port"):
            self._refresh()
            self._rebind.start()

    def _apply_bridge_change(self) -> None:
        host = _bridge_of(self)
        if host is None:
            self._refresh()
            return
        host.restart(on_ready=lambda _host: self._refresh())
        self._refresh()


class LicenseSection(SettingCard):
    """Card-key status, re-activation, and the (admin-only) kill-switch."""

    title = "settings.license.title"

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, subtitle="settings.license.subtitle")
        self._status = CaptionLabel("", self)
        self._status.setWordWrap(True)
        self._layout.addWidget(self._status)
        self.reactivate_button = PushButton(tr("settings.license.reactivate"), self)
        self.reactivate_button.clicked.connect(self._reactivate)
        self.add_row("settings.license.status", self.reactivate_button)
        # The kill-switch is a developer/self-build affordance. In a packaged
        # build the gate is always enforced regardless of this value, so the
        # switch would be a lie — hide the whole row instead of letting a user
        # think licensing can be turned off in a shipped exe.
        self._kill_switch = self.add_check("settings.license.enabled", "license_enabled",
                                           "settings.license.enabled.hint")
        from ...platform import paths
        if paths.is_frozen():
            holder = self._kill_switch.parentWidget()
            if holder is not None:
                holder.setVisible(False)
        # The endpoint is neither shown nor editable: it is an implementation
        # detail, and an editable field only invites pointing a signature-
        # verifying client at a host whose replies it cannot authenticate.
        # ``license_server`` stays in the config so a self-build can override it.
        self.track_text(self._refresh)
        self.stretch()

    def _gate(self) -> Any:
        window = self.window()
        return getattr(window, "gate", None)

    def _refresh(self) -> None:
        gate = self._gate()
        if gate is None:
            self._status.setText(tr("settings.license.off"))
            return
        status = getattr(gate, "status", None)
        if status is None:
            self._status.setText(tr("settings.license.unknown"))
            return
        state = tr("settings.license.active") if status.unlocked else tr("settings.license.locked")
        limit = status.max_devices or "∞"
        self._status.setText(
            tr("settings.license.line", state=state, product=status.product or "-",
               devices=f"{status.bound_devices}/{limit}", message=status.message or "")
        )

    def _reactivate(self) -> None:
        window = self.window()
        hook = getattr(window, "reactivate", None)
        if callable(hook):
            hook()
            self._refresh()


#: Order matters: this is the order the sections appear in the dialog/page.
section_classes = (
    DownloadsSection,
    NetworkSection,
    OutputSection,
    BehaviourSection,
    AppearanceSection,
    ToolsSection,
    BrowserSection,
    LicenseSection,
)


def all_sections(parent: QWidget | None = None) -> list[SettingCard]:
    """Instantiate every section, ready to be dropped into a layout.

    The free/community build has no card key, so the licence section (status,
    re-activation, kill-switch) is left out entirely rather than shown dead.
    """
    from ...platform.edition import FREE

    classes = [c for c in section_classes if not (FREE and c is LicenseSection)]
    return [cls(parent) for cls in classes]
