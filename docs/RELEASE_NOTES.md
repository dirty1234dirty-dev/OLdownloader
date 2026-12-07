# Release notes

## v1.1.6 — 2026-12-08

**開源 · 免費 · 無卡密。** 本版把整個專案以 MIT 授權公開，並同時發佈免卡密版本。

### Highlights

- **開源授權**：LICENSE 改為 MIT；新增 `NOTICE` 列出第三方元件（PySide6 LGPL、yt-dlp Unlicense、
  ffmpeg LGPL、aiohttp Apache-2.0、curl_cffi MIT）。
- **免費版建置**：新增 `build/build_windows.py --free` 與 `build/entry_free.py`，
  產物 `dist/Multi-Function-Downloader-Free.exe`。`ol_downloader/platform/edition.py` 的 `FREE`
  一旦為真，`LicenseGate.enabled` 恆為 `False`，設定頁不再建立授權區塊，`_liccore` 不進
  bundle（`license` 指令顯示「授權已停用」，`valid True`、`device True`）。
- **Android**：`License.FREE_BUILD` 常數；免費 APK 直接回傳已解鎖結果。
- **架構不動**：引擎、UI、CLI、擴充功能、bridge 皆未重構，兩版共用同一棵原始碼樹。

## v1.1.4 — 2026-10-11

Android 專屬：APK 內建**原生 YouTube 連結解析**，與瀏覽器擴充面板行為一致。

### Highlights

- **YouTube 解析**：加入任務時偵測 YouTube 連結即顯示解析面板（標題、畫質、音訊），
  與擴充 popup 相同的三種動作——下載影片＋音訊（合併）、僅影片、僅音訊；playlist-only
  會提示「無單一影片可解析」。
- **免 player-JS 解密**：改走 innertube `youtubei/v1/player` 的 `ANDROID_VR` client，
  回傳未簽章的直接 URL；watch 頁 `ytInitialPlayerResponse` 為備援。
- **內建 MP4 合成器**：Android 無 ffmpeg，改以自寫 ISO-BMFF muxer 將視訊＋音訊
  （漸進 MP4 或分段 DASH）合併為單一可播放 MP4；已用真實 YouTube 串流驗證（ffmpeg 可解碼）。
- **引擎**：任務新增 `merge_audio_url`，主串流完成後續抓音訊並就地合成（失敗保留影片）。
- Windows 可攜單檔：OLdownloader.exe（免安裝，單檔即可執行）。

## v1.2.0 — 2026-10-10

卡號授權版：OLdownloader 現在以 Orbit Logic 的卡號平台（`faka`）做線上驗證與裝置綁定。

### Highlights

- **卡號驗證**：打包版啟動時連線授權伺服器驗證卡號；原始碼執行時預設停用（方便開發與測試）。
- **裝置綁定（HWID）**：以穩定的機器指紋（`sha256(機器特徵 + 本機鹽)`）識別裝置，每張卡可綁
  裝置數由後台設定（商品或卡號層級，預設 5、0 = 不限）。複製 App 資料夾到別台機器不會沿用同一
  HWID。
- **一律線上**：連不到授權伺服器即進入鎖定，不使用離線快取授權；停權卡號立即失效。
- **鎖定體驗**：未啟用／停權時下載功能全面停用，狀態列顯示原因並可點擊輸入卡號；另有啟用
  對話框與設定頁「授權」區塊。啟用失敗（卡號錯誤、裝置額滿、停權、連線失敗）都會顯示後端原文。
- **後台管理**：卡號平台新增 `card_devices` 表、`/api/oldl/activate|check|report` 端點，卡密頁
  顯示已綁裝置數（可點入查看/移除裝置），商品表單可設每卡裝置上限。
- **CLI**：新增 `oldl license` / `oldl license --key <卡號>`。

## v1.1.0 — 2026-10-09

瀏覽器版：OLdownloader 現在可以直接從瀏覽器接收下載，同一個埠上還會開出網頁主控台，並能把
Bilibili／TikTok 的播放頁解析成真正的媒體網址，而不是把 HTML 存下來。

### Highlights

- **迴圈埠橋接**（`ol_downloader/core/server/`）：HTTP + WebSocket 控制通道，綁定
  `127.0.0.1:9876`、只接受迴圈來源、CORS 與 `Host` 都做白名單校驗（`http://127.0.0.1.evil.example`
  這類前綴繞不過去，IPv6 的 `[::1]` 與 `[::1].evil.test` 也分辨得出來），加上配對金鑰。
- **MV3 瀏覽器擴充功能**（`extension/chrome/`）：popup 顯示目前頁面的解析結果，支援四語系
  （`en / zh_CN / zh_TW / ru`）、設定頁可一鍵匯出資料夾；訊息鍵名只用 `[A-Za-z_]`，
  避免 Chrome 對鍵名的限制導致清單載入失敗。
- **解析器擴充**：新增 Bilibili（`bilibili.py`）與 TikTok（`tiktok.py`）解析器，
  `yt_dlp_adapter` 以程式庫模式橋接；`GenericExtractor` 依舊墊底。
- **`resolve` 全面接線**：橋接、CLI 與加入對話框都能帶回 `plan`（含 `filename` 與
  `audio_url`），並支援 `payload.resolved`／`payload.merge_audio_url`。
- **yt-dlp 與 ffmpeg 內建**進 Windows build。YouTube 目前只出分離的視訊／音訊串流，
  任務取得兩者後以 ffmpeg 合成單一檔案，完成時回報合併後的大小。擴充功能的
  「下載（影片＋音訊）」走的就是這條路。
- **清晰度／音訊選單**：彈出視窗把零散的格式列改成兩個下拉選單（清晰度、音訊），
  加上「下載（影片＋音訊）」主按鈕與「僅影片」「僅音訊」；Bilibili 的分P 用第三個下拉選單。
- **YouTube 合輯提示**：純播放清單會直接顯示「此處無法解析」，帶 `list=` 的觀看網址則
  自動忽略合輯、只解析該支影片並提示。
- **快捷鍵**（`ui/shortcuts.py`）、**狀態列速度圖**（`SpeedGraph`）、**設定頁修正**
  （「使用預設資料夾」的勾選框回到路徑同一列、連線數單位移出 spinbox suffix）。
- **迴圈執行緒的 Qt 分發**：`ui/app.py` 的 `_QtPoster` 用佇列 signal 把事件送回 UI 執行緒，
  修掉「新增的任務不會出現在清單」的回歸。

### Fixed

- CORS 前綴繞過（`Origin` 尾端匹配）與 IPv6 `Host` 解析。
- Chrome 不接受含點號的訊息鍵，導致擴充功能清單無法載入。
- 合併後的任務仍回報視訊軌大小（看起來像沒合併）；音訊抓取改成 3 次重試。

### Known limitations

- 純 YouTube 合輯／播放清單不支援（介面會明確提示）。
- Android 版只支援 HTTP(S)，不含 HLS/m3u8；「開啟資料夾」多數裝置退化成「複製路徑」。
- 螢幕擷取與 F12 網頁媒體擷取不在範圍內——擴充功能只解析「目前這個分頁」的 URL。

## v1.0.0 — 2026-10-09

首個公開版本：一個有 Qt 桌面介面、可用腳本操作的指令列，以及一個輕量的 Android 伴隨應用。

### Highlights

- **零合併引擎**（`ol_downloader/core/engine/`）：共用一個 aiohttp session、每個任務最多
  `subworker_count` 個並行區段、預配置最終檔、絕定位址寫入——完成時沒有拼接步驟。
- **崩潰安全續傳**：`<output>.oldl`（`OLDL1\0` 標頭、`<QQQ>` 三元組、`size|etag|lastModified`
  指紋）在每個結束路徑落盤；指紋不符就從頭開始，不把新位元組寫進不同的檔案。
- **動態負載平衡**：最慢剩餘區段對半切（≥ 1 MiB、每 200 ms 一次），伺服器中途不支援
  `Range` 時退化成單串流。
- **M3U8/HLS**：master 檔位選擇、6 個並行分段、位元組區間／已知大小播放清單走零合併路徑，
  未知大小先緩衝再拼接一次，AES-128-CBC（可選 `cryptography`）。
- **三層架構**：`core`（標準庫 + aiohttp、不碰 Qt）／`ui`（PySide6）／`platform`（OS 差異）。
- **Fluent 風格介面**、**`oldl` 指令列**（結束碼 0/1/2，無 Qt 可跑）、
  **Android APK**（純 Java、前景下載服務、不需 Gradle）。
- **多語系**（繁中／簡中／English／ Русский）、速度限制、任務佇列、分類與資料夾規則。

### Known limitations

- Android 版只支援 HTTP(S)，不含 HLS/m3u8。
- 未知大小的 HLS 播放清單會先緩衝到 `<output>.hls/` 再拼接，不是零合併路徑。

## Artifacts

| 產物 | 尺寸 | 說明 |
|---|---|---|
| Windows GUI（onedir） | `dist/OLdownloader/OLdownloader.exe` 15,503,904 B（資料夾 264,785,864 B） | 視窗版；`_internal/extension/chrome` 內含擴充功能，另有 yt-dlp 與 ffmpeg |
| Windows GUI（onefile） | `dist/OLdownloader.exe` 108,327,609 B | 單一可攜檔案（含 yt-dlp + ffmpeg）；冷啟動 `list` 約 2.4 s |
| Android APK | `android/dist/OLdownloader.apk` 75,127 B | 需 JDK 17 + SDK 34，不需 Gradle |
| 瀏覽器擴充功能 | 設定 → 瀏覽器 → 匯出 | MV3，4 語系 × 47 訊息 |

## Verification

- `QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests -t .` → **268 tests, 1 skipped**
- `python -m pyflakes ol_downloader tests build` → clean
- `python build/build_windows.py --check` → **13/13**
- 授權整合測試：真實 `faka`（uvicorn）↔ 真實客戶端，啟用／重覆啟用／停權／解除停權／回報全通。
- YouTube 合併實測：視訊 + 音訊兩軌皆存在，回報大小與檔案一致。

## 產品介紹

OLdownloader 屬 **Orbit Logic** 產品線，介紹、其餘產品與聯絡方式見
<https://dirty1234dirty-dev.github.io/OrbitLogic/>。
