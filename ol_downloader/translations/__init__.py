"""Message catalogues.

Each module in this package owns one slice of the UI and declares the same
four dicts — ``EN_US`` is the source of truth (the strings that used to be
hardcoded), the others are translations::

    EN_US = {"home.title": "Downloads"}
    ZH_CN = {"home.title": "下载"}
    ZH_TW = {"home.title": "下載"}
    RU_RU = {"home.title": "Загрузки"}

:func:`ol_downloader.i18n.tr` reads the merge produced here. Keeping the
slices in separate files lets each slice be written and reviewed on its own
without two people editing one giant dict.

Layout:

* ``common``  — cross-cutting words (button verbs, status names)
* ``shell``   — the frameless window: title bar, nav rail, status strip
* ``settings``— the settings page/dialog and its sections
* ``addtask`` — the add-download dialog, about dialog/page
* ``browse``  — home page, task cards, shared components
* ``license`` — card-key activation dialog and the locked state
"""

from __future__ import annotations

from . import addtask, browse, common, license, settings, shell

__all__ = ["MESSAGES", "MODULES"]

#: locale tag -> {key: text}, already merged across every module.
MODULES = (common, shell, settings, addtask, browse, license)


#: locale tag -> the module attribute that carries it.
_ATTR = {"en_US": "EN_US", "zh_CN": "ZH_CN", "zh_TW": "ZH_TW", "ru_RU": "RU_RU"}


def _merge() -> dict[str, dict[str, str]]:
    merged: dict[str, dict[str, str]] = {tag: {} for tag in _ATTR}
    for module in MODULES:
        for tag, attr in _ATTR.items():
            part = getattr(module, attr, None)
            if not isinstance(part, dict):
                continue
            merged[tag].update(part)
    return merged


MESSAGES: dict[str, dict[str, str]] = _merge()
