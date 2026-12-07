"""Settings surfaces: the section cards, the dialog and the page.

Owned by :mod:`ol_downloader.ui.dialogs.settings_sections`,
:mod:`ol_downloader.ui.dialogs.settings` and :mod:`ol_downloader.ui.pages.settings`.

Each dict maps an i18n key to its text for that locale.
Keys are dotted and namespaced by surface, e.g. ``home.filter.all``.
``EN_US`` is mandatory; the other three are too — write real
translations, never placeholder markers or an English copy.

Reused from ``common`` (never redefined here): ``common.browse``,
``common.close``, ``unit.connections``, ``unit.seconds``.
"""

from __future__ import annotations

EN_US = {
    # -- shells ------------------------------------------------------------- #
    "settings.title": "Settings",
    "settings.page.subtitle": (
        "Changes apply immediately and are written to disk; running "
        "tasks keep the options snapshot they started with."
    ),
    # -- downloads ---------------------------------------------------------- #
    "settings.downloads.title": "Downloads",
    "settings.downloads.subtitle": "How many transfers run at once.",
    "settings.downloads.concurrent": "Concurrent downloads",
    "settings.downloads.concurrent.hint": "Tasks beyond this wait in the queue.",
    "settings.downloads.connections": "Connections per task",
    "settings.downloads.connections.hint": "Parallel ranges inside one HTTP download.",
    "settings.downloads.retries": "Retries",
    "settings.downloads.retries.hint": "Attempts before a connection is failed.",
    "settings.downloads.chunk_size": "Read buffer per connection",
    "settings.downloads.chunk_size.hint": "Bigger buffers mean fewer syscalls; smaller ones react faster.",
    "settings.downloads.auto_start": "Start new tasks immediately",
    "settings.downloads.resume": "Resume interrupted downloads",
    "settings.downloads.resume.hint": "Reuse the .oldl record left by an interrupted run.",
    # -- network ------------------------------------------------------------ #
    "settings.network.title": "Network",
    "settings.network.user_agent": "User agent",
    "settings.network.proxy": "Proxy",
    "settings.network.proxy.placeholder": "http://host:port  (empty = no proxy)",
    "settings.network.referer": "Referer",
    "settings.network.timeout": "Request timeout",
    "settings.network.verify_tls": "Verify TLS certificates",
    "settings.network.speed_limit": "Speed limit",
    "settings.network.speed_limit.hint": "0 = unlimited.",
    # -- output ------------------------------------------------------------- #
    "settings.output.title": "Output",
    "settings.output.folder": "Download folder",
    "settings.output.folder.hint": (
        "Leave empty (or tick the box) to use the system Downloads folder."
    ),
    "settings.output.use_default": "Use default folder",
    "settings.output.template": "File name template",
    "settings.output.template.hint": "Placeholders: {title} {ext} {id} {index} {date}.",
    "settings.output.conflict": "If the file exists",
    "settings.output.conflict.keep": "Keep both (append 1)",
    "settings.output.conflict.overwrite": "Overwrite",
    "settings.output.conflict.ask": "Ask each time",
    "settings.output.folder_dialog": "Choose download folder",
    "settings.output.category": "Group files into folders by type",
    "settings.output.keep_time": "Preserve the source file's timestamp",
    # -- behaviour ---------------------------------------------------------- #
    "settings.behaviour.title": "Behaviour",
    "settings.behaviour.close_mode": "On close",
    "settings.behaviour.close_mode.ask": "Ask each time",
    "settings.behaviour.close_mode.background": "Run in the background",
    "settings.behaviour.close_mode.quit": "Quit completely",
    "settings.behaviour.notify": "Notify when a download finishes",
    "settings.behaviour.sound": "Play a sound when a download finishes",
    "settings.behaviour.start_minimized": "Start minimized",
    # -- appearance --------------------------------------------------------- #
    "settings.appearance.title": "Appearance",
    "settings.appearance.theme": "Theme",
    "settings.appearance.theme.hint": "Applies immediately.",
    "settings.appearance.language": "Language",
    "settings.theme.system": "Follow system",
    "settings.theme.light": "Light",
    "settings.theme.dark": "Dark",
    "settings.language.auto": "Auto",
    # -- external tools ----------------------------------------------------- #
    "settings.tools.title": "External tools",
    "settings.tools.subtitle": "Optional helpers. OLdownloader works without them.",
    "settings.tools.ffmpeg": "ffmpeg",
    "settings.tools.ffmpeg.hint": "Which ffmpeg to use for merging a video-only stream with its audio. Leave empty to use the one bundled with the app.",
    "settings.tools.locate_ffmpeg": "Locate ffmpeg",
    # -- browser ------------------------------------------------------------ #
    "settings.browser.title": "Browser",
    "settings.browser.subtitle": (
        "Let the OLdownloader extension and the web console drive this app."
    ),
    "settings.browser.enabled": "Enable local bridge",
    "settings.browser.enabled.hint": (
        "Listens on 127.0.0.1 only, so nothing outside this computer can reach it."
    ),
    "settings.browser.port": "Port",
    "settings.browser.port.hint": (
        "If it is taken the bridge moves up to the next 24 ports."
    ),
    "settings.browser.code": "Pairing code",
    "settings.browser.code.hint": (
        "Six digits the extension types once; the token is remembered after that."
    ),
    "settings.browser.code.copy": "Copy",
    "settings.browser.console": "Web console",
    "settings.browser.console.hint": (
        "The same queue, progress and controls, in a browser tab."
    ),
    "settings.browser.open": "Open console",
    "settings.browser.extension": "Open extension folder",
    "settings.browser.export": "Export extension...",
    "settings.browser.export.dialog": "Choose where to save the extension copy",
    "settings.browser.export.done": "Extension copied to:\n{path}",
    "settings.browser.export.failed": "Could not export the extension: {error}",
    "settings.browser.install": (
        "Load extension/chrome as an unpacked extension; Edge uses the same "
        "folder. It finds this app on its own."
    ),
    "settings.browser.status.disabled": "The bridge is off.",
    "settings.browser.status.starting": "Starting the local bridge...",
    "settings.browser.status.running": "Listening on {url}.",
    "settings.browser.status.failed": "Could not start: {error}",
    "settings.browser.install.button": "Install extension…",
    "settings.browser.install.title": "Install the browser extension",
    "settings.browser.install.intro": (
        "The extension is already inside this app, so there is nothing to download. "
        "Copy it to a permanent folder, then load that folder in your browser."
    ),
    "settings.browser.install.steps": "Then:",
    "settings.browser.install.step1": "Open {url} in Chrome or Edge.",
    "settings.browser.install.step2": "Turn on Developer mode.",
    "settings.browser.install.step3": "Click Load unpacked and choose the folder shown above.",
    "settings.browser.install.step4": "Open the extension popup and press Connect.",
    "settings.browser.install.note": (
        "Chrome and Edge use the same folder. The extension finds this app on its own."
    ),
    "settings.browser.install.copy": "Copy extension",
    "settings.browser.install.open": "Open extensions page",
    "settings.browser.install.no_browser": (
        "Could not open the browser. Type chrome://extensions yourself."
    ),


    "settings.license.title": "License",
    "settings.license.subtitle": (
        "Card-key activation. Downloads are disabled until a valid key is bound "
        "to this device."
    ),
    "settings.license.status": "Status",
    "settings.license.line": "{state} · {product} · devices {devices} · {message}",
    "settings.license.active": "Active",
    "settings.license.locked": "Locked",
    "settings.license.unknown": "Checking…",
    "settings.license.off": "Licensing is disabled for this build.",
    "settings.license.reactivate": "Enter / change card key",
    "settings.license.enabled": "Enforce card-key licensing",
    "settings.license.enabled.hint": (
        "Off in a source checkout so development needs no server; a packaged "
        "build keeps it on."
    ),
}

ZH_CN = {
    "settings.title": "设置",
    "settings.page.subtitle": (
        "更改会立即生效并写入磁盘；正在运行的任务仍使用启动时的选项快照。"
    ),
    "settings.downloads.title": "下载",
    "settings.downloads.subtitle": "同时运行的传输数量。",
    "settings.downloads.concurrent": "并发下载数",
    "settings.downloads.concurrent.hint": "超出的任务将在队列中等待。",
    "settings.downloads.connections": "每个任务的连接数",
    "settings.downloads.connections.hint": "单次 HTTP 下载内部的并行分块。",
    "settings.downloads.retries": "重试次数",
    "settings.downloads.retries.hint": "连接判定为失败前的尝试次数。",
    "settings.downloads.chunk_size": "每个连接的读取缓冲区",
    "settings.downloads.chunk_size.hint": "缓冲区越大系统调用越少,越小则响应更快。",
    "settings.downloads.auto_start": "立即启动新任务",
    "settings.downloads.resume": "续传中断的下载",
    "settings.downloads.resume.hint": "续传上次中断留下的 .oldl 记录。",
    "settings.network.title": "网络",
    "settings.network.user_agent": "User-Agent",
    "settings.network.proxy": "代理服务器",
    "settings.network.proxy.placeholder": "http://host:port  （留空 = 不使用代理）",
    "settings.network.referer": "Referer 来源页",
    "settings.network.timeout": "请求超时",
    "settings.network.verify_tls": "验证 TLS 证书",
    "settings.network.speed_limit": "限速",
    "settings.network.speed_limit.hint": "0 = 不限速。",
    "settings.output.title": "输出",
    "settings.output.folder": "下载文件夹",
    "settings.output.folder.hint": "留空（或勾选该框）即使用系统的下载文件夹。",
    "settings.output.use_default": "使用默认文件夹",
    "settings.output.template": "文件名模板",
    "settings.output.template.hint": "占位符：{title} {ext} {id} {index} {date}。",
    "settings.output.conflict": "文件已存在时",
    "settings.output.conflict.keep": "两者都保留（追加 1）",
    "settings.output.conflict.overwrite": "覆盖",
    "settings.output.conflict.ask": "每次询问",
    "settings.output.folder_dialog": "选择下载文件夹",
    "settings.output.category": "按类型将文件分类到文件夹",
    "settings.output.keep_time": "保留源文件的时间戳",
    "settings.behaviour.title": "行为",
    "settings.behaviour.close_mode": "关闭窗口时",
    "settings.behaviour.close_mode.ask": "每次询问",
    "settings.behaviour.close_mode.background": "后台运行",
    "settings.behaviour.close_mode.quit": "完全退出",
    "settings.behaviour.notify": "下载完成时通知",
    "settings.behaviour.sound": "下载完成时播放提示音",
    "settings.behaviour.start_minimized": "启动时最小化",
    "settings.appearance.title": "外观",
    "settings.appearance.theme": "主题",
    "settings.appearance.theme.hint": "立即生效。",
    "settings.appearance.language": "语言",
    "settings.theme.system": "跟随系统",
    "settings.theme.light": "浅色",
    "settings.theme.dark": "深色",
    "settings.language.auto": "自动",
    "settings.tools.title": "外部工具",
    "settings.tools.subtitle": "可选的辅助工具。没有它们 OLdownloader 也能正常工作。",
    "settings.tools.ffmpeg": "ffmpeg",
    "settings.tools.ffmpeg.hint": "合并视频与音频使用的 ffmpeg。留空则使用程序内置的 ffmpeg。",
    "settings.tools.locate_ffmpeg": "定位 ffmpeg",
    # -- browser ------------------------------------------------------------ #
    "settings.browser.title": "浏览器",
    "settings.browser.subtitle": "让 OLdownloader 扩展与网页控制台接管本程序。",
    "settings.browser.enabled": "启用本地桥接",
    "settings.browser.enabled.hint": "仅监听 127.0.0.1，本机以外无法访问。",
    "settings.browser.port": "端口",
    "settings.browser.port.hint": "端口被占用时会自动向后顺延 24 个端口。",
    "settings.browser.code": "配对码",
    "settings.browser.code.hint": "扩展首次连接时输入的六位数字，之后会记住令牌。",
    "settings.browser.code.copy": "复制",
    "settings.browser.console": "网页控制台",
    "settings.browser.console.hint": "在浏览器标签页中看到同样的队列、进度与操作。",
    "settings.browser.open": "打开控制台",
    "settings.browser.extension": "打开扩展目录",
    "settings.browser.export": "导出扩展...",
    "settings.browser.export.dialog": "选择扩展副本的保存位置",
    "settings.browser.export.done": "扩展已复制到：\n{path}",
    "settings.browser.export.failed": "导出扩展失败：{error}",
    "settings.browser.install": (
        "以“加载已解压的扩展程序”方式载入 extension/chrome，Edge 使用同一目录；"
        "扩展会自动找到本程序。"
    ),
    "settings.browser.status.disabled": "桥接已关闭。",
    "settings.browser.status.starting": "正在启动本地桥接……",
    "settings.browser.status.running": "正在 {url} 上监听。",
    "settings.browser.status.failed": "启动失败：{error}",


    "settings.license.title": "授权",
    "settings.license.subtitle": "卡号激活。绑定有效卡号到此设备前，下载功能将保持停用。",
    "settings.license.status": "状态",
    "settings.license.line": "{state} · {product} · 设备 {devices} · {message}",
    "settings.license.active": "已激活",
    "settings.license.locked": "已锁定",
    "settings.license.unknown": "检查中…",
    "settings.license.off": "此版本未启用授权。",
    "settings.license.reactivate": "输入／更换卡号",
    "settings.license.enabled": "启用卡号授权",
    "settings.license.enabled.hint": "源码运行时默认关闭，无需服务器；打包版本默认开启。",
}

ZH_TW = {
    "settings.title": "設定",
    "settings.page.subtitle": (
        "變更會立即生效並寫入磁碟；執行中的工作仍使用啟動時的選項快照。"
    ),
    "settings.downloads.title": "下載",
    "settings.downloads.subtitle": "同時執行的傳輸數量。",
    "settings.downloads.concurrent": "並行下載數",
    "settings.downloads.concurrent.hint": "超出的工作將在佇列中等候。",
    "settings.downloads.connections": "每個工作的連線數",
    "settings.downloads.connections.hint": "單次 HTTP 下載內部的平行分塊。",
    "settings.downloads.retries": "重試次數",
    "settings.downloads.retries.hint": "連線判定為失敗前的嘗試次數。",
    "settings.downloads.chunk_size": "每個連線的讀取緩衝區",
    "settings.downloads.chunk_size.hint": "緩衝區越大系統呼叫越少,越小則回應更快。",
    "settings.downloads.auto_start": "立即開始新工作",
    "settings.downloads.resume": "繼續中斷的下載",
    "settings.downloads.resume.hint": "續傳上次中斷留下的 .oldl 記錄。",
    "settings.network.title": "網路",
    "settings.network.user_agent": "User-Agent",
    "settings.network.proxy": "代理伺服器",
    "settings.network.proxy.placeholder": "http://host:port  （留空 = 不使用代理）",
    "settings.network.referer": "Referer 來源頁",
    "settings.network.timeout": "要求逾時",
    "settings.network.verify_tls": "驗證 TLS 憑證",
    "settings.network.speed_limit": "速度上限",
    "settings.network.speed_limit.hint": "0 = 不限速。",
    "settings.output.title": "輸出",
    "settings.output.folder": "下載資料夾",
    "settings.output.folder.hint": "留空（或勾選該方塊）即使用系統的下載資料夾。",
    "settings.output.use_default": "使用預設資料夾",
    "settings.output.template": "檔名樣板",
    "settings.output.template.hint": "佔位符：{title} {ext} {id} {index} {date}。",
    "settings.output.conflict": "檔案已存在時",
    "settings.output.conflict.keep": "兩者都保留（附加 1）",
    "settings.output.conflict.overwrite": "覆寫",
    "settings.output.conflict.ask": "每次詢問",
    "settings.output.folder_dialog": "選擇下載資料夾",
    "settings.output.category": "依類型將檔案分類到資料夾",
    "settings.output.keep_time": "保留來源檔案的時間戳記",
    "settings.behaviour.title": "行為",
    "settings.behaviour.close_mode": "關閉視窗時",
    "settings.behaviour.close_mode.ask": "每次詢問",
    "settings.behaviour.close_mode.background": "在後台運行",
    "settings.behaviour.close_mode.quit": "完全關閉",
    "settings.behaviour.notify": "下載完成時通知",
    "settings.behaviour.sound": "下載完成時播放提示音",
    "settings.behaviour.start_minimized": "啟動時最小化",
    "settings.appearance.title": "外觀",
    "settings.appearance.theme": "主題",
    "settings.appearance.theme.hint": "立即生效。",
    "settings.appearance.language": "語言",
    "settings.theme.system": "跟隨系統",
    "settings.theme.light": "淺色",
    "settings.theme.dark": "深色",
    "settings.language.auto": "自動",
    "settings.tools.title": "外部工具",
    "settings.tools.subtitle": "選用的輔助工具。沒有它們 OLdownloader 仍可正常運作。",
    "settings.tools.ffmpeg": "ffmpeg",
    "settings.tools.ffmpeg.hint": "合併視訊與音訊使用的 ffmpeg。留空則使用程式內建的 ffmpeg。",
    "settings.tools.locate_ffmpeg": "尋找 ffmpeg",
    # -- browser ------------------------------------------------------------ #
    "settings.browser.title": "瀏覽器",
    "settings.browser.subtitle": "讓 OLdownloader 擴充功能與網頁主控台接管本程式。",
    "settings.browser.enabled": "啟用本機橋接",
    "settings.browser.enabled.hint": "僅監聽 127.0.0.1，本機以外無法存取。",
    "settings.browser.port": "連接埠",
    "settings.browser.port.hint": "連接埠被佔用時會自動向後順延 24 個連接埠。",
    "settings.browser.code": "配對碼",
    "settings.browser.code.hint": "擴充功能首次連線時輸入的六位數字，之後會記住權杖。",
    "settings.browser.code.copy": "複製",
    "settings.browser.console": "網頁主控台",
    "settings.browser.console.hint": "在瀏覽器分頁中看到同樣的佇列、進度與操作。",
    "settings.browser.open": "開啟主控台",
    "settings.browser.extension": "開啟擴充功能資料夾",
    "settings.browser.export": "匯出擴充功能…",
    "settings.browser.export.dialog": "選擇擴充功能複本的儲存位置",
    "settings.browser.export.done": "擴充功能已複製到：\n{path}",
    "settings.browser.export.failed": "匯出擴充功能失敗：{error}",
    "settings.browser.install": (
        "以「載入未封裝的擴充功能」方式載入 extension/chrome，Edge 使用同一目錄；"
        "擴充功能會自動找到本程式。"
    ),
    "settings.browser.status.disabled": "橋接已關閉。",
    "settings.browser.status.starting": "正在啟動本機橋接……",
    "settings.browser.status.running": "正在 {url} 上監聽。",
    "settings.browser.status.failed": "啟動失敗：{error}",


    "settings.license.title": "授權",
    "settings.license.subtitle": "卡號啟用。綁定有效卡號到此裝置前，下載功能會保持停用。",
    "settings.license.status": "狀態",
    "settings.license.line": "{state} · {product} · 裝置 {devices} · {message}",
    "settings.license.active": "已啟用",
    "settings.license.locked": "已鎖定",
    "settings.license.unknown": "檢查中…",
    "settings.license.off": "此版本未啟用授權。",
    "settings.license.reactivate": "輸入／更換卡號",
    "settings.license.enabled": "啟用卡號授權",
    "settings.license.enabled.hint": "原始碼執行時預設關閉，不需伺服器；打包版本預設開啟。",
}

RU_RU = {
    "settings.title": "Настройки",
    "settings.page.subtitle": (
        "Изменения применяются сразу и сохраняются на диск; запущенные задачи "
        "продолжают работать с параметрами, действовавшими на момент старта."
    ),
    "settings.downloads.title": "Загрузки",
    "settings.downloads.subtitle": "Сколько передач выполняется одновременно.",
    "settings.downloads.concurrent": "Одновременных загрузок",
    "settings.downloads.concurrent.hint": "Задачи сверх этого ждут в очереди.",
    "settings.downloads.connections": "Соединений на задачу",
    "settings.downloads.connections.hint": "Параллельные диапазоны внутри одной загрузки по HTTP.",
    "settings.downloads.retries": "Повторы",
    "settings.downloads.retries.hint": "Попыток до признания соединения неудачным.",
    "settings.downloads.chunk_size": "Буфер чтения на соединение",
    "settings.downloads.chunk_size.hint": "Больший буфер — меньше системных вызовов, меньший — быстрее реакция.",
    "settings.downloads.auto_start": "Запускать новые задачи сразу",
    "settings.downloads.resume": "Возобновлять прерванные загрузки",
    "settings.downloads.resume.hint": "Продолжать по запису .oldl от прерванной загрузки.",
    "settings.network.title": "Сеть",
    "settings.network.user_agent": "User-Agent",
    "settings.network.proxy": "Прокси",
    "settings.network.proxy.placeholder": "http://host:port  (пусто = без прокси)",
    "settings.network.referer": "Referer (источник)",
    "settings.network.timeout": "Тайм-аут запроса",
    "settings.network.verify_tls": "Проверять сертификаты TLS",
    "settings.network.speed_limit": "Ограничение скорости",
    "settings.network.speed_limit.hint": "0 — без ограничения.",
    "settings.output.title": "Вывод",
    "settings.output.folder": "Папка загрузок",
    "settings.output.folder.hint": (
        "Оставьте пустым (или отметьте флажок), чтобы использовалась "
        "системная папка «Загрузки»."
    ),
    "settings.output.use_default": "Использовать папку по умолчанию",
    "settings.output.template": "Шаблон имени файла",
    "settings.output.template.hint": "Подстановки: {title} {ext} {id} {index} {date}.",
    "settings.output.conflict": "Если файл существует",
    "settings.output.conflict.keep": "Сохранить оба (добавить 1)",
    "settings.output.conflict.overwrite": "Перезаписать",
    "settings.output.conflict.ask": "Спрашивать каждый раз",
    "settings.output.folder_dialog": "Выбор папки загрузок",
    "settings.output.category": "Раскладывать файлы по папкам по типу",
    "settings.output.keep_time": "Сохранять исходную дату файла",
    "settings.behaviour.title": "Поведение",
    "settings.behaviour.close_mode": "При закрытии",
    "settings.behaviour.close_mode.ask": "Спрашивать каждый раз",
    "settings.behaviour.close_mode.background": "Свернуть в трей",
    "settings.behaviour.close_mode.quit": "Полностью выйти",
    "settings.behaviour.notify": "Уведомлять о завершении загрузки",
    "settings.behaviour.sound": "Проигрывать звук по завершении загрузки",
    "settings.behaviour.start_minimized": "Запускать свёрнутым",
    "settings.appearance.title": "Оформление",
    "settings.appearance.theme": "Тема",
    "settings.appearance.theme.hint": "Применяется сразу.",
    "settings.appearance.language": "Язык",
    "settings.theme.system": "Как в системе",
    "settings.theme.light": "Светлая",
    "settings.theme.dark": "Тёмная",
    "settings.language.auto": "Авто",
    "settings.tools.title": "Внешние инструменты",
    "settings.tools.subtitle": "Необязательные помощники. OLdownloader работает и без них.",
    "settings.tools.ffmpeg": "ffmpeg",
    "settings.tools.ffmpeg.hint": "Какой ffmpeg использовать для склейки видео и аудио. Оставьте пустым, чтобы использовать встроенный.",
    "settings.tools.locate_ffmpeg": "Найти ffmpeg",
    # -- browser ------------------------------------------------------------ #
    "settings.browser.title": "Браузер",
    "settings.browser.subtitle": (
        "Пусть расширение OLdownloader и веб-консоль управляют этим приложением."
    ),
    "settings.browser.enabled": "Включить локальный мост",
    "settings.browser.enabled.hint": (
        "Слушает только 127.0.0.1, вне этого компьютера недоступен."
    ),
    "settings.browser.port": "Порт",
    "settings.browser.port.hint": (
        "Если порт занят, мост сдвигается на следующие 24 порта."
    ),
    "settings.browser.code": "Код связывания",
    "settings.browser.code.hint": (
        "Шесть цифр, которые расширение вводит один раз; затем токен запоминается."
    ),
    "settings.browser.code.copy": "Копировать",
    "settings.browser.console": "Веб-консоль",
    "settings.browser.console.hint": (
        "Очередь, прогресс и управление — в той же вкладке браузера."
    ),
    "settings.browser.open": "Открыть консоль",
    "settings.browser.extension": "Открыть папку расширения",
    "settings.browser.export": "Экспорт расширения...",
    "settings.browser.export.dialog": "Куда сохранить копию расширения",
    "settings.browser.export.done": "Расширение скопировано в:\n{path}",
    "settings.browser.export.failed": "Не удалось экспортировать расширение: {error}",
    "settings.browser.install": (
        "Загрузите extension/chrome как распакованное расширение; Edge "
        "использует ту же папку. Оно найдёт это приложение само."
    ),
    "settings.browser.status.disabled": "Мост выключен.",
    "settings.browser.status.starting": "Запуск локального моста...",
    "settings.browser.status.running": "Слушает на {url}.",
    "settings.browser.status.failed": "Не удалось запустить: {error}",


    "settings.license.title": "Лицензия",
    "settings.license.subtitle": "Активация по ключу-карте. Загрузки отключены, пока к устройству не привязан действующий ключ.",
    "settings.license.status": "Статус",
    "settings.license.line": "{state} · {product} · устройств {devices} · {message}",
    "settings.license.active": "Активна",
    "settings.license.locked": "Заблокирована",
    "settings.license.unknown": "Проверка…",
    "settings.license.off": "В этой сборке лицензирование отключено.",
    "settings.license.reactivate": "Ввести / сменить ключ",
    "settings.license.enabled": "Проверять лицензию",
    "settings.license.enabled.hint": "В исходниках по умолчанию выключено (сервер не нужен); в собранной версии включено.",
}
