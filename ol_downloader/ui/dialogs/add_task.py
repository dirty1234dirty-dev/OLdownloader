"""``AddTaskDialog`` — the parse-before-confirm flow (gd3 ``TaskDraft``).

Two rules from ``docs/ARCHITECTURE_RESEARCH.md`` §1.8 shape this dialog:

1. **Parse before confirm.** The URL is run through the extractor registry
   and the protocol registry *while the dialog is open*, so the user sees the
   resolved title, size and format instead of discovering them when a file
   lands on disk.
2. **Parsing never happens on the GUI thread.** Extraction is network I/O;
   it runs on the global ``QThreadPool`` and reports back through a queued
   Qt signal — the same marshalling rule the engine uses (``LoopRunner``'s
   dispatcher).

The dialog also accepts *batch* input — paste N lines, one URL per line —
because that is how people actually move lists around. Batch mode parses
every URL in the same workers and summarises the results, while still
showing the first resolvable title as a concrete preview.
"""

from __future__ import annotations

import asyncio
import tempfile
from typing import Any

from PySide6.QtCore import (QObject, QRunnable, Qt, QThreadPool, QTimer,
                            Signal, Slot)
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFileDialog,
                               QFrame, QHBoxLayout, QHeaderView, QLabel,
                               QPlainTextEdit, QPushButton, QSpinBox,
                               QTableWidget, QTableWidgetItem, QVBoxLayout,
                               QWidget)

from ... import i18n
from ...core.config.cfg import config
from ...core.model.task import TaskOptions
from ...i18n import tr, trn
from ..components import (CaptionLabel, LineEdit, PrimaryPushButton,
                          TaskProgressBar, TitleLabel, UrlLineEdit,
                          human_bytes, is_valid_url)
from .settings_sections import SettingCard

__all__ = ["AddTaskDialog", "TaskDraft", "CATEGORIES"]

#: i18n key for the label shown to the user → stored in ``TaskOptions.category``.
CATEGORIES: tuple[tuple[str, str], ...] = (
    ("addtask.category.video", "video"), ("addtask.category.audio", "audio"),
    ("addtask.category.image", "image"), ("common.file", "file"),
    ("addtask.category.other", "other"),
)


def _field_text(label_key: str, value: str) -> str:
    """``Title: —`` — the noun comes from ``common.*``, the separator from us.

    Locales restyle the separator through ``addtask.field`` (a full-width
    colon in Chinese, say) without re-defining Title/Size/Format/Source.
    """
    return tr("addtask.field", label=tr(label_key), value=value)


def _row_labels(row: QWidget) -> list[QLabel]:
    """The ``label`` and optional ``hint`` ``SettingCard.add_row`` just made."""
    return [child for child in row.children() if isinstance(child, QLabel)]


def _source_plan(info: Any, link: str, format_id: str = "") -> Any:
    """The :class:`~ol_downloader.core.extract.Plan` for a parsed link.

    The extraction layer's job is to turn a watch page into bytes, and until
    this existed it only ever labelled the preview: a Bilibili URL was parsed
    for its title and then downloaded as HTML. When extraction produced a
    real media URL it becomes the task's URL, the page becomes its Referer,
    whatever headers the extractor asked for ride along, and — for a
    video-only rendition — the audio stream comes with it so the engine can
    merge.

    Anything without formats (a plain ``.mp4`` link, a parse that found
    nothing) keeps the original URL untouched.
    """
    from ...core.extract import source_from_plan

    return source_from_plan(info, link, format_id)


class TaskDraft:
    """What the dialog hands back: a URL plus the resolved name to build it.

    Mirrors gd3's ``DraftItem`` — the *options* are frozen at confirm time so
    later Settings edits cannot retroactively change an accepted draft.
    """

    __slots__ = (
        "url", "name", "info", "error", "headers", "referer", "audio_url",
        "filename",
    )

    def __init__(self, url: str, name: str = "", info: Any = None,
                 error: str = "", headers: dict[str, str] | None = None,
                 referer: str = "", audio_url: str = "",
                 filename: str = "") -> None:
        #: The URL the *engine* fetches — the plan's URL when extraction
        #: produced a media URL, otherwise the link the user pasted.
        self.url = url
        self.name = name
        self.info = info
        self.error = error
        #: Request headers the extractor says the media host needs (Bilibili's
        #: CDN 403s without the watch-page Referer, for instance).
        self.headers = dict(headers or {})
        self.referer = referer
        #: Audio-only stream to merge in, when the video has no soundtrack.
        self.audio_url = audio_url
        #: ``title.ext`` the plan suggests; only used when a merge is needed,
        #: where the extension-less CDN URL gives the probe nothing to name it.
        self.filename = filename


# --------------------------------------------------------------------------- #
# Background parsing
# --------------------------------------------------------------------------- #


class _ParseBridge(QObject):
    """Cross-thread funnel: worker → GUI (Qt queues it automatically)."""

    #: url, MediaInfo | None, error text, content length (0 = unknown)
    resolved = Signal(str, object, str, int)
    #: parse-round number, so a superseded round cannot corrupt the counter
    finished = Signal(int)


class _ParseTask(QRunnable):
    """Extract one URL off the GUI thread."""

    def __init__(self, bridge: _ParseBridge, url: str, round_no: int) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._bridge = bridge
        self._url = url
        self._round = round_no

    @Slot()
    def run(self) -> None:
        info: Any = None
        error = ""
        try:
            from ...core.extract import registry as extractors

            info = asyncio.run(extractors.extract(self._url))
        except Exception as exc:  # noqa: BLE001 - report, never kill the pool
            error = f"{type(exc).__name__}: {exc}"
            info = None

        size = _probe_size(self._url) if not error else 0
        self._bridge.resolved.emit(self._url, info, error, size)
        self._bridge.finished.emit(self._round)


def _probe_size(url: str) -> int:
    """1-byte ranged GET via the core HTTP prober (HEAD lies on some CDNs).

    Only run for links that already look like media: probing a web page or
    a playlist would report the size of the *document*, which is worse than
    showing ``--``. Best effort — a refusal simply reports 0.
    """
    try:
        from ...core.extract import is_direct_media_url
        from ...core.protocols.http import probe

        if not is_direct_media_url(url):
            return 0
        options = config.task_options(
            url=url, output_folder=tempfile.gettempdir(), resume_enabled=False
        )
        return int(asyncio.run(probe(url, options)).size)
    except Exception:  # noqa: BLE001 - size is cosmetic
        return 0


# --------------------------------------------------------------------------- #
# Dialog
# --------------------------------------------------------------------------- #


class AddTaskDialog(QDialog):
    """Paste a link (or a list of them), see what it is, then confirm."""

    #: Tests flip this to keep ``_debounce`` from touching the network.
    parse_enabled = True

    def __init__(
        self,
        service: Any = None,
        parent: QWidget | None = None,
        *,
        url: str = "",
        urls: list[str] | None = None,
    ) -> None:
        super().__init__(parent)
        self.service = service
        self.added_tasks: list[Any] = []
        self.drafts: list[TaskDraft] = []
        self._resolved: dict[str, tuple[Any, str, int]] = {}
        self._pending = 0
        self._round = 0
        self._parse_batch = False
        self._preview_url = ""
        #: True while the status line shows a batch *progress* message — the
        #: text itself is translated, so the workers' "did anyone answer?"
        #: check must not pattern-match English.
        self._status_progress = False
        self._option_rows: list[tuple[QWidget, str, str]] = []
        self.options_title: QLabel | None = None

        self._bridge = _ParseBridge(self)
        self._bridge.resolved.connect(self._on_resolved)
        self._bridge.finished.connect(self._on_finished)

        self._initWidget()
        self._initLayout()
        self._initConnection()
        self._initData(url=url, urls=urls)

    # -- 4-phase init ------------------------------------------------------- #

    def _initWidget(self) -> None:
        self.heading = TitleLabel(tr("addtask.heading"))
        self.batch_check = QCheckBox(tr("addtask.batch_check"))

        self.url_edit = UrlLineEdit(tr("addtask.url_placeholder"))
        self.url_edit.setObjectName("bigUrl")
        self.batch_edit = QPlainTextEdit()
        self.batch_edit.setPlaceholderText(tr("addtask.batch_placeholder"))
        self.batch_edit.setFixedHeight(120)
        self.batch_edit.hide()
        self.batch_count = CaptionLabel("")
        self.batch_count.hide()

        # -- parse preview card ------------------------------------------ #
        self.parse_card = QFrame(self)
        self.parse_card.setObjectName("card")
        self.busy_bar = TaskProgressBar(self.parse_card, height=4)
        self.busy_bar.set_busy(True)
        self.parse_status = CaptionLabel(tr("addtask.status.waiting"))
        self.field_title = CaptionLabel(_field_text("common.title", "—"))
        self.field_size = CaptionLabel(_field_text("common.size", "—"))
        self.field_format = CaptionLabel(_field_text("common.format", "—"))
        self.field_source = CaptionLabel(_field_text("common.source", "—"))

        # -- options ------------------------------------------------------- #
        self.name_edit = LineEdit(tr("addtask.name_placeholder"))
        self.name_edit.setObjectName("inlineEdit")

        self.folder_edit = LineEdit(tr("addtask.folder_placeholder"))
        self.folder_edit.setObjectName("inlineEdit")
        self.folder_edit.setText(str(config.get("download_folder") or ""))
        self.folder_browse = QPushButton(tr("common.browse"))
        self.folder_default = QCheckBox(tr("addtask.folder_default"))
        self.folder_default.setChecked(not bool(self.folder_edit.text()))

        self.threads = QSpinBox()
        self.threads.setRange(1, 64)
        self.threads.setValue(int(config.get("subworker_count") or 8))
        # The unit is a label next to the box, not a suffix inside it: the only
        # editable text should be the number.
        self.threads_unit = CaptionLabel(tr("unit.connections"))

        self.category = QComboBox()
        for label_key, data in CATEGORIES:
            self.category.addItem(tr(label_key), data)

        self.headers = QTableWidget(0, 2)
        self.headers.setHorizontalHeaderLabels(
            [tr("addtask.headers.key"), tr("addtask.headers.value")]
        )
        self.headers.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch
        )
        self.headers.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.Stretch
        )
        self.headers.verticalHeader().setVisible(False)
        self.headers.setAlternatingRowColors(True)
        self.headers.setMinimumHeight(96)
        self.header_add = QPushButton(tr("addtask.header_add"))
        self.header_del = QPushButton(tr("addtask.header_del"))

        # -- quality / audio picker ---------------------------------------- #
        # The extraction layer has always produced per-height rows and a
        # separate audio list, but nothing in the desktop UI consumed them, so
        # a parsed video was always downloaded at whatever ``best_format``
        # happened to be. These two combos are that missing control: empty
        # until a parse reports formats, and hidden entirely for a plain file
        # link where there is nothing to choose.
        self.quality = QComboBox()
        self.quality.setMinimumWidth(200)
        self.quality_row = QWidget(self)
        quality_line = QHBoxLayout(self.quality_row)
        quality_line.setContentsMargins(0, 0, 0, 0)
        quality_line.setSpacing(8)
        quality_line.addWidget(self.quality, 1)
        self.quality_row.hide()

        self.audio = QComboBox()
        self.audio.setMinimumWidth(200)
        self.audio_row = QWidget(self)
        audio_line = QHBoxLayout(self.audio_row)
        audio_line.setContentsMargins(0, 0, 0, 0)
        audio_line.setSpacing(8)
        audio_line.addWidget(self.audio, 1)
        self.audio_row.hide()

        self.cancel_button = QPushButton(tr("common.cancel"))
        self.add_button = PrimaryPushButton(tr("common.add"))

    def _initLayout(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(10)

        top = QHBoxLayout()
        top.addWidget(self.heading, 1)
        top.addWidget(self.batch_check, 0, Qt.AlignmentFlag.AlignBottom)
        root.addLayout(top)

        root.addWidget(self.url_edit)
        root.addWidget(self.batch_edit)
        root.addWidget(self.batch_count)

        card = QVBoxLayout(self.parse_card)
        card.setContentsMargins(14, 12, 14, 12)
        card.setSpacing(5)
        card.addWidget(self.busy_bar)
        card.addWidget(self.parse_status)
        card.addWidget(self.field_title)
        size_row = QHBoxLayout()
        size_row.addWidget(self.field_size)
        size_row.addWidget(self.field_format)
        size_row.addStretch(1)
        card.addLayout(size_row)
        card.addWidget(self.field_source)
        root.addWidget(self.parse_card)

        options = SettingCard(title=tr("addtask.options.title"))
        option_titles = options.findChildren(QLabel)
        self.options_title = option_titles[0] if option_titles else None
        self._add_option_row(
            options, "addtask.row.file_name", self.name_edit,
            "addtask.row.file_name_hint",
        )
        # Above folder/threads: when a parse offers qualities, which rendition
        # to fetch is the first decision, and it changes the resulting size.
        self.quality_option_row = self._add_option_row(
            options, "addtask.row.quality", self.quality_row,
            "addtask.row.quality_hint",
        )
        self.audio_option_row = self._add_option_row(
            options, "addtask.row.audio", self.audio_row,
            "addtask.row.audio_hint",
        )
        self.quality_option_row.hide()
        self.audio_option_row.hide()
        folder_row = QWidget()
        folder_line = QHBoxLayout(folder_row)
        folder_line.setContentsMargins(0, 0, 0, 0)
        folder_line.setSpacing(6)
        folder_line.addWidget(self.folder_edit, 1)
        folder_line.addWidget(self.folder_browse, 0)
        folder_line.addWidget(self.folder_default, 0)
        self._add_option_row(options, "addtask.row.folder", folder_row)
        threads_row = QWidget()
        threads_line = QHBoxLayout(threads_row)
        threads_line.setContentsMargins(0, 0, 0, 0)
        threads_line.setSpacing(6)
        threads_line.addWidget(self.threads, 0)
        threads_line.addWidget(self.threads_unit, 0)
        self._add_option_row(options, "addtask.row.threads", threads_row)
        self._add_option_row(options, "addtask.row.category", self.category)
        self._add_option_row(options, "addtask.row.headers", self.headers)
        header_buttons = QWidget()
        hb = QHBoxLayout(header_buttons)
        hb.setContentsMargins(0, 0, 0, 0)
        hb.setSpacing(6)
        hb.addWidget(self.header_add)
        hb.addWidget(self.header_del)
        hb.addStretch(1)
        options.add_row("", header_buttons)
        root.addWidget(options, 1)

        footer = QHBoxLayout()
        footer.setContentsMargins(0, 4, 0, 0)
        footer.addStretch(1)
        footer.addWidget(self.cancel_button)
        footer.addWidget(self.add_button)
        root.addLayout(footer)

        self.setMinimumSize(620, 640)

    def _add_option_row(
        self,
        card: SettingCard,
        label_key: str,
        widget: QWidget,
        hint_key: str = "",
    ) -> QWidget:
        """``SettingCard.add_row`` plus the keys, so ``retranslate`` repeats it."""
        row = card.add_row(tr(label_key), widget, tr(hint_key) if hint_key else "")
        self._option_rows.append((row, label_key, hint_key))
        return row

    def _initConnection(self) -> None:
        self.batch_check.toggled.connect(self._switch_mode)
        self.url_edit.textChanged.connect(self._on_text_changed)
        self.url_edit.batchPasted.connect(self._on_batch_paste)
        self.batch_edit.textChanged.connect(self._on_text_changed)

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(400)
        self._debounce.timeout.connect(self._start_parse)

        self.folder_default.toggled.connect(self._toggle_default)
        self.folder_browse.clicked.connect(self._browse)
        self.folder_edit.editingFinished.connect(self._commit_folder)
        self.header_add.clicked.connect(lambda: self._add_header_row("", ""))
        self.header_del.clicked.connect(self._remove_header_row)

        self.cancel_button.clicked.connect(self.reject)
        self.add_button.clicked.connect(self.accept)

        # The dialog is transient: ``Signal`` holds this bound method weakly,
        # so closing it drops the connection with no bookkeeping.
        i18n.changed.connect(self.retranslate)

    def _initData(self, *, url: str = "", urls: list[str] | None = None) -> None:
        initial = list(urls or [])
        if url:
            initial.insert(0, url)
        if len(initial) > 1:
            self.batch_check.setChecked(True)
            self.batch_edit.setPlainText("\n".join(initial))
        elif initial:
            self.url_edit.setText(initial[0])
        self._refresh_accept()
        self._schedule_parse()

    # -- modes -------------------------------------------------------------- #

    def _switch_mode(self, batch: bool) -> None:
        self.url_edit.setVisible(not batch)
        self.batch_edit.setVisible(batch)
        self.batch_count.setVisible(batch)
        self.name_edit.setEnabled(not batch)
        if batch:
            self._sync_batch_count()
        self._refresh_accept()
        self._schedule_parse()

    def _on_batch_paste(self, lines: list[str]) -> None:
        self.batch_check.setChecked(True)
        self.batch_edit.setPlainText("\n".join(lines))
        self._switch_mode(True)

    def _on_text_changed(self, *_args: Any) -> None:
        if self.batch_check.isChecked():
            self._sync_batch_count()
        self._refresh_accept()
        self._schedule_parse()

    def _sync_batch_count(self) -> None:
        count = len(self.urls())
        self.batch_count.setText(
            trn("plural.link", count) if count else tr("addtask.batch_none")
        )

    def urls(self) -> list[str]:
        """Deduplicated, order-preserving, validity-filtered link list."""
        if self.batch_check.isChecked():
            raw = self.batch_edit.toPlainText()
        else:
            raw = self.url_edit.text()
        out: list[str] = []
        for line in raw.replace("\r", "\n").split("\n"):
            item = line.strip()
            if item and is_valid_url(item) and item not in out:
                out.append(item)
        return out

    def _refresh_accept(self) -> None:
        self.add_button.setEnabled(bool(self.urls()))

    # -- parsing ------------------------------------------------------------ #

    def _schedule_parse(self) -> None:
        self._debounce.start()

    def _start_parse(self) -> None:
        if not self.parse_enabled:
            return
        urls = self.urls()
        self._round += 1
        if not urls:
            self._pending = 0
            self.busy_bar.set_busy(False)
            self._status_progress = False
            self.parse_status.setText(tr("addtask.status.waiting"))
            self._clear_preview()
            return

        self._parse_batch = self.batch_check.isChecked()
        self._preview_url = urls[0]

        # Already answered links are not re-fetched: extraction for a given
        # URL is deterministic, and re-running it on every keystroke of a
        # 200-line batch would hammer the origin.
        todo = [u for u in urls if u not in self._resolved]
        if todo:
            self._pending = len(todo)
            self.busy_bar.set_busy(True)
            pool = QThreadPool.globalInstance()
            for link in todo:
                pool.start(_ParseTask(self._bridge, link, self._round))
        else:
            self._pending = 0
            self.busy_bar.set_busy(False)
        if not self._parse_batch and todo:
            self._clear_preview()
        self._report(urls)

    def _clear_preview(self) -> None:
        self.field_title.setText(_field_text("common.title", "—"))
        self.field_size.setText(_field_text("common.size", "—"))
        self.field_format.setText(_field_text("common.format", "—"))
        self.field_source.setText(_field_text("common.source", "—"))
        self._fill_choices(None)

    def _fill_choices(self, info: Any) -> None:
        """Populate the quality and audio combos from a parsed ``MediaInfo``.

        Both rows stay hidden unless the parse produced something to choose
        from, so a plain ``.mp4`` link keeps the dialog exactly as it was. The
        first entry of each list is the extractor's own best pick, which is what
        :func:`source_from_plan` would use with no selection at all.
        """
        from ...core.server.serialise import audio_rows, quality_rows

        for combo, row, rows in (
            (self.quality, self.quality_option_row, quality_rows(info)),
            (self.audio, self.audio_option_row, audio_rows(info)),
        ):
            combo.blockSignals(True)
            combo.clear()
            for entry in rows:
                combo.addItem(str(entry.get("label") or ""),
                              str(entry.get("format_id") or ""))
            combo.blockSignals(False)
            has_rows = bool(rows)
            # Hide the whole row, not just the inner holder: ``add_row`` wraps
            # it with a label and hint, and leaving that visible would show an
            # empty "Video quality" caption over nothing.
            combo.setVisible(has_rows)
            row.setVisible(has_rows)

    def _chosen_format_id(self) -> str:
        """The picked video rendition, or ``""`` for the extractor's default.

        Only single mode uses a choice: a batch has one URL per line and the
        combo describes the *first* parse, so applying it to the rest would
        pin unrelated videos to someone else's format id.
        """
        if self.batch_check.isChecked():
            return ""
        # ``isHidden`` rather than ``isVisible``: visibility is false for every
        # widget whose window is not shown yet, which would silently drop the
        # choice whenever the dialog is built but not yet on screen.
        if self.quality_option_row.isHidden():
            return ""
        return str(self.quality.currentData() or "")

    def _chosen_audio_id(self) -> str:
        if self.batch_check.isChecked():
            return ""
        if self.audio_option_row.isHidden():
            return ""
        return str(self.audio.currentData() or "")

    def _fill_preview(self, info: Any, size: int, url: str) -> None:
        title = str(getattr(info, "title", "") or "") or url
        ext = str(getattr(info, "ext", "") or "")
        source = str(getattr(info, "extractor", "") or "generic")
        self.field_title.setText(_field_text("common.title", title))
        self.field_size.setText(
            _field_text("common.size", human_bytes(size) if size > 0 else "--")
        )
        self.field_format.setText(_field_text("common.format", ext or "—"))
        self.field_source.setText(_field_text("common.source", source))
        self._fill_choices(info)

    def _report(self, urls: list[str]) -> None:
        """Refresh the status line and preview from every answer we hold."""
        known = [(u, self._resolved[u]) for u in urls if u in self._resolved]

        if self._parse_batch:
            self._status_progress = True
            failures = sum(1 for _u, (_info, error, _size) in known if error)
            if self._pending:
                self.parse_status.setText(
                    tr(
                        "addtask.status.parsing",
                        done=len(known),
                        total=len(urls),
                    )
                )
            else:
                key = (
                    "addtask.status.parsed_failures" if failures
                    else "addtask.status.parsed"
                )
                self.parse_status.setText(
                    tr(
                        key,
                        done=len(known),
                        total=len(urls),
                        failed=failures,
                    )
                )
            for _u, (info, error, size) in known:
                if not error and info is not None:
                    self._fill_preview(info, size, _u)
                    break
            else:
                self._clear_preview()
            return

        if not urls:
            return
        entry = self._resolved.get(urls[0])
        if entry is None:
            return  # no answer yet; ``_on_resolved`` will fill it
        info, error, size = entry
        if error or info is None:
            self._status_progress = False
            self.parse_status.setText(
                tr(
                    "addtask.status.resolve_failed",
                    error=error or tr("addtask.status.no_media"),
                )
            )
            self._clear_preview()
        else:
            self._status_progress = False
            self.parse_status.setText(tr("addtask.status.resolved"))
            self._fill_preview(info, size, urls[0])

    @Slot(str, object, str, int)
    def _on_resolved(self, url: str, info: Any, error: str, size: int) -> None:
        self._resolved[url] = (info, error, size)
        self._report(self.urls())

    @Slot(int)
    def _on_finished(self, round_no: int) -> None:
        if round_no != self._round:
            return  # a superseded round: its answer still lands in _resolved
        if self._pending <= 0:
            return
        self._pending -= 1
        if self._pending <= 0:
            self.busy_bar.set_busy(False)
            if self._status_progress:
                # Workers died without reporting — never lie about "Parsing".
                # The check is the flag, not the text: the line is translated,
                # so ``startswith("Pars")`` would only ever match English.
                self._status_progress = False
                self.parse_status.setText(tr("addtask.status.no_info"))
            self._refresh_accept()
        self._report(self.urls())

    # -- option helpers ------------------------------------------------------ #

    def _commit_folder(self) -> None:
        if not self.folder_default.isChecked():
            config.set("download_folder", self.folder_edit.text().strip())

    def _toggle_default(self, on: bool) -> None:
        self.folder_edit.setEnabled(not on)
        if on:
            self.folder_edit.clear()
            config.set("download_folder", "")
        else:
            folder = config.resolved_folder()
            self.folder_edit.setText(folder)
            config.set("download_folder", folder)

    def _browse(self) -> None:
        start = self.folder_edit.text() or config.resolved_folder()
        chosen = QFileDialog.getExistingDirectory(
            self, tr("addtask.choose_folder"), start
        )
        if chosen:
            self.folder_edit.setText(chosen)
            self.folder_default.setChecked(False)
            config.set("download_folder", chosen)

    def _add_header_row(self, key: str, value: str) -> None:
        row = self.headers.rowCount()
        self.headers.insertRow(row)
        self.headers.setItem(row, 0, QTableWidgetItem(key))
        self.headers.setItem(row, 1, QTableWidgetItem(value))

    def _remove_header_row(self) -> None:
        row = self.headers.currentRow()
        if row >= 0:
            self.headers.removeRow(row)

    def header_dict(self) -> dict[str, str]:
        """Custom request headers from the editor, key → value."""
        out: dict[str, str] = {}
        for row in range(self.headers.rowCount()):
            key_item = self.headers.item(row, 0)
            value_item = self.headers.item(row, 1)
            key = (key_item.text() if key_item else "").strip()
            if not key:
                continue
            out[key] = (value_item.text() if value_item else "").strip()
        return out

    # -- language ------------------------------------------------------------- #

    def retranslate(self) -> None:
        """Re-read every string after ``i18n.changed``.

        Only labels move: the links, the name, the folder and the header rows
        the user is editing keep their text, and the parse line is rebuilt
        from state instead of being re-worded in place.
        """
        self.heading.setText(tr("addtask.heading"))
        self.batch_check.setText(tr("addtask.batch_check"))
        self.url_edit.setPlaceholderText(tr("addtask.url_placeholder"))
        self.batch_edit.setPlaceholderText(tr("addtask.batch_placeholder"))
        self.name_edit.setPlaceholderText(tr("addtask.name_placeholder"))
        self.folder_edit.setPlaceholderText(tr("addtask.folder_placeholder"))
        self.folder_browse.setText(tr("common.browse"))
        self.folder_default.setText(tr("addtask.folder_default"))
        self.threads_unit.setText(tr("unit.connections"))

        for index, (label_key, _data) in enumerate(CATEGORIES):
            if index < self.category.count():
                self.category.setItemText(index, tr(label_key))

        self.headers.setHorizontalHeaderLabels(
            [tr("addtask.headers.key"), tr("addtask.headers.value")]
        )
        self.header_add.setText(tr("addtask.header_add"))
        self.header_del.setText(tr("addtask.header_del"))
        self.cancel_button.setText(tr("common.cancel"))
        self.add_button.setText(tr("common.add"))

        if self.options_title is not None:
            self.options_title.setText(tr("addtask.options.title"))
        for row, label_key, hint_key in self._option_rows:
            labels = _row_labels(row)
            if not labels:
                continue
            labels[0].setText(tr(label_key))
            if hint_key and len(labels) > 1:
                labels[1].setText(tr(hint_key))

        self._sync_batch_count()
        self._retranslate_status()

    def _retranslate_status(self) -> None:
        """Rebuild the parse line from state — it was rendered in the old locale."""
        # Clear first: ``_report`` re-fills whatever it can answer, and the
        # fields it cannot ("Title: —") must at least carry the new locale.
        self._clear_preview()
        urls = self.urls()
        if not urls:
            self._status_progress = False
            self.parse_status.setText(tr("addtask.status.waiting"))
            return
        if self._parse_batch or urls[0] in self._resolved:
            self._report(urls)
        else:
            self._status_progress = False
            self.parse_status.setText(tr("addtask.status.waiting"))

    # -- confirm ------------------------------------------------------------- #

    def build_drafts(self) -> list[TaskDraft]:
        """Resolve a name per URL; single mode honours the name field."""
        drafts: list[TaskDraft] = []
        single = not self.batch_check.isChecked()
        requested = self.name_edit.text().strip() if single else ""
        chosen = self._chosen_format_id()
        for link in self.urls():
            info, error, _size = self._resolved.get(link, (None, "", 0))
            name = requested
            if not name and info is not None:
                title = str(getattr(info, "title", "") or "")
                ext = str(getattr(info, "ext", "") or "")
                if title and ext and not title.endswith(f".{ext}"):
                    name = f"{title}.{ext}"
                else:
                    name = title
            plan = _source_plan(info, link, chosen)
            drafts.append(
                TaskDraft(plan.url, name=name, info=info, error=error,
                          headers=plan.headers,
                          referer=plan.headers.get("Referer", ""),
                          audio_url=plan.audio_url,
                          filename=plan.filename)
            )
        return drafts

    def build_options(self) -> TaskOptions:
        """Freeze the option snapshot (Bili23-style) at confirm time.

        Everything not typed into this dialog comes from
        :meth:`DownloadConfig.task_options`, so a Settings edit reaches every
        construction site instead of only the ones somebody remembered to
        update.
        """
        headers = dict(config.headers())
        headers.update(self.header_dict())
        folder = "" if self.folder_default.isChecked() else self.folder_edit.text().strip()
        return config.task_options(
            url="",
            output_folder=folder or config.resolved_folder(),
            file_name=self.name_edit.text().strip(),
            headers=tuple(headers.items()),
            subworker_count=int(self.threads.value()),
            category=str(self.category.currentData() or "other"),
        )

    def accept(self) -> None:
        drafts = self.build_drafts()
        if not drafts:
            return
        self.drafts = drafts
        base = self.build_options()
        tasks = self._make_tasks(drafts, base)
        if self.service is not None and tasks:
            self.service.add_many(tasks)
        self.added_tasks = list(tasks)
        super().accept()

    def _make_tasks(self, drafts: list[TaskDraft], base: TaskOptions) -> list[Any]:
        from ...core.protocols import create_task

        single = len(drafts) == 1
        tasks: list[Any] = []
        for draft in drafts:
            # A fixed file name only makes sense for one link — in batch mode
            # every task must derive its own name from the probe.
            forced = base.file_name if (single and base.file_name) else ""
            if not forced and draft.audio_url:
                # A merge needs a name with an extension up front: the two CDN
                # URLs carry none, so the probe would save "download".
                forced = draft.filename
            headers = dict(base.headers)
            headers.update(draft.headers)
            if draft.referer and "Referer" not in headers:
                headers["Referer"] = draft.referer
            options = base.with_(
                url=draft.url, file_name=forced, headers=tuple(headers.items()),
                merge_audio_url=draft.audio_url,
            )
            tasks.append(create_task(draft.url, options, name=draft.name))
        return tasks
