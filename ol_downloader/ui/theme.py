"""Fluent-inspired design system: palettes, QSS, icons.

Why hand-rolled QSS instead of qfluentwidgets
---------------------------------------------
``docs/ARCHITECTURE_RESEARCH.md`` §1 describes Ghost-Downloader-3's Fluent
surface, but that surface is built on **qfluentwidgets** — a third-party
library OLdownloader must not depend on (PySide6 + stdlib only). The look is
therefore *recreated*: two colour dictionaries (light/dark) render into a
single stylesheet with ``string.Template`` placeholders, and every icon is
painted from an embedded SVG string so no image files ship with the app.

Layout of this module:

``LIGHT`` / ``DARK``
    The two palettes. Every key used by :data:`QSS_TEMPLATE` lives here, so a
    missing colour fails loudly at ``apply_theme`` time instead of silently
    rendering white-on-white.
:class:`Color`
    Tiny hex helper (``Color("#0067c0").darken(0.2)``) used by the palette
    definitions and by widgets that need a one-off tint.
:func:`apply_theme`
    Renders the stylesheet, installs the matching ``QPalette`` and notifies
    :func:`on_change` listeners (widgets re-fetch icons because a ``QIcon``
    bakes its colour at raster time).
:func:`icon`
    ``icon("pause") -> QIcon`` from an embedded SVG.
"""

from __future__ import annotations

import re
from string import Template
from typing import Any, Callable

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QIcon,
    QPalette,
    QPainter,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QApplication

__all__ = [
    "ACCENT",
    "ACCENT_DARK",
    "ACCENT_LIGHT",
    "Color",
    "DARK",
    "LIGHT",
    "apply_theme",
    "build_qss",
    "current",
    "icon",
    "on_change",
    "palette_for",
    "resolve_mode",
    "status_colors",
]

# --------------------------------------------------------------------------- #
# Colour helper
# --------------------------------------------------------------------------- #


class Color(str):
    """A ``#rrggbb`` string with a couple of arithmetic helpers.

    Subclassing :class:`str` means a ``Color`` can be dropped straight into a
    stylesheet, while ``.lighten()``/``.darken()`` keep palette definitions
    readable (``ACCENT.darken(0.12)`` instead of a second magic hex).
    """

    __slots__ = ()

    @property
    def rgb(self) -> tuple[int, int, int]:
        text = str(self).lstrip("#")
        if len(text) == 3:
            text = "".join(ch * 2 for ch in text)
        return (int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16))

    @property
    def qcolor(self) -> QColor:
        return QColor(str(self))

    def _mix(self, other: "Color | str", amount: float) -> "Color":
        r1, g1, b1 = self.rgb
        r2, g2, b2 = Color(other).rgb
        t = min(1.0, max(0.0, amount))
        return Color(
            "#%02x%02x%02x"
            % (round(r1 + (r2 - r1) * t), round(g1 + (g2 - g1) * t), round(b1 + (b2 - b1) * t))
        )

    def lighten(self, amount: float) -> "Color":
        """Blend toward white by ``amount`` (0..1)."""
        return self._mix("#ffffff", amount)

    def darken(self, amount: float) -> "Color":
        """Blend toward black by ``amount`` (0..1)."""
        return self._mix("#000000", amount)

    def with_alpha(self, alpha: int) -> str:
        """``#rrggbb`` + alpha as a Qt-friendly ``rgba()`` string."""
        r, g, b = self.rgb
        a = max(0, min(255, int(alpha)))
        return f"rgba({r}, {g}, {b}, {round(a / 255 * 100)})"


ACCENT = Color("#005fb8")          # Windows-11 style accent
ACCENT_LIGHT = Color("#4cc2ff")    # dark-theme accent
ACCENT_DARK = Color("#004c94")     # pressed accent


# --------------------------------------------------------------------------- #
# Palettes
# --------------------------------------------------------------------------- #


def _soft(fg: str, bg: str, amount: float = 0.15) -> str:
    """Opaque blend of ``fg`` into ``bg`` — Qt's QSS alpha support is patchy,
    so every "tinted" colour is pre-multiplied instead of using ``rgba()``."""
    return str(Color(fg)._mix(bg, 1.0 - amount))


LIGHT: dict[str, str] = {
    "name": "light",
    "bg": "#f3f3f3",
    "surface": "#ffffff",
    "card": "#ffffff",
    "card_alt": "#fafafa",
    "border": "#e3e3e3",
    "border_hover": "#c9c9c9",
    "subtle": "#f0f0f0",
    "subtle_hover": "#e9e9e9",
    "subtle_pressed": "#e2e2e2",
    "input_bg": "#ffffff",
    "text": "#1b1b1b",
    "text_secondary": "#5d5d5d",
    "text_muted": "#8a8a8a",
    "text_disabled": "#a8a8a8",
    "accent": str(ACCENT),
    "accent_hover": str(ACCENT.lighten(0.12)),
    "accent_pressed": str(ACCENT.darken(0.14)),
    "accent_text": "#ffffff",
    "icon": "#333333",
    "track": "#e6e6e6",
    "scroll_handle": "#c4c4c4",
    "scroll_handle_hover": "#a6a6a6",
    "success": "#0f7b0f",
    "warning": "#9d5d00",
    "danger": "#c42b1c",
    "info": str(ACCENT),
    "neutral": "#6b6b6b",
    "shadow": "#000000",
    "nav_bg": "#efefef",
    "nav_hover": "#e4e4e4",
    "nav_selected": "#ffffff",
    "tooltip_bg": "#2b2b2b",
    "tooltip_text": "#ffffff",
    "menu_hover": "#eaeaea",
    "selection": str(ACCENT),
    "checked": str(ACCENT),
}

DARK: dict[str, str] = {
    "name": "dark",
    "bg": "#202020",
    "surface": "#2b2b2b",
    "card": "#2d2d2d",
    "card_alt": "#323232",
    "border": "#3d3d3d",
    "border_hover": "#565656",
    "subtle": "#333333",
    "subtle_hover": "#3a3a3a",
    "subtle_pressed": "#404040",
    "input_bg": "#2b2b2b",
    "text": "#f2f2f2",
    "text_secondary": "#b9b9b9",
    "text_muted": "#8f8f8f",
    "text_disabled": "#6d6d6d",
    "accent": str(ACCENT_LIGHT),
    "accent_hover": str(ACCENT_LIGHT.lighten(0.12)),
    "accent_pressed": str(ACCENT_LIGHT.darken(0.16)),
    "accent_text": "#0a0a0a",
    "icon": "#e6e6e6",
    "track": "#3a3a3a",
    "scroll_handle": "#5a5a5a",
    "scroll_handle_hover": "#767676",
    "success": "#6ccb5f",
    "warning": "#fce100",
    "danger": "#ff99a4",
    "info": str(ACCENT_LIGHT),
    "neutral": "#9a9a9a",
    "shadow": "#000000",
    "nav_bg": "#262626",
    "nav_hover": "#333333",
    "nav_selected": "#333333",
    "tooltip_bg": "#f2f2f2",
    "tooltip_text": "#1b1b1b",
    "menu_hover": "#3a3a3a",
    "selection": str(ACCENT_LIGHT),
    "checked": str(ACCENT_LIGHT),
}

for _pal in (LIGHT, DARK):
    _bg = _pal["bg"]
    for _tone in ("success", "warning", "danger", "info", "neutral"):
        _pal[f"{_tone}_soft"] = _soft(_pal[_tone], _bg)
    _pal["accent_soft"] = _soft(_pal["accent"], _bg, 0.18)
    _pal["danger_hover"] = str(Color(_pal["danger"]).lighten(0.12) if _pal["name"] == "dark"
                               else Color(_pal["danger"]).darken(0.12))
del _bg, _pal, _tone

#: Per-``TaskStatus`` pill colours (tone name shared with the QSS rules).
STATUS_TONES: dict[str, str] = {
    "WAITING": "neutral",
    "RUNNING": "info",
    "PAUSED": "warning",
    "COMPLETED": "success",
    "FAILED": "danger",
}


def status_colors() -> dict[str, tuple[str, str]]:
    """``{tone: (foreground, background)}`` for the current palette."""
    pal = current()
    out: dict[str, tuple[str, str]] = {}
    for tone in ("neutral", "info", "warning", "success", "danger"):
        out[tone] = (pal[tone], pal[f"{tone}_soft"])
    return out


# --------------------------------------------------------------------------- #
# Theme state
# --------------------------------------------------------------------------- #

_state: dict[str, Any] = {"mode": "light", "palette": LIGHT, "app": None}
_listeners: list[Any] = []


def current() -> dict[str, str]:
    """The palette currently installed by :func:`apply_theme`."""
    return _state["palette"]  # type: ignore[return-value]


def palette_for(mode: str) -> dict[str, str]:
    return DARK if str(mode).lower() == "dark" else LIGHT


def _system_mode(app: QApplication | None) -> str:
    """Detect the OS theme: Qt 6.5 ``colorScheme()`` first, palette second."""
    try:
        from PySide6.QtGui import QGuiApplication

        scheme = QGuiApplication.styleHints().colorScheme()
        if scheme == Qt.ColorScheme.Dark:
            return "dark"
        if scheme == Qt.ColorScheme.Light:
            return "light"
    except Exception:  # noqa: BLE001 - platform plugins may lack the hint
        pass
    probe = app.palette() if app is not None else QPalette()
    window = probe.color(QPalette.ColorRole.Window)
    return "dark" if window.lightness() < 128 else "light"


def resolve_mode(app: QApplication | None, mode: str) -> str:
    """``system`` → a concrete ``light``/``dark``."""
    mode = str(mode or "system").lower()
    if mode not in ("system", "light", "dark"):
        mode = "system"
    if mode == "system":
        return _system_mode(app)
    return mode


def on_change(callback: Callable[[dict[str, str]], None]) -> Callable[[dict[str, str]], None]:
    """Register a theme-change listener.

    Bound methods are held weakly (a destroyed widget must not be kept alive
    by the theme module), plain functions strongly — the same rule
    ``ol_downloader.core.signal`` applies.
    """
    import inspect
    import weakref

    if inspect.ismethod(callback):
        try:
            ref: Any = weakref.WeakMethod(callback)
        except TypeError:
            ref = callback
    else:
        ref = callback
    if ref not in _listeners:
        _listeners.append(ref)
    return callback


def _notify(palette: dict[str, str]) -> None:
    import weakref

    alive: list[Any] = []
    for ref in _listeners:
        target = ref() if isinstance(ref, (weakref.WeakMethod, weakref.ReferenceType)) else ref
        if target is None:
            continue
        alive.append(ref)
        try:
            target(palette)
        except Exception:  # noqa: BLE001 - a bad listener must not break theming
            import traceback

            traceback.print_exc()
    _listeners[:] = alive


# --------------------------------------------------------------------------- #
# Stylesheet
# --------------------------------------------------------------------------- #

QSS_TEMPLATE = """
/* ------------------------------------------------------------------ *
 * OLdownloader — Fluent-inspired stylesheet (generated, do not edit)  *
 * ------------------------------------------------------------------ */
QWidget {
    color: ${text};
    font-size: 13px;
    background: transparent;
}
QMainWindow, QDialog {
    background: ${bg};
}
QLabel { color: ${text}; background: transparent; }
QLabel#title { font-size: 20px; font-weight: 600; color: ${text}; }
QLabel#subtitle { font-size: 13px; color: ${text_secondary}; }
QLabel#caption { font-size: 12px; color: ${text_secondary}; }
QLabel#muted { font-size: 12px; color: ${text_muted}; }
QLabel#value { font-size: 13px; color: ${text}; font-family: 'Cascadia Mono', 'Consolas', monospace; }
QLabel#empty { font-size: 14px; color: ${text_muted}; padding: 40px 24px; }
QLabel#pageTitle { font-size: 26px; font-weight: 600; }
QLabel#statusDot { border-radius: 4px; min-width: 8px; max-width: 8px; min-height: 8px; max-height: 8px; }
QLabel#statusDot[state="ok"] { background: ${success}; }
QLabel#statusDot[state="bad"] { background: ${danger}; }
QLabel#statusDot[state="idle"] { background: ${text_disabled}; }

/* Pills ------------------------------------------------------------ */
QLabel[tone] {
    border-radius: 9px;
    padding: 2px 9px;
    font-size: 11px;
    font-weight: 600;
    background: ${neutral_soft};
    color: ${neutral};
}
QLabel[tone="info"]    { background: ${info_soft};    color: ${info}; }
QLabel[tone="success"] { background: ${success_soft}; color: ${success}; }
QLabel[tone="warning"] { background: ${warning_soft}; color: ${warning}; }
QLabel[tone="danger"]  { background: ${danger_soft};  color: ${danger}; }

/* Buttons ---------------------------------------------------------- */
QPushButton {
    background: ${surface};
    border: 1px solid ${border};
    border-radius: 6px;
    padding: 6px 14px;
    min-height: 20px;
    color: ${text};
}
QPushButton:hover { background: ${subtle_hover}; border-color: ${border_hover}; }
QPushButton:pressed { background: ${subtle_pressed}; }
QPushButton:disabled { background: ${surface}; border-color: ${border}; color: ${text_disabled}; }
QPushButton:checked { background: ${accent_soft}; border-color: ${accent}; color: ${text}; }

QPushButton#primary {
    background: ${accent};
    border-color: ${accent};
    color: ${accent_text};
    font-weight: 600;
    padding: 6px 18px;
}
QPushButton#primary:hover { background: ${accent_hover}; border-color: ${accent_hover}; }
QPushButton#primary:pressed { background: ${accent_pressed}; border-color: ${accent_pressed}; }
QPushButton#primary:disabled { background: ${subtle}; border-color: ${border}; color: ${text_disabled}; }

QPushButton#subtle {
    background: transparent;
    border-color: transparent;
    color: ${text_secondary};
}
QPushButton#subtle:hover { background: ${subtle_hover}; border-color: transparent; color: ${text}; }
QPushButton#subtle:pressed { background: ${subtle_pressed}; }
QPushButton#subtle:disabled { background: transparent; color: ${text_disabled}; }

QPushButton#chip {
    background: ${surface};
    border: 1px solid ${border};
    border-radius: 14px;
    padding: 4px 14px;
    color: ${text_secondary};
}
QPushButton#chip:hover { background: ${subtle_hover}; border-color: ${border_hover}; }
QPushButton#chip:checked { background: ${accent_soft}; border-color: ${accent}; color: ${text}; font-weight: 600; }

QToolButton {
    background: transparent;
    border: 1px solid transparent;
    border-radius: 5px;
    padding: 4px;
    color: ${icon};
}
QToolButton:hover { background: ${subtle_hover}; border-color: ${border}; }
QToolButton:pressed { background: ${subtle_pressed}; }
QToolButton:disabled { color: ${text_disabled}; background: transparent; border-color: transparent; }
QToolButton#iconButton { min-width: 26px; max-width: 26px; min-height: 26px; max-height: 26px; padding: 3px; }
QToolButton#iconButton[variant="danger"]:hover { background: ${danger_soft}; }
QToolButton#windowControl { min-width: 34px; max-width: 34px; min-height: 28px; max-height: 28px; border-radius: 0; }
QToolButton#windowControl:hover { background: ${subtle_hover}; }
QToolButton#windowControl[role="close"]:hover { background: #c42b1c; color: #ffffff; }
QToolButton#titleBarAdd { padding: 3px 10px; }
QToolButton#navButton {
    border-radius: 6px;
    padding: 9px 10px;
    text-align: left;
    color: ${text_secondary};
    background: transparent;
}
QToolButton#navButton:hover { background: ${nav_hover}; color: ${text}; }
QToolButton#navButton:checked { background: ${nav_selected}; color: ${text}; font-weight: 600; }

/* Line edits ------------------------------------------------------- */
QLineEdit, QPlainTextEdit, QTextEdit {
    background: ${input_bg};
    border: 1px solid ${border};
    border-radius: 6px;
    padding: 7px 10px;
    color: ${text};
    selection-background-color: ${selection};
    selection-color: ${accent_text};
}
QLineEdit:hover, QPlainTextEdit:hover { border-color: ${border_hover}; }
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus { border-color: ${accent}; }
QLineEdit:disabled, QPlainTextEdit:disabled { background: ${subtle}; color: ${text_disabled}; }
QLineEdit[state="error"] { border-color: ${danger}; }
QLineEdit[state="ok"] { border-color: ${success}; }
QPlainTextEdit { padding: 8px 10px; }
QLineEdit#bigUrl { font-size: 15px; padding: 12px 40px 12px 14px; min-height: 22px; }
QLineEdit#inlineEdit { padding: 5px 8px; }

/* Combo boxes ------------------------------------------------------ */
QComboBox {
    background: ${surface};
    border: 1px solid ${border};
    border-radius: 6px;
    padding: 5px 26px 5px 10px;
    min-height: 20px;
    color: ${text};
}
QComboBox:hover { border-color: ${border_hover}; background: ${subtle_hover}; }
QComboBox:on { border-color: ${accent}; background: ${surface}; }
QComboBox:disabled { background: ${subtle}; color: ${text_disabled}; }
QComboBox::drop-down { subcontrol-origin: padding; subcontrol-position: center right; width: 24px; border-left: 1px solid ${border}; }
QComboBox::down-arrow { image: none; width: 8px; height: 8px; }
QComboBox QAbstractItemView {
    background: ${surface};
    border: 1px solid ${border};
    border-radius: 6px;
    padding: 4px;
    selection-background-color: ${accent_soft};
    selection-color: ${text};
    outline: none;
}

/* Check boxes / radios --------------------------------------------- */
QCheckBox { spacing: 8px; color: ${text}; background: transparent; }
QCheckBox:disabled { color: ${text_disabled}; }
QCheckBox::indicator {
    width: 17px; height: 17px;
    border: 1px solid ${border_hover};
    border-radius: 4px;
    background: ${surface};
}
QCheckBox::indicator:hover { border-color: ${accent}; }
QCheckBox::indicator:checked {
    background: ${accent};
    border-color: ${accent};
    image: none;
}
QCheckBox::indicator:checked:hover { background: ${accent_hover}; }
QCheckBox::indicator:disabled { background: ${subtle}; border-color: ${border}; }
QCheckBox::indicator:unchecked:disabled { background: ${subtle}; }

QRadioButton::indicator { width: 16px; height: 16px; border-radius: 9px; border: 1px solid ${border_hover}; background: ${surface}; }
QRadioButton::indicator:checked { border: 5px solid ${accent}; background: ${surface}; }

/* Spin boxes -------------------------------------------------------- */
QSpinBox, QDoubleSpinBox {
    background: ${input_bg};
    border: 1px solid ${border};
    border-radius: 6px;
    padding: 5px 8px;
    min-height: 20px;
    color: ${text};
}
QSpinBox:hover, QDoubleSpinBox:hover { border-color: ${border_hover}; }
QSpinBox:focus, QDoubleSpinBox:focus { border-color: ${accent}; }
QSpinBox::up-button, QDoubleSpinBox::up-button,
QSpinBox::down-button, QDoubleSpinBox::down-button {
    subcontrol-origin: border; subcontrol-position: top right/bottom right;
    width: 18px; border-left: 1px solid ${border}; border-top-right-radius: 6px; border-bottom-right-radius: 6px;
    background: transparent;
}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover { background: ${subtle_hover}; }
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow,
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow { width: 6px; height: 6px; image: none; }

/* Progress bars ----------------------------------------------------- */
QProgressBar {
    background: ${track};
    border: none;
    border-radius: 5px;
    height: 10px;
    text-align: center;
    color: transparent;
}
QProgressBar::chunk { background: ${accent}; border-radius: 5px; }

/* Tables ------------------------------------------------------------ */
QTableWidget, QTableView {
    background: ${surface};
    border: 1px solid ${border};
    border-radius: 6px;
    gridline-color: ${border};
    selection-background-color: ${accent_soft};
    selection-color: ${text};
    alternate-background-color: ${card_alt};
}
QHeaderView::section {
    background: ${subtle};
    color: ${text_secondary};
    border: none;
    border-bottom: 1px solid ${border};
    border-right: 1px solid ${border};
    padding: 5px 8px;
    font-weight: 600;
}
QTableCornerButton::section { background: ${subtle}; border: none; }

/* Lists / trees ------------------------------------------------------ */
QListWidget, QTreeWidget, QListView, QTreeView {
    background: ${surface};
    border: 1px solid ${border};
    border-radius: 6px;
    padding: 4px;
    outline: none;
}
QListWidget::item, QTreeWidget::item {
    padding: 6px 8px;
    border-radius: 4px;
}
QListWidget::item:hover, QTreeWidget::item:hover { background: ${subtle_hover}; }
QListWidget::item:selected, QTreeWidget::item:selected {
    background: ${accent_soft};
    color: ${text};
}

/* Scroll areas ------------------------------------------------------- */
QScrollArea { border: none; background: transparent; }
QAbstractScrollArea::corner { background: transparent; }
QScrollBar:vertical {
    background: transparent;
    width: 12px;
    margin: 2px;
}
QScrollBar::handle:vertical {
    background: ${scroll_handle};
    border-radius: 5px;
    min-height: 32px;
}
QScrollBar::handle:vertical:hover { background: ${scroll_handle_hover}; }
QScrollBar:horizontal {
    background: transparent;
    height: 12px;
    margin: 2px;
}
QScrollBar::handle:horizontal {
    background: ${scroll_handle};
    border-radius: 5px;
    min-width: 32px;
}
QScrollBar::handle:horizontal:hover { background: ${scroll_handle_hover}; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; background: none; border: none; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QScrollBar { border: none; }

/* Menus --------------------------------------------------------------- */
QMenu {
    background: ${surface};
    border: 1px solid ${border};
    border-radius: 8px;
    padding: 5px;
    color: ${text};
}
QMenu::item {
    background: transparent;
    border-radius: 5px;
    padding: 7px 26px 7px 12px;
    margin: 1px 2px;
}
QMenu::item:selected { background: ${menu_hover}; }
QMenu::item:disabled { color: ${text_disabled}; }
QMenu::separator { height: 1px; background: ${border}; margin: 5px 8px; }
QMenu::indicator { width: 14px; height: 14px; }

/* Tooltips ------------------------------------------------------------ */
QToolTip {
    background: ${tooltip_bg};
    color: ${tooltip_text};
    border: 1px solid ${border};
    border-radius: 5px;
    padding: 5px 8px;
    font-size: 12px;
}

/* Status bar / tabs / frames ------------------------------------------ */
QStatusBar { background: ${bg}; border-top: 1px solid ${border}; color: ${text_secondary}; }
QStatusBar::item { border: none; }
QFrame#card {
    background: ${card};
    border: 1px solid ${border};
    border-radius: 10px;
}
QFrame#card:hover {
    background: ${card_alt};
    border-color: ${border_hover};
}
QFrame#card[state="running"] { border-left: 3px solid ${info}; }
QFrame#card[state="paused"]  { border-left: 3px solid ${warning}; }
QFrame#card[state="completed"] { border-left: 3px solid ${success}; }
QFrame#card[state="failed"]  { border-left: 3px solid ${danger}; }
QFrame#card[state="waiting"] { border-left: 3px solid ${neutral}; }
QFrame#card[frameless="true"] { border: none; background: transparent; }
QFrame#card[frameless="true"]:hover { background: transparent; border: none; }
QLabel#cardName { color: ${text}; }
QFrame#hairline { background: ${border}; max-height: 1px; border: none; }
QFrame#titleBar { background: ${bg}; border-bottom: 1px solid ${border}; }
QFrame#navRail { background: ${nav_bg}; border-right: 1px solid ${border}; }
QFrame#statusStrip { background: ${bg}; border-top: 1px solid ${border}; }
QFrame#toast {
    background: ${surface};
    border: 1px solid ${border_hover};
    border-radius: 8px;
}
QTabBar::tab {
    background: transparent;
    border: none;
    border-bottom: 2px solid transparent;
    padding: 8px 14px;
    color: ${text_secondary};
    margin-right: 4px;
}
QTabBar::tab:selected { color: ${text}; border-bottom-color: ${accent}; font-weight: 600; }
QTabBar::tab:hover:!selected { color: ${text}; background: ${subtle_hover}; border-radius: 6px 6px 0 0; }
QTabWidget::pane { border: none; border-top: 1px solid ${border}; }

QSplitter::handle { background: ${border}; }

QToolTip, QMenu, QComboBox QAbstractItemView { font-size: 13px; }
"""


def build_qss(palette: dict[str, str] | None = None) -> str:
    """Render :data:`QSS_TEMPLATE` for ``palette`` (defaults to the current one)."""
    pal = palette or current()
    missing = re.findall(r"\$\{(\w+)\}", QSS_TEMPLATE)
    absent = sorted({key for key in missing if key not in pal})
    if absent:
        raise KeyError(f"palette is missing QSS keys: {', '.join(absent)}")
    return Template(QSS_TEMPLATE).substitute(**pal)


def _qt_palette(pal: dict[str, str]) -> QPalette:
    """A ``QPalette`` mirroring the stylesheet (menus, tooltips, placeholders)."""
    def c(key: str) -> QColor:
        return QColor(pal[key])

    p = QPalette()
    p.setColor(QPalette.ColorRole.Window, c("bg"))
    p.setColor(QPalette.ColorRole.WindowText, c("text"))
    p.setColor(QPalette.ColorRole.Base, c("surface"))
    p.setColor(QPalette.ColorRole.AlternateBase, c("card_alt"))
    p.setColor(QPalette.ColorRole.Text, c("text"))
    p.setColor(QPalette.ColorRole.Button, c("surface"))
    p.setColor(QPalette.ColorRole.ButtonText, c("text"))
    p.setColor(QPalette.ColorRole.Highlight, c("selection"))
    p.setColor(QPalette.ColorRole.HighlightedText, c("accent_text"))
    p.setColor(QPalette.ColorRole.ToolTipBase, c("tooltip_bg"))
    p.setColor(QPalette.ColorRole.ToolTipText, c("tooltip_text"))
    p.setColor(QPalette.ColorRole.PlaceholderText, c("text_muted"))
    p.setColor(QPalette.ColorRole.Link, c("accent"))
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, c("text_disabled"))
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, c("text_disabled"))
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, c("text_disabled"))
    return p


def apply_theme(app: QApplication | None, mode: str = "system") -> str:
    """Install the stylesheet + palette for ``mode``; return the resolved mode.

    ``mode`` is ``config.theme.value`` in practice — one of
    ``{"system", "light", "dark"}``.
    """
    resolved = resolve_mode(app, str(mode or "system"))
    pal = palette_for(resolved)
    _state.update({"mode": resolved, "palette": pal, "app": app})
    if app is not None:
        app.setStyleSheet(build_qss(pal))
        app.setPalette(_qt_palette(pal))
    _ICON_CACHE.clear()
    _notify(pal)
    return resolved


# --------------------------------------------------------------------------- #
# Icons
# --------------------------------------------------------------------------- #

#: ``name -> SVG body`` on a 24×24 grid. ``{C}`` is substituted with the
#: current palette's icon colour so a theme switch re-renders them.
_ICONS: dict[str, str] = {
    "add": '<path d="M19 13h-6v6h-2v-6H5v-2h6V5h2v6h6v2z" fill="{C}"/>',
    "play": '<path d="M8 5v14l11-7z" fill="{C}"/>',
    "pause": '<path d="M6 19h4V5H6v14zm8-14v14h4V5h-4z" fill="{C}"/>',
    "delete": (
        '<path d="M6 19c0 1.1.9 2 2 2h8c1.1 0 2-.9 2-2V7H6v12z" fill="{C}"/>'
        '<path d="M19 4h-3.5l-1-1h-5l-1 1H5v2h14V4z" fill="{C}"/>'
    ),
    "retry": (
        '<path d="M17.65 6.35A7.96 7.96 0 0 0 12 4c-4.42 0-7.99 3.58-7.99 8s3.57 8 '
        '7.99 8c3.73 0 6.84-2.55 7.73-6h-2.08c-.82 2.33-3.04 4-5.65 4-3.31 0-6-2.69-6-6'
        's2.69-6 6-6c1.66 0 3.14.69 4.22 1.78L13 11h7V4l-2.35 2.35z" fill="{C}"/>'
    ),
    "folder": (
        '<path d="M10 4H4c-1.1 0-1.99.9-1.99 2L2 18c0 1.1.9 2 2 2h16c1.1 0 2-.9 '
        '2-2V8c0-1.1-.9-2-2-2h-8l-2-2z" fill="{C}"/>'
    ),
    "settings": (
        '<path d="M19.14 12.94c.04-.3.06-.61.06-.94s-.02-.64-.07-.94l2.03-1.58a.49.49 '
        '0 0 0 .12-.61l-1.92-3.32a.49.49 0 0 0-.59-.22l-2.39.96c-.5-.38-1.03-.7-1.62-.94'
        'l-.36-2.54a.48.48 0 0 0-.48-.41h-3.84c-.24 0-.43.17-.47.41l-.36 2.54c-.59.24-1.13.57'
        '-1.62.94l-2.39-.96a.49.49 0 0 0-.59.22L2.74 8.87a.48.48 0 0 0 .12.61l2.03 1.58c-.05.3'
        '-.09.63-.09.94s.02.64.07.94l-2.03 1.58a.49.49 0 0 0-.12.61l1.92 3.32c.12.22.37.29.59'
        '.22l2.39-.96c.5.38 1.03.7 1.62.94l.36 2.54c.05.24.24.41.48.41h3.84c.24 0 .44-.17.47'
        '-.41l.36-2.54c.59-.24 1.13-.56 1.62-.94l2.39.96c.22.08.47 0 .59-.22l1.92-3.32a.49.49 '
        '0 0 0-.12-.61l-2.01-1.58zM12 15.6A3.6 3.6 0 1 1 12 8.4a3.6 3.6 0 0 1 0 7.2z" fill="{C}"/>'
    ),
    "link": (
        '<path d="M3.9 12c0-1.71 1.39-3.1 3.1-3.1h4V7H7c-2.76 0-5 2.24-5 5s2.24 5 5 5h4v-1.9H7'
        'c-1.71 0-3.1-1.39-3.1-3.1zM8 13h8v-2H8v2zm9-6h-4v1.9h4c1.71 0 3.1 1.39 3.1 3.1s-1.39 '
        '3.1-3.1 3.1h-4V17h4c2.76 0 5-2.24 5-5s-2.24-5-5-5z" fill="{C}"/>'
    ),
    "close": '<path d="M19 6.41 17.59 5 12 10.59 6.41 5 5 6.41 10.59 12 5 17.59 6.41 19 12 13.41 17.59 19 19 17.59 13.41 12z" fill="{C}"/>',
    "minimize": '<path d="M19 13H5v-2h14v2z" fill="{C}"/>',
    "maximize": '<path d="M7 14H5v5h5v-2H7v-3zm-2-4h2V7h3V5H5v5zm12 7h-3v2h5v-5h-2v3zM14 5v2h3v3h2V5h-5z" fill="{C}"/>',
    "restore": '<path d="M4 8h11v11H4V8zm2 8h7v-7H6v7zm12-9h-4v2h2v5h2V7zM8 4v2H6v5H4V4h4z" fill="{C}"/>',
    "copy": (
        '<path d="M16 1H4c-1.1 0-2 .9-2 2v14h2V3h12V1zm3 4H8c-1.1 0-2 .9-2 2v14c0 1.1.9 2 2 '
        '2h11c1.1 0 2-.9 2-2V7c0-1.1-.9-2-2-2zm0 16H8V7h11v14z" fill="{C}"/>'
    ),
    "clipboard": (
        '<path d="M19 2h-4.18C14.4.84 13.3 0 12 0c-1.3 0-2.4.84-2.82 2H5c-1.1 0-2 .9-2 2v16c0 '
        '1.1.9 2 2 2h14c1.1 0 2-.9 2-2V4c0-1.1-.9-2-2-2zm-7 0c.55 0 1 .45 1 1s-.45 1-1 1-1-.45-1'
        '-1 .45-1 1-1zm7 18H5V4h2v3h10V4h2v16z" fill="{C}"/>'
    ),
    "check": '<path d="M9 16.17 4.83 12l-1.42 1.41L9 19 21 7l-1.41-1.41z" fill="{C}"/>',
    "warning": '<path d="M1 21h22L12 2 1 21zm12-3h-2v-2h2v2zm0-4h-2v-4h2v4z" fill="{C}"/>',
    "speed": (
        '<path d="M20.38 8.57l-1.23 1.85a8 8 0 0 1-.22 7.58H5.07A8 8 0 0 1 15.58 6.85l1.85-1.23'
        'A10 10 0 0 0 3.35 19a2 2 0 0 0 1.72 1h13.85a2 2 0 0 0 1.74-1 10 10 0 0 0-.27-10.44z" '
        'fill="none" stroke="{C}" stroke-width="1.7"/>'
        '<path d="M10.59 15.41a2 2 0 0 0 2.82 0l4.24-6.36-6.36 4.24a2 2 0 0 0 0 2.82z" fill="{C}"/>'
    ),
    "home": '<path d="M10 20v-6h4v6h5v-8h3L12 3 2 12h3v8z" fill="{C}"/>',
    "info": '<path d="M11 7h2v2h-2V7zm0 4h2v6h-2v-6zm1-9C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm0 18c-4.41 0-8-3.59-8-8s3.59-8 8-8 8 3.59 8 8-3.59 8-8 8z" fill="{C}"/>',
    "download": '<path d="M19 9h-4V3H9v6H5l7 7 7-7zM5 18v2h14v-2H5z" fill="{C}"/>',
    "app": (
        '<rect x="2" y="2" width="20" height="20" rx="5" fill="{C}"/>'
        '<path d="M12 6.6v7.2M8.4 10.4 12 14l3.6-3.6" stroke="#ffffff" stroke-width="1.9" '
        'fill="none" stroke-linecap="round" stroke-linejoin="round"/>'
    ),
    "menu": '<path d="M3 6h18v2H3zm0 5h18v2H3zm0 5h18v2H3z" fill="{C}"/>',
    "chevron": '<path d="M8.6 5.6 15 12l-6.4 6.4" fill="none" stroke="{C}" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/>',
}

_ICON_CACHE: dict[tuple[str, str], QIcon] = {}


def _render_svg(svg: str, size: int = 48) -> QPixmap:
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    try:
        from PySide6.QtSvg import QSvgRenderer

        renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
        if renderer.isValid():
            painter = QPainter(pixmap)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            renderer.render(painter, QRectF(0, 0, size, size))
            painter.end()
            return pixmap
    except Exception:  # noqa: BLE001 - QtSvg is optional at runtime
        pass
    # Last resort: Qt's SVG image plugin (same markup, no renderer API).
    try:
        alt = QPixmap()
        if alt.loadFromData(svg.encode("utf-8"), "SVG") and not alt.isNull():
            return alt.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio,
                              Qt.TransformationMode.SmoothTransformation)
    except Exception:  # noqa: BLE001
        pass
    return _draw_fallback(size)


def _draw_fallback(size: int) -> QPixmap:
    """Vector-free stand-in so a broken SVG plugin never yields a blank icon."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(current()["icon"]))
    pen.setWidthF(size * 0.1)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    margin = size * 0.25
    painter.drawEllipse(QRectF(margin, margin, size - 2 * margin, size - 2 * margin))
    painter.end()
    return pixmap


def icon(name: str, color: str | None = None, size: int = 48) -> QIcon:
    """Build a ``QIcon`` from the embedded SVG called ``name``.

    ``color`` defaults to the active palette's icon colour, which is what
    makes icons follow a light/dark switch. Unknown names degrade to the
    ``info`` glyph rather than raising: a missing icon must never take the
    window down.
    """
    body = _ICONS.get(name) or _ICONS["info"]
    tint = str(color) if color else current()["icon"]
    key = (name, tint)
    cached = _ICON_CACHE.get(key)
    if cached is not None:
        return cached
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="{size}" '
        f'height="{size}">{body.replace("{C}", tint)}</svg>'
    )
    built = QIcon(_render_svg(svg, size))
    _ICON_CACHE[key] = built
    return built


def app_font(point_size: int = 10, *, weight: int = QFont.Weight.Normal) -> QFont:
    """A font with sane fallbacks on Windows/macOS/Linux."""
    font = QFont()
    font.setFamilies(["Segoe UI Variable", "Segoe UI", "Noto Sans", "PingFang SC", "sans-serif"])
    font.setPointSize(point_size)
    font.setWeight(weight)
    return font
