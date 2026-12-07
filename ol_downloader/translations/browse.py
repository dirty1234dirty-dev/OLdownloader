"""The home page, the task cards and the shared components.

Owned by :mod:`ol_downloader.ui.pages.home`, :mod:`ol_downloader.ui.cards.task_card`
and :mod:`ol_downloader.ui.components`.

Each dict maps an i18n key to its text for that locale.
Keys are dotted and namespaced by surface, e.g. ``home.filter.all``.
``EN_US`` is mandatory; the other three are too — write real
translations, never ``TODO`` or an English copy.

What lives here and what does not:

* words that already exist in ``common``/``shell`` (``Downloads``,
  ``Add download``, ``{n} running``… ) are *not* redefined — the UI files
  read those keys directly;
* the detail-line tokens (``paused``… ) are lowercase on purpose: they sit
  inside a sentence, and ``tests/test_ui_headless.py`` pins the English
  wording of a paused card;
* toast sentences carry the whole sentence so a locale can move the
  ``{n}``/``{name}`` slot around;
* byte counts, speeds, ETAs and percentages are never here — they are
  international and ``human_bytes``/``human_eta``/``human_percent`` own them.
"""

from __future__ import annotations


EN_US: dict[str, str] = {
    # -- home page: header row, filters, empty states ----------------------- #
    "home.clear_completed": "Clear completed",
    "home.filter.all": "All",
    "home.filter.active": "Active",
    "home.url.placeholder": "Paste a link, e.g. https://…/video.mp4",
    "home.empty.first": (
        "<b>No downloads yet</b><br/>"
        "Paste a link above — the app resolves the title and size before "
        "it fetches a single byte."
    ),
    "home.empty.filtered": "<b>Nothing here</b><br/>No task matches the current filter.",
    # -- home toasts (translated at emit time; they never retranslate) ------ #
    "home.toast.added.one": "Added {n} download",
    "home.toast.added.other": "Added {n} downloads",
    "home.toast.finished": "Finished: {name}",
    "home.toast.failed": "Failed: {name}",
    "home.toast.cleared.one": "Cleared {n} completed task",
    "home.toast.cleared.other": "Cleared {n} completed tasks",
    # -- task card: action labels and the detail line ----------------------- #
    "card.start_resume": "Start / resume",
    "card.copy_link": "Copy link",
    "card.cancel_remove": "Cancel and remove",
    "card.detail.done": "done",
    "card.detail.paused": "paused",
    "card.detail.waiting": "waiting",
    "card.detail.failed": "download failed",
    # -- shared components -------------------------------------------------- #
    "component.url.placeholder": "Paste a link…",
}

ZH_CN: dict[str, str] = {
    "home.clear_completed": "清除已完成",
    "home.filter.all": "全部",
    "home.filter.active": "进行中",
    "home.url.placeholder": "粘贴链接，例如 https://…/video.mp4",
    "home.empty.first": (
        "<b>暂无下载任务</b><br/>"
        "在上方粘贴链接——应用会在传输任何数据之前，"
        "先解析出标题和大小。"
    ),
    "home.empty.filtered": "<b>这里没有内容</b><br/>没有符合当前筛选条件的任务。",
    "home.toast.added.one": "已添加 {n} 个下载",
    "home.toast.added.other": "已添加 {n} 个下载",
    "home.toast.finished": "已完成：{name}",
    "home.toast.failed": "失败：{name}",
    "home.toast.cleared.one": "已清除 {n} 个已完成任务",
    "home.toast.cleared.other": "已清除 {n} 个已完成任务",
    "card.start_resume": "开始 / 继续",
    "card.copy_link": "复制链接",
    "card.cancel_remove": "取消并移除",
    "card.detail.done": "完成",
    "card.detail.paused": "已暂停",
    "card.detail.waiting": "排队中",
    "card.detail.failed": "下载失败",
    "component.url.placeholder": "粘贴链接…",
}

ZH_TW: dict[str, str] = {
    "home.clear_completed": "清除已完成",
    "home.filter.all": "全部",
    "home.filter.active": "進行中",
    "home.url.placeholder": "貼上連結，例如 https://…/video.mp4",
    "home.empty.first": (
        "<b>尚未有下載項目</b><br/>"
        "在上方貼上連結——應用程式會在傳輸任何資料之前，"
        "先解析出標題和大小。"
    ),
    "home.empty.filtered": "<b>這裡沒有內容</b><br/>沒有符合目前篩選條件的任務。",
    "home.toast.added.one": "已新增 {n} 個下載",
    "home.toast.added.other": "已新增 {n} 個下載",
    "home.toast.finished": "已完成：{name}",
    "home.toast.failed": "失敗：{name}",
    "home.toast.cleared.one": "已清除 {n} 個已完成任務",
    "home.toast.cleared.other": "已清除 {n} 個已完成任務",
    "card.start_resume": "開始 / 繼續",
    "card.copy_link": "複製連結",
    "card.cancel_remove": "取消並移除",
    "card.detail.done": "完成",
    "card.detail.paused": "已暫停",
    "card.detail.waiting": "排隊中",
    "card.detail.failed": "下載失敗",
    "component.url.placeholder": "貼上連結…",
}

RU_RU: dict[str, str] = {
    "home.clear_completed": "Очистить завершённые",
    "home.filter.all": "Все",
    "home.filter.active": "Активные",
    "home.url.placeholder": "Вставьте ссылку, например https://…/video.mp4",
    "home.empty.first": (
        "<b>Загрузок пока нет</b><br/>"
        "Вставьте ссылку выше — приложение определит название и размер "
        "ещё до первого байта."
    ),
    "home.empty.filtered": "<b>Здесь пусто</b><br/>Ни одна задача не подходит под текущий фильтр.",
    # Russian keeps all four CLDR categories; i18n.trn picks by n.
    "home.toast.added.one": "Добавлена {n} загрузка",
    "home.toast.added.few": "Добавлено {n} загрузки",
    "home.toast.added.many": "Добавлено {n} загрузок",
    "home.toast.added.other": "Добавлено {n} загрузок",
    "home.toast.finished": "Завершено: {name}",
    "home.toast.failed": "Ошибка: {name}",
    "home.toast.cleared.one": "Удалена {n} завершённая задача",
    "home.toast.cleared.few": "Удалены {n} завершённые задачи",
    "home.toast.cleared.many": "Удалено {n} завершённых задач",
    "home.toast.cleared.other": "Удалено {n} завершённых задач",
    "card.start_resume": "Запустить / продолжить",
    "card.copy_link": "Скопировать ссылку",
    "card.cancel_remove": "Отменить и удалить",
    "card.detail.done": "завершено",
    "card.detail.paused": "на паузе",
    "card.detail.waiting": "в очереди",
    "card.detail.failed": "не удалось загрузить",
    "component.url.placeholder": "Вставьте ссылку…",
}
