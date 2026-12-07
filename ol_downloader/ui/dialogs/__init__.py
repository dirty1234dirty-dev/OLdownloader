"""Dialogs. Import surface is flat: ``from ol_downloader.ui.dialogs import …``."""

from __future__ import annotations

from .about import AboutDialog, AboutBody
from .add_task import AddTaskDialog, TaskDraft
from .license import ActivationDialog
from .settings import SettingsDialog
from .settings_sections import all_sections

__all__ = [
    "AboutBody",
    "AboutDialog",
    "ActivationDialog",
    "AddTaskDialog",
    "SettingsDialog",
    "TaskDraft",
    "all_sections",
]
