# OLdownloader browser extension

A Manifest V3 extension for **Chrome** and **Edge** that hands downloads and
page media to the OLdownloader desktop app over a loopback HTTP/WebSocket
bridge. No build step, no bundler, no `node_modules` — `manifest.json`, three
JavaScript files and four locale folders is the whole thing, so what you load
is what you read.

## Install (unpacked)

1. Start OLdownloader (or `oldl serve`).
2. Open `chrome://extensions` (Edge: `edge://extensions`) and enable
   **Developer mode**.
3. **Load unpacked** → select this directory (`extension/chrome`). Installed
   from the packaged exe, **Settings → Browser → Open extension folder**
   reveals it (the app ships this folder inside its own bundle).
4. Click the toolbar button → **Settings → Browser** in the app shows a six
   digit code → type it into the extension → **Connect**.

Both browsers use the same folder; nothing is Chrome-specific.

## What it does

| Feature | Where |
| --- | --- |
| Pairing (six digit code → long-lived token) | `background.js` → `POST /api/v1/pair` |
| Port discovery across 24 loopback ports | `background.js` → `probe()` |
| Take over downloads the browser starts | `chrome.downloads.onCreated` |
| Network media sniffing (`media`, `.mp4`, `.m3u8`, …) | `chrome.webRequest.onBeforeRequest` |
| DOM media scanning + resource timing + MutationObserver | `content.js` |
| Live task list, pause/resume/folder | popup → `/api/v1/state` and `/api/v1/tasks/{id}/action` |
| Site panel: YouTube / Bilibili / TikTok streams, Bilibili parts | popup → `POST /api/v1/parse` |
| Context-menu download of a link or the whole page | `contextMenus` |
| Web console link | popup footer → `GET /` |

On YouTube, Bilibili and TikTok the popup shows a dedicated media panel instead
of relying on the generic sniffer, because those pages never expose the media
in the DOM. It calls the app's parser and renders whatever it returns:

- **YouTube** — one row per stream, with the resolution/bitrate label and the
  app's recommended one tagged. The app ships yt-dlp embedded, so this list is
  populated out of the box; rows that carry only a video track are labelled
  `video only` (current YouTube has no muxed progressive format, so joining
  audio back needs ffmpeg — a Windows-side limitation the label makes visible).
- **Bilibili** — the **parts** of a multi-page upload (a row per `P`) above the
  qualities of the selected part. A part row sends its `?p=N` page URL, which
  the app's own extractor resolves; a quality row sends the concrete stream.
- **TikTok** — the watermark-free progressive stream(s).

Rows marked `resolved` are handed to the app as-is, so a CDN URL that has no
file extension (YouTube's `googlevideo` links) is not fetched a second time to
guess its type.

Captured resources are deduplicated by URL, capped at 60 in
`chrome.storage.local`, and batched to the app at most once per second — a
page segmenting a video into hundreds of requests produces one POST, not one
per segment.

## Security model

Mirrors `ol_downloader/core/server/bridge.py`, which is the authority:

- the extension only ever connects to `http://127.0.0.1` (ports 9876–9899);
- the token is obtained by typing the app's six digit pairing code and is
  stored in `chrome.storage.local`;
- nothing is executed from a remote origin — the manifest declares no remote
  code and no `eval`;
- the app rejects any `Host` header that is not loopback and rate-limits
  pairing attempts, so neither a hostile page nor a script guessing six
  digits can drive the socket.

## Locales

`_locales/{en,zh_CN,zh_TW,ru}` matches the desktop app's four languages;
`default_locale` is `en`. Chrome picks the folder from the browser's own
language setting, which is independent of the language chosen inside the app.
