# Multi-Function Downloader（原 OLdownloader）

**開源 · 完全免費 · 無需卡密。**

本專案已以 GNU AGPL-3.0 授權開源；[Releases](https://github.com/dirty1234dirty-dev/OLdownloader/releases/latest)
上的版本是**免費版**：免卡密、免啟用、免註冊，下載即可用。

## 這是什麼

跨平台（Windows / Android）的高速下載管理器。HTTP 引擎會**先一次配置好最終檔案**，再由多個
worker 直接把各自的位元組區間寫進絕對位址，因此分段下載**完成即最終檔、零合併**——沒有
`.part`、沒有拼接、沒有收尾改名。中斷的下載會從一個小的二進位記錄（`<output>.oldl`）續傳，
該記錄對遠端檔案的 `size|etag|lastModified` 做指紋校驗，上游檔案一變就不會續錯。

引擎之上還有：M3U8/HLS 處理器、協定註冊表＋站台解析器層（內嵌 yt-dlp）、有連線數上限的任務
佇列、Fluent 風格的 PySide6 桌面介面、無畫面的 `oldl` 指令列，以及純 Java、具前景下載服務的
Android APK。同一個迴圈埠 HTTP/WebSocket 橋接把這條佇列同時開放給內建的 MV3 瀏覽器擴充功能
（Chrome/Edge）與自帶的網頁主控台。

## 功能

- **分段多連線下載**：`Range: bytes=0-0` 探測後把 `[0, size)` 切成連續區段（預設 8 條連線、
  1–64 可調），每個 worker 以絕對位址寫入共用的預配置檔案。
- **零合併完成**：正在寫入的檔案*就是*最終檔——沒有 `.part`、沒有拼接、完成時不改名。
- **崩潰安全續傳**：`<output>.oldl`（`OLDL1\0` 標頭、`<QQQ>` 三元組、`size|etag|lastModified`
  指紋）在每個結束路徑落盤；指紋不符就強制從頭開始。
- **動態負載平衡**：最慢的剩餘區段若仍 ≥ 1 MiB 就對半切，每 200 ms 最多重切一次。
- **M3U8 / HLS**：master 檔位選擇、6 個並行分段、零合併路徑、AES-128-CBC。
- **解析器註冊表**：`http` / `m3u8` 協定，依 URL 分派；yt-dlp 與 ffmpeg **已內建**在 Windows 版，
  YouTube 等站台開箱可用；影片＋音訊自動以內建 ffmpeg 合併。
- **解析快照**：加入任務前先解析，可選畫質、只下影片／只下音訊／兩者合併。
- **五個持久狀態**、**Fluent 風格介面**、**`oldl` 指令列**、**瀏覽器擴充與網頁主控台**、
  **繁中／簡中／英文／俄文**四語系。

## 下載

到 [Releases](https://github.com/dirty1234dirty-dev/OLdownloader/releases/latest)：

| 產物 | 平台 | 說明 |
|---|---|---|
| `Multi-Function-Downloader-Free.exe` | Windows 10/11 x64 | 單檔免安裝（約 142 MB），內含 yt-dlp + ffmpeg，**無需卡密** |
| `OLdownloader.apk` | Android 5.0+ | 純 Java，免 Gradle，側載安裝 |

## 從原始碼建置

```sh
pip install PySide6 PyInstaller aiohttp yt-dlp imageio-ffmpeg

python build/build_windows.py --check            # 13 項前置檢查
python build/build_windows.py --onefile          # 商業版（卡密閘門開啟）
python build/build_windows.py --onefile --free   # 免費版（閘門編譯掉）
```

免費版只是同一棵原始碼樹加上 `build/entry_free.py` 設定的 `OLDL_FREE_EDITION=1`，
其餘每一行程式都相同。詳見 [`docs/BUILD.md`](docs/BUILD.md)。

## 授權

AGPL-3.0，見 [`LICENSE`](LICENSE)。第三方元件與其授權列在 [`NOTICE`](NOTICE)。

## 產品

Multi-Function Downloader 屬 **Orbit Logic** 產品線。

- 產品網站：<https://dirty1234dirty-dev.github.io/OrbitLogic/>
- 商店：<https://olithm.com/>
