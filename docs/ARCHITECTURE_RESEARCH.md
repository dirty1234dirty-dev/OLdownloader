# OLdownloader — Downloader Architecture Research

Research date: 2026-10-09
Primary reference: local clone of **Ghost-Downloader-3 (gd3)** at
`C:\Users\dirty\AppData\Local\Temp\opencode\refs\gd3` (read directly).
Secondary references: 7 GitHub repos researched via GitHub API trees + `raw.githubusercontent.com`.

Table of contents:

1. [Ghost-Downloader-3 (primary, GPLv3)](#1-ghost-downloader-3-primary)
2. [yt-dlp (Unlicense)](#2-yt-dlp)
3. [bezzad/Downloader (MIT, C#)](#3-bezzaddownloader)
4. [putyy/res-downloader (Apache-2.0, Go)](#4-putyyres-downloader)
5. [soimort/you-get (MIT)](#5-soimortyou-get)
6. [lingochamp/FileDownloader (Apache-2.0, Java/Android)](#6-lingochampfiledownloader)
7. [JoeanAmier/TikTokDownloader (GPL-3.0)](#7-joeanamiertiktokdownloader)
8. [ScottSloan/Bili23-Downloader (GPL-3.0)](#8-scottsloanbili23-downloader)
9. [Consolidated OLdownloader design](#9-consolidated-oldownloader-design)
10. [License compatibility warning](#10-license-compatibility-warning)

---

## 1. Ghost-Downloader-3 (primary)

**Repo**: local clone, `pyproject.toml` name `ghost-downloader-3`, version 4.3.5.
**Purpose**: multi-protocol desktop downloader (Windows/macOS/Linux) + Android sharing one
business engine; browser extension pushes captured resources into the app.
**License**: **GNU GPL v3** (root `LICENSE`, first line "GNU GENERAL PUBLIC LICENSE Version 3").
Python ≥ 3.13, PySide6 + qfluentwidgets UI, `wreq` (Rust reqwest binding) HTTP client with
TLS-fingerprint emulation, `winloop`/`uvloop` event loop, `libtorrent`, `aioftp`, `m3u8`, `mpegdash`,
`loguru`.

### 1.1 Module layout

```
Ghost-Downloader-3.py        # entry: logging hook, qconfig.load, singleton app, wires Engine→MainWindow
app/
  engine.py                  # Engine: constructs & orders all services (50 lines, pure wiring)
  startup.py                 # createEngine(): CoroutineRunner(winloop/uvloop loop, QTimer dispatcher),
                             # loadPacks(), seedPacks(), translators
  loader.py                  # pack discovery: manifest.toml → importlib spec_from_file_location,
                             # dependency topological order w/ cycle & missing-dep detection
  client.py                  # buildClient()/toEmulation(): wreq client + browser TLS fingerprint registry
  sources.py                 # multi-source (github/gitcode) release/raw fetch w/ asyncio.staggered_race
  signal.py                  # Signal/BoundSignal: descriptor-based, WeakMethod slots (Qt-free)
  signal_bus.py              # SignalBus(QObject): 3 process-level events only
  checksum.py, format.py, i18n.py, install.py, update.py, bootstrap_list.py
  config/cfg.py              # QConfig ConfigItem tree (download, category, browser, aria2rpc, network…)
  config/paths.py, config/constants.py
  models/task.py             # TaskStatus, TaskError, TaskOptions(+Resource/Page/Merge variants),
                             # TaskFile, TaskStep, Task (494 lines — the whole domain model)
  models/pack.py             # TaskParser, PackConfig, BinaryRuntime, PackManifest, FeaturePack
  models/serialization.py    # dataclass ↔ dict, polymorphic "type": "module.Class" dispatch
  services/
    task_service.py          # TaskStore + TaskQueue + TaskService (685 lines) — the only public verb surface
    task_draft.py            # DraftItem/TaskDraft: parse-before-confirm flow, SequenceMatcher diffing
    feature_service.py       # parser priority routing, card/page/runtime factory, association registry
    speed_meter.py           # global 1 Hz speed tick + cooperative speed limit
    coroutine_runner.py      # own event-loop thread + thread-safe submit/cancel/post
    aria2_rpc.py             # minimal aria2 JSON-RPC (HTTP + WebSocket) adapter
    browser_service.py, port_listener.py, category_service.py, name_conflict_queue.py,
    runtime_status.py, update_service.py, plan.py, websocket_stream.py, clipboard (view/shell)
  platform/                  # desktop.py, application.py, filesystem.py, sysio.py (pwrite/ftruncate),
                             # android.py, windows.py, file_association.py, url_scheme.py, run_at_login.py
  view/                      # pages/, cards/, dialogs/, components/, shell/ (tray, dock, clipboard),
                             # windows/ (main, oobe), qfw_patch.py — pure presentation
features/                    # "FeaturePack" vertical slices, each a folder with manifest.toml:
  http_pack/  ftp_pack/  m3u8_pack/  yt_dlp_pack/  bili_pack/  ffmpeg_pack/
  bittorrent_pack/  ed2k_pack/  github_pack/  huggingface_pack/  jack_yao/
docs/adr/                    # 18 architecture decision records (very high signal)
tests/, scripts/, tools/, browser_extension/
```

**Constitution** (`CLAUDE.md`): Zen rules (flat > nested, explicit > implicit, YAGNI), a closed
**verb table** (`load/fetch/probe/parse/match/build/create/to/set/update/add/start/pause/stop/
remove/delete/run/supervise/...`), banned actor names (`manager/controller/coordinator/provider/
repository/facade/pipeline/context`), signal naming `{noun}{PastParticiple}`, and a 4-phase
`__init__` (`_initWidget/_initLayout/_bind`) for all QWidgets. Services own private state and
communicate only via signals; services never hold View references.

### 1.2 Task state machine

Five states only (`app/models/task.py:27`):

```python
class TaskStatus(IntEnum):
    WAITING = auto(); RUNNING = auto(); PAUSED = auto(); COMPLETED = auto(); FAILED = auto()
```

* **Task status is derived, not stored**: `Task.updateStatus()` (`task.py:340`) recomputes from the
  *selected* steps: any `FAILED` → FAILED; all `COMPLETED` → COMPLETED (sets `completedAt`, back-fills
  `fileSize` from received bytes); any `RUNNING` → RUNNING; all `PAUSED` → PAUSED; else WAITING.
* Steps carry the same enum. `TaskStep.setStatus()` normalizes side effects (COMPLETED ⇒ progress=100,
  speed=0, error=None) and re-derives the parent task status.
* **Task-level verbs** fan out to steps: `Task.setStatus(RUNNING)` resets FAILED steps to WAITING
  first; `reset()` clears progress/checksums for redownload.
* Queue lives outside the model: `TaskQueue` keeps `_waiting: list[str]` and `_running: {taskId:
  workId}`; `TaskService._pump()` dispatches while `runningCount < cfg.maxTaskNum`, `_rebalance()`
  demotes overflow running tasks back to WAITING when maxTaskNum shrinks.
* Lifecycle verbs in `TaskService`: `add / start / pause / delete / redownload / edit / setCategory /
  updateSelection / startAll / pauseAll / resumeSaved / stop / flush`.
  Mutations that must not race a running coroutine go through `_cancelWork(task, finished=cb)` —
  cancellation completes first, then the callback runs (pause, edit, redownload, delete all use this).
* **Not states**: Seeding (separate `_seeding` work map, task stays COMPLETED — ADR 0011),
  Checksum (separate `_checksums` map), Pausable (derived from the running step's `canPause`),
  Name Conflict (queue + dialog flow, task not yet in store).
* Persistence: `TaskStore` writes `tasks.jsonl` (one JSON object per line), atomic via `.tmp` +
  `replace()`, debounced 0.2 s (`_flushSoon`/`_debouncedFlush`). Polymorphic records: `toDict()`
  adds `"type": "<module>.<ClassName>"`, `fromDict()` resolves through `Task._registry` /
  `TaskStep._registry` populated by `__init_subclass__`, with bare-classname backward-compat fallback.

### 1.3 Download engine — segmentation **without a merge step**

This is gd3's central trick, implemented in `features/http_pack/task.py` (`HttpTaskStep`, 473 lines):

1. **Probe** once with `Range: bytes=0-0` to resolve redirects (`_effectiveUrl`) and range support;
   `fileSize`, `canUseRangeRequests`, `httpByteOffset`, `lastModified` come from the parser.
2. **Pre-allocate the final file**: `os.open(outputPath, O_RDWR|O_CREAT)` then `ftruncate(fd, fileSize)`.
   The file being written *is* the final placeholder — there are no `.part` segment files.
3. **Subworkers = byte ranges**: `_buildSubworkers()` splits `[0, fileSize)` into `subworkerCount`
   (default 8, config `preBlockNum`, range 1–256) contiguous ranges; each `HttpSubworker` holds
   `index, start, end, receivedBytes`.
4. **Positional writes**: each subworker streams its range and calls
   `pwrite(fd, chunk, subworker.position)` (`app/platform/sysio.py`). Because every subworker writes
   into the *same* pre-sized file at its own absolute offset, segments are already in final order —
   **no concatenation/merge/move step exists at all**. Completion = all ranges done → delete record.
5. **Resume record** lives *next to* the output as `{outputPath}.ghd` (ADR 0015 "part path beside each
   output"): fixed 24-byte records `struct.pack("<QQQ", start, position, end)` per subworker, rewritten
   every second by `_supervise()` (seek 0 / write / flush / truncate). `_loadRecord()` rebuilds
   subworkers on restart; `canPause` is `canUseRangeRequests` (a non-range stream can't resume).
6. **Dynamic load balancing**: `_reassignSubworker()` splits the slowest subworker's *remaining*
   range in half and spawns an extra subworker task, throttled to one split per 0.2 s and only when
   remaining ≥ `cfg.maxReassignSize` (default 512 KiB). After resume it re-splits until it reaches the
   configured subworker count again.
7. **Auto speed-up** (`_autoSpeedUp`): keeps a 5-sample speed history, requires <15 % deviation
   (steady state), adds 4 subworkers, then checks after 5 s whether `speedRatio ≥ 0.8 × workerRatio`;
   if not, permanently disables acceleration for that step.
8. **Degradation paths**: `RangeNotSupportedError` (HTTP 200 mid-flight) → drop to single stream
   (`canUseRangeRequests=False`, `ftruncate(0)`, delete record, restart); `PermanentDownloadError`
   for 400/401/403/404/405/410/451 or `cf-mitigated`; fatal errnos (`ENOSPC/EDQUOT/EROFS/EIO/39/112`)
   abort immediately; everything else retries every 5 s.
9. **Concurrency**: `asyncio.TaskGroup` of subworker tasks + a `_supervise()` task; `CancelledError`
   → PAUSED; `ExceptionGroup` unwrapped to a single `TaskError`.
10. **Cleanup**: on success the `.ghd` record is deleted; optionally restores `Last-Modified` mtime;
    `Task.run()` deletes `partPath` when the whole task completes.
11. **Where merging *does* happen**: only for media that genuinely needs muxing. `ffmpeg_pack` provides
    `FFmpegStep`/`FFmpegResourceStep`; `bili_pack` (`BilibiliVideoStep`+`BilibiliAudioStep`+
    `BilibiliMergeStep`) and `yt_dlp_pack` (`YouTubeMergeStep` → ffmpeg subprocess) run mux as a
    normal `TaskStep` in the step list, so merge failure/pause/retry is modeled like any other step.
    `m3u8_pack` shells out to a downloader (m3u8→`FFmpegStep` binary-merge option).
12. **Container trick worth copying** (`app/container.py`, 403 lines): for YouTube *range-clipped*
    downloads it parses MP4 `sidx`/`moov` boxes or WebM `Cues`, computes byte ranges for a time span,
    and patches `stco/co64` chunk offsets + `mvhd/tkhd/mdhd` durations so the clipped header is valid —
    no ffmpeg remux needed for the common case.

Related engine pieces:

* **`app/services/speed_meter.py` (56 lines)**: `addSpeed(n)` accumulates bytes; a 1 Hz coroutine
  ticks `currentSpeed = bytes; bytes = 0` and emits `speedChanged`; `waitForSpeedLimit()` is a
  cooperative `while isSpeedLimitEnabled and bytes > speedLimitation: sleep(0.1)` awaited after every
  chunk write. Speed limit is *global*, opt-in, with remembered rate (ADR 0001: disabling keeps value).
  `TaskService._refreshSpeedMeter()` starts/stops the meter with the last running task/seed.
* **`app/services/coroutine_runner.py`**: one daemon thread runs the loop; `submit(coro, done, failed,
  owner=widget)` returns `wrk_<uuid>`; results marshalled back to the UI thread through an injected
  dispatcher (`QTimer.singleShot(0, application, fn)`); `cancel(workId, finished=cb)` supports
  "cancel then continue"; `owner=QWidget` auto-cancels on widget `destroyed` and guards callbacks with
  `shiboken6.isValid`. ADR 0012: dispatcher thread owns all service state; loop thread owns sockets;
  no locks anywhere.
* **`app/client.py`**: `buildClient()` assembles wreq `ClientConfig` (TLS verify, proxy from
  `cfg.proxyServer` with system fallback, redirect limit 10, read timeout) and applies a browser
  **emulation profile** (chrome/edge/firefox/safari/okhttp families, version-pinned from
  `Emulation.*` names); `matchIdentityPreset(host)` applies per-host identity presets (e.g. pretend
  to be a native client for `*.pcs.baidu.com`); `matchEmulation(sourceUa)` mirrors a provided UA.
* **`app/sources.py`**: update/asset fetches race GitHub + GitCode via `asyncio.staggered_race`
  (50 ms stagger) and `asyncio.gather` with "highest version wins"; raw probes use `Range: bytes=0-0`.

### 1.4 Config

`app/config/cfg.py` subclasses qfluentwidgets `QConfig`; every setting is a typed `ConfigItem` with
validator + serializer (`downloadFolder`, `maxTaskNum` 1–10, `nameConflict`, `isSpeedLimitEnabled` +
`speedLimitation`, `preBlockNum`, `autoSpeedUp`, `maxReassignSize`, `clientProfile`,
`headersPresets`, `identityPresets`, browser/aria2 ports & tokens, `closeMode`, language, geometry).
Pack-owned settings are injected into the same `cfg` class by `PackConfig.__init_subclass__`
(prefix `pack_<ClassName>_<attr>`) and loaded by `PackConfig.load()`. Helper functions
(`currentHeaders()`, `proxy()`) sit next to the config object.

### 1.5 Signal bus & signals

* `app/signal.py`: framework-agnostic `Signal` descriptor + `BoundSignal`; slots connected with
  `WeakMethod` (auto-disconnect on GC), optional `owner.destroyed` unhook. Services expose
  `taskAdded/taskRemoved/taskStarted/taskPaused/taskCompleted/taskFailed/tasksAllCompleted/
  queueChanged/diskSpaceInsufficient/nameConflicted/checksum* /seeding*` etc.
* `app/signal_bus.py`: a `QObject` with only 3 process-level events (`activationRequested`,
  `openUriRequested`, `exceptionCaught`) — deliberately *not* for task/business signals.

### 1.6 FeaturePack / plugin system

* A pack = folder with `manifest.toml` (`entry`, `class`, `dependencies`, `version`, `gdMinVersion`),
  loaded via `importlib.util.spec_from_file_location(..., submodule_search_locations=[packDir])`
  (`app/loader.py`). Dependency graph is topologically ordered; cycles/missing deps skip the pack.
* `FeaturePack` API (`app/models/pack.py`): `parsers: list[type[TaskParser]]`, `config: PackConfig`,
  `taskCardClass/draftCardClass/optionCards/editCards/detailCards`, `runtimes(): BinaryRuntime[]`,
  `fileTypes()`, `uriSchemes()`, `pages()`, async `activate()/deactivate()`.
  The service injects `pack.parse`, `pack.addTask`, `pack.submit` at registration.
* `TaskParser` has `priority` (list sorted ascending), `match(options)`, `matchPassive(options)`,
  `async parse(options) -> Task`; `FeatureService.parse()` picks the first match, after applying the
  host identity preset; `delegate = pack.parse` lets one pack chain to another (e.g. http fallback).
* Distribution: **Seed Features** (`features/`, read-only, shipped) are synced into a mutable
  `APP_DATA_DIR/features/` by version comparison (`seedPacks`); updates arrive as packs staged by
  `UpdateService` and applied on restart.
* `BinaryRuntime` models external tools (ffmpeg, aria2?, etc.) with `probeVersion/install/delete`,
  install folder ownership rules (only touch own files) — ADR 0017: runtime install is **not** a Task.

### 1.7 aria2 RPC compatibility

`app/services/aria2_rpc.py` (229 lines) is a *minimal* drop-in endpoint, not an aria2 clone:
`PortListener` on loopback (`cfg.aria2RpcPort` default 16800) speaks raw HTTP + WebSocket upgrade
(`websocket_stream.py`), CORS preflight, 2 MiB request cap, `token:` secret param with 1 s delay on
mismatch. Implemented methods: `aria2.getVersion`, `aria2.getGlobalOption`, `aria2.addUri`
(headers parsed from `header`/`user-agent`/`referer` options, `dir`, `out`). `addUri` →
`featureService.parse()` → either `taskService.add()` or a task-draft prompt
(`cfg.shouldDraftTakenDownload`). Gid is a random hex token (fire-and-forget; behavior "以 aria2 原始实现为准").

### 1.8 Task creation flow (Task Draft)

`app/services/task_draft.py`: `DraftItem(url, parseId, task, error, categoryOverride,
confirmedOptions)`. `setUrls()` diffs old/new URL lists with `difflib.SequenceMatcher` so unchanged
URLs keep their in-flight parse; each URL parses via `coroutineRunner.submit(featureService.parse(...))`.
States: Parsing / Resolved / Failed (Failed not terminal — `refresh(url)` retries). `confirm(autoStart)`
emits `taskConfirmed` per item, or stashes `confirmedOptions` if still parsing so the parse result
auto-confirms later. Browser extension & aria2 & clipboard all feed this same draft path.

### 1.9 Name conflict & placeholders (worth stealing wholesale)

ADR 0014: **disk is the truth**. `TaskStore.add()` creates a *Placeholder* (0-byte file / empty dir)
for every final path with `exist_ok=False` (Windows `O_EXCL` semantics); `FileExistsError` ⇒ conflict.
Choices: `keepBoth` (append `(1)` before extension), `overwrite` (via injected `deleteRecoverably` =
move to trash; falls back to keepBoth), `ask` (returns `None`, `nameConflicted` signal → queue → dialog).
Unfinished tasks' placeholders are never overwritten. Replacing a completed task's path only removes
the old *record* ("Replace", not delete). Placeholders are held for the task's whole life and released
on removal; unfinished output + `.ghd` are always deleted with the task.

### 1.10 UI separation & Android

* `app/view/**` never owns state; it holds service references and connects to signals; cards are
  resolved per-pack by `FeatureService.taskCard/draftCard/createEditDialog`.
* Android: same `Engine`, platform differences injected at construction (`app/platform/android.py`,
  Chaquo `nativeLibraryDir`); each pack ships an optional `android.py` projection module (e.g.
  `features/http_pack/android.py` exposes `editFields(task)` for the Kotlin side); the Kotlin
  `Bridge` enters the engine only through a single `request` entry point (ADR 0012) and the engine's
  dispatcher thread owns all state.

### 1.11 Borrowable ideas (gd3)

1. Pre-allocate final file + `pwrite` at absolute offsets ⇒ **zero merge/copy step** and O(1) resume.
2. Tiny fixed-size binary resume record beside the output (`{p}.ghd`, `<QQQ` triples), rewritten 1 Hz.
3. Derived task status from steps + a queue outside the model; cancel-then-continue (`finished` cb).
4. Placeholder/O_EXCL name-conflict resolution with trash-based overwrite fallback.
5. Parser registry with priorities + `matchPassive` (clipboard sniff) + draft-before-confirm UX.
6. One event-loop thread, thread-safe `submit/cancel/post`, UI callbacks re-dispatched via Qt timer —
   no locks (ADR 0012).
7. FeaturePack manifest + dependency-ordered loader + seed/runtime split for update-safe plugins.
8. Speed meter as a byte counter + cooperative waiter (works for every protocol, not just HTTP).
9. aria2 JSON-RPC shim as an *adapter*, not a rewrite.
10. Closed verb/naming vocabulary (`CLAUDE.md`) keeping the domain language consistent.

---

## 2. yt-dlp

**Repo**: https://github.com/yt-dlp/yt-dlp · language Python · **License: Unlicense (public domain)**
(verified from `LICENSE`: "free and unencumbered software released into the public domain").
Very actively maintained (last push 2026-09-27; ~2,690 open issues — the cost of covering the whole web).

### Purpose

Feature-rich CLI audio/video downloader; the de-facto extractor standard.

### Key modules (from repo tree)

* `yt_dlp/YoutubeDL.py` — orchestrator: options, `extract_info`, format selection, download pipeline,
  post-processing, overwrites.
* `yt_dlp/extractor/` — **976 files**; `common.py` (`class InfoExtractor`, ~8 k lines) is the base
  class; `_extractors.py`/`extractors.py` are the generated registries; `generic.py` = fallback
  extractor; `commonprotocols.py`, `unsupported.py`, `abc.py` (lazy base).
* `yt_dlp/downloader/` — `common.py` (base `FileDownloader`), `http.py` (range/multi-connection),
  `hls.py`/`dash.py`/`fragment.py` (fragmented, resume via `.part` + frag files), `f4m.py`, `ism.py`,
  `rtmp.py`, `external.py` (aria2c/axelwget delegates), `websocket.py`, `mhtml.py`.
* `yt_dlp/networking/` — pluggable request backends (`_urllib`, `_requests`, `_curlcffi` w/
  TLS impersonation, `_websockets`), `exceptions.py`, `impersonate.py`.
* `yt_dlp/postprocessor/` — `ffmpeg.py`, `embedthumbnail`, `metadataparser`, `modify_chapters`,
  `sponsorblock`, `movefilesafterdownload`, `exec`.
* `yt_dlp/plugins.py` — external plugin loading; `cookies.py`, `cache.py`, `utils/` (`traversal.py`
  `traverse_obj` is the canonical safe data-extraction helper).

### Core abstractions worth borrowing

* **`info_dict` (media info) with a documented key schema**; `formats[]` entries
  (`url, format_id, ext, width/height, vcodec/acodec, tbr, protocol, http_headers, fragments[]`),
  plus `entries` for playlists and `urltransparent`/`url_result` for delegating to another extractor.
* **Extractor registration & selection**: `_VALID_URL` regex + classmethod `suitable(url)` /
  `_match_id`, ordered `_extractors` list, `suitable()` first-match, `working()`/`IE_KEYS`, lazy
  import for startup speed (`devscripts/make_lazy_extractors.py`).
* `InfoExtractor` helper surface: `_search_regex/_search_json/_html_search_meta/_og_search_*`,
  `_download_webpage/_parse_json/_parse_xml`, `report_*`, `raise_geo_restricted`,
  `playlist_result/url_result` — a complete "scrape safely, fail non-fatally" toolkit.
* Generic extractor ladder (direct media URL → oEmbed → embedded players → HTML5 video → redirects),
  i.e. **a last-resort extractor that always runs after specific ones**.
* Post-processor chain as separate pipeline stage after download (metadata embed, chapters, remux).
* External downloader delegation (`aria2c`) and `--downloader-args` escape hatch.

### Notable bugs / limitations

* Not a download manager: no persistent task queue, no pause-all/resume-all across restarts as an app
  feature (it has `--continue`/resume for segments but no queue/priority model).
* Fragmented-media resume relies on `.part` + `.frag` files next to output; delete/merge semantics are
  simpler than gd3's placeholder model (overwrites/renames happen at the end).
* Extractors break constantly (web churn) — huge maintenance tail; some extractors legally restricted
  (`report_drm` refuses DRM).
* Codebase is large and legacy-styled (class-level IE registry, metaclass-free but heavily
  classmethod-based); steep forking cost.

### Features worth porting

Extractor registry + `_VALID_URL` matching; `info_dict`/`formats` schema; generic fallback extractor;
`traverse_obj`-style safe extraction; post-processor chain; format selection/resolution ranking;
plugin directory (`yt_dlp/plugins`); subtitle/automatic-caption handling; `--print`/JSON output modes.

---

## 3. bezzad/Downloader

**Repo**: https://github.com/bezzad/Downloader · language C# (.NET 8+) · **License: MIT**
(verified `LICENSE`: "MIT License … Copyright (c) 2021 Behzad Khosravifar"). Active (push 2026-10-04,
0 open issues).

### Purpose

Library-first multipart HTTP download engine with async progress events; ships a separate GUI
(`Downloader.Desktop`).

### Key modules (`src/Downloader/`)

`DownloadService`/`AbstractDownloadService` (facade), `DownloadBuilder` (fluent API),
`DownloadConfiguration`, `RemoteFileResolver` (HEAD/Range probe without downloading),
`Chunk` + `ChunkHub` (chunk creation/validation from config), `ChunkDownloader` (per-chunk worker),
`ConcurrentStream`/`ConcurrentPacketBuffer` (ordered writes into one file),
`Packet`, `Bandwidth`/`ThrottledStream` (speed limit + measurement),
`PauseToken`/`PauseTokenSource`, `TaskStateManagement` (state + `AggregateException`),
`Serializer/JsonBinarySerializer` (persist package), `SocketClient`, `Request`/`RequestConfiguration`,
`DownloadPackage` (chunks + streams + resume data), `FileExistPolicy`, exceptions
(`IncompleteDownloadException`, `FileExistException`), `Downloader.Test` (unit + integration +
dummy HTTP server).

### Core abstractions worth borrowing

* **ChunkHub**: validates `Content-Length`/`Accept-Ranges`/`Content-Range`, computes chunk count/size,
  and rebuilds chunks for resume — same responsibility as gd3's `_buildSubworkers`.
* **Retry with exponential backoff + full jitter**, capped at `MaxBackoffMs = 10 s`
  (`ChunkDownloader.GetBackoffDelay`), plus `IsChunkIncomplete()` distinction between sized and
  open-ended chunks.
* **Embed resume metadata inside the target file** (`.download` temp extension + embedded package
  JSON) so "automatic resume" needs no sidecar file; `RemoteFileResolver` for name/size/range probe.
* Documented **fallback-to-single-chunk conditions**: missing `Content-Length`, `Accept-Ranges: none`,
  missing `Content-Range`, and `Content-Encoding` compressed responses (Range addresses the
  *compressed* stream) — a checklist gd3 handles via `RangeNotSupportedError` + `accept-encoding:
  identity`.
* `PauseToken` pattern: pause is a cooperative token checked inside the read loop (fast pause), and
  `ThrottledStream` wraps the source for both speed cap and measurement.

### Notable bugs / limitations

* C#/.NET only — ideas are portable, code is not (MIT makes adaptation fine).
* Temp-then-rename (`.download`) contradicts gd3's no-rename approach; doubles peak metadata work
  and means the final name appears only at completion.
* Older versions had gaps around resume-after-stop and null refs — now covered by dedicated
  regression tests (`RetryAfterStopStressTest`, `StopRaisesNoNullReferenceTest`, `Issue226/231/236`),
  i.e. the *tests* are the artifact to copy as much as the code.

### Features worth porting

Chunk validation matrix; backoff+jitter; embedded resume metadata; `RemoteFileResolver`; bandwidth
accounting; fluent builder; in-memory vs on-disk multipart; "download a specific byte range" API.

---

## 4. putyy/res-downloader

**Repo**: https://github.com/putyy/res-downloader · language Go (+ Wails/Vue) ·
**License: Apache-2.0** (verified `LICENSE`: Apache License Version 2.0). Active (push 2026-10-04).

### Purpose

Cross-platform **resource sniffing** tool: MITM proxy captures WeChat Channels/mini-programs,
Douyin, Kuaishou, Xiaohongshu, live streams, m3u8, music sites, etc., then downloads them.

### Key modules (`core/`)

`proxy.go` (goproxy MITM w/ cert install), `middleware.go` (`Middleware`/`HandleApi`),
`rule.go` (`Rule`/`RuleSet`: `*`, `*.domain`, `!negation` include/exclude rules loaded from config
text), `resource.go` (`Resource`: dedupe `markMedia`, type filtering by MIME, `download`,
`parseHeaders`, WeChat `wxFileDecode`), `downloader.go` (`FileDownloader` + `DownloadTask`:
N parallel tasks, progress chan, `verifyDownload`), `plugins/plugin.default.go`,
`plugins/plugin.qq.com.go`, `shared/plugin.go` (`Bridge` callbacks + `Plugin` interface with
`Domains()/OnRequest()/OnResponse()`), `shared/base.go` (Wails events `Send`), `aes.go`,
`storage.go`, `config.go`, `system_{os}.go`; `frontend/` Vue UI; `docs/` docsify site.

### Core abstractions worth borrowing

* **Sniffing as a source, not a protocol**: proxy observes traffic, turns matches into
  `MediaInfo` records emitted to the UI (`progressEventsEmit`), then hands off to its own downloader.
* **Plugin interface per domain**: `Domains() + OnRequest + OnResponse` with a `Bridge` for host
  callbacks — a clean way to add site-specific decoding (e.g. WeChat encrypted file) without touching
  the core proxy.
* **Rule engine** for capture filtering: allow-all `*`, wildcard `*.domain`, negative `!domain`,
  comments `#` — cheap, user-editable, and reusable for "which URLs may become tasks".
* Resource dedupe/mark map (`MediaIsMarked/MarkMedia`) so repeated identical requests in a page
  don't flood the list.
* Multi-task downloader with its own progress channel + verification pass.

### Notable bugs / limitations

* MITM requires **installing a CA certificate** and granting network permission (README warns
  explicitly); TLS-pinned apps cannot be sniffed without extra work.
* Author states maintenance is slow ("个人事务原因… Issue/PR 响应会比较慢").
* Go + Wails stack doesn't port to Python directly; only the *shape* (proxy → rules → plugin →
  resource list → downloader) is reusable.
* Win7 users must stay on v2.3.0 (newer runtime drop).

### Features worth porting

Sniffer subsystem (`ol_downloader/core/sniff/`): local HTTP(S) proxy + rule set + plugin hooks +
resource list → "create task" bridge. Content-type → category mapping. Progress events over a UI bus.

---

## 5. soimort/you-get

**Repo**: https://github.com/soimort/you-get · language Python · **License: MIT** (verified
`LICENSE.txt`: "MIT License … 2012-2024 Mort Yao"). Still receiving commits (push 2026-10-06) but
385 open issues; large site matrix with many stale extractors.

### Purpose

"Dumb downloader that scrapes the web" — CLI downloader with per-site extractors.

### Key modules (`src/you_get/`)

`common.py` (~1.9 k lines: HTTP helpers `get_content/post_content/url_size/url_info/url_locations`,
`download_urls`, `url_save`, `download_url_ffmpeg`, progress bars, proxy/cookie handling, CLI
`script_main`), `extractor.py` (`Extractor`, `VideoExtractor`), `extractors/*` (~100 site modules
incl. `universal.py`, `bilibili.py`, `youtube.py`), `processor/` (`ffmpeg.py`, `join_flv.py`,
`join_mp4.py`, `join_ts.py`), `json_output.py`, `util/`.

### Core abstractions worth borrowing

* **`VideoExtractor` lifecycle**: `prepare()` (fetch metadata) → `extract()` → `download()`, with
  state on the instance: `streams{}`, `dash_streams{}`, `audiolang`, `caption_tracks`,
  `danmaku/lyrics`, and `stream_types` class attribute ordering formats. Mirrors yt-dlp's info_dict
  in a smaller shape.
* **`url_to_module()` dispatch**: normalize host → strip `.com.cn` → take second-level domain → look
  up `SITES` dict → `import_module('you_get.extractors.<site>')`; on miss, follow `get_location()`
  redirect and retry; final fallback = `extractors.universal`. A very cheap **registry-free extractor
  router** (dynamic import by domain) with a universal fallback — worth combining with yt-dlp's
  regex matching.
* Format/stream id printing helpers (`p_stream`, `p_i`) and `--json` output for structured use.
* Segmented merge helpers (`join_ts`/`join_mp4`) — the *classic* merge approach gd3 deliberately
  avoids for plain HTTP but still needs for FLV/TS chains.

### Notable bugs / limitations

* Synchronous/blocking `urllib`-style IO with module-level globals (proxy, cookies) — no concurrency,
  no queue, no resume across runs.
* Flat untyped dicts for stream metadata; heavy use of `try/except: pass` around stream ordering.
* Site extractors bit-rot; many require `faker` headers or fail silently (`general_m3u8_extractor`
  is minimal).
* CLI-centric: no persistent task store, no progress persistence.

### Features worth porting

Domain → extractor dynamic routing + universal fallback; `match1/matchall/r1` regex helpers (yt-dlp
has stronger equivalents); simple `streams`-dict model for small extractors; json output mode.

---

## 6. lingochamp/FileDownloader

**Repo**: https://github.com/lingochamp/FileDownloader · language Java (Android) ·
**License: Apache-2.0** (verified `LICENSE.txt` and `library/LICENSE`: Apache License 2.0).
**Effectively in maintenance mode**: last push 2024-08-04, 193 open issues; README explicitly says
unit-test coverage is very low and all new development happens in its successor **okdownload**.

### Purpose

Android multi-task download engine: multitask, multithread (multi-connection), breakpoint resume,
high concurrency, single/multi-process.

### Key modules (`library/src/main/java/com/liulishuo/filedownloader/`)

`FileDownloader` (entry + `init` with custom components), `services/` (download service,
`NoDatabaseImpl`), `download/` (`DownloadLaunchRunnable` — task splitter/launcher,
`DownloadRunnable`, `FetchDataTask` — per-connection byte pump, `ConnectTask`,
`ConnectionProfile`, `DownloadStatusCallback`, `ProcessCallback`),
`connection/` (`FileDownloadConnection` interface, `FileDownloadUrlConnection`, `RedirectHandler`,
`DefaultConnectionCountAdapter`), `database/` (`FileDownloadDatabase`, `RemitDatabase` — *remit*
writes to SQLite so each chunk's breakpoint is flushed only when safe, `SqliteDatabaseImpl`),
`model/ConnectionModel`, plus queue/status listeners elsewhere.

### Core abstractions worth borrowing

* **Component swap table** (the most valuable part): `Connection`, `OutputStream`,
  `Database`, `ConnectionCountAdapter`, `IdGenerator`, `ForegroundServiceConfig` — all replaceable via
  `DownloadMgrInitialParams.InitCustomMaker`. OLdownloader should expose exactly this kind of seam.
* **`RemitDatabase`**: persist breakpoint info with controlled commit frequency (not per byte) —
  the durable-resume equivalent of gd3's 1 Hz `.ghd` rewrite.
* `ConnectionCountAdapter`: decide multi-connection count *per file/URL* rather than a global knob.
* Android lifecycle lessons: foreground service from 8.0, `FOREGROUND_SERVICE` permission, cleartext
  policy on 9.0 — directly relevant to the Android parity plan.
* `RedirectHandler` + `ConnectionModel` (serializable request snapshot) as the resume unit.

### Notable bugs / limitations

* Dead-ish: superseded by `okdownload`; README says only bug fixes land here; low test coverage is
  self-declared.
* Database write behavior historically caused performance/ANR issues (hence `RemitDatabase`) — a
  caution: batch persistence, never per-chunk synchronous writes on the UI thread.
* Old style (callbacks/interfaces, no coroutines); Java → Python translation needed.

### Features worth porting

Pluggable component registry; connection-count adapter; remitted/batched breakpoint persistence;
foreground-service pattern for Android; id-generation keyed by URL+path (stable task ids).

---

## 7. JoeanAmier/TikTokDownloader

**Repo**: https://github.com/JoeanAmier/TikTokDownloader (now branded **DouK-Downloader**) ·
language Python (≥3.12), aiohttp/httpx · **License: GPL-3.0** (verified `license` file begins
"GNU GENERAL PUBLIC LICENSE Version 3"; GitHub API `spdx_id = GPL-3.0`). Active (push 2026-09-22).

### Purpose

Douyin/TikTok media downloader + data collector with terminal/GUI/WebUI editions, batch & account
scraping, live-stream capture.

### Key modules (`src/`)

`downloader/download.py` (`Downloader`: `run/run_batch/run_general/run_music/run_live`,
semaphore-limited `request_file`, `download_file` writing to a `cache` then `save_file` rename,
`__get_resume_byte_position` + `__update_headers_range` for resume, `__head_file`,
`_download_initial_check`, skip logic `is_downloaded/is_skip`, naming
`generate_detail_name/generate_music_name`, `storage_folder`, `delete`,
`statistics_count`), `extract/extractor.py`, `link/extractor.py` + `requester.py`,
`interface/*` (per-API endpoint models), `models/*` (pydantic-ish dataclasses),
`config/parameter.py` + `settings.py`, `tools/retry.py`, `tools/progress.py`, `tools/session.py`,
`tools/file_folder.py`, `manager/{cache,database,recorder}.py`, `storage/{csv,xlsx,sql,sqlite,mysql,
text}.py`, `module/{cookie,ffmpeg,migrate_folder}.py`, `encrypt/*` (aBogus/msToken… — **unmaintained
by policy**), `gui_edition/`, `tui_edition/`, `cli_edition/`, `application/` (monitor/server modes),
`locale/` gettext i18n.

### Core abstractions worth borrowing

* **Retry decorators** (`Retry.retry`, `retry_lite`, `retry_limited`, `retry_infinite`): wrapped
  functions return bool; loop `max_retry` times with `wait()`; a final "finished" attempt can set
  `self.finished`. Simple, composable, protocol-agnostic — good template for OLdownloader's retry
  policy layer.
* **Skip/dedupe discipline**: `is_downloaded(id)`, `is_skip(id, path)` before any network work;
  HEAD probe (`__head_file`) + `Range` resume position detection before streaming.
* **Cache → rename** (`download_file` writes `cache`, `save_file(cache, actual)`): crash-safe
  completion marker (gd3's placeholder approach is an alternative; choose one and document it).
* **Collision/naming pipeline**: `generate_detail_name` + `storage_folder` + `create_detail_folder`
  + `deal_folder_path` (root/season/author templating) — a full "naming rule" subsystem.
* **Multi-storage sink abstraction** (`storage/manager.py` + csv/xlsx/sql/sqlite/mysql/text) for the
  *metadata* side of downloads (history/records), decoupled from file writing.
* Config snapshot in `config/parameter.py` (single immutable parameter object passed everywhere) and
  gettext-based `locale/` i18n.

### Notable bugs / limitations

* **GPL-3.0** — see license section (copyleft if code is reused).
* Encryption-parameter generation intentionally frozen for compliance reasons (README warning);
  platform features may break and require user-supplied sign code.
* Announced full rewrite for v6.0 (GUI/WebUI) — APIs may churn.
* Concurrency is a plain `asyncio.Semaphore` around requests; no per-connection chunking (single
  stream per file), so no range-parallelism to borrow.

### Features worth porting

Retry decorator family; skip/HEAD/Range resume checks; naming+folder templating; metadata sinks
(csv/xlsx/sqlite); parameter-object config; progress rendering abstraction; i18n layout.

---

## 8. ScottSloan/Bili23-Downloader

**Repo**: https://github.com/ScottSloan/Bili23-Downloader · language Python (PySide6) ·
**License: GPL-3.0** (verified `LICENSE`: "GNU GENERAL PUBLIC LICENSE Version 3"). Active
(push 2026-10-02, 7 open issues).

### Purpose

Cross-platform Bilibili downloader: multi-thread download, audio/video split, danmaku/metadata,
naming rules, categories, batch parse, MCP bridge.

### Key modules

```
src/main.py
src/gui/           # interface/, component/ (download_list model+delegate+proxy, setting cards,
                   # dialogs per feature), sys_tray
src/util/
  download/task/     # info.py (TaskInfo), manager.py (TaskManager), options.py, db.py,
                     # hash_id.py, query_worker.py, reparse_worker.py
  download/downloader/ # downloader.py (TokenBucket, ChunkWorker(QRunnable), Downloader(QObject)),
                     # manager.py, merger.py (Merger), parse_worker.py
  download/parse/     # video_info/audio_info/query_worker
  parse/parser/       # per content type (video/bangumi/space/favlist/history/…), episode/
  ffmpeg/             # command.py, runner.py
  thread/             # pool.py, dispatcher.py, async_.py, worker_base.py
  common/             # enum.py (DownloadStatus…), config.py, signal_bus.py, database.py,
                      # data/naming_convention.py, format/file_name.py, naming_rules.py
  mcp/                # MCP server exposing download/parse/task tools (stdio_bridge)
  network/            # request.py, cdn.py, proxy.py, area.py, download_url.py
```

### Core abstractions worth borrowing

* **`TaskInfo` as nested dataclasses with explicit snapshots** (`src/util/download/task/info.py`):
  `Basic/File/Episode/Download/Options/Naming` sub-objects, `to_dict/from_dict` with field filtering
  via `@lru_cache`'d `_field_names`. Two patterns stand out:
  * **`OptionsInfo`** freezes download options *at task creation* — the docstring explains the bug it
    prevents: user changing settings while a task is queued must not alter that task's behavior.
  * **`NamingInfo`** freezes the naming *template string itself* (not a rule id, since rules can be
    edited/deleted later). Both default to `None` = "not frozen → fall back to current global config",
    preserving old records.
* **`DownloadStatus` enum** (richer than gd3's five):
  `QUEUED=0, PARSING=1, DOWNLOADING=2, PAUSED=3, COMPLETED=4, FFMPEG_QUEUED=5, MERGING=6,
  CONVERTING=7, ADDITIONAL_PROCESSING=8, FAILED=100, FFMPEG_FAILED=101, INVALID=1000`
  (`src/util/common/enum.py:115`). Note `INVALID` = completed-but-file-moved detection.
* **`TokenBucket` rate limiter** shared by all `ChunkWorker`s (`downloader.py:34`) — a cleaner global
  speed limit than gd3's sleep-loop (works per-task and globally, no busy-wait).
* **`ChunkWorker(QRunnable)`** with `generation` counter: `is_generation_active(generation)` makes
  stale workers self-terminate after pause/restart — solves the "old worker writes after resume"
  race without locks.
  Also `_interruptible_sleep`, `_is_retryable_exception` classification, and offset
  `_load_offset/_commit_offset/_get_offsets` (chunk-offset persistence per file).
* **`Downloader._schedule_auto_retry`**: exponential re-queue with a countdown label
  (`_update_retry_label`), separate from user-visible FAILED.
* **`Merger`**: ffmpeg orchestration as a first-class state (`FFMPEG_QUEUED → MERGING → COMPLETED/
  FFMPEG_FAILED`), `stop(timeout)`/`detach()`/`retire_runner()` to survive cancel, progress parsing,
  post-merge rename, optional cover embed/subtitle embed/m4a→mp3/remux, "keep original files".
* **`TaskManager`**: DB-backed queue with `update_async` + **debounced flush batches**
  (`_flush_pending_snapshots`, `_write_updates`), `cancel_many_async`, temp-file cleanup workers,
  `reparse_needed` checks, and a frozen "number token" allocator (`_get_number`/`_rollback_number`)
  to keep episode numbering consistent under batch creation.
* `FileConflictResolution` (`AUTO_RENAME` / `OVERWRITE`), `ProxyMode`, `FFmpegSource`
  (`BUNDLED/SYSTEM/CUSTOM`) enums — small, complete config vocabulary.
* **MCP server** (`src/util/mcp/`) exposing parse/download/task as tools — an easy way to make
  OLdownloader scriptable/agent-accessible.

### Notable bugs / limitations

* **GPL-3.0** — copyleft; see license section.
* Qt coupling in the *download* layer (`ChunkWorker` is a `QRunnable`, `Downloader`/`Merger` are
  `QObject`s) — engine is not headless-friendly; OLdownloader must not copy this (keep core Qt-free,
  like gd3's `CoroutineRunner`).
* Status stored as raw `int` with parallel `status_label` strings (label is UI text in the model).
* Bilibili-specific parse tree is deep; generalizing requires the parser/episode split to be redone.

### Features worth porting

Options/naming snapshot-at-creation; `TokenBucket`; generation-counter workers; auto-retry scheduler;
ffmpeg state machine with detach/stop timeouts; DB write batching; task-id hash
(`hash_id.py`); MCP tool bridge; conflict-resolution enum.

---

## 9. Consolidated OLdownloader design

Goals: **headless Python core**, gd3-style zero-merge engine, yt-dlp-class extraction, pluggable
protocols/sniffing, desktop + Android parity, clean licensing (see §10).

### 9.1 Package layout

```
ol_downloader/
  pyproject.toml
  ol_downloader/
    __init__.py
    core/                         # NO Qt, NO kivy — pure Python + asyncio
      __init__.py
      model/
        status.py                 # TaskStatus IntEnum (5 states) + DownloadPhase (extended labels)
        task.py                   # Task, TaskStep, TaskFile, TaskError, TaskOptions (+variants)
        serialization.py          # dataclass<->dict, polymorphic "type" registry (gd3 pattern)
        naming.py                 # NameRule, template render, sanitize (port Bili naming snapshots)
      engine/
        runner.py                 # LoopRunner: own thread + loop, submit/cancel/post (port gd3)
        queue.py                  # TaskQueue: waiting list, running map, pump/rebalance
        speed.py                  # SpeedMeter (byte counter + tick) AND TokenBucket limiter
        store.py                  # TaskStore: tasks.jsonl atomic flush + placeholders + conflicts
        watcher.py                # output-file disappearance detection (protocol-agnostic)
      protocols/                  # registry of download protocols
        base.py                   # ProtocolHandler: probe(), build_steps(), capabilities
        registry.py               # register/match by scheme+priority (mirror FeatureService)
        http/
          step.py                 # HttpStep: subworkers, pwrite, .ghd record, split/reassign
          client.py               # session factory: UA/emulation/proxy/TLS options
          sniff.py                # Range/Content-Length/Content-Encoding fallback matrix
        ftp/step.py
        m3u8/step.py
        torrent/step.py           # optional, libtorrent-backed (feature-gated)
        ed2k/step.py              # optional (feature-gated)
      extract/
        base.py                   # Extractor: valid_urls(), match(url), extract() -> MediaInfo
        registry.py               # ordered list + priority + generic fallback (yt-dlp + gd3 hybrid)
        generic.py                # direct URL / redirect / HTML5 / oEmbed ladder
        info.py                   # MediaInfo, Format, Fragment, SubtitleTrack (info_dict subset)
        yt_dlp_adapter.py         # optional: run yt-dlp as library/subprocess -> MediaInfo
      sniff/                      # optional capture subsystem (res-downloader shape)
        proxy.py                  # loopback MITM (cert gen/install), rules.py, plugins.py
      services/
        task_service.py           # public verbs: add/start/pause/delete/redownload/edit/...
        draft.py                  # TaskDraft/DraftItem parse-before-confirm
        category.py               # extension -> category -> output folder
        checksum.py
        plan.py                   # shutdown/sleep/open-after-all-done
      ipc/
        protocol.py               # message schemas (JSON-RPC-ish over stdio/socket/named pipe)
        server.py                 # serves core to UI processes
        aria2.py                  # aria2 JSON-RPC compat adapter (port gd3 aria2_rpc.py)
        browser.py                # browser-extension listener (pair token, wake link)
      platform/
        fs.py                     # pwrite/ftruncate/safe_delete/trash/recoverable delete
        paths.py                  # APP_DATA_DIR, portable mode, features dirs
        notify.py                 # desktop notifications (thin shim)
      config/
        cfg.py                    # typed config items w/ validators (no Qt dependency)
        schema.py
      plugins/                    # FeaturePack-equivalent loader
        manifest.py               # manifest.toml parse (entry/class/deps/version/min_app_version)
        loader.py                 # importlib + dependency topo order + seed sync
        pack.py                   # Pack protocol: parsers, runtime tools, ui_hooks (optional)
    ui_desktop/                   # PySide6 (or kivy) — imports core, never the reverse
      app.py  window/  pages/  cards/  dialogs/  shell/  qrc/
    ui_android/                   # Kotlin project + Chaquo bridge (see 9.7)
    cli/                          # `oldl` CLI: add/list/pause/resume/json output
  features/                       # shipped packs (seed): http_pack, m3u8_pack, yt_dlp_pack, ...
  tests/
  docs/adr/
```

### 9.2 Task model & state machine

```python
class TaskStatus(IntEnum):      # persisted, exactly 5 (gd3-compatible)
    WAITING; RUNNING; PAUSED; COMPLETED; FAILED

class Phase(StrEnum):           # display-only, never persisted as state
    PARSING = "parsing"; QUEUED = "queued"; DOWNLOADING = "downloading"
    MERGING = "merging"; CONVERTING = "converting"; ADDITIONAL = "additional"
    FAILED = "failed"; INVALID = "invalid"   # invalid = completed but output file gone
```

* `Task` fields: `taskId, name, url, packId/protocolId, outputFolder, category, status (derived),
  steps[], files[] | None, fileSize, createdAt/completedAt, checksums{}, shouldSeed, error`.
* `TaskStep` fields: `stepId, stepIndex, fileIndex, status, progress, receivedBytes, speed, error,
  canPause (class attr)`, abstract `async run(reportSpeed, waitForSpeedLimit)`.
* **Derived status rule** (port gd3 `updateStatus`): selection-aware; any FAILED → FAILED; all
  COMPLETED → COMPLETED; any RUNNING → RUNNING; all PAUSED → PAUSED; else WAITING.
* **Transitions** enforced in `TaskService` only:
  * `add` → placeholders (O_EXCL) → category folder → disk-space check → `_schedule` (WAITING).
  * `_dispatch`: WAITING → RUNNING (`runner.submit(task.run(...))`).
  * `pause`: cancel work → PAUSED (only if `task.canPause`); `start`: → WAITING → pump.
  * step failure → FAILED with `TaskError(message, params)` (single error boundary).
  * `redownload`: cancel → delete files → `reset()` → schedule (same Task record).
  * `edit`: cancel → (maybe delete) → `replaceWith(newTask)`/`setOptions` → update placeholders →
    schedule; reuse progress only when `canReuseProgress(newTask)` (same size + same class).
  * `resumeSaved`: RUNNING→WAITING on boot; completed tasks get output watcher (+ optional seeding).
* Persistence: `tasks.jsonl` with `type: "ol_downloader.core.protocols.http.HttpTask"` polymorphic
  records; debounced 200 ms flush; atomic tmp+replace.
* **Snapshots (from Bili23)**: freeze `OptionsInfo` (headers, UA, subworker count, output folder,
  category) and `NamingInfo` (template string) at `add()` time so later settings changes never
  mutate queued tasks; `None` means "legacy record → use current defaults".

### 9.3 Engine design (zero-merge)

Port gd3's `HttpStep` as the reference implementation, with these refinements:

1. `probe()` → final URL, size, `accept-ranges`, `last-modified`, ETag; store validators.
2. `ftruncate(preallocate)` + single `fd` opened `O_RDWR|O_CREAT` shared by all subworkers.
3. Subworkers write with `pwrite(fd, chunk, offset)` — **no merge, no rename, no temp part files**.
4. Resume record `{output}.ghd`: `<QQQ>` (start, position, end) triples, rewritten at 1 Hz by a
   supervisor task; version the header (add magic + format version + etag) so a changed remote file
   invalidates the record instead of producing corrupt output.
5. Range degradation: `RangeNotSupportedError` → single-stream restart with `ftruncate(0)`; always
   send `accept-encoding: identity`.
6. Load balancing: split slowest remaining range (≥ `maxReassignSize`, ≥ 1 split / 200 ms); optional
   auto-speed-up with the 5-sample stability heuristic.
7. Retry: per-subworker, 5 s fixed delay (gd3) *or* exponential backoff + full jitter capped at 10 s
   (bezzad) — recommend backoff+jitter with `Retry-After` respect; classify fatal disk errnos
   (`ENOSPC/EDQUOT/EROFS/EIO`) as non-retryable; HTTP 4xx permanent list (400/401/403/404/405/410/451).
8. Media steps that truly need muxing run as explicit `FFmpegStep` (state `MERGING`,
   detach/stop with timeout per Bili23), or use gd3's `container.py` sidx/cues patching to clip
   MP4/WebM without remux.
9. Speed: every written chunk calls `meter.add(n)` then `await meter.wait_for_limit()`; meter tick
   1 Hz for UI; optional `TokenBucket` for smoother limiting.
10. Completion: delete `.ghd`, restore mtime if configured, emit `taskCompleted`, start output
    watcher; missing file later ⇒ `INVALID` + `fileDisappeared` event (gd3 `_onWatchedFileChanged`).

### 9.4 Protocol handler registry

```python
@dataclass(frozen=True)
class Capabilities:
    supports_range: bool; supports_pause: bool; supports_seed: bool; multi_file: bool

class ProtocolHandler(Protocol):
    schemes: tuple[str, ...]           # ("http", "https"), ("magnet",), ("ed2k",), ("ftp",)
    priority: int
    def match(self, options: TaskOptions) -> bool: ...
    async def probe(self, options) -> ProbeResult: ...
    def build_steps(self, probe: ProbeResult, task: Task) -> list[TaskStep]: ...
```

* Registry ordered by `priority`; `match()` first-wins (gd3 `FeatureService.parse`).
* Handlers register **scheme associations** (OS "open with") and **file types** (`.torrent`,
  `.m3u8`) through the same declaration, as gd3 FeaturePacks do.
* Passive matching (`match_passive`) for clipboard/sniffer suggestions without committing.
* Built-in: `http`, `ftp`, `m3u8`, `yt-dlp` (wraps an extractor result), optional `torrent`, `ed2k`.

### 9.5 Extractor registry

Hybrid of yt-dlp and you-get:

* `Extractor.valid_urls: list[str]` regexes; classmethod `suitable(url)` (yt-dlp) for fast routing;
  ordered priority list, `GenericExtractor` always last.
* Output contract = **`MediaInfo`** (subset of yt-dlp `info_dict`):
  `{id, title, ext, webpage_url, extractor, formats[], entries[], subtitles[], thumbnail,
  duration, http_headers}` with `Format{url, format_id, protocol, vcodec, acodec, width, height,
  tbr, fragments[], http_headers}`.
* Adapter: `yt_dlp_adapter.extract(url) -> MediaInfo` — run yt-dlp in **library mode** (preferred,
  Unlicense) or as a subprocess; gd3 ADR 0007 documents doing exactly this ("yt-dlp library mode").
* Results feed the **TaskDraft**: parse → user confirms options (format/quality/naming/category) →
  `taskService.add()`.
* you-get style dynamic domain → module import as a *secondary* fast path for simple sites.

### 9.6 UI separation & IPC

* Core has **zero UI imports**; communication is signals (`Signal` descriptor à la gd3 `app/signal.py`,
  WeakMethod slots) + an `ipc/` layer.
* Desktop UI runs in the same process but on the dispatcher thread; `LoopRunner.post()` marshals
  callbacks (gd3 `CoroutineRunner` with `QTimer.singleShot` dispatcher). Widgets hold services and
  connect to signals; services never reference widgets (gd3 constitution).
* Out-of-process UI (optional/Android/remote): `ipc/server.py` exposes the same verbs as JSON messages
  over stdio/loopback socket; message schema shared with the aria2 adapter.
* External control surfaces (all adapters → same verb layer):
  * **aria2 JSON-RPC** (`addUri`, `getVersion`, `getGlobalOption`, token auth, HTTP+WS) — port gd3.
  * **Browser extension** endpoint with pair token + `oldl://` wake link.
  * **Clipboard listener** using `match_passive`.
  * **MCP server** exposing `parse/download/task` tools (Bili23 pattern) for agent use.
* View structure to copy: `pages/` (task list, settings), `cards/` (per-pack task card with
  `taskCardClass` override), `dialogs/` (draft, name conflict, file select, edit),
  `shell/` (tray, dock, clipboard), 4-phase widget init.

### 9.7 Android parity plan

1. **Core stays Python** (Chaquo/Kivy, or Chaquo + native shell): `core/` must be import-clean —
   no Qt, no Windows-only APIs; platform differences behind `core/platform/*` shims
   (gd3: `IS_ANDROID = hasattr(sys, "getandroidapilevel")`, `nativeLibraryDir()`).
2. **Single entry point rule** (gd3 ADR 0012): the JVM thread owns no engine state; every call
   crosses one `request()` boundary onto the engine dispatcher thread. Document this as an ADR on
   day one — it prevents the races gd3 hit when they "de-Qt'ed" the bridge.
3. **Per-pack `android.py` projections**: packs expose a plain-dict view of edit fields for the
   Kotlin UI (gd3 `features/http_pack/android.py::editFields`), so Kotlin never introspects
   Python dataclasses.
4. **Android-specific services**: `Storage Access Framework` folder picker behind `platform/paths.py`;
   foreground download service + notification (FileDownloader lessons: Android 8+ foreground service,
   `FOREGROUND_SERVICE` permission, cleartext policy); no file-watch API → replace `QFileSystemWatcher`
   with a periodic existence check behind the same `watcher` interface.
5. **UI**: Kotlin/Compose (or Kivy) talking to the same IPC verbs; keep the task list model
   serialization identical to `tasks.jsonl` records so desktop and Android can share task files.
6. **Runtime tools** (ffmpeg) on Android: `BinaryRuntime`-style probe/install from a pack with
   ABI-specific assets; never assume PATH.

### 9.8 Suggested build-out order

1. `core/model` + `serialization` + `config` (with tests).
2. `LoopRunner` + `TaskService`/`TaskQueue` + `TaskStore` (placeholder conflict) + `SpeedMeter`.
3. `protocols/http` (probe/subworkers/pwrite/`.ghd`/degrade/split) — the heart.
4. `extract/` + generic fallback + yt-dlp adapter + `TaskDraft`.
5. `ipc/` (CLI + JSON server) then desktop UI; aria2 adapter; browser extension.
6. `m3u8`, `ftp` packs; `FFmpegStep`; categories/naming rules.
7. Sniffer subsystem; torrent/ed2k as optional packs; Android bridge.

### 9.9 Browser bridge and extension (as built, v1.1.0)

The §9.6 "out-of-process UI / JSON server" line and the §9.8 step-5 "JSON server + browser
extension" were realised as `core/server/` plus `extension/chrome`, with these decisions
made instead of the ones sketched above:

* **One socket, not native messaging.** Native messaging needs a registry manifest per
  browser; an HTTP probe on loopback either connects or it does not. `BridgeServer`
  serves REST **and** a WebSocket state stream, so the extension popup and the web
  console (`GET /`, a single self-contained HTML document) speak the same JSON over the
  same port — one route table, one wire format (`core/server/serialise.py`), one thing
  to test. This is why there is no `ipc/` package and no `oldl://` wake link.
* **The security model is the design.** Binds `127.0.0.1` only; rejects any `Host`
  header that is not an exact loopback literal (DNS rebinding); requires `X-OL-Token`
  (or `Authorization: Bearer`, or `?token=` for the WebSocket, which cannot set headers)
  for everything but `ping`/`pair`; rate-limits `pair` to 6 failures per minute because a
  six-digit code is only strong when guessing is slow; reflects CORS for loopback and
  `chrome-extension://`-style origins **only**, comparing a parsed hostname rather than a
  string prefix. Each of these has a test in `tests/test_server.py`.
* **The extension is a pure-JS MV3 worker with no build step.** `chrome.downloads`
  interception, `webRequest` media sniffing, a content-script page scan, a capture
  buffer, and a command switch — no bundler, no TypeScript, so `extension/chrome/` is
  the artifact. `tests/test_extension.py` stands in for "does it load": manifest
  shape, permission coverage (every `chrome.*` namespace the code calls), locale parity,
  message-key reachability, `esprima` syntax, and agreement with `bridge.DEFAULT_PORT`,
  `PORT_SPAN`, `PROTOCOL_VERSION` and the route table.
* **Extractors moved from "preview only" to the download path.** `core/extract/resolve()`
  is now called by the add-task dialog, `oldl add` **and** `_handle_create_task`, so a
  watch page becomes the media URL before it becomes a task — previously the parsed
  title was displayed and the page URL was downloaded. Direct media links and non-page
  file extensions short-circuit, and the generic sniffer reads only an 8 KiB prefix
  before deciding "not HTML", so a signed extension-less CDN link is not buffered to
  4 MB.

---

## 10. License compatibility warning

Licenses verified by fetching each repo's LICENSE file (or GitHub API `license.spdx_id`):

| Project | License (verified) | Type | Key obligations / risk |
|---|---|---|---|
| **Ghost-Downloader-3** | **GNU GPLv3** | Strong copyleft | Derivative works distributed as an app must be GPLv3, source included, same license, no added restrictions. |
| **yt-dlp** | **Unlicense** (public domain) | Public domain | No obligations; may copy code into any license. Still keep attribution as courtesy. |
| **bezzad/Downloader** | **MIT** | Permissive | Keep copyright + license notice; commercial OK; GPLv2-incompatible (MIT code can't go *into* GPLv2, but can be relicensed into GPLv3+ combined works). |
| **putyy/res-downloader** | **Apache-2.0** | Permissive | Keep NOTICE/copyright; patent grant + patent retaliation clause; explicit GPLv2-incompatible (Apache 2.0 → GPLv3 only); state changes to files. |
| **soimort/you-get** | **MIT** | Permissive | Same as MIT above. |
| **lingochamp/FileDownloader** | **Apache-2.0** | Permissive | Same as Apache-2.0 above. |
| **JoeanAmier/TikTokDownloader** | **GPL-3.0** | Strong copyleft | Reusing its code makes OLdownloader derivative → whole app must be GPLv3. |
| **ScottSloan/Bili23-Downloader** | **GPL-3.0** | Strong copyleft | Same as above. |

**Rules for OLdownloader:**

1. **Do not copy code** from Ghost-Downloader-3, TikTokDownloader, or Bili23-Downloader into an
   OLdownloader tree unless OLdownloader itself will be distributed under **GPLv3**. Reading them for
   architecture (as this document does) and re-implementing ideas in your own words is fine;
   translating/extending their actual source is not (ideas/algorithms are not copyrightable,
   expression is). Given gd3 is the primary reference, **plan for GPLv3** unless you commit to
   clean-room re-implementation of everything observed.
2. **MIT (you-get, bezzad/Downloader)**: copy freely into *any* license, including proprietary,
   provided the original copyright + MIT notice is retained (put it in `THIRD_PARTY_LICENSES`).
   Note: combining MIT code with GPLv3 code is allowed (result is GPLv3); combining MIT code into a
   GPLv2-only project is not.
3. **Apache-2.0 (res-downloader, FileDownloader)**: copy freely into any license, but (a) preserve
   `NOTICE`/attribution, (b) mark modified files, (c) Apache-2.0 is **incompatible with GPLv2**
   (fine with GPLv3). Patent termination clause applies.
4. **Unlicense (yt-dlp)**: no obligations. This is why wrapping yt-dlp (library mode or subprocess)
   and vendoring small pieces is the safest extraction strategy.
5. **Mixed-licensing composition** used by OLdownloader (GPLv3 core referencing MIT/Apache/Unlicense
   helpers) is workable **only if the core itself is GPLv3-compatible** (i.e., GPLv3 or more
   permissive). The reverse (Apache-2.0-only app statically incorporating GPL code) is not.
6. **Runtime dependencies**: LGPL/GPL *binaries* invoked as separate processes (ffmpeg is LGPL/GPL
   depending on build; libtorrent is **BSL-1.0** since 2.0 — permissive) do not infect your code if
   merely executed, but shipping/distribution still requires license texts. gd3 ADR 0002
   ("minimal lgpl self-built ffmpeg") shows the care needed if you bundle ffmpeg.
7. **Not a lawyer**: this is engineering guidance, not legal advice; have the final license
   decision reviewed before distributing binaries.

**Recommendation:** choose **GPLv3** for OLdownloader if you intend to reuse gd3/Bili23/TikTok
code; choose **MIT/Apache-2.0 + clean-room** if you want permissive reuse of yt-dlp/you-get/bezzad
ideas only, in which case treat all GPL projects as *read-only references* and keep a paper trail
(like this document) of what was learned vs. copied.
