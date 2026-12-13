<p align="center">
  <a href="https://github.com/dirty1234dirty-dev/OLdownloader"><img alt="GitHub" src="https://img.shields.io/badge/GitHub-OLdownloader-0D1117?style=flat-square&logo=github&logoColor=white"></a>
  <a href="https://olithm.com/"><img alt="Website" src="https://img.shields.io/badge/website-olithm.com-4F9DFF?style=flat-square&logo=googlechrome&logoColor=white"></a>
  <a href="https://github.com/dirty1234dirty-dev/OLdownloader/releases/latest"><img alt="Download" src="https://img.shields.io/badge/download-Releases-2EA043?style=flat-square&logo=github&logoColor=white"></a>
  <img alt="Version" src="https://img.shields.io/badge/version-v1.1.6-blue?style=flat-square">
  <img alt="AGPL-3.0" src="https://img.shields.io/badge/license-AGPL--3.0-3DA639?style=flat-square">
  <img alt="Free" src="https://img.shields.io/badge/price-free%20%C2%B7%20no%20card%20key-8B5CF6?style=flat-square">
  <img alt="Windows" src="https://img.shields.io/badge/platform-Windows%20%2F%20Android-0078D4?style=flat-square&logo=windows&logoColor=white">
</p>

<p align="center"><b>English</b> · <a href="README.zh-TW.md">繁體中文</a> · <a href="README.zh-CN.md">简体中文</a></p>

<!-- community-badges:start -->
<p align="center">
  <a href="https://github.com/dirty1234dirty-dev/OLdownloader/graphs/contributors"><img alt="Contributors" src="https://img.shields.io/github/contributors/dirty1234dirty-dev/OLdownloader?style=flat-square"></a>
  <a href="CONTRIBUTING.md"><img alt="PRs welcome" src="https://img.shields.io/badge/PRs-welcome-8B5CF6?style=flat-square"></a>
  <a href="https://github.com/dirty1234dirty-dev/OLdownloader/discussions"><img alt="Discussions" src="https://img.shields.io/badge/discussions-open-4F9DFF?style=flat-square&logo=github"></a>
  <a href="https://www.olithm.com/me"><img alt="Sponsor OLITHM" src="https://img.shields.io/badge/sponsor-OLITHM-8B5CF6?style=flat-square"></a>
</p>
<!-- community-badges:end -->

# Multi-Function Downloader (formerly OLdownloader)

A cross-platform **high-speed download manager** for video, audio, and ordinary files: a
multi-connection engine that writes straight into the final file, an M3U8/HLS processor, a
parser registry with yt-dlp built in, a Fluent-style PySide6 desktop UI, a headless `oldl`
command line, a pure-Java Android app, and an MV3 browser extension sharing one loopback queue.

**Free and open source.** The project is published under the GNU AGPL-3.0 licence, and the build on
[Releases](https://github.com/dirty1234dirty-dev/OLdownloader/releases/latest) is the
**free edition — no card key, no activation, no account**. Run it and download.

> 本專案已開源（AGPL-3.0）並且**完全免費**：Releases 上的版本無需卡密、免啟用、免註冊。

## OlithmRouter · Unified LLM API Gateway

<div align="center">
  <a href="https://olithm.com/?utm_source=github&utm_medium=repo&utm_campaign=OLdownloader">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="assets/router-banner-dark.png">
      <img src="assets/router-banner-light.png" alt="OlithmRouter — unified LLM API gateway: one key for GPT, Claude, and Gemini" width="100%">
    </picture>
  </a>
</div>

Looking for what else OLITHM builds? [**OlithmRouter**](https://olithm.com/?utm_source=github&utm_medium=repo&utm_campaign=OLdownloader) is our own **unified LLM API gateway**: **one API key, one Base URL**. A single domain speaks the **OpenAI, Anthropic, and Gemini** protocols natively and serves GPT, Claude, Gemini, Grok, DeepSeek, GLM, Kimi, and more. Codex, Claude Code, Gemini CLI, and OpenCode connect by changing one line of Base URL. Stable groups hold a 99%+ availability rate, failover happens only when an upstream really errors, models are never silently downgraded, and usage is metered and itemised.

<p>
  <a href="https://olithm.com/?utm_source=github&utm_medium=repo&utm_campaign=OLdownloader"><img alt="Website" src="https://img.shields.io/badge/website-olithm.com-4F9DFF?style=flat-square&logo=googlechrome&logoColor=white"></a>
  <a href="https://olithm.com/models?utm_source=github&utm_medium=repo&utm_campaign=OLdownloader"><img alt="Model catalog" src="https://img.shields.io/badge/models-live%20pricing-2EA043?style=flat-square"></a>
  <a href="https://olithm.com/docs?utm_source=github&utm_medium=repo&utm_campaign=OLdownloader"><img alt="API docs" src="https://img.shields.io/badge/API%20docs-quick%20start-0A84FF?style=flat-square"></a>
  <a href="https://github.com/dirty1234dirty-dev/OLAPIConnect"><img alt="One-click Windows client" src="https://img.shields.io/badge/Windows%20client-one--click%20setup-0078D4?style=flat-square&logo=windows&logoColor=white"></a>
</p>

---

## Star history

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=dirty1234dirty-dev/OLdownloader&type=Date&theme=dark">
    <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/svg?repos=dirty1234dirty-dev/OLdownloader&type=Date">
    <img alt="Star history" src="https://api.star-history.com/svg?repos=dirty1234dirty-dev/OLdownloader&type=Date" width="100%">
  </picture>
</p>

## Features

- **Segmented multi-connection downloads** — probe with `Range: bytes=0-0`, split `[0, size)` into
  contiguous segments (8 connections by default, 1–64 adjustable), every worker writes absolute
  offsets into one pre-allocated file.
- **Zero-merge completion** — the file being written *is* the final file: no `.part` chunks, no
  concatenation, no rename on completion.
- **Crash-safe resume** — `<output>.oldl` (`OLDL1\0` header, `<QQQ>` start/position/end triples,
  `size|etag|lastModified` fingerprint) is flushed on every exit path; a fingerprint mismatch
  restarts from zero instead of writing new bytes into a different file.
- **Dynamic load balancing** — the slowest remaining segment is halved while it is still ≥ 1 MiB,
  at most once per 200 ms; falls back to a single stream when a server drops `Range` mid-download.
- **M3U8 / HLS** — master playlist rendition selection (highest `BANDWIDTH`, overridable with
  `?bandwidth=<n>` or `#<n>`), 6 concurrent segments, byte-range/known-size playlists on the
  zero-merge path, unknown sizes buffered to `<output>.hls/` and joined once, AES-128-CBC when
  `cryptography` is installed.
- **Protocol and extractor registry** — `http` (priority 10) and `m3u8` (priority 50) register at
  import; an ordered extractor registry dispatches by URL with `GenericExtractor` always last;
  `extract/ytdlp_adapter.py` drives yt-dlp in library mode. yt-dlp and ffmpeg **ship inside the
  Windows build**, so YouTube and other manifest-backed sites work out of the box.
- **Video + audio auto-mux** — YouTube serves separate video/audio streams; the task fetches both,
  muxes them with the bundled ffmpeg, and reports the merged size.
- **Parse snapshot** — a task is parsed before it is added, so the dialog shows title, resolution
  (dropdown) and audio options: video only, audio only, or both muxed.
- **Five durable states** (`WAITING/RUNNING/PAUSED/COMPLETED/FAILED`), derived from the steps —
  never stored separately.
- **Fluent-style PySide6 UI** — frameless window, animated navigation bar, task cards, add dialog
  (single URL or batch paste, parse-before-confirm), settings page, about page, system tray
  (close-to-tray), toasts, system/light/dark themes.
- **`oldl` command line** — `add / list / start / pause / resume / delete / clear-completed /
  config / parse / serve`, `--data-dir` to override the profile, `list --json` for machines,
  exit codes 0/1/2 — runs on plain Python without Qt.
- **Browser extension and web console** — one loopback port, pairing key, CORS and Host checks.
- **Localisation** — Traditional Chinese, Simplified Chinese, English, Russian; speed limits, queue,
  category and folder rules.

## Download

Get the latest build from [Releases](https://github.com/dirty1234dirty-dev/OLdownloader/releases/latest):

| Artifact | Platform | Notes |
|---|---|---|
| `Multi-Function-Downloader-Free.exe` | Windows 10/11 x64 | Portable single file (~142 MB); bundles yt-dlp + ffmpeg. **No card key.** |
| `OLdownloader.apk` | Android 5.0+ | Sideload; pure Java, no Gradle |

## Quick start

### Desktop UI

```sh
python -m ol_downloader
```

### Command line

```sh
python -m ol_downloader add https://example.com/file.zip -o ./dl --concurrent 8
python -m ol_downloader list --json
python -m ol_downloader serve --open    # loopback bridge for the extension (127.0.0.1:9876)
```

### Browser extension

1. Settings → Browser → **Export extension…**, or use `extension/chrome` directly.
2. Open `chrome://extensions`, enable Developer mode, **Load unpacked**, pick that folder.
3. On a supported site, choose **resolution** and **audio** in the popup, then press
   **Download (video + audio)**.

The extension hands the task to the local bridge, so browser downloads and pasted links share one
queue. YouTube playlists are not parsed (the popup says so); a watch URL that also carries `list=`
ignores the playlist and resolves the single video.

### Web console

```sh
python -m ol_downloader serve
```

## Build from source

```sh
pip install PySide6 PyInstaller aiohttp yt-dlp imageio-ffmpeg

python build/build_windows.py --check            # 13 pre-flight checks
python build/build_windows.py --onefile          # commercial build (card-key gate on)
python build/build_windows.py --onefile --free   # free build (gate compiled out)
python android/build_apk.py --check && python android/build_apk.py
```

Details: [`docs/BUILD.md`](docs/BUILD.md) · release notes: [`docs/RELEASE_NOTES.md`](docs/RELEASE_NOTES.md).

### Two editions, one tree

| | Free / community | Commercial |
|---|---|---|
| Build | `--free` | default |
| Card key | compiled out (`platform/edition.py` → `FREE`) | always online when frozen |
| Artifact | `dist/Multi-Function-Downloader-Free.exe` | `dist/Multi-Function-Downloader.exe` |

The free edition is a normal build with `OLDL_FREE_EDITION=1` set by
`build/entry_free.py`; every other line of code is identical.

## Project layout

```
OLdownloader/
├── ol_downloader/
│   ├── core/                     # Pure Python + asyncio (no Qt)
│   │   ├── engine/               # multi-connection engine, resume, load balancing
│   │   ├── protocols/            # http / m3u8 handlers
│   │   ├── extract/              # extractor registry, yt-dlp bridge
│   │   └── server/               # loopback bridge, WebSocket, web console
│   ├── ui/                       # PySide6 shell (window, pages, dialogs, components)
│   ├── platform/                 # paths, pwrite, notifications, ffmpeg/extension export, licensing
│   ├── cli/                      # oldl front end
│   └── translations/             # four locales
├── extension/chrome/             # MV3 extension (popup / background / content)
├── android/                      # pure-Java APK (no Gradle)
├── build/                        # PyInstaller specs, build scripts, version resource
├── docs/                         # ARCHITECTURE_RESEARCH / BUILD / RELEASE_NOTES
└── tests/                        # 268 unittest cases
```

Three layers: `core` depends only on the standard library and aiohttp and never touches Qt; `ui`
imports `core`; `core` never imports `ui`. Merged files are maintained by the engine itself
(`merge_audio_url`), so the zero-merge path is unaffected.

## Tests

```sh
QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests -t .
```

268 tests (1 skipped). Also `python -m pyflakes ol_downloader tests build` and
`python build/build_windows.py --check`.

## Licence

AGPL-3.0 — see [`LICENSE`](LICENSE). Third-party components and their licences are listed in
[`NOTICE`](NOTICE).

## Products

Multi-Function Downloader is part of the **Orbit Logic** product line.

- Product site: <https://dirty1234dirty-dev.github.io/OrbitLogic/>
- Shop: <https://olithm.com/>
