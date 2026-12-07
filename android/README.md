# OLdownloader (Android)

A plain-Java, no-Gradle Android port of the `ol_downloader` engine. Same
architecture as the Python reference (`ol_downloader/core/**`): probe →
preallocate → N zero-merge subworkers → `OLDL1\0` resume records → FIFO
queue with a concurrency cap.

## Layout

```
android/
├── app/src/main/
│   ├── AndroidManifest.xml          permissions, activities, dataSync service
│   ├── java/com/oldownloader/app/   14 sources (engine + service + UI)
│   └── res/                         layouts, strings (en / 繁中), themes, icons
├── build_apk.py                     the whole toolchain in one script
├── gen_icons.py                     regenerates res/mipmap-*/ic_launcher.png
├── out/                             scratch (wiped every build)
└── dist/OLdownloader.apk            the signed artifact
```

| Source | Mirrors |
| --- | --- |
| `HttpEngine.java` | `core/protocols/http.py` (probe, ranges, records, degrade, retries) |
| `TaskQueue.java` | `core/engine/queue.py` (FIFO pump, rebalance) |
| `TaskStore.java` | `core/engine/store.py` (`tasks.jsonl`, debounced flush) |
| `SpeedMeter.java` | `core/engine/speed.py` (1 Hz tick, cooperative limit) |
| `Task` / `TaskStatus` | `core/model/task.py`, `core/model/status.py` |
| `Settings.java` | `core/config/cfg.py` (same SharedPreferences key names) |
| `DownloadService.java` | `core/engine/service.py` (add/start/pause/delete/redownload) |

## Toolchain (no Gradle, no Maven, no network)

* Android SDK bits in `$ANDROID_HOME` (default:
  `C:\Users\dirty\AppData\Local\Temp\opencode\androidsdk`):
  `platforms/android-34/android.jar`, `build-tools/34.0.0/{aapt2,zipalign,apksigner,lib/d8.jar}`
* JDK 17 in `$JAVA_HOME` (default:
  `C:\Users\dirty\AppData\Local\Temp\opencode\envsetup\jdk-17.0.20.1+1`):
  `javac`, `java`, `jar`, `keytool`
* Python 3 (stdlib only) for the script and icon generator

## Build

```sh
python android/build_apk.py --check   # verify toolchain + versions
python android/build_apk.py           # compile, dex, align, sign, verify
```

Pipeline: `aapt2 compile` → `aapt2 link` (generates `R.java`) → `javac
-source 8 -target 8 -bootclasspath android.jar` → `jar` → `d8 --min-api 21`
→ append `classes.dex` → `zipalign -f 4` → `apksigner sign` (local debug key
`oldebug.keystore` beside the script, alias `ol`, pass `android`) → `apksigner verify`.

Output: `android/dist/OLdownloader.apk`, package `com.oldownloader.app`,
minSdk 21 / targetSdk 34, `v1+v2+v3` signatures, signed with the persistent
local debug key `android/oldebug.keystore` (alias `ol`, pass `android`).

## Verify

```sh
cmd /c "$ANDROID_HOME/build-tools/34.0.0/apksigner.bat" verify --verbose android/dist/OLdownloader.apk
"$ANDROID_HOME/build-tools/34.0.0/aapt2.exe" dump badging android/dist/OLdownloader.apk
python -m pyflakes android/build_apk.py android/gen_icons.py
python -m unittest discover -s tests      # Python engine suite, must stay green
```

## Behaviour notes / deviations from Python

* **Pause** flips every non-FAILED step (including COMPLETED) to PAUSED so
  the derived status really reads PAUSED; byte positions — not step
  statuses — decide what is re-downloaded on resume.
* **Redownload** deletes the output file *and* its `.oldl` record before
  `task.reset()` (Python keeps the record; reusing it against a fresh file
  would resurrect stale byte ranges).
* **Resume** reuses the persisted `output_path` without re-deduplicating;
  dedupe only runs when the path is empty.
* **Cancel** = stop + delete record + FAILED("Cancelled", non-retryable);
  the partial file stays until redownload/remove.
* Pause/resume pressed within the same few milliseconds can leave a task
  showing PAUSED after a resume — tap resume again.
* HLS/m3u8 playlists are out of scope (HTTP(S) files only).
* "Open folder" tries a `ACTION_VIEW` directory intent and falls back to
  copy-path + toast (no FileProvider, no scoped-storage tree access).

## Runtime permissions

* `WRITE_EXTERNAL_STORAGE` requested on API ≤ 28 only when the default
  download folder is the shared `Download/` directory (API 29+ uses the
  scoped-storage-safe fallback: `getExternalFilesDir(Download)`).
* `POST_NOTIFICATIONS` requested on API 33+ (foreground + completion pings).
