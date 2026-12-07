"""Headless UI tests: Qt's offscreen platform, no display, no network.

Run with ``python tests/test_ui_headless.py`` — plain stdlib unittest,
no pytest and no display. The module also collects under pytest if a
checkout happens to have it, but nothing here depends on that.

Three rules every test here follows:

1. **No display.** ``QT_QPA_PLATFORM=offscreen`` is set *before* PySide6 is
   imported, so the suite runs on a build agent with no X server. A
   ``QApplication`` is created at import time because rendering a ``QPixmap``
   outside one hard-crashes Qt — there is no Python-level exception to catch.
2. **No network.** ``AddTaskDialog.parse_enabled`` is switched off for the
   whole module (parsing is the dialog's only source of I/O), and the tasks
   handed to a real ``TaskService`` are parked in PAUSED, which
   ``TaskService._dispatch`` refuses before it schedules anything.
3. **No writes outside a scratch directory.** ``setUpModule`` points
   ``platform.paths`` and ``config`` at a temp dir; ``tearDownModule`` puts
   the originals back so sibling test modules see the world they expected.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QCoreApplication, QPoint, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QGuiApplication, QKeySequence  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QCheckBox, QSpinBox  # noqa: E402

from ol_downloader import i18n  # noqa: E402
from ol_downloader.core.config.cfg import config  # noqa: E402
from ol_downloader.core.engine.runner import LoopRunner  # noqa: E402
from ol_downloader.core.engine.service import TaskService  # noqa: E402
from ol_downloader.core.engine.store import TaskStore  # noqa: E402
from ol_downloader.core.model.status import TaskStatus  # noqa: E402
from ol_downloader.core.model.task import TaskOptions, TaskStep  # noqa: E402
from ol_downloader.core.protocols.http import HttpTask  # noqa: E402
from ol_downloader.core.signal import Signal  # noqa: E402
from ol_downloader.platform import paths  # noqa: E402
from ol_downloader.ui import theme  # noqa: E402
from ol_downloader.ui.cards import TaskCard  # noqa: E402
from ol_downloader.ui.components import (  # noqa: E402
    CaptionLabel,
    TaskProgressBar,
    human_bytes,
    human_eta,
    human_percent,
    is_valid_url,
    show_toast,
)
from ol_downloader.ui.dialogs import AboutBody, AddTaskDialog, SettingsDialog  # noqa: E402
from ol_downloader.ui.dialogs.about import (  # noqa: E402
    ABOUT_URL,
    FEATURES,
    STORE_URL,
    WEBSITE_URL,
)
from ol_downloader.ui.dialogs.settings_sections import (  # noqa: E402
    DownloadsSection,
    OutputSection,
    all_sections,
    section_classes,
)
from ol_downloader.ui.pages import AboutPage, HomePage, SettingsPage  # noqa: E402
from ol_downloader.ui.window import MainWindow  # noqa: E402
from ol_downloader.ui.app import _qt_dispatcher  # noqa: E402

#: The dialog's parser is the only I/O in the UI layer — off for the suite.
AddTaskDialog.parse_enabled = False

APP = QApplication.instance() or QApplication([sys.argv[0]])

_ORIGINAL: dict[str, str] = {}
_SCRATCH: str = ""


def setUpModule() -> None:  # noqa: N802 - unittest hook name
    global _SCRATCH
    _SCRATCH = tempfile.mkdtemp(prefix="oldl-ui-")
    _ORIGINAL["data_dir"] = str(paths.DATA_DIR)
    _ORIGINAL["config_path"] = str(config.path)
    paths.set_data_dir(_SCRATCH)
    config.path = str(paths.CONFIG_FILE)
    config.load()
    # These assertions pin English wording, so pin the locale too — otherwise
    # a machine whose OS language is zh_TW would silently fail here.
    i18n.set_locale(i18n.DEFAULT_LOCALE)
    theme.apply_theme(APP, config.get("theme"))


def tearDownModule() -> None:  # noqa: N802 - unittest hook name
    i18n.set_locale(i18n.DEFAULT_LOCALE)
    config.path = _ORIGINAL["config_path"]
    paths.set_data_dir(_ORIGINAL["data_dir"])
    shutil.rmtree(_SCRATCH, ignore_errors=True)


def pump(rounds: int = 5) -> None:
    """Let queued dispatcher callbacks (``QTimer.singleShot(0, …)``) run."""
    for _ in range(rounds):
        QCoreApplication.processEvents()


def paused_task(name: str = "clip.mp4", folder: str | None = None) -> HttpTask:
    """A real ``HttpTask`` that will never be dispatched.

    One PAUSED step makes ``Task.update_status()`` report PAUSED, and
    ``TaskService._dispatch`` refuses any status outside WAITING/RUNNING — so
    the service accepts it, the card renders it, and nothing opens a socket.
    """
    options = TaskOptions(
        url="http://127.0.0.1:9/never-contacted.bin",
        output_folder=folder or _SCRATCH,
        start_immediately=True,
    )
    task = HttpTask(name, options)
    step = TaskStep()
    step.set_status(TaskStatus.PAUSED)
    task.add_step(step)
    task.update_status()
    if task.status is not TaskStatus.PAUSED:  # pragma: no cover - guard rail
        raise AssertionError(f"expected PAUSED, got {task.status.name}")
    return task


class _StubService:
    """Signal-accurate stand-in for tests that only exercise rendering.

    The signals are class attributes on purpose: ``core.signal.Signal`` is a
    descriptor, and only a class-level one hands out a bound signal with
    ``connect`` on it — an instance attribute would just be the descriptor.
    """

    taskAdded = Signal()
    taskStarted = Signal()
    taskPaused = Signal()
    taskCompleted = Signal()
    taskFailed = Signal()
    taskRemoved = Signal()
    taskProgressed = Signal()
    tasksChanged = Signal()

    def __init__(self) -> None:
        self.calls: list[str] = []

    def tasks(self) -> list[HttpTask]:
        return []

    def stats(self) -> dict[str, int]:
        return {"total": 0, "running": 1, "waiting": 0, "max": 3}

    def emit_progress(self) -> None:
        return None

    def set_max_concurrent(self, value: int) -> None:
        self.calls.append(f"max_concurrent={value}")

    def close(self) -> None:
        self.calls.append("close")

    # verbs a TaskCard may reach ------------------------------------------- #
    def pause(self, task_id: str) -> None:
        self.calls.append(f"pause:{task_id}")

    def start(self, task_id: str) -> None:
        self.calls.append(f"start:{task_id}")

    def delete(self, task_id: str, remove_files: bool = False) -> None:
        self.calls.append(f"delete:{task_id}")

    def redownload(self, task_id: str) -> None:
        self.calls.append(f"redownload:{task_id}")

    def clear_completed(self) -> int:
        return 0


# --------------------------------------------------------------------------- #
# Theme
# --------------------------------------------------------------------------- #


class ThemeTests(unittest.TestCase):
    def test_apply_theme_returns_a_mode_and_renders_a_complete_stylesheet(self) -> None:
        mode = theme.apply_theme(APP, "light")
        self.assertIn(mode, ("light", "dark"))
        qss = theme.build_qss()
        self.assertGreater(len(qss), 2000)
        self.assertNotIn("${", qss, "unsubstituted palette key left in the QSS")

    def test_every_embedded_icon_renders(self) -> None:
        names = [
            "add", "play", "pause", "delete", "retry", "folder", "settings",
            "link", "close", "minimize", "maximize", "restore", "copy",
            "clipboard", "check", "warning", "speed", "home", "info",
            "download", "app", "chevron", "menu",
        ]
        for name in names:
            with self.subTest(icon=name):
                self.assertFalse(theme.icon(name).isNull(), f"{name} did not render")

    def test_status_colors_cover_every_tone(self) -> None:
        colors = theme.status_colors()
        self.assertEqual(
            sorted(colors), ["danger", "info", "neutral", "success", "warning"]
        )
        for tone, pair in colors.items():
            with self.subTest(tone=tone):
                self.assertTrue(pair[0].startswith("#"))
                self.assertTrue(pair[1].startswith("#"))
                self.assertNotEqual(pair[0], pair[1])


# --------------------------------------------------------------------------- #
# Formatting + primitives
# --------------------------------------------------------------------------- #


class FormattingTests(unittest.TestCase):
    def test_human_bytes(self) -> None:
        self.assertEqual(human_bytes(0), "0 B")
        self.assertEqual(human_bytes(1536), "1.5 KB")
        self.assertEqual(human_bytes(3 * 1024 ** 3), "3.0 GB")
        self.assertEqual(human_bytes(float("nan")), "--")
        self.assertEqual(human_bytes(float("inf")), "--")
        self.assertEqual(human_bytes(-5), "--")
        self.assertEqual(human_bytes(None), "0 B")
        self.assertEqual(human_bytes("garbage"), "--")

    def test_human_eta_is_defined_only_when_it_can_be(self) -> None:
        self.assertEqual(human_eta(93), "01:33")
        self.assertEqual(human_eta(3 * 3600 + 5), "3:00:05")
        self.assertEqual(human_eta(0), "--:--")
        self.assertEqual(human_eta(-1), "--:--")
        self.assertEqual(human_eta(float("inf")), "--:--")
        self.assertEqual(human_eta(float("nan")), "--:--")
        self.assertEqual(human_eta(None), "--:--")

    def test_human_percent_never_leaves_the_range(self) -> None:
        self.assertEqual(human_percent(50), "50.0%")
        self.assertEqual(human_percent(-3), "0.0%")
        self.assertEqual(human_percent(101), "100.0%")
        self.assertEqual(human_percent(float("inf")), "0.0%")

    def test_is_valid_url(self) -> None:
        self.assertTrue(is_valid_url("https://example.com/a.mp4"))
        self.assertTrue(is_valid_url("http://localhost:8080/x"))
        self.assertTrue(is_valid_url("ftp://example.com/x"), "whitelisted scheme")
        self.assertFalse(is_valid_url("gopher://example.com/x"), "unknown scheme")
        self.assertFalse(is_valid_url("not a url"))
        self.assertFalse(is_valid_url(""))

    def test_progress_bar_clamps_non_finite_values(self) -> None:
        bar = TaskProgressBar()
        bar.set_value(float("nan"))
        self.assertEqual(bar.value(), 0.0)
        bar.set_value(float("inf"))
        self.assertEqual(bar.value(), 100.0)
        bar.set_value(-20)
        self.assertEqual(bar.value(), 0.0)
        bar.set_value(42.5)
        self.assertAlmostEqual(bar.value(), 42.5)

    def test_progress_bar_busy_toggle_runs_the_animation(self) -> None:
        bar = TaskProgressBar()
        self.assertFalse(bar.is_busy())
        bar.set_busy(True)
        self.assertTrue(bar.is_busy())
        bar.set_busy(False)
        self.assertFalse(bar.is_busy())

    def test_toast_without_a_host_declines_rather_than_crashing(self) -> None:
        self.assertIsNone(show_toast(None, "no host"))


# --------------------------------------------------------------------------- #
# Add-task dialog
# --------------------------------------------------------------------------- #


class AddTaskDialogTests(unittest.TestCase):
    def test_batch_mode_deduplicates_and_filters(self) -> None:
        dialog = AddTaskDialog(None)
        dialog.batch_check.setChecked(True)
        dialog.batch_edit.setPlainText(
            "https://a.com/1.mp4\nnot a url\nhttps://b.com/2.mp4\n"
            "https://a.com/1.mp4\n   \n"
        )
        self.assertEqual(
            dialog.urls(), ["https://a.com/1.mp4", "https://b.com/2.mp4"]
        )
        self.assertEqual(dialog.batch_count.text(), "2 link(s) detected")
        self.assertTrue(dialog.add_button.isEnabled())
        self.assertFalse(dialog.name_edit.isEnabled(), "a fixed name would collide")
        dialog.reject()

    def test_confirm_builds_concrete_tasks_without_touching_the_network(self) -> None:
        dialog = AddTaskDialog(None)
        dialog.batch_check.setChecked(True)
        dialog.batch_edit.setPlainText(
            "https://example.com/a.mp4\nhttps://example.com/b.mp4"
        )
        options = dialog.build_options()
        drafts = dialog.build_drafts()
        tasks = dialog._make_tasks(drafts, options)

        self.assertEqual(len(tasks), 2)
        for task in tasks:
            self.assertIsInstance(task, HttpTask)
            self.assertTrue(task.options.url.startswith("https://"))
            self.assertEqual(task.options.file_name, "", "batch names stay free")
        dialog.reject()

    def test_confirm_without_links_is_a_no_op(self) -> None:
        dialog = AddTaskDialog(None)
        dialog.accept()
        self.assertEqual(dialog.added_tasks, [])
        self.assertEqual(dialog.drafts, [])

    def test_disabled_parser_never_starts_a_worker(self) -> None:
        dialog = AddTaskDialog(None, url="https://example.com/video.mp4")
        dialog._start_parse()
        self.assertEqual(dialog.parse_status.text(), "Waiting for a link…")
        self.assertEqual(dialog._pending, 0)
        dialog.reject()

    def test_drafts_honour_the_name_field_only_in_single_mode(self) -> None:
        dialog = AddTaskDialog(None, url="https://example.com/video.mp4")
        dialog.name_edit.setText("renamed.mp4")
        drafts = dialog.build_drafts()
        self.assertEqual([d.url for d in drafts], ["https://example.com/video.mp4"])
        self.assertEqual(drafts[0].name, "renamed.mp4")

        dialog.batch_check.setChecked(True)
        dialog.batch_edit.setPlainText(
            "https://example.com/a.mp4\nhttps://example.com/b.mp4"
        )
        drafts = dialog.build_drafts()
        self.assertEqual(len(drafts), 2)
        self.assertEqual([d.name for d in drafts], ["", ""])
        dialog.reject()

    def test_header_editor_round_trips_into_the_options(self) -> None:
        dialog = AddTaskDialog(None)
        dialog._add_header_row("X-Token", "abc")
        dialog._add_header_row("", "ignored")
        self.assertEqual(dialog.header_dict(), {"X-Token": "abc"})

        options = dialog.build_options()
        self.assertIn(("X-Token", "abc"), options.headers)
        self.assertTrue(options.headers, "the tuple must carry every pair")
        for key, value in options.headers:
            self.assertIsInstance(key, str)
            self.assertIsInstance(value, str)
        dialog.reject()

    def test_multi_line_paste_switches_to_batch_mode(self) -> None:
        dialog = AddTaskDialog(None)
        # Drive a real Ctrl+V through Qt rather than a Python override:
        # PySide6 does not expose QLineEdit.insertFromMimeData to Python,
        # so only the genuine paste path proves the newlines survive it.
        blob = """https://a.com/1.mp4
https://b.com/2.mp4"""
        QGuiApplication.clipboard().setText(blob)
        QTest.keySequence(dialog.url_edit, QKeySequence.Paste)

        self.assertEqual(dialog.url_edit.text(), "https://a.com/1.mp4",
                         "the single-line field must collapse to line one")
        self.assertTrue(dialog.batch_check.isChecked(), "batch mode must open")
        self.assertEqual(dialog.urls(),
                         ["https://a.com/1.mp4", "https://b.com/2.mp4"])
        dialog.reject()

    def test_options_snapshot_reads_the_config(self) -> None:
        original = int(config.get("max_retries"))
        try:
            config.set("max_retries", 11)
            dialog = AddTaskDialog(None)
            options = dialog.build_options()
            self.assertEqual(options.max_retries, 11)
            self.assertEqual(options.subworker_count, int(config.get("subworker_count")))
            self.assertEqual(options.output_folder, config.resolved_folder())
            self.assertEqual(options.category, "video")
            self.assertTrue(options.start_immediately)
            dialog.reject()
        finally:
            config.set("max_retries", original)

    def test_single_link_is_validated_without_parsing(self) -> None:
        dialog = AddTaskDialog(None, url="https://example.com/video.mp4")
        self.assertEqual(dialog.urls(), ["https://example.com/video.mp4"])
        self.assertTrue(dialog.add_button.isEnabled())
        self.assertTrue(dialog.name_edit.isEnabled())
        self.assertEqual(dialog.parse_status.text(), "Waiting for a link…")
        dialog.reject()

    def test_options_rows_carry_a_bare_number_and_a_shared_folder_row(self) -> None:
        dialog = AddTaskDialog(None)
        self.addCleanup(dialog.deleteLater)
        # The connections box holds the number only; the unit is a sibling.
        self.assertEqual(dialog.threads.suffix(), "")
        self.assertEqual(
            dialog.threads_unit.text().strip(),
            i18n.tr("unit.connections").strip(),
        )
        self.assertIs(
            dialog.threads_unit.parentWidget(),
            dialog.threads.parentWidget(),
        )
        # The default-folder toggle shares the folder row instead of owning a
        # second row whose label repeated the checkbox text.
        self.assertIs(
            dialog.folder_default.parentWidget(),
            dialog.folder_edit.parentWidget(),
        )
        label_keys = [key for _row, key, _hint in dialog._option_rows]  # noqa: SLF001
        self.assertIn("addtask.row.folder", label_keys)
        self.assertIn("addtask.row.threads", label_keys)
        self.assertNotIn("addtask.row.default_folder", label_keys)
        dialog.reject()


# --------------------------------------------------------------------------- #
# Settings + About
# --------------------------------------------------------------------------- #


class SettingsAndAboutTests(unittest.TestCase):
    def test_about_introduces_the_product_and_links_the_site(self) -> None:
        body = AboutBody()
        self.assertTrue(body.description.text().strip())
        self.assertTrue(body.website.text().strip())
        # The blurb and the links must match the public pages, so every URL the
        # About body renders is asserted rather than just one of them.
        for label, url in (
            (body.website, WEBSITE_URL),
            (body.store, STORE_URL),
            (body.about_site, ABOUT_URL),
        ):
            self.assertIn(f'href="{url}"', label.text())
            self.assertEqual(label.toolTip(), url)
        self.assertTrue(body.tagline.text().strip())

    def test_about_lists_the_highlights_the_site_advertises(self) -> None:
        body = AboutBody()
        self.assertEqual(len(body.features), len(FEATURES))
        for row in body.features:
            self.assertTrue(row.label.text().strip())
            self.assertFalse(row.label.text().startswith("about."))
        self.assertTrue(body.features_title.text().strip())

    def test_about_carries_no_credits_or_licence_wall(self) -> None:
        body = AboutBody()
        for attr in (
            "credits_title",
            "credits_note",
            "licence",
            "doc_link",
            "credit_rows",
        ):
            self.assertFalse(
                hasattr(body, attr),
                f"AboutBody still builds a {attr} block",
            )
        rendered = body.description.text() + body.website.text()
        self.assertNotIn("GPL", rendered)
        self.assertNotIn("licence", rendered.lower())
        self.assertNotIn("license", rendered.lower())

    def test_config_round_trip_updates_the_widget(self) -> None:
        section = DownloadsSection()
        spins = section.findChildren(QSpinBox)
        self.assertTrue(spins, "DownloadsSection should own at least one spin box")
        concurrent = spins[0]

        original = int(config.get("max_task_num"))
        try:
            concurrent.setValue(7)
            self.assertEqual(int(config.get("max_task_num")), 7, "widget → config")
            config.set("max_task_num", 5)
            self.assertEqual(concurrent.value(), 5, "config → widget")
        finally:
            config.set("max_task_num", original)

    def test_dialog_and_page_share_the_same_sections(self) -> None:
        dialog = SettingsDialog()
        page = SettingsPage()
        self.assertEqual(len(dialog.sections), len(section_classes))
        self.assertEqual(len(page.sections), len(section_classes))
        self.assertEqual(
            [type(s) for s in dialog.sections], [type(s) for s in page.sections]
        )
        self.assertEqual(
            [type(s) for s in page.sections], [type(s) for s in all_sections()]
        )

    def test_the_use_default_folder_toggle_is_actually_laid_out(self) -> None:
        """Regression: a parented widget no layout claims is drawn at (0, 0).

        The toggle was created and wired but never added to a layout, so it
        floated over the card title. Geometry is the only honest check here —
        a floating widget is still ``isVisible()``.
        """
        section = OutputSection()
        self.addCleanup(section.deleteLater)
        section.resize(900, 640)
        section.show()
        pump()

        heading = section._heading  # noqa: SLF001
        self.assertIsNotNone(heading)
        box = section.use_default
        self.assertGreater(box.geometry().width(), 0)
        # Both live in different parents, so compare after mapping into the
        # card's coordinates.
        box_top = box.mapTo(section, QPoint(0, 0)).y()
        heading_bottom = heading.mapTo(
            section, QPoint(0, heading.height())
        ).y()
        self.assertGreater(
            box_top,
            heading_bottom,
            "the toggle overlaps the card title — it is not in a layout",
        )
        self.assertIn(box, section.findChildren(QCheckBox))

        # …and it belongs on the folder row, not on a line of its own.
        edit_centre = section.folder_edit.mapTo(
            section, section.folder_edit.rect().center()
        ).y()
        box_centre = box.mapTo(section, box.rect().center()).y()
        self.assertLess(
            abs(edit_centre - box_centre),
            8,
            "the toggle is not on the same row as the folder field",
        )
        section.hide()

    def test_the_connections_box_holds_only_the_number(self) -> None:
        # The unit used to be a spin-box *suffix*, i.e. text inside the
        # editable field. It is now a label beside it, so the box can only ever
        # contain digits.
        previous = i18n.get_locale()
        i18n.set_locale("en_US")
        try:
            section = DownloadsSection()
            self.addCleanup(section.deleteLater)
            unit = i18n.tr("unit.connections").strip()
            captions = [
                c
                for c in section.findChildren(CaptionLabel)
                if c.text().strip() == unit
            ]
            self.assertTrue(captions, "no unit label beside the connections box")
            row = captions[0].parentWidget()
            self.assertIsNotNone(row)
            spins = row.findChildren(QSpinBox)
            self.assertEqual(len(spins), 1)
            self.assertEqual(spins[0].suffix(), "", "the box still carries a suffix")
            self.assertEqual(spins[0].value(), int(config.get("subworker_count")))
        finally:
            i18n.set_locale(previous)

    def test_the_use_default_toggle_gates_the_folder_controls(self) -> None:
        section = OutputSection()
        self.addCleanup(section.deleteLater)
        original = str(config.get("download_folder") or "")
        chosen = str(Path(_SCRATCH) / "chosen-folder")
        try:
            config.set("download_folder", chosen)
            pump()
            # A concrete folder means the toggle is off and the box editable.
            self.assertFalse(section.use_default.isChecked())
            self.assertEqual(section.folder_edit.text(), chosen)
            self.assertTrue(section.folder_edit.isEnabled())
            self.assertTrue(section.browse_button.isEnabled())

            section.use_default.setChecked(True)
            pump()
            self.assertEqual(str(config.get("download_folder") or ""), "")
            self.assertFalse(section.folder_edit.isEnabled())
            self.assertFalse(section.browse_button.isEnabled())

            section.use_default.setChecked(False)
            pump()
            self.assertTrue(section.folder_edit.text())
            self.assertTrue(section.folder_edit.isEnabled())
            self.assertTrue(section.browse_button.isEnabled())
        finally:
            config.set("download_folder", original)


# --------------------------------------------------------------------------- #
# Extension export
# --------------------------------------------------------------------------- #


class ExtensionExportTests(unittest.TestCase):
    def test_export_writes_a_loadable_copy(self) -> None:
        parent = Path(tempfile.mkdtemp(prefix="oldl-ext-"))
        self.addCleanup(shutil.rmtree, parent, True)

        target = paths.export_extension(parent)
        self.assertEqual(target.name, "MFD-extension")
        for relative in (
            "manifest.json",
            "background.js",
            "content.js",
            "popup.html",
            "popup.js",
            "popup.css",
            "_locales/en/messages.json",
            "icons/icon16.png",
        ):
            self.assertTrue((target / relative).is_file(), relative)

        # A stray file must not survive a re-export: the copy replaces the
        # folder rather than merging into whatever was already there.
        (target / "stray.txt").write_text("x", encoding="utf-8")
        again = paths.export_extension(parent)
        self.assertEqual(again, target)
        self.assertFalse((target / "stray.txt").exists())
        self.assertTrue((target / "manifest.json").is_file())

    def test_sync_never_creates_a_copy_the_user_did_not_ask_for(self) -> None:
        parent = Path(tempfile.mkdtemp(prefix="oldl-sync-"))
        self.addCleanup(shutil.rmtree, parent, True)

        self.assertIsNone(paths.sync_exported_extension(parent))
        self.assertFalse((parent / "MFD-extension").exists())

    def test_sync_leaves_an_up_to_date_copy_alone(self) -> None:
        parent = Path(tempfile.mkdtemp(prefix="oldl-sync-"))
        self.addCleanup(shutil.rmtree, parent, True)

        paths.export_extension(parent)
        # Chrome caches the unpacked folder; rewriting an identical copy on
        # every launch would look like a change and force a reload prompt.
        self.assertIsNone(paths.sync_exported_extension(parent))

    def test_sync_refreshes_a_stale_copy(self) -> None:
        """The bug this guards: Chrome loads the exported folder by path, so an
        app update that never refreshed it kept running old JavaScript and
        every extension fix appeared to do nothing."""
        parent = Path(tempfile.mkdtemp(prefix="oldl-sync-"))
        self.addCleanup(shutil.rmtree, parent, True)

        target = paths.export_extension(parent)
        victim = target / "background.js"
        victim.write_text("// stale build\n", encoding="utf-8")

        refreshed = paths.sync_exported_extension(parent)
        self.assertEqual(refreshed, target)
        source = paths.extension_dir() / "background.js"
        self.assertEqual(victim.read_bytes(), source.read_bytes())
        # And it settles: the next launch must not rewrite again.
        self.assertIsNone(paths.sync_exported_extension(parent))


# --------------------------------------------------------------------------- #
# Task card
# --------------------------------------------------------------------------- #


class TaskCardTests(unittest.TestCase):
    def test_card_renders_a_paused_task(self) -> None:
        service = _StubService()
        task = paused_task()
        card = TaskCard(task, service)

        self.assertEqual(card.pill.property("tone"), "warning")
        self.assertEqual(card.name_label.text(), "clip.mp4")
        self.assertIn("paused", card.detail.text())
        self.assertTrue(card.btn_delete.isVisibleTo(card))
        self.assertEqual(card.folder(), _SCRATCH)

        card.refresh()
        card.deleteLater()


# --------------------------------------------------------------------------- #
# Main window
# --------------------------------------------------------------------------- #


class EngineThreadAddTests(unittest.TestCase):
    """A task added from the engine thread must still make a card.

    The browser bridge adds tasks from the engine's own thread. The dispatcher
    used to be ``QTimer.singleShot(0, thunk)``, which silently never fires
    there — that thread has no Qt event loop — so the task downloaded (the
    status strip kept moving) while the list stayed empty.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.runner = LoopRunner()
        cls.runner.set_dispatcher(_qt_dispatcher(APP))
        cls.store = TaskStore(str(paths.TASKS_FILE))
        cls.service = TaskService(cls.store, runner=cls.runner, max_task_num=2)
        cls.service.startup()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.service.close()

    def test_a_task_added_on_the_engine_thread_appears_in_the_list(self) -> None:
        from ol_downloader.core.protocols import create_task

        window = MainWindow(self.service)
        self.addCleanup(window.shutdown)
        pump()
        before = len(window.home.cards)

        async def add_on_engine_thread() -> str:
            options = config.task_options(
                url="http://127.0.0.1:9/never.mp4",
                file_name="never.mp4",
                start_immediately=False,
            )
            task = create_task(options.url, options, name="never.mp4")
            self.service.add(task)
            # Keep it off the wire; the point is the card, not the transfer.
            self.service.pause(task.task_id)
            return task.task_id

        task_id = self.runner.submit(add_on_engine_thread()).result(10)
        pump()
        self.assertIn(task_id, window.home.cards)
        self.assertEqual(len(window.home.cards), before + 1)
        # The store is shared with the other window tests; leave it as found.
        self.service.delete(task_id, remove_files=False)
        pump()


class _FakeTray:
    """Minimal stand-in for a present, visible ``QSystemTrayIcon``."""

    def __init__(self) -> None:
        self.hidden = False
        self.tooltip = ""

    def isVisible(self) -> bool:  # noqa: N802 - Qt API name
        return not self.hidden

    def hide(self) -> None:  # noqa: N802 - Qt API name
        self.hidden = True

    def showMessage(self, *args) -> None:  # noqa: N802 - Qt API name
        pass

    def setToolTip(self, text: str) -> None:  # noqa: N802 - Qt API name
        self.tooltip = text


class MainWindowTests(unittest.TestCase):
    """A real ``TaskService`` on a temp store — the wiring under test."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.runner = LoopRunner()
        cls.runner.set_dispatcher(lambda thunk: QTimer.singleShot(0, thunk))
        cls.store = TaskStore(str(paths.TASKS_FILE))
        cls.service = TaskService(cls.store, runner=cls.runner, max_task_num=2)
        cls.service.startup()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.service.close()

    def _window(self) -> MainWindow:
        window = MainWindow(self.service)
        self.addCleanup(window.shutdown)
        pump()
        return window

    def test_a_service_task_becomes_a_card(self) -> None:
        window = self._window()
        self.service.add(paused_task(name="card.mp4"))
        pump()

        self.assertEqual(len(window.home.cards), 1)
        card = next(iter(window.home.cards.values()))
        self.assertIsInstance(card, TaskCard)
        self.assertEqual(card.pill.property("tone"), "warning")

        self.service.delete(card.task.task_id, remove_files=False)
        pump()
        self.assertEqual(len(window.home.cards), 0)

    def test_navigation_keeps_the_stack_and_the_rail_in_step(self) -> None:
        window = self._window()
        window.navigate(2)
        self.assertEqual(window.stack.currentIndex(), 2)
        self.assertTrue(window.nav_about.isChecked())
        self.assertFalse(window.nav_home.isChecked())

        window.set_nav_expanded(True)
        self.assertEqual(window.nav_home.text(), "Home")
        window.set_nav_expanded(False)
        self.assertEqual(window.nav_home.text(), "")

    def test_reactivate_opens_the_card_key_dialog_even_when_unlocked(self) -> None:
        """The "enter / change card key" button must open the dialog regardless.

        Regression: ``maybe_prompt_activation`` ignored its ``force`` argument,
        so an already-unlocked app returned early and the button looked dead.
        """
        from unittest import mock

        import ol_downloader.ui.dialogs as dialogs

        window = self._window()

        class _Status:
            message = "ok"

        class _Gate:
            unlocked = True
            status = _Status()
            token = "CARD-0001"

        window.gate = _Gate()

        seen: list = []

        class _StubDialog:
            def __init__(self, gate, parent=None, *, message=""):
                seen.append((gate, message))

            def exec(self):
                return 0

        with mock.patch.object(dialogs, "ActivationDialog", _StubDialog):
            window.reactivate()
        self.assertEqual(len(seen), 1)

    def test_status_strip_clears_the_lock_after_re_activation(self) -> None:
        """After re-activating a valid key the strip must stop saying "locked".

        Regression: the reset branch compared the strip text against the empty
        reason form ("locked — · click…"), which never matched a real locked
        message ("locked — 卡號不存在 · …"), so the strip stayed locked even
        though the gate was unlocked and downloads worked.
        """
        window = self._window()

        class _Status:
            def __init__(self, valid: bool, message: str) -> None:
                self.valid = valid
                self.message = message

        class _Gate:
            def __init__(self) -> None:
                self.unlocked = False
                self.status = _Status(False, "卡號不存在")

        gate = _Gate()
        window.gate = gate

        window.update_status()
        self.assertTrue(window._hint_locked)
        locked_text = window.hint_label.text()

        gate.unlocked = True
        gate.status = _Status(True, "ok")
        window.update_status()
        self.assertFalse(window._hint_locked)
        self.assertNotEqual(window.hint_label.text(), locked_text)

    def test_lock_layer_covers_the_app_while_locked(self) -> None:
        """A locked gate raises the full-window overlay and disables the UI."""
        window = self._window()

        class _Status:
            message = "卡號已停用"

        class _Gate:
            def __init__(self, unlocked: bool) -> None:
                self.unlocked = unlocked
                self.status = _Status()

        window.gate = _Gate(False)
        window._on_license_checked()
        self.assertFalse(window._lock_layer.isHidden())
        self.assertFalse(window.nav.isEnabled())
        self.assertFalse(window.stack.isEnabled())

        window.gate = _Gate(True)
        window._on_license_checked()
        self.assertTrue(window._lock_layer.isHidden())
        self.assertTrue(window.nav.isEnabled())
        self.assertTrue(window.stack.isEnabled())

    def test_close_mode_background_keeps_running_in_the_tray(self) -> None:
        """``close_mode=background``: the window hides, the process lives on."""
        window = self._window()
        window.show()
        window.tray = _FakeTray()

        original = config.get("close_mode")
        try:
            config.set("close_mode", "background")
            window.close()
            self.assertFalse(window.closed)
            self.assertFalse(window.isVisible())
        finally:
            config.set("close_mode", original)

    def test_close_mode_ask_can_fully_quit(self) -> None:
        """The ``ask`` prompt, answered "quit", shuts the window down."""
        service = TaskService(TaskStore(str(paths.TASKS_FILE)), runner=LoopRunner())
        window = MainWindow(service)
        self.addCleanup(window.shutdown)
        window.tray = _FakeTray()

        original = config.get("close_mode")
        try:
            config.set("close_mode", "ask")
            window._ask_close_mode = lambda: "quit"  # type: ignore[method-assign]
            window.close()
            self.assertTrue(window.closed)
        finally:
            config.set("close_mode", original)

    def test_shutdown_closes_the_engine_exactly_once(self) -> None:
        service = TaskService(TaskStore(str(paths.TASKS_FILE)), runner=LoopRunner())
        calls: list[str] = []
        service.close = lambda: calls.append("close")  # type: ignore[method-assign]

        window = MainWindow(service)
        window.shutdown()
        window.shutdown()
        window.close()

        self.assertEqual(calls, ["close"])
        self.assertTrue(window.closed)

    def test_start_hidden_is_honoured_only_when_the_config_asks(self) -> None:
        original = bool(config.get("start_minimized"))
        try:
            config.set("start_minimized", True)
            window = self._window()
            self.assertTrue(window.start_hidden)
            window.shutdown()

            config.set("start_minimized", False)
            window = self._window()
            self.assertFalse(window.start_hidden)
        finally:
            config.set("start_minimized", original)

    def test_status_strip_reflects_the_engine(self) -> None:
        window = self._window()
        task = self.service.add(paused_task(name="stats.mp4"))
        pump()

        # apply_runtime_settings() re-syncs the queue with the persisted
        # config, so the strip reports the configured cap rather than the
        # constructor argument.
        window.update_status()
        self.assertIn(f"{len(self.service.tasks())} total",
                      window.counts_label.text())
        self.assertIn(f"max {int(config.get('max_task_num'))}",
                      window.counts_label.text())
        self.assertTrue(window.speed_label.text().endswith("/s"))

        self.service.delete(task.task_id, remove_files=False)
        pump()

    def test_window_builds_with_every_page(self) -> None:
        window = self._window()
        self.assertEqual(window.stack.count(), 3)
        self.assertIsInstance(window.stack.widget(0), HomePage)
        self.assertIsInstance(window.stack.widget(1), SettingsPage)
        self.assertIsInstance(window.stack.widget(2), AboutPage)
        self.assertEqual(window.nav.width(), 64)
        self.assertEqual(window.start_hidden, bool(config.get("start_minimized")))
        self.assertEqual(window.speed_label.text(), "0 B/s")

    def test_language_switch_retranslates_the_live_window(self) -> None:
        """The Language setting used to be inert — this is the regression."""
        window = self._window()
        # Tooltips read "<label>  (Ctrl+N)": the label must follow the locale
        # while the sequence stays exactly what the keyboard says, so these
        # compare prefixes rather than whole strings.
        self.assertTrue(window.nav_home.toolTip().startswith("Home"))
        original = i18n.get_locale()
        try:
            i18n.set_locale("ru_RU")
            self.assertEqual(i18n.get_locale(), "ru_RU")
            self.assertTrue(window.nav_home.toolTip().startswith("Главная"))
            self.assertTrue(
                window.add_button.toolTip().startswith("Добавить загрузку")
            )
            self.assertIn("всего", window.counts_label.text())
            self.assertIn("макс.", window.counts_label.text())
            # Switching back must restore the original wording exactly.
            i18n.set_locale("en_US")
            self.assertTrue(window.nav_home.toolTip().startswith("Home"))
            self.assertTrue(window.add_button.toolTip().startswith("Add download"))
        finally:
            i18n.set_locale(original)

    def test_config_language_drives_the_locale(self) -> None:
        """``config.language`` is what the settings combo writes."""
        original = i18n.get_locale()
        i18n.bind_config(config)
        try:
            config.set("language", "ru_RU")
            self.assertEqual(i18n.get_locale(), "ru_RU")
            config.set("language", "zh_TW")
            self.assertEqual(i18n.get_locale(), "zh_TW")
            # "auto" falls back to the OS language, never to a crash.
            config.set("language", "auto")
            self.assertIn(i18n.get_locale(), i18n.LOCALES)
        finally:
            config.set("language", "auto")
            i18n.set_locale(original)

    def test_every_declared_shortcut_binds_a_real_target(self) -> None:
        """``ui.shortcuts.SHORTCUTS`` is the contract; one stale name and a
        key press would be swallowed by ``getattr`` at bind time."""
        from ol_downloader.ui.shortcuts import SHORTCUTS

        window = self._window()
        for sequence, _hint_key, target in SHORTCUTS:
            self.assertTrue(
                callable(getattr(window, target, None)),
                f"{sequence} points at missing {target!r}",
            )
        self.assertEqual(len(window._shortcuts), len(SHORTCUTS))
        for bound, (sequence, _hint_key, _target) in zip(
            window._shortcuts, SHORTCUTS
        ):
            self.assertEqual(bound.key(), QKeySequence(sequence))
            self.assertEqual(
                bound.context(), Qt.ShortcutContext.WindowShortcut
            )
            self.assertTrue(bound.isEnabled())

    def test_shortcuts_reach_their_targets(self) -> None:
        window = self._window()
        window.goto_settings()
        self.assertEqual(window.stack.currentIndex(), 1)
        window.goto_about()
        self.assertEqual(window.stack.currentIndex(), 2)
        # The URL-bar shortcut always lands on Home, never on the page the
        # user happened to be reading.
        window.focus_url_bar()
        self.assertEqual(window.stack.currentIndex(), 0)
        # Must not raise when nothing is selected, whatever the focus state.
        window.clear_completed()
        self.assertEqual(window.stack.currentIndex(), 0)

    def test_shortcut_hints_are_visible_and_locale_independent(self) -> None:
        from ol_downloader.ui.shortcuts import SHORTCUT_HINTS, hinted

        window = self._window()
        self.assertIn(SHORTCUT_HINTS["add"], window.add_button.toolTip())
        self.assertIn(SHORTCUT_HINTS["home"], window.nav_home.toolTip())
        self.assertIn(
            SHORTCUT_HINTS["clear_completed"],
            window.home.clear_button.toolTip(),
        )
        self.assertEqual(hinted("Anything", "no-such-key"), "Anything")
        # Two bindings on one hint key are reported together, not twice.
        self.assertEqual(
            SHORTCUT_HINTS["settings"], "Ctrl+2, Ctrl+,"
        )

    def test_speed_graph_renders_flat_and_busy_series(self) -> None:
        window = self._window()
        graph = window.speed_graph
        self.assertEqual(graph.values(), [])

        # An all-zero series is the idle case: it must still paint, as a
        # flat line, rather than divide by a zero peak.
        graph.set_values([0.0] * 12)
        self.assertEqual(graph.values(), [0.0] * 12)
        window.show()
        self.assertFalse(graph.grab().isNull())

        graph.set_values([0.0, 4096.0, 1024.0, 8192.0])
        self.assertEqual(graph.values(), [0.0, 4096.0, 1024.0, 8192.0])
        self.assertFalse(graph.grab().isNull())

        # Unparseable samples are dropped wholesale: a corrupt meter must
        # not blank the graph, and one bad value must not poison the rest.
        graph.set_values(["nope"])  # type: ignore[list-item]
        self.assertEqual(graph.values(), [0.0, 4096.0, 1024.0, 8192.0])
        window.hide()

    def test_status_strip_feeds_the_graph_from_the_meter(self) -> None:
        window = self._window()
        window.update_status()
        self.assertIsInstance(window.speed_graph.values(), list)
        history = self.service.meter.history()
        self.assertEqual(len(window.speed_graph.values()), len(history))

    def test_every_locale_covers_the_english_catalogue(self) -> None:
        for tag in i18n.LOCALES:
            i18n.set_locale(tag)
            self.assertEqual(
                i18n.untranslated(),
                set(),
                f"{tag} is missing keys: {sorted(i18n.untranslated())}",
            )
        i18n.set_locale(i18n.DEFAULT_LOCALE)


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


def main() -> int:
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
