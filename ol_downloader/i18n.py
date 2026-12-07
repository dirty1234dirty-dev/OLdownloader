"""Runtime localisation for the Multi-Function Downloader GUI.

Why this exists
---------------
``DownloadConfig.language`` has been a setting since v1, but nothing read it —
every widget was built from a hardcoded English literal, so the Language combo
did nothing. This module is the missing piece.

Design
------
Catalogues are plain Python dicts (``ol_downloader/translations/*``), not
``.po``/``.qm`` files, because:

* PyInstaller bundles them with no data-file plumbing and no importer hook;
* the compiler is the interpreter — a missing key is a test failure, not a
  runtime ``??`` in the UI;
* contributors can add a language by copying a file.

Resolution order for :func:`tr`: current catalogue → ``en_US`` catalogue → the
key itself. The English catalogue is the *source of truth* (the strings that
were in the code), so falling back is never lossy.

Switching locale fires :data:`changed`; widgets re-apply their text in a
``retranslate()`` method rather than being rebuilt, so a live switch keeps
scroll position, focus and the user's in-progress edits.
"""

from __future__ import annotations

import locale as _syslocale
import os
from typing import Any, Callable

from .core.signal import Signal
from .translations import MESSAGES

__all__ = [
    "DEFAULT_LOCALE",
    "LANG_NAMES",
    "LOCALES",
    "changed",
    "bind_config",
    "catalog",
    "get_locale",
    "locale_name",
    "resolve",
    "set_locale",
    "tr",
    "trn",
    "untranslated",
]

#: Locales the app ships, in menu order. Matches ``DownloadConfig.language``.
LOCALES: tuple[str, ...] = ("en_US", "zh_CN", "zh_TW", "ru_RU")

#: Used for unknown/unsupported settings values and as the fallback tier.
DEFAULT_LOCALE = "en_US"

#: Native names for the Language combo — never translated, that is the point.
LANG_NAMES: dict[str, str] = {
    "en_US": "English",
    "zh_CN": "简体中文",
    "zh_TW": "繁體中文",
    "ru_RU": "Русский",
}

#: Fired after the active locale changes. Slots must re-read :func:`tr`.
class _SignalHost:
    """Module-level owner so the ``Signal`` descriptor has an instance.

    ``Signal`` is a descriptor: accessed on a *class* it hands back the
    descriptor itself, not a connectable signal. Resolving it once through a
    throwaway instance is what gives the module a real ``changed`` to connect
    to.
    """

    changed = Signal()


changed = _SignalHost().changed


_current: str = DEFAULT_LOCALE
#: locale -> merged (English base + local override) key/value map.
_catalogs: dict[str, dict[str, str]] = {}
#: The config object :func:`bind_config` is already listening to.
_bound_to: Any = None


# --------------------------------------------------------------------------- #
# Catalogue loading
# --------------------------------------------------------------------------- #


def _build_catalogs() -> dict[str, dict[str, str]]:
    """Merge every translation module into one flat map per locale.

    English is loaded first so a partial translation never produces a missing
    key — ``tr`` can therefore never raise or return ``None``.
    """
    built: dict[str, dict[str, str]] = {tag: dict(MESSAGES.get(DEFAULT_LOCALE, {})) for tag in LOCALES}
    for tag in LOCALES:
        local = MESSAGES.get(tag) or {}
        built[tag].update(local)
    # A locale that forgot a key keeps the English text.
    for tag in LOCALES:
        built[tag] = {**built[DEFAULT_LOCALE], **built[tag]}
    return built


def catalog(tag: str | None = None) -> dict[str, str]:
    """Read-only view of the resolved catalogue for ``tag`` (default: current)."""
    if not _catalogs:
        _catalogs.update(_build_catalogs())
    return _catalogs.get(tag or _current, _catalogs[DEFAULT_LOCALE])


# --------------------------------------------------------------------------- #
# Locale selection
# --------------------------------------------------------------------------- #


def _normalise(tag: str | None) -> str | None:
    """Map a POSIX/Windows locale string onto one of :data:`LOCALES`."""
    if not tag:
        return None
    tag = tag.replace("-", "_").split(".")[0].split("@")[0]
    if not tag or tag.lower() in ("c", "posix"):
        return None
    low = tag.lower()
    if low.startswith("zh"):
        if low in ("zh_tw", "zh_hk", "zh_mo", "zh_hant"):
            return "zh_TW"
        return "zh_CN"
    if low.startswith("ru"):
        return "ru_RU"
    if low.startswith("en"):
        return "en_US"
    return None


def _detect_system() -> str:
    """Best-effort system language; never raises (it runs at import time)."""
    try:
        tag = _syslocale.getlocale()[0]
    except Exception:  # noqa: BLE001 - getlocale is best-effort on Windows
        tag = None
    if not tag:
        for var in ("LC_ALL", "LC_MESSAGES", "LANGUAGE", "LANG"):
            value = os.environ.get(var)
            if value:
                tag = value
                break
    return _normalise(tag) or DEFAULT_LOCALE


def resolve(value: Any, system: str | None = None) -> str:
    """Turn a ``config.language`` value into a concrete locale tag.

    ``auto`` (and anything unrecognised, including a value written by an older
    build) asks the OS; an explicit tag is used verbatim if we ship it.
    """
    tag = _normalise(str(value)) if value else None
    if tag is not None and tag in LOCALES:
        return tag
    if value in LOCALES:  # already canonical, e.g. "en_US" passed as-is
        return str(value)
    if tag is not None:  # e.g. "fr_FR" normalises to nothing → system
        return tag
    return _normalise(system) or _detect_system()


def set_locale(tag: str) -> str:
    """Activate ``tag``. Returns the locale actually selected.

    Idempotent: re-selecting the active locale does not emit :data:`changed`,
    so a settings widget reflecting its own write cannot loop.
    """
    global _current
    if not _catalogs:
        _catalogs.update(_build_catalogs())
    wanted = tag if tag in LOCALES else resolve(tag)
    if wanted == _current:
        return _current
    _current = wanted
    changed.emit()
    return _current


def get_locale() -> str:
    """The active locale tag."""
    return _current


def locale_name(tag: str) -> str:
    """Native display name — the combo shows these untranslated."""
    return LANG_NAMES.get(tag, tag)


# --------------------------------------------------------------------------- #
# Lookup
# --------------------------------------------------------------------------- #


def tr(key: str, /, **fmt: Any) -> str:
    """Translate ``key``, then ``str.format(**fmt)``.

    Returns the key itself when nothing knows it: a visible oddity in a dev
    build beats a crash in a release, and :func:`untranslated` makes it a test
    failure anyway.
    """
    table = catalog()
    text = table.get(key)
    if text is None:
        text = catalog(DEFAULT_LOCALE).get(key)
    if text is None:
        return key
    if not fmt:
        return text
    try:
        return text.format(**fmt)
    except (KeyError, IndexError, ValueError):
        return text


def _plural_form(n: int) -> str:
    """CLDR-style plural category for the active locale.

    English keeps the classical one/other split; Russian needs the full
    one/few/many set (``1 ссылка``, ``2 ссылки``, ``5 ссылок``); Chinese has
    no plural morphology at all, so ``other`` always wins.
    """
    locale_tag = _current
    if locale_tag == "ru_RU":
        n10, n100 = abs(n) % 10, abs(n) % 100
        if n10 == 1 and n100 != 11:
            return "one"
        if n10 in (2, 3, 4) and n100 not in (12, 13, 14):
            return "few"
        return "many"
    if locale_tag == "en_US":
        return "one" if abs(n) == 1 else "other"
    return "other"


def trn(key: str, n: int, /, **fmt: Any) -> str:
    """Plural-aware :func:`tr`.

    Looks for ``<key>.<category>``, then ``<key>.other``, then ``<key>``.
    ``n`` is always available to the format string as ``{n}``.
    """
    form = _plural_form(n)
    for candidate in (f"{key}.{form}", f"{key}.other", key):
        table = catalog()
        if candidate in table or candidate in catalog(DEFAULT_LOCALE):
            return tr(candidate, n=n, **fmt)
    return key


def untranslated() -> set[str]:
    """Keys the active locale is missing — asserted empty by the test suite."""
    base = catalog(DEFAULT_LOCALE)
    here = _catalogs.get(_current, {})
    return {k for k in base if k not in here}


# --------------------------------------------------------------------------- #
# Config plumbing
# --------------------------------------------------------------------------- #


def bind_config(cfg: Any) -> None:
    """Apply ``cfg.language`` now and follow every later write.

    Called once from :func:`ol_downloader.ui.app.run_app`. Kept out of the
    module body so importing :mod:`ol_downloader.i18n` (the CLI, the tests)
    does not drag the config singleton in.

    Idempotent: a second call re-applies the value but does not stack another
    listener (a doubled listener would call ``set_locale`` twice, and the
    second call is where the no-op check lives).
    """
    global _bound_to
    set_locale(resolve(cfg.get("language")))
    if _bound_to is cfg:
        return
    _bound_to = cfg
    handler: Callable[[str, Any], None] = lambda key, value: (
        set_locale(resolve(value)) if key == "language" else None
    )
    cfg.changed.connect(handler)
