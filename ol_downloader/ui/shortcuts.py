"""Keyboard shortcuts: the one file that declares every accelerator.

It holds two things and nothing else — the binding table, so a reviewer can
read off every shortcut without walking the shell, and the tooltip helper
that makes them discoverable in the first place.

The sequences are deliberately **not** translation keys. ``Ctrl+N`` is what
the user's keyboard is labelled, in every locale: Russian would otherwise
promise a Cyrillic letter that no accelerator map contains, and the shortcut
would silently do nothing. Only the surrounding words are translated.
"""

from __future__ import annotations

from typing import Iterable

__all__ = ["SHORTCUTS", "SHORTCUT_HINTS", "hinted", "sequences_for"]

#: ``(sequence, hint key, method name on ``MainWindow``)``. Read top to
#: bottom: the hint key is what appears in the tooltip, so two bindings that
#: share a key ("settings" on both ``Ctrl+2`` and ``Ctrl+,``) are reported
#: together rather than as two unrelated hints.
SHORTCUTS: tuple[tuple[str, str, str], ...] = (
    ("Ctrl+N", "add", "add_from_title"),
    ("Ctrl+1", "home", "goto_home"),
    ("Ctrl+2", "settings", "goto_settings"),
    ("Ctrl+,", "settings", "goto_settings"),
    ("Ctrl+3", "about", "goto_about"),
    ("F1", "about", "goto_about"),
    ("Ctrl+Q", "quit", "close"),
    ("Ctrl+L", "focus_url", "focus_url_bar"),
    ("Ctrl+Shift+C", "clear_completed", "clear_completed"),
)

#: ``hint key -> sequences as shown in a tooltip``.
SHORTCUT_HINTS: dict[str, str] = {}
for _sequence, _hint_key, _target in SHORTCUTS:
    existing = SHORTCUT_HINTS.get(_hint_key)
    SHORTCUT_HINTS[_hint_key] = (
        f"{existing}, {_sequence}" if existing else _sequence
    )
del _sequence, _hint_key, _target


def hinted(text: str, hint_key: str) -> str:
    """Append ``  (Ctrl+N)`` to ``text`` when ``hint_key`` has a sequence."""
    sequence = SHORTCUT_HINTS.get(hint_key)
    return f"{text}  ({sequence})" if sequence else text


def sequences_for(hint_keys: Iterable[str]) -> list[str]:
    """Sequences for each key, for tests and any future shortcut sheet."""
    return [SHORTCUT_HINTS[key] for key in hint_keys if key in SHORTCUT_HINTS]
