"""Reusable presentation widgets (the gd3 ``view/components`` layer).

Import surface is deliberately flat::

    from ol_downloader.ui.components import TaskProgressBar, PillLabel

Every widget here is service-agnostic: it renders state it is *given* and
emits plain Qt signals. Wiring to ``TaskService`` happens in the cards and
pages, never in a component — the rule from
``docs/ARCHITECTURE_RESEARCH.md`` §9.6 ("services never hold view
references", "widgets connect to service signals").
"""

from __future__ import annotations

from .buttons import IconButton, PrimaryPushButton, PushButton, ToolButton
from .labels import (
    BodyLabel,
    CaptionLabel,
    PillLabel,
    TitleLabel,
    ValueLabel,
    human_bytes,
    human_eta,
    human_percent,
    icon_label,
)
from .line_edit import LineEdit, UrlLineEdit, is_valid_url
from .progress import SpeedGraph, TaskProgressBar
from .toast import Toast, dismiss_toasts, show_toast

__all__ = [
    "BodyLabel",
    "CaptionLabel",
    "IconButton",
    "LineEdit",
    "PillLabel",
    "PrimaryPushButton",
    "PushButton",
    "SpeedGraph",
    "TaskProgressBar",
    "TitleLabel",
    "Toast",
    "ToolButton",
    "UrlLineEdit",
    "ValueLabel",
    "dismiss_toasts",
    "human_bytes",
    "human_eta",
    "human_percent",
    "icon_label",
    "is_valid_url",
    "show_toast",
]
