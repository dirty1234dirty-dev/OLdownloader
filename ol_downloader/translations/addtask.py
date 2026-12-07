"""The parse-before-confirm add dialog and the about surfaces.

Owned by :mod:`ol_downloader.ui.dialogs.add_task`,
:mod:`ol_downloader.ui.dialogs.about` and :mod:`ol_downloader.ui.pages.about`.

Each dict maps an i18n key to its text for that locale.
Keys are dotted and namespaced by surface, e.g. ``home.filter.all``.
``EN_US`` is mandatory; the other three are too — write real
translations, never ``TODO`` or an English copy.

Shared words (``common.browse``, ``common.cancel``, ``common.add``,
``common.file``, ``common.title`` …) come from :mod:`.common`; this file only
adds what is unique to the two surfaces. The preview fields build their labels
from ``common.title`` / ``common.size`` / ``common.format`` / ``common.source``
through the ``addtask.field`` template, so a locale may restyle the separator
without re-defining the noun.
"""

from __future__ import annotations


EN_US: dict[str, str] = {
    # -- add dialog: chrome ----------------------------------------------- #
    "addtask.heading": "Add download",
    "addtask.batch_check": "Batch add (one URL per line)",
    "addtask.url_placeholder": "Paste a link, e.g. https://…/video.mp4",
    "addtask.batch_placeholder": "https://example.com/one.mp4\nhttps://example.com/two.mp4",
    "addtask.name_placeholder": "Optional file name",
    "addtask.folder_placeholder": "Download folder",
    "addtask.folder_default": "Use default folder",
    "addtask.choose_folder": "Choose download folder",
    # -- add dialog: parse preview ---------------------------------------- #
    "addtask.status.waiting": "Waiting for a link…",
    "addtask.status.parsing": "Parsing… {done}/{total} known",
    "addtask.status.parsed": "Parsed {done}/{total} link(s)",
    "addtask.status.parsed_failures": "Parsed {done}/{total} link(s) · {failed} failed",
    "addtask.status.resolved": "Resolved",
    "addtask.status.resolve_failed": "Could not resolve: {error}",
    "addtask.status.no_media": "no media information",
    "addtask.status.no_info": "No media information found",
    "addtask.field": "{label}: {value}",
    "addtask.batch_none": "No links yet",
    # -- add dialog: categories (the noun for File is ``common.file``) ----- #
    "addtask.category.video": "Video",
    "addtask.category.audio": "Audio",
    "addtask.category.image": "Image",
    "addtask.category.other": "Other",
    # -- add dialog: options card ----------------------------------------- #
    "addtask.options.title": "Options",
    "addtask.row.file_name": "File name",
    "addtask.row.file_name_hint": "Empty = derive from the link.",
    "addtask.row.quality": "Video quality",
    "addtask.row.quality_hint": (
        "Which rendition to fetch. Shown only when the link offers more than "
        "one; a video-only choice pulls the audio track and merges it."
    ),
    "addtask.row.audio": "Audio track",
    "addtask.row.audio_hint": (
        "Audio-only choice, for downloading a soundtrack without the video."
    ),
    "addtask.row.folder": "Folder",
    "addtask.row.threads": "Threads",
    "addtask.row.category": "Category",
    "addtask.row.headers": "Headers",
    # -- add dialog: header editor ---------------------------------------- #
    "addtask.headers.key": "Header",
    "addtask.headers.value": "Value",
    "addtask.header_add": "Add header",
    "addtask.header_del": "Remove selected",
    # -- about: identity --------------------------------------------------- #
    "about.window_title": "About Multi-Function Downloader",
    "about.version": "Version {version}",
    "about.tagline": "Cross-platform high-speed download manager",
    "about.description": (
        "Segmented multi-connection acceleration: the moment a download "
        "finishes, the file on disk <b>is</b> the final file — no stitching to "
        "wait for and no stray temp files left behind.<br/>"
        "Resume is supported and video plus audio are merged automatically; "
        "<b>YouTube parsing goes up to 8K (7680×4320)</b>. Works on desktop and "
        "Android, and the portable build needs no installation."
    ),
    "about.features_title": "Highlights",
    "about.feature.speed": "Multi-connection speed — smart segmentation fills your bandwidth",
    "about.feature.final": "Finished means final — zero merge, no temp fragments",
    "about.feature.resume": "Safe resume — a changed source re-downloads instead of corrupting",
    "about.feature.balance": "Smart load balancing — slow ranges are split again on the fly",
    "about.feature.stream": "Streams and playlists — pick a quality, video and audio merge",
    "about.feature.youtube": "YouTube up to 8K — full quality list, auto-muxed to one file",
    "about.feature.extension": "Browser extension — send page links straight to the app",
    "about.feature.languages": "Four languages — 繁體中文 / 简体中文 / English / Русский",
    "about.website": 'Product page: <a href="{url}">oldl.olithm.eu.cc</a>',
    "about.store": 'Buy a card key: <a href="{url}">olithm.eu.cc</a>',
    "about.about_site": 'Company overview: <a href="{url}">about.olithm.eu.cc</a>',
}

ZH_CN: dict[str, str] = {
    "addtask.heading": "添加下载",
    "addtask.batch_check": "批量添加（每行一个链接）",
    "addtask.url_placeholder": "粘贴链接，例如 https://…/video.mp4",
    "addtask.batch_placeholder": "https://example.com/one.mp4\nhttps://example.com/two.mp4",
    "addtask.name_placeholder": "可选的文件名",
    "addtask.folder_placeholder": "下载文件夹",
    "addtask.folder_default": "使用默认文件夹",
    "addtask.choose_folder": "选择下载文件夹",
    "addtask.status.waiting": "等待粘贴链接…",
    "addtask.status.parsing": "正在解析… 已知 {done}/{total}",
    "addtask.status.parsed": "已解析 {done}/{total} 个链接",
    "addtask.status.parsed_failures": "已解析 {done}/{total} 个链接 · {failed} 个失败",
    "addtask.status.resolved": "解析成功",
    "addtask.status.resolve_failed": "无法解析：{error}",
    "addtask.status.no_media": "无媒体信息",
    "addtask.status.no_info": "未找到媒体信息",
    "addtask.field": "{label}：{value}",
    "addtask.batch_none": "尚未检测到链接",
    "addtask.category.video": "视频",
    "addtask.category.audio": "音频",
    "addtask.category.image": "图片",
    "addtask.category.other": "其他",
    "addtask.options.title": "选项",
    "addtask.row.file_name": "文件名",
    "addtask.row.file_name_hint": "留空则从链接推导。",
    "addtask.row.quality": "视频画质",
    "addtask.row.quality_hint": "选择要下载的画质。仅在链接提供多个画质时显示；纯视频选项会自动带上音轨并合并。",
    "addtask.row.audio": "音轨",
    "addtask.row.audio_hint": "仅音频选项，用于只下载声音、不要画面。",
    "addtask.row.folder": "文件夹",
    "addtask.row.threads": "线程数",
    "addtask.row.category": "类别",
    "addtask.row.headers": "请求头",
    "addtask.headers.key": "字段",
    "addtask.headers.value": "值",
    "addtask.header_add": "添加请求头",
    "addtask.header_del": "删除所选",
    "about.window_title": "关于 Multi-Function Downloader",
    "about.version": "版本 {version}",
    "about.tagline": "跨平台高速下载管理器",
    "about.description": (
        "分段多连接加速：下载完成的那一刻，磁盘上的文件<b>就是</b>最终文件——"
        "无需等待拼接，也不会留下零散临时文件。<br/>"
        "支持断点续传，视频与音频自动合并；"
        "<b>YouTube 解析最高可选 8K（7680×4320）</b>。"
        "桌面与 Android 皆可使用，便携版免安装。"
    ),
    "about.features_title": "功能亮点",
    "about.feature.speed": "多连接高速——智能分段，自动吃满带宽",
    "about.feature.final": "完成即最终文件——零合并、无临时碎片",
    "about.feature.resume": "安全续传——源文件变动会自动重新下载，不会写出损坏文件",
    "about.feature.balance": "智能负载均衡——较慢的分段实时再切细，保持稳定",
    "about.feature.stream": "串流与播放列表——可选画质，视频与音频自动合并",
    "about.feature.youtube": "YouTube 最高 8K——完整画质清单，自动合成单一文件",
    "about.feature.extension": "浏览器扩展——一键把网页链接送进下载器",
    "about.feature.languages": "四种语言——繁體中文 / 简体中文 / English / Русский",
    "about.website": '产品页面：<a href="{url}">oldl.olithm.eu.cc</a>',
    "about.store": '购买授权卡号：<a href="{url}">olithm.eu.cc</a>',
    "about.about_site": '公司总览：<a href="{url}">about.olithm.eu.cc</a>',
}

ZH_TW: dict[str, str] = {
    "addtask.heading": "新增下載",
    "addtask.batch_check": "批次新增（每行一個連結）",
    "addtask.url_placeholder": "貼上連結，例如 https://…/video.mp4",
    "addtask.batch_placeholder": "https://example.com/one.mp4\nhttps://example.com/two.mp4",
    "addtask.name_placeholder": "選填的檔案名稱",
    "addtask.folder_placeholder": "下載資料夾",
    "addtask.folder_default": "使用預設資料夾",
    "addtask.choose_folder": "選擇下載資料夾",
    "addtask.status.waiting": "等待貼上連結…",
    "addtask.status.parsing": "正在解析… 已知 {done}/{total}",
    "addtask.status.parsed": "已解析 {done}/{total} 個連結",
    "addtask.status.parsed_failures": "已解析 {done}/{total} 個連結 · {failed} 個失敗",
    "addtask.status.resolved": "解析成功",
    "addtask.status.resolve_failed": "無法解析：{error}",
    "addtask.status.no_media": "無媒體資訊",
    "addtask.status.no_info": "未找到媒體資訊",
    "addtask.field": "{label}：{value}",
    "addtask.batch_none": "尚未偵測到連結",
    "addtask.category.video": "影片",
    "addtask.category.audio": "音訊",
    "addtask.category.image": "圖片",
    "addtask.category.other": "其他",
    "addtask.options.title": "選項",
    "addtask.row.file_name": "檔案名稱",
    "addtask.row.file_name_hint": "留空則從連結推導。",
    "addtask.row.quality": "影片畫質",
    "addtask.row.quality_hint": "選擇要下載的畫質。僅在連結提供多種畫質時顯示；純視訊選項會自動帶上音軌並合併。",
    "addtask.row.audio": "音軌",
    "addtask.row.audio_hint": "僅音訊選項，用於只下載聲音、不要畫面。",
    "addtask.row.folder": "資料夾",
    "addtask.row.threads": "執行緒數",
    "addtask.row.category": "類別",
    "addtask.row.headers": "請求標頭",
    "addtask.headers.key": "欄位",
    "addtask.headers.value": "值",
    "addtask.header_add": "新增請求標頭",
    "addtask.header_del": "刪除選取",
    "about.window_title": "關於 Multi-Function Downloader",
    "about.version": "版本 {version}",
    "about.tagline": "跨平台高速下載管理器",
    "about.description": (
        "分段多連線加速：下載完成的那一刻，磁碟上的檔案<b>就是</b>最終檔——"
        "不用等待拼接，也不會留下零散暫存檔。<br/>"
        "支援續傳，影片與音訊自動合併；"
        "<b>YouTube 解析最高可選 8K（7680×4320）</b>。"
        "桌面與 Android 都好用，可攜版免安裝。"
    ),
    "about.features_title": "功能亮點",
    "about.feature.speed": "多連線高速——智慧分段，自動吃滿頻寬",
    "about.feature.final": "完成即最終檔——零合併、無暫存碎片",
    "about.feature.resume": "安全續傳——來源檔案變動會自動重新下載，不會寫出毀損檔",
    "about.feature.balance": "智慧負載平衡——較慢的區段即時再切細，維持穩定高速",
    "about.feature.stream": "串流與清單——可選畫質，影片與音訊自動合併成單一檔案",
    "about.feature.youtube": "YouTube 最高 8K——完整畫質清單，自動合成單一檔案",
    "about.feature.extension": "瀏覽器擴充——一鍵把網頁連結送進下載器",
    "about.feature.languages": "四種語言——繁體中文 / 简体中文 / English / Русский",
    "about.website": '產品頁面：<a href="{url}">oldl.olithm.eu.cc</a>',
    "about.store": '購買授權卡號：<a href="{url}">olithm.eu.cc</a>',
    "about.about_site": '公司總覽：<a href="{url}">about.olithm.eu.cc</a>',
}

RU_RU: dict[str, str] = {
    "addtask.heading": "Добавить загрузку",
    "addtask.batch_check": "Массовое добавление (по одной ссылке в строке)",
    "addtask.url_placeholder": "Вставьте ссылку, например https://…/video.mp4",
    "addtask.batch_placeholder": "https://example.com/one.mp4\nhttps://example.com/two.mp4",
    "addtask.name_placeholder": "Необязательное имя файла",
    "addtask.folder_placeholder": "Папка для загрузок",
    "addtask.folder_default": "Использовать папку по умолчанию",
    "addtask.choose_folder": "Выберите папку для загрузок",
    "addtask.status.waiting": "Ожидание ссылки…",
    "addtask.status.parsing": "Разбор… известно {done}/{total}",
    "addtask.status.parsed": "Разобрано {done}/{total} ссылок",
    "addtask.status.parsed_failures": "Разобрано {done}/{total} ссылок · не удалось: {failed}",
    "addtask.status.resolved": "Ссылка разобрана",
    "addtask.status.resolve_failed": "Не удалось разобрать ссылку: {error}",
    "addtask.status.no_media": "медиаинформация не найдена",
    "addtask.status.no_info": "Медиаинформация не найдена",
    "addtask.field": "{label}: {value}",
    "addtask.batch_none": "Ссылок пока нет",
    "addtask.category.video": "Видео",
    "addtask.category.audio": "Аудио",
    "addtask.category.image": "Изображение",
    "addtask.category.other": "Прочее",
    "addtask.options.title": "Параметры",
    "addtask.row.file_name": "Имя файла",
    "addtask.row.file_name_hint": "Оставьте пустым — имя возьмётся из ссылки.",
    "addtask.row.quality": "Качество видео",
    "addtask.row.quality_hint": "Какую версию скачивать. Показывается, только если ссылка предлагает несколько; версия без звука скачает дорожку и склеит её.",
    "addtask.row.audio": "Аудиодорожка",
    "addtask.row.audio_hint": "Только звук — скачать дорожку без видео.",
    "addtask.row.folder": "Папка",
    "addtask.row.threads": "Потоки",
    "addtask.row.category": "Категория",
    "addtask.row.headers": "Заголовки",
    "addtask.headers.key": "Заголовок",
    "addtask.headers.value": "Значение",
    "addtask.header_add": "Добавить заголовок",
    "addtask.header_del": "Удалить выбранные",
    "about.window_title": "О программе Multi-Function Downloader",
    "about.version": "Версия {version}",
    "about.tagline": "Кроссплатформенный менеджер быстрых загрузок",
    "about.description": (
        "Сегментированное ускорение по нескольким соединениям: в момент "
        "завершения файл на диске <b>и есть</b> итоговый — не нужно ждать "
        "склейки и не остаётся временных фрагментов.<br/>"
        "Есть докачка, видео и аудио объединяются автоматически; "
        "<b>разбор YouTube — до 8K (7680×4320)</b>. Работает на компьютере и "
        "Android, портативная сборка не требует установки."
    ),
    "about.features_title": "Возможности",
    "about.feature.speed": "Скорость на нескольких соединениях — умная нарезка заполняет канал",
    "about.feature.final": "Готово значит итог — без склейки и временных файлов",
    "about.feature.resume": "Безопасная докачка — изменившийся источник скачивается заново",
    "about.feature.balance": "Умная балансировка — медленные участки дробятся на лету",
    "about.feature.stream": "Потоки и плейлисты — выбор качества, видео и аудио объединяются",
    "about.feature.youtube": "YouTube до 8K — полный список качеств, автосклейка в один файл",
    "about.feature.extension": "Расширение браузера — ссылки со страницы сразу в приложение",
    "about.feature.languages": "Четыре языка — 繁體中文 / 简体中文 / English / Русский",
    "about.website": 'Страница продукта: <a href="{url}">oldl.olithm.eu.cc</a>',
    "about.store": 'Купить ключ-карту: <a href="{url}">olithm.eu.cc</a>',
    "about.about_site": 'О компании: <a href="{url}">about.olithm.eu.cc</a>',
}
