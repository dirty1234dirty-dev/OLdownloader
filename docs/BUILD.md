# 建置指南（BUILD）

OLdownloader 的三個產物都由腳本產生：Windows 的 PyInstaller 版、Android 的 APK，以及
瀏覽器擴充功能（純靜態資料，直接匯出）。所有命令都在 `OLdownloader/` 專案根目錄執行。

## 0. 環境

- Python **3.11+**（本機驗證於 3.14.7），`pip 26.x`
- 開發期外掛：`PySide6`、`PyInstaller`、`pyflakes`；`esprima` 只用來語法檢查擴充功能的
  JavaScript（`node` 不可用的替代方案）
- 解析與合併依賴：`yt-dlp`（程式庫模式）、`imageio-ffmpeg`（提供靜態 ffmpeg）

沒有 `requirements.txt`／`pyproject.toml`——專案刻意保持「把專案目錄丟上來就能跑」，
核心只需要 `aiohttp`，其餘都是可選。

## 1. 確認建置前置條件

```sh
python build/build_windows.py --check
```

13 項檢查：`python / PySide6 / PyInstaller / yt-dlp / ffmpeg / spec / icon /
version resource / extension / dispatch / ui imports / pyflakes / tests`。
任何一項不是 `[ok]` 就先修再建。

## 2. 測試與靜態檢查

```sh
QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests -t .
python -m pyflakes ol_downloader tests build
python -m compileall -q ol_downloader
```

擴充功能的 JavaScript：

```sh
python -c "import esprima,pathlib;[esprima.parseScript((pathlib.Path('extension/chrome')/f).read_text(encoding='utf-8')) for f in ('background.js','content.js','popup.js')]"
```

`tests/test_extension.py` 另外檢查：訊息鍵名只含 `[A-Za-z_]`（Chrome 不接受點號）、
`popup.html` 的 id 與腳本引用一致、四語系鍵集一致、腳本用到的鍵都有定義。

## 3. Windows 版

```sh
python build/build_windows.py            # onedir → dist/OLdownloader/
python build/build_windows.py --onefile  # 單一檔案 → dist/OLdownloader.exe
```

- spec 在 `build/ol_downloader.spec`；`yt_dlp` 全量收集、`aiohttp` 全量收集、
  `cryptography` 有裝才收（HLS AES-128 需要）。
- ffmpeg 由 `build_windows.py::write_ffmpeg()` 從 `imageio-ffmpeg` 複製到
  `build/ffmpeg/ffmpeg.exe`，spec 再搬進 bundle；`ol_downloader.platform.ffmpeg`
  依序找：設定值 → bundle 內 `<_MEIPASS>/ffmpeg/ffmpeg.exe` → `PATH`。
- 擴充功能以資料檔形式放在 `_internal/extension/chrome`，設定頁的「匯出擴充功能…」
  會把它複製到使用者選的資料夾。
- 版本資源由 `ol_downloader/__init__.py` 的 `__version__` 產生（
  `build/version_info.txt` 是 one-file 模板）。
- **建置前先關掉正在執行的 `OLdownloader`**，否則寫入 `dist/` 會撞到 `PermissionError`。

### 產物

| 產物 | 路徑 |
|---|---|
| onedir | `dist/Multi-Function-Downloader/`（+ `_internal/`） |
| onefile | `dist/Multi-Function-Downloader.exe` |
| 免費版 onefile | `dist/Multi-Function-Downloader-Free.exe`（`--free`） |

### 免費版（無卡密）

```sh
python build/build_windows.py --onefile --free
```

`--free` 會改用 `build/entry_free.py`（先設 `OLDL_FREE_EDITION=1` 再匯入套件），
`platform/edition.py` 的 `FREE` 因此為真：`LicenseGate.enabled` 永遠回 `False`、
設定頁不建立授權區塊、`_liccore` 不會被打包。其餘程式碼與商業版完全相同。

## 4. Android 版

```sh
python android/build_apk.py --check   # JDK / SDK / build-tools
python android/build_apk.py           # android/dist/OLdownloader.apk
```

不需要 Gradle、不需要 AndroidX、不需要連網。已知限制：Android 版只支援 HTTP(S)
（不含 HLS/m3u8）、「開啟資料夾」多數裝置退化成「複製路徑」、下載資料夾用文字欄位設定。

## 5. 瀏覽器擴充功能

- 原始碼：`extension/chrome/`（`manifest.json` + `popup` + `background` + `content`）
- 內建 4 語系 `en / zh_CN / zh_TW / ru`
- 匯出：設定 → 瀏覽器 → 「匯出擴充功能…」，或直接複製整個資料夾
- 載入：`chrome://extensions` → 開發人員模式 → 載入未封裝

後端要先跑起來（`python -m ol_downloader serve` 或使用桌面板），擴充功能連
`127.0.0.1:9876` 的迴圈埠橋接，配對金鑰由 `addin` 視窗產生。

## 6. 撈煙測試

1. 啟動 exe，確認視窗、導覽列與設定頁正常。
2. `python -m ol_downloader --help`（無 Qt 也可跑）。
3. 加入一個真實 HTTP 下載，確認狀態與 `list --json` 一致；再測中斷 → 續傳。
4. 安裝 APK 並完成一次 HTTP 下載。
5. 載入 `extension/chrome`、完成配對，從瀏覽器點一次下載，確認出現在同一份清單。
6. YouTube 選一個有分離視訊／音訊的影片，確認合併後的檔案兩軌都在、回報大小是合併後大小。

## 7. 發行

1. `ol_downloader/__init__.py` 的 `__version__` 加一（Windows 版本資源跟著變）。
2. 在 `docs/RELEASE_NOTES.md` 寫本版：亮點、已知限制、產物尺寸。
3. 重新跑第 1–6 節的檢查。
4. 歸檔 `dist/` 與 `android/dist/` 的產物。

## 8. 常見問題

- **卡號授權**：打包後的 exe 預設開啟卡號驗證（`license_enabled`），會連 `license_server`
  （`faka` 平台）。要在本機測試未授權流程，可設 `license_enabled=false`；原始碼直跑
  （`python -m ol_downloader`）預設關閉。
- **`PermissionError` 寫 dist**：有 `OLdownloader` 行程在跑，先關掉。
- **YouTube 沒有聲音**：代表只下了視訊軌；確認使用的是含 ffmpeg 的新 build，
  以及擴充功能是重新匯入後的版本。
- **合成失敗**：看任務的 `error`；`ffmpeg` 找不到時會明確回報，此時確認
  `_internal/ffmpeg/ffmpeg.exe` 是否存在。
- **擴充功能載入失敗（鍵名錯誤）**：訊息鍵只能含 `[A-Za-z_]`，
  `tests/test_extension.py` 會擋住含點號的鍵。
