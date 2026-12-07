package com.oldownloader.app;

import java.io.ByteArrayOutputStream;
import java.io.Closeable;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.MalformedURLException;
import java.net.URL;
import java.nio.charset.Charset;
import java.text.ParseException;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.Date;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.TimeZone;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * The Android port of ``ol_downloader/core/protocols/http.py`` — the
 * zero-merge segmented engine:
 *
 * <ol>
 *   <li>probe with {@code Range: bytes=0-0} to learn size + range support +
 *       validators;</li>
 *   <li>preallocate the <b>final</b> file to {@code size} (no {@code .part}
 *       rename, no merge step);</li>
 *   <li>split {@code [0, size)} into N contiguous ranges; each worker streams
 *       into its <b>own</b> {@link RandomAccessFile} handle at absolute
 *       offsets — separate handles mean no file-position race;</li>
 *   <li>resume state lives beside the output as {@code <output>.oldl}: magic
 *       {@code OLDL1\0}, then {@code <QQQ} (start, position, end) triples,
 *       then the {@code size|etag|lastModified} fingerprint that invalidates
 *       a stale record;</li>
 *   <li>a 200 where 206 was expected degrades to a single stream (record
 *       deleted, file truncated, restarted from byte 0);</li>
 *   <li>always sends {@code Accept-Encoding: identity} — transparent gzip
 *       corrupts byte offsets;</li>
 *   <li>retries with exponential backoff <b>with full jitter</b>
 *       ({@code uniform(0, min(10, 0.5 * 2**attempt))}), honouring
 *       {@code Retry-After}; HTTP 400/401/403/404/405/410/451 never retry,
 *       5xx does.</li>
 * </ol>
 */
public final class HttpEngine {

    /** Resume-record magic: {@code "OLDL1\0"}. */
    public static final String RECORD_MAGIC = "OLDL1\0";

    static final Charset UTF8 = Charset.forName("UTF-8");

    /** Read/write granularity. Larger than the Python 4 KiB to cut syscalls. */
    static final int CHUNK = 64 * 1024;

    /** Minimum size of a range worth splitting (kept for parity). */
    static final int MIN_SPLIT = 512 * 1024;

    /** Give-up ceiling for a single attempt loop. */
    static final int MAX_REDIRECTS = 10;

    /** How long a terminal join waits for workers before forcing a pause. */
    static final long JOIN_TIMEOUT_MS = 20000L;

    /** Progress callbacks are throttled to 4 Hz per task. */
    static final long PROGRESS_THROTTLE_MS = 250L;

    /** Resume records are flushed at most 1 Hz (plus every terminal path). */
    static final long RECORD_THROTTLE_MS = 1000L;

    /** HTTP statuses that will never succeed on retry (Python matrix). */
    private static final Set<Integer> PERMANENT = Collections.unmodifiableSet(
            new HashSet<Integer>(Arrays.asList(400, 401, 403, 404, 405, 410, 451)));

    private static final Pattern CONTENT_RANGE_TOTAL = Pattern.compile("/(\\d+)\\s*$");
    private static final Pattern CONTENT_RANGE_PARTS = Pattern.compile("bytes\\s+(\\d+)-(\\d+)/(\\d+)");
    private static final Pattern FILENAME_PARAM = Pattern.compile(
            "filename\\*\\s*=\\s*UTF-8''([^;]+)|filename\\s*=\\s*\"?([^\";]+)\"?",
            Pattern.CASE_INSENSITIVE);
    private static final Pattern DIGITS = Pattern.compile("\\d+");

    private final Settings settings;
    private final SpeedMeter meter;
    private final Object runsLock = new Object();
    private final Map<String, RunState> runs = new LinkedHashMap<String, RunState>();

    public HttpEngine(Settings settings, SpeedMeter meter) {
        this.settings = settings;
        this.meter = meter;
    }

    // ------------------------------------------------------------------ //
    // Errors
    // ------------------------------------------------------------------ //

    /** Single error boundary for a task (Python ``TaskError``). */
    public static class TaskException extends Exception {
        private static final long serialVersionUID = 1L;

        /** Retry the attempt after a backoff. */
        public final boolean retryable;

        /** Parsed {@code Retry-After}, seconds; -1 when absent/unparseable. */
        public double retryAfterSec = -1;

        public TaskException(String message, boolean retryable) {
            super(message);
            this.retryable = retryable;
        }

        TaskException withRetryAfter(double seconds) {
            this.retryAfterSec = seconds;
            return this;
        }
    }

    /** Server ignored {@code Range} and replied 200 → degrade to one stream. */
    public static final class RangeNotSupportedError extends TaskException {
        private static final long serialVersionUID = 1L;

        public RangeNotSupportedError(String url) {
            super("Server does not support range requests: " + url, true);
        }
    }

    // ------------------------------------------------------------------ //
    // Probe
    // ------------------------------------------------------------------ //

    /** What the one-byte {@code Range} GET revealed about the remote file. */
    public static final class ProbeResult {
        public final String url;
        public final String finalUrl;
        public final String fileName;
        public final long size;
        public final boolean supportsRange;
        public final String etag;
        public final String lastModified;
        public final String contentType;

        ProbeResult(String url, String finalUrl, String fileName, long size,
                    boolean supportsRange, String etag, String lastModified, String contentType) {
            this.url = url;
            this.finalUrl = finalUrl;
            this.fileName = fileName;
            this.size = size;
            this.supportsRange = supportsRange;
            this.etag = etag;
            this.lastModified = lastModified;
            this.contentType = contentType;
        }
    }

    /**
     * Discover size, range support and validators with a 1-byte GET.
     *
     * <p>A HEAD would be cheaper but plenty of CDNs answer HEAD with a
     * different (or no) {@code Content-Length} — the {@code Range: bytes=0-0}
     * trick also <em>proves</em> range support. Blocking: run it off the main
     * thread.</p>
     */
    public static ProbeResult probe(String url, Map<String, String> headers)
            throws TaskException, IOException {
        return probe(url, headers, 15000);
    }

    /** What an optional HEAD added to a probe that could not learn the size. */
    static final class HeadInfo {
        long size;
        String etag = "";
        String lastModified = "";
        String contentType = "";
    }

    /**
     * One {@code HEAD} used only to recover a length the range probe could not
     * see. A {@code Range: bytes=0-0} probe is answered by CDNs that omit
     * {@code Content-Length} and {@code Content-Range} but still honour a
     * plain HEAD, and a zero length disables every completeness check
     * downstream — which is exactly how a 2 GB file "completes" at 4 KB.
     *
     * <p>Best effort by construction: any failure returns {@code null} so the
     * download proceeds with an unknown length instead of being blocked by an
     * optional optimisation.</p>
     */
    static HeadInfo headProbe(String url, Map<String, String> headers, int timeoutMs) {
        HeadInfo info = new HeadInfo();
        HttpURLConnection conn = null;
        try {
            conn = openFollowing(url, baseHeaders(headers), timeoutMs, "HEAD");
            int code = conn.getResponseCode();
            if (code >= 400) {
                return null;
            }
            String raw = header(conn, "Content-Length");
            if (raw == null || !DIGITS.matcher(raw.trim()).matches()) {
                return null;
            }
            long size = parseLongSafe(raw.trim());
            if (size <= 0) {
                return null;
            }
            info.size = size;
            info.etag = nvl(header(conn, "ETag"));
            info.lastModified = nvl(header(conn, "Last-Modified"));
            info.contentType = nvl(header(conn, "Content-Type"));
            return info;
        } catch (RuntimeException e) {
            return null;
        } catch (TaskException e) {
            return null;
        } catch (IOException e) {
            return null;
        } finally {
            if (conn != null) {
                drainQuietly(conn);
                conn.disconnect();
            }
        }
    }

    /** {@link #probe(String, Map)} with an explicit timeout. */
    public static ProbeResult probe(String url, Map<String, String> headers, int timeoutMs)
            throws TaskException, IOException {
        Map<String, String> request = baseHeaders(headers);
        request.put("Range", "bytes=0-0");
        HttpURLConnection conn = openFollowing(url, request, timeoutMs);
        String finalUrl;
        String name;
        long size;
        boolean supportsRange;
        String etag;
        String lastModified;
        String contentType;
        try {
            finalUrl = conn.getURL().toString();
            int code = conn.getResponseCode();
            if (code >= 400) {
                throw statusError(code, finalUrl, conn);
            }
            size = 0;
            supportsRange = false;
            if (code == 206) {
                supportsRange = true;
                String contentRange = header(conn, "Content-Range");
                if (contentRange != null) {
                    Matcher m = CONTENT_RANGE_TOTAL.matcher(contentRange);
                    if (m.find()) {
                        size = parseLongSafe(m.group(1));
                    }
                }
            } else if (code == 200) {
                // Some servers accept the header but still reply 200 with the
                // full body; Accept-Ranges decides range support then.
                supportsRange = "bytes".equalsIgnoreCase(header(conn, "Accept-Ranges"));
                String raw = header(conn, "Content-Length");
                if (raw != null && DIGITS.matcher(raw.trim()).matches()) {
                    size = parseLongSafe(raw.trim());
                }
            } else {
                throw statusError(code, finalUrl, conn);
            }
            String disposition = header(conn, "Content-Disposition");
            name = guessFileName(finalUrl, disposition);
            etag = nvl(header(conn, "ETag"));
            lastModified = nvl(header(conn, "Last-Modified"));
            contentType = nvl(header(conn, "Content-Type"));
        } finally {
            drainQuietly(conn);
            conn.disconnect();
        }
        if (size <= 0) {
            HeadInfo head = headProbe(finalUrl.isEmpty() ? url : finalUrl, headers, timeoutMs);
            if (head != null) {
                size = head.size;
                if (etag.isEmpty()) {
                    etag = head.etag;
                }
                if (lastModified.isEmpty()) {
                    lastModified = head.lastModified;
                }
                if (contentType.isEmpty()) {
                    contentType = head.contentType;
                }
            }
        }
        return new ProbeResult(
                url, finalUrl, name, size, supportsRange, etag, lastModified, contentType);
    }

    // ------------------------------------------------------------------ //
    // Download
    // ------------------------------------------------------------------ //

    /**
     * Probe → preallocate → N subworker ranges → record lifecycle.
     * Blocking: the caller (service worker thread) owns the thread.
     *
     * <p>Returns after COMPLETED, PAUSED or FAILED; the terminal state is
     * pushed through {@code listener} and stamped on the task.</p>
     */
    public void download(Task task, ProgressListener listener) {
        RunState state = new RunState(task, listener);
        synchronized (runsLock) {
            if (runs.containsKey(task.getId())) {
                return; // a previous run for this task is still unwinding
            }
            runs.put(task.getId(), state);
        }
        // A pause/cancel/removal can land between queue dispatch and here.
        TaskStatus entry = task.getStatus();
        if (entry == TaskStatus.PAUSED || entry == TaskStatus.COMPLETED
                || (entry == TaskStatus.FAILED && !task.isErrorRetryable())) {
            synchronized (runsLock) {
                runs.remove(task.getId());
            }
            if (listener != null) {
                listener.onStatusChanged(task, entry);
            }
            return;
        }
        try {
            try {
                task.clearError();
                ProbeResult probed = probeWithRetry(task);
                prepare(task, probed, state);
                while (true) {
                    synchronized (state.lock) {
                        if (state.paused || state.cancelled || state.failure != null) {
                            break;
                        }
                        state.stop = false;
                    }
                    List<Worker> workers = buildWorkers(task, state);
                    runWorkers(workers, state);
                    if (state.paused || state.cancelled || state.failure != null) {
                        break;
                    }
                    if (state.rangeNotSupported) {
                        degrade(task, state);
                        continue;
                    }
                    break;
                }
            } catch (TaskException te) {
                if (state.failure == null) {
                    state.failure = te;
                }
            } catch (InterruptedException ie) {
                Thread.currentThread().interrupt();
                state.paused = true;
            }
            finishTerminal(state);
            // YouTube DASH: the video stream has no audio; pull the audio and
            // mux the pair into the one file the user asked for.
            if (state.failure == null && !state.paused && !state.cancelled
                    && state.outputPath != null && !state.outputPath.isEmpty()) {
                String audioUrl = task.getMergeAudioUrl();
                if (audioUrl != null && !audioUrl.isEmpty()) {
                    mergeAudio(task, state, audioUrl);
                }
            }
        } finally {
            synchronized (runsLock) {
                runs.remove(task.getId());
            }
        }
    }

    // -- run control ----------------------------------------------------- //

    /** Request a pause for a live run (safe from any thread). */
    public void pause(String taskId) {
        RunState state;
        synchronized (runsLock) {
            state = runs.get(taskId);
        }
        if (state != null) {
            state.requestPause();
        }
    }

    /**
     * Request cancellation: stop, drop the resume record, fail the task as
     * non-retryable (the partial file stays on disk; redownload cleans it).
     */
    public void cancel(String taskId) {
        RunState state;
        synchronized (runsLock) {
            state = runs.get(taskId);
        }
        if (state != null) {
            state.requestCancel();
        }
    }

    public boolean isRunning(String taskId) {
        synchronized (runsLock) {
            return runs.containsKey(taskId);
        }
    }

    /** Pause every live run (service shutdown). */
    public void shutdown() {
        List<RunState> live;
        synchronized (runsLock) {
            live = new ArrayList<RunState>(runs.values());
        }
        for (RunState state : live) {
            state.requestPause();
        }
    }

    // ------------------------------------------------------------------ //
    // Steps: probe / prepare / workers
    // ------------------------------------------------------------------ //

    private ProbeResult probeWithRetry(Task task) throws TaskException, InterruptedException {
        int attempts = 0;
        Map<String, String> headers = task.getHeaders();
        while (true) {
            try {
                return probe(task.getUrl(), headers, settings.getTimeoutMs());
            } catch (TaskException e) {
                if (!e.retryable) {
                    throw e;
                }
                attempts++;
                if (attempts > settings.getMaxRetries()) {
                    throw e;
                }
                sleepBackoff(attempts, e);
            } catch (IOException e) {
                attempts++;
                if (attempts > settings.getMaxRetries()) {
                    throw new TaskException(
                            "Probe failed after " + settings.getMaxRetries()
                                    + " retries: " + e, true);
                }
                sleepBackoff(attempts, null);
            }
        }
    }

    /** Resolve the output path, preallocate the final file, build ranges. */
    private void prepare(Task task, ProbeResult probed, RunState state) throws TaskException {
        String folderPath = task.getFolder();
        if (folderPath == null || folderPath.isEmpty()) {
            folderPath = java.io.File.separator + "sdcard" + File.separator + "Download";
        }
        File folder = new File(folderPath);
        if (!folder.isDirectory() && !folder.mkdirs()) {
            throw new TaskException("Cannot create folder: " + folder, false);
        }

        String name = task.getName().isEmpty() ? probed.fileName : task.getName();
        name = sanitizeName(name);

        String path = task.getOutputPath();
        if (path == null || path.isEmpty()) {
            path = deduplicate(new File(folder, name).getAbsolutePath(), task.getId());
            task.setOutputPath(path);
            task.setName(fileNameOnly(path));
        }

        long size = probed.size;
        task.setTotalSize(size);

        // Pre-allocate the *final* file: no .part rename, no merge step.
        try {
            RandomAccessFileAccess.preallocate(path, size);
        } catch (IOException e) {
            throw new TaskException("Disk error: " + e.getMessage(), false);
        }

        state.outputPath = path;
        state.recordPath = path + ".oldl";
        state.size = size;
        state.url = probed.finalUrl == null || probed.finalUrl.isEmpty()
                ? task.getUrl() : probed.finalUrl;
        state.fingerprint = fingerprint(probed, size);

        synchronized (state.lock) {
            state.ranges.clear();
            if (!probed.supportsRange || size <= 0) {
                // Single stream: end = -1 means "read until EOF".
                Range single = new Range(0, 0, 0, -1);
                single.resumable = probed.supportsRange;
                state.ranges.add(single);
            } else {
                ResumeRecord record = loadRecord(state.recordPath);
                if (record != null && Arrays.equals(record.fingerprint, state.fingerprint)
                        && record.count > 0) {
                    for (int i = 0; i < record.count; i++) {
                        state.ranges.add(new Range(
                                i, record.starts[i], record.positions[i], record.ends[i]));
                    }
                } else {
                    buildRanges(size, task.getSubworkerCount(), state.ranges);
                }
            }
            if (state.ranges.isEmpty()) {
                state.ranges.add(new Range(0, 0, 0, -1));
            }
            task.setAllSteps(TaskStatus.WAITING, state.ranges.size());
            long received = 0;
            for (int i = 0; i < state.ranges.size(); i++) {
                Range r = state.ranges.get(i);
                received += r.received();
                if (r.isDone()) {
                    task.setStep(i, TaskStatus.COMPLETED);
                }
            }
            task.setReceived(received);
        }
    }

    /** Spawn one worker thread per range; every worker owns its own handle. */
    private List<Worker> buildWorkers(Task task, RunState state) {
        synchronized (state.lock) {
            state.workers.clear();
            task.setAllSteps(TaskStatus.RUNNING, state.ranges.size());
            String shortId = task.getId();
            if (shortId.length() > 8) {
                shortId = shortId.substring(0, 8);
            }
            List<Worker> workers = new ArrayList<Worker>(state.ranges.size());
            for (Range range : state.ranges) {
                Worker worker = new Worker(state, range);
                worker.thread = new Thread(worker, "oldl-" + shortId + "-" + range.index);
                worker.thread.setDaemon(true);
                state.workers.add(worker);
                workers.add(worker);
            }
            for (Worker worker : workers) {
                worker.thread.start();
            }
            return workers;
        }
    }

    /** Join the round, with a deadline so a wedged read cannot hang forever. */
    private void runWorkers(List<Worker> workers, RunState state) throws InterruptedException {
        long deadline = System.currentTimeMillis() + JOIN_TIMEOUT_MS;
        boolean stuck = false;
        for (Worker worker : workers) {
            long remain = Math.max(1L, deadline - System.currentTimeMillis());
            worker.thread.join(remain);
            if (worker.thread.isAlive()) {
                stuck = true;
            }
        }
        if (stuck && !state.paused && !state.cancelled && state.failure == null) {
            // A read outlived connect+read timeouts; stop and keep the record
            // so the user can resume instead of waiting on a ghost thread.
            synchronized (state.lock) {
                state.paused = true;
                state.stop = true;
            }
        }
    }

    /**
     * Range support vanished mid-download: delete the record, truncate the
     * file and restart as one stream (Python ``_degrade_to_single_stream``).
     */
    private void degrade(Task task, RunState state) throws TaskException {
        deleteQuietly(state.recordPath);
        try {
            RandomAccessFileAccess.preallocate(state.outputPath, 0);
            if (state.size > 0) {
                RandomAccessFileAccess.preallocate(state.outputPath, state.size);
            }
        } catch (IOException e) {
            throw new TaskException("Disk error: " + e.getMessage(), false);
        }
        synchronized (state.lock) {
            state.ranges.clear();
            // The origin just refused ranges, so it can never be asked for an
            // open-ended suffix either.
            state.ranges.add(new Range(0, 0, 0, -1));
            state.rangeNotSupported = false;
            state.stop = false;
            state.failure = null;
            state.workers.clear();
            state.resetSpeedWindow();
            task.setReceived(0);
            task.setAllSteps(TaskStatus.RUNNING, 1);
        }
    }

    /** Terminal transition for the whole task. */
    private void finishTerminal(RunState state) {
        Task task = state.task;
        if (state.cancelled) {
            state.recordClosed = true;
            deleteQuietly(state.recordPath);
            task.markStepsFailed();
            task.setError("Cancelled", false);
            finishProgress(state);
            if (state.listener != null) {
                state.listener.onFailed(task, "Cancelled");
            }
            return;
        }
        if (state.paused) {
            task.markStepsPaused();
            finishProgress(state);
            if (state.listener != null) {
                state.listener.onStatusChanged(task, TaskStatus.PAUSED);
            }
            return;
        }
        if (state.failure != null) {
            task.markStepsFailed();
            task.setError(state.failure.getMessage(), state.failure.retryable);
            finishProgress(state);
            if (state.listener != null) {
                state.listener.onFailed(task, state.failure.getMessage());
            }
            return;
        }
        // Success: no record survives a clean completion.
        //
        // Last line of defence. Every worker above can be fooled by a server
        // that lies about one response's extent, but the negotiated size came
        // from a *different* request than the data — comparing the two is the
        // only check that catches a 2 GB file arriving as 4 KB. A preallocated
        // file always has the right *apparent* size, so the cursors (not the
        // file length) are what gets summed.
        long expected = state.size;
        if (expected > 0) {
            long got = 0;
            synchronized (state.lock) {
                for (Range r : state.ranges) {
                    got += r.received();
                }
            }
            if (got < expected) {
                // Also set ``failure``: the caller gates the audio merge on it,
                // and muxing an audio track into a truncated video would report
                // a success the user cannot use.
                String message = "Downloaded data is incomplete ("
                        + (expected - got) + " bytes missing)";
                state.failure = new TaskException(message, true);
                task.markStepsFailed();
                task.setError(message, true);
                finishProgress(state);
                if (state.listener != null) {
                    state.listener.onFailed(task, message);
                }
                return;
            }
        }
        state.recordClosed = true;
        task.setAllSteps(TaskStatus.COMPLETED, state.ranges.size());
        if (task.getTotalSize() <= 0) {
            long received;
            synchronized (state.lock) {
                received = state.receivedLocked();
            }
            task.setTotalSize(received);
        }
        task.setCompletedAt(System.currentTimeMillis() / 1000.0);
        task.setError("", true);
        finishProgress(state);
        deleteQuietly(state.recordPath);
        if (state.listener != null) {
            state.listener.onCompleted(task);
        }
    }

    private void finishProgress(RunState state) {
        state.saveRecord(true);
        state.emitProgress(true);
        state.task.setSpeed(0.0);
    }

    /**
     * Pull the audio-only stream beside the finished video and remux the two
     * into {@code state.outputPath}. Best-effort: a failure here leaves the
     * (silent) video in place rather than failing the whole task, because a
     * video without sound is still a download the user asked for.
     */
    private void mergeAudio(Task task, RunState state, String audioUrl) {
        String audioTmp = state.outputPath + ".audio.tmp";
        String muxTmp = state.outputPath + ".mux.tmp";
        try {
            Map<String, String> headers = task.getHeaders();
            ProbeResult probe = probeWithRetryUrl(audioUrl, headers);
            downloadToFile(audioUrl, headers, audioTmp, probe.size);
            Mp4Muxer.mux(state.outputPath, audioTmp, muxTmp);
            java.io.File out = new java.io.File(state.outputPath);
            java.io.File mux = new java.io.File(muxTmp);
            if (mux.isFile() && mux.length() > 0) {
                if (out.exists() && !out.delete()) {
                    // Windows/Android occasionally refuses while a handle is
                    // open; fall back to leaving the muxed temp beside it.
                }
                if (!mux.renameTo(out)) {
                    copyFile(mux, out);
                }
            }
        } catch (Throwable t) {
            android.util.Log.e("OLdownloader", "merge audio failed: " + t);
        } finally {
            deleteQuietly(audioTmp);
            deleteQuietly(muxTmp);
            task.setMergeAudioUrl("");
        }
    }

    /** Probe a URL reusing the caller's headers (audio merge path). */
    private ProbeResult probeWithRetryUrl(String url, Map<String, String> headers)
            throws TaskException, InterruptedException {
        int attempts = 0;
        while (true) {
            try {
                return probe(url, headers, settings.getTimeoutMs());
            } catch (TaskException e) {
                if (!e.retryable || ++attempts > settings.getMaxRetries()) {
                    throw e;
                }
                sleepBackoff(attempts, e);
            } catch (IOException e) {
                if (++attempts > settings.getMaxRetries()) {
                    throw new TaskException("audio probe failed: " + e, true);
                }
                sleepBackoff(attempts, null);
            }
        }
    }

    /** Single-stream download of {@code url} to {@code path}. */
    private void downloadToFile(String url, Map<String, String> headers, String path, long size)
            throws TaskException, IOException, InterruptedException {
        Map<String, String> request = engineHeaders(headers);
        HttpURLConnection conn = openFollowing(url, request, settings.getTimeoutMs());
        try {
            int code = conn.getResponseCode();
            if (code >= 400) {
                throw statusError(code, url, conn);
            }
            // A truncated audio track gets muxed into silent gaps while the
            // merge still reports success, so the declared length is checked
            // whenever the server declares one.
            long expected = size;
            String rawLen = header(conn, "Content-Length");
            if (rawLen != null && DIGITS.matcher(rawLen.trim()).matches()) {
                long declared = parseLongSafe(rawLen.trim());
                if (declared > 0) {
                    expected = declared;
                }
            }
            InputStream in = conn.getInputStream();
            java.io.FileOutputStream out = new java.io.FileOutputStream(path);
            long written = 0;
            try {
                byte[] buf = new byte[CHUNK];
                int n;
                while ((n = in.read(buf)) >= 0) {
                    if (n == 0) {
                        continue;
                    }
                    out.write(buf, 0, n);
                    written += n;
                    meter.add(n);
                }
            } finally {
                out.close();
                in.close();
            }
            if (expected > 0 && written < expected) {
                throw new TaskException(
                        "Audio stream ended early (" + (expected - written)
                                + " bytes missing)", true);
            }
        } finally {
            conn.disconnect();
        }
    }

    private static void copyFile(java.io.File src, java.io.File dst) throws IOException {
        java.io.FileInputStream in = new java.io.FileInputStream(src);
        java.io.FileOutputStream out = new java.io.FileOutputStream(dst);
        try {
            byte[] buf = new byte[128 * 1024];
            int n;
            while ((n = in.read(buf)) >= 0) {
                out.write(buf, 0, n);
            }
        } finally {
            in.close();
            out.close();
        }
    }

    // ------------------------------------------------------------------ //
    // Worker
    // ------------------------------------------------------------------ //

    /** One contiguous byte range written into the pre-allocated file. */
    private final class Worker implements Runnable {

        final RunState state;
        final Range range;
        Thread thread;
        volatile HttpURLConnection conn;
        volatile boolean finished;

        Worker(RunState state, Range range) {
            this.state = state;
            this.range = range;
        }

        @Override
        public void run() {
            int attempts = 0;
            RandomAccessFileAccess raf = null;
            try {
                // Each worker owns a private handle for the whole run: Java has
                // no pwrite, so a shared handle would race on file position.
                raf = new RandomAccessFileAccess(state.outputPath);
                while (!state.stop) {
                    if (range.isDone()) {
                        finished = true;
                        break;
                    }
                    try {
                        boolean eof = downloadOnce(raf);
                        if (range.end < 0) {
                            if (eof) {
                                finished = true;
                                break;
                            }
                        } else if (range.isDone()) {
                            finished = true;
                            break;
                        }
                        // Short body: loop and request the remainder.
                    } catch (RangeNotSupportedError e) {
                        state.rangeNotSupported = true;
                        state.stop = true;
                        break;
                    } catch (TaskException e) {
                        if (!e.retryable) {
                            state.fail(e);
                            break;
                        }
                        attempts++;
                        if (attempts > settings.getMaxRetries()) {
                            state.fail(new TaskException(
                                    "Download failed after " + settings.getMaxRetries()
                                            + " retries: " + e.getMessage(), true));
                            break;
                        }
                        sleepBackoff(attempts, e);
                    } catch (IOException e) {
                        if (state.stop) {
                            break;
                        }
                        attempts++;
                        if (attempts > settings.getMaxRetries()) {
                            state.fail(new TaskException(
                                    "Download failed after " + settings.getMaxRetries()
                                            + " retries: " + e, true));
                            break;
                        }
                        sleepBackoff(attempts, null);
                    }
                }
            } catch (InterruptedException ie) {
                // Pause / cancel / speed-limit interruption: flags were set
                // before the interrupt, so the terminal path knows why.
                Thread.currentThread().interrupt();
            } catch (IOException openError) {
                state.fail(new TaskException("Disk error: " + openError.getMessage(), false));
            } finally {
                if (raf != null) {
                    raf.closeQuietly();
                }
                publishStep();
                state.saveRecord(true);
                state.emitProgress(true);
            }
        }

        /** Publish this worker's terminal status (RUNNING means "undecided"). */
        private void publishStep() {
            if (finished) {
                state.task.setStep(range.index, TaskStatus.COMPLETED);
            } else if (state.paused) {
                state.task.setStep(range.index, TaskStatus.PAUSED);
            }
            // Cancelled or failed siblings stay RUNNING; finishTerminal turns
            // them into FAILED (or COMPLETED on the success path).
        }

        /** One HTTP attempt for the remaining slice of this range. */
        private boolean downloadOnce(RandomAccessFileAccess raf)
                throws TaskException, IOException, InterruptedException {
            long pos;
            long end;
            synchronized (state.lock) {
                pos = range.pos;
                end = range.end;
            }
            Map<String, String> headers = engineHeaders(state.task.getHeaders());
            boolean resuming = false;
            if (end >= 0) {
                headers.put("Range", "bytes=" + pos + "-" + end);
            } else if (pos > range.start && range.resumable) {
                // Only an origin that proved it honours ranges may be asked for
                // an open-ended suffix; otherwise the resume would restart the
                // body at 0 while the cursor says otherwise.
                headers.put("Range", "bytes=" + pos + "-");
                resuming = true;
            }
            HttpURLConnection connection = openFollowing(state.url, headers, settings.getTimeoutMs());
            conn = connection;
            try {
                int code = connection.getResponseCode();
                if (code >= 400) {
                    throw statusError(code, state.url, connection);
                }
                if (end >= 0 && code == 200) {
                    // Server ignored Range; the parent restarts us as one stream.
                    throw new RangeNotSupportedError(state.url);
                }
                if (code == 206) {
                    String contentRange = header(connection, "Content-Range");
                    if (end < 0) {
                        // We asked for EOF but got a partial body: re-anchor the
                        // end so progress maths stay sane.
                        if (contentRange != null) {
                            Matcher m = CONTENT_RANGE_PARTS.matcher(contentRange);
                            if (m.find()) {
                                long total = parseLongSafe(m.group(3));
                                long reanchored = total > 0 ? total - 1 : -1;
                                if (reanchored >= 0) {
                                    synchronized (state.lock) {
                                        range.end = reanchored;
                                    }
                                    end = reanchored;
                                }
                            }
                        }
                    } else if (contentRange != null) {
                        Matcher m = CONTENT_RANGE_PARTS.matcher(contentRange);
                        if (m.find() && parseLongSafe(m.group(1)) != pos) {
                            // The server answered a different slice than asked:
                            // byte offsets cannot be trusted any more.
                            throw new RangeNotSupportedError(state.url);
                        }
                    }
                } else if (resuming) {
                    // The open Range was ignored and the body replays from byte
                    // 0. Keeping the cursor would shift every following byte by
                    // `pos`, i.e. silently corrupt the file.
                    synchronized (state.lock) {
                        range.pos = range.start;
                        pos = range.start;
                    }
                    resuming = false;
                }
                if (end < 0) {
                    // A single stream has no negotiated length, so derive one
                    // from this response. Without it every completeness check
                    // below is skipped and a 4 KiB body looks like success.
                    long bodyStart = code == 206 ? pos : range.start;
                    String rawLen = header(connection, "Content-Length");
                    if (rawLen != null && DIGITS.matcher(rawLen.trim()).matches()) {
                        long len = parseLongSafe(rawLen.trim());
                        if (len > 0) {
                            end = bodyStart + len - 1;
                            synchronized (state.lock) {
                                range.end = end;
                            }
                        }
                    }
                }
                synchronized (state.lock) {
                    if (range.pos < range.start) {
                        throw new TaskException("Invalid resume position", false);
                    }
                }

                InputStream in = connection.getInputStream();
                byte[] buf = new byte[CHUNK];
                long written = 0;
                boolean eof = false;
                while (true) {
                    if (state.stop) {
                        return false;
                    }
                    int n = in.read(buf);
                    if (n < 0) {
                        eof = true;
                        break;
                    }
                    if (n == 0) {
                        continue;
                    }
                    // Re-balancing or a re-anchor can shrink ``end`` underneath
                    // us; never write past the slice this worker owns.
                    if (end >= 0) {
                        long room;
                        synchronized (state.lock) {
                            room = end - range.pos + 1;
                        }
                        if (room <= 0) {
                            eof = true;
                            break;
                        }
                        if (n > room) {
                            n = (int) Math.min(room, n);
                        }
                    }
                    synchronized (state.lock) {
                        range.pos += n;
                    }
                    // Absolute offset on this worker's private handle.
                    raf.seek(range.pos - n);
                    raf.write(buf, 0, n);
                    written += n;
                    meter.add(n);
                    meter.acquire(n); // cooperative limit; interruptible
                    state.accountSpeed(n);
                    state.emitProgress(false);
                }
                // Short-read detection. ``written == 0`` used to be the only
                // case checked, so a body that delivered *some* bytes and then
                // stopped counted as complete — a preallocated file then had
                // the right size and garbage content.
                if (!state.stop && end >= 0) {
                    boolean incomplete;
                    synchronized (state.lock) {
                        incomplete = !range.isDone();
                    }
                    if (incomplete) {
                        long missing;
                        synchronized (state.lock) {
                            missing = end - range.pos + 1;
                        }
                        throw new TaskException(
                                "Connection closed before the range completed ("
                                        + missing + " bytes missing)", true);
                    }
                }
                return eof;
            } finally {
                conn = null;
                connection.disconnect();
            }
        }

        private void sleepBackoff(int attempts, TaskException cause) throws InterruptedException {
            HttpEngine.sleepBackoff(attempts, cause);
        }
    }

    /** Full-jitter backoff, stretched by an honourable Retry-After. */
    static void sleepBackoff(int attempts, TaskException cause) throws InterruptedException {
        double delay = backoffDelay(attempts);
        if (cause != null && cause.retryAfterSec > 0) {
            delay = Math.max(delay, Math.min(cause.retryAfterSec, 60.0));
        }
        if (delay > 0) {
            Thread.sleep((long) (delay * 1000.0));
        }
    }

    // ------------------------------------------------------------------ //
    // Shared run state
    // ------------------------------------------------------------------ //

    /** Everything the worker threads share for one download() call. */
    private final class RunState {

        final Task task;
        final ProgressListener listener;
        final Object lock = new Object();
        final List<Range> ranges = new ArrayList<Range>();
        final List<Worker> workers = new ArrayList<Worker>();

        String outputPath = "";
        String recordPath = "";
        String url = "";
        long size;
        byte[] fingerprint = new byte[0];

        volatile boolean stop;
        volatile boolean paused;
        volatile boolean cancelled;
        volatile boolean rangeNotSupported;
        volatile boolean recordClosed;
        volatile TaskException failure;

        private long lastRecordSaveMs;
        private long lastProgressMs;
        private long windowBytes;
        private long windowStartMs;
        private double speed;

        RunState(Task task, ProgressListener listener) {
            this.task = task;
            this.listener = listener;
        }

        void requestPause() {
            synchronized (lock) {
                if (cancelled || paused) {
                    return;
                }
                paused = true;
                stop = true;
            }
            interruptWorkers();
        }

        void requestCancel() {
            synchronized (lock) {
                cancelled = true;
                stop = true;
            }
            interruptWorkers();
        }

        /** Interrupt the threads and yank their connections out of any read. */
        private void interruptWorkers() {
            List<Worker> live;
            synchronized (lock) {
                live = new ArrayList<Worker>(workers);
            }
            for (Worker worker : live) {
                HttpURLConnection connection = worker.conn;
                if (connection != null) {
                    try {
                        connection.disconnect();
                    } catch (RuntimeException e) {
                        // ignored: best-effort wake-up
                    }
                }
                Thread t = worker.thread;
                if (t != null) {
                    t.interrupt();
                }
            }
        }

        void fail(TaskException error) {
            synchronized (lock) {
                if (failure == null) {
                    failure = error;
                }
            }
            stop = true;
        }

        void accountSpeed(long n) {
            synchronized (lock) {
                windowBytes += n;
                long now = System.currentTimeMillis();
                if (windowStartMs == 0) {
                    windowStartMs = now;
                }
                double elapsed = (now - windowStartMs) / 1000.0;
                if (elapsed >= 1.0) {
                    speed = windowBytes / elapsed;
                    windowBytes = 0;
                    windowStartMs = now;
                }
            }
        }

        void resetSpeedWindow() {
            synchronized (lock) {
                windowBytes = 0;
                windowStartMs = System.currentTimeMillis();
                speed = 0.0;
            }
        }

        long receivedLocked() {
            long total = 0;
            for (Range r : ranges) {
                total += r.received();
            }
            return total;
        }

        void emitProgress(boolean force) {
            long now = System.currentTimeMillis();
            long received;
            double currentSpeed;
            synchronized (lock) {
                if (!force && now - lastProgressMs < PROGRESS_THROTTLE_MS) {
                    return;
                }
                lastProgressMs = now;
                received = receivedLocked();
                currentSpeed = speed;
            }
            task.setReceived(received);
            task.setSpeed(currentSpeed);
            if (listener != null) {
                listener.onProgress(task);
            }
        }

        /**
         * Fold every cursor into the on-disk record. Written on every terminal
         * path and throttled to 1 Hz in between so a crash stays recoverable.
         */
        void saveRecord(boolean force) {
            synchronized (lock) {
                if (recordPath.isEmpty() || recordClosed) {
                    return;
                }
                boolean singleStream = true;
                for (Range r : ranges) {
                    if (r.end >= 0) {
                        singleStream = false;
                        break;
                    }
                }
                if (singleStream || ranges.isEmpty()) {
                    // Python only persists records for bounded ranges.
                    return;
                }
                long now = System.currentTimeMillis();
                if (!force && now - lastRecordSaveMs < RECORD_THROTTLE_MS) {
                    return;
                }
                lastRecordSaveMs = now;
                try {
                    ByteArrayOutputStream bos = new ByteArrayOutputStream();
                    bos.write(RECORD_MAGIC.getBytes(UTF8));
                    writeLe64(bos, ranges.size());
                    for (Range r : ranges) {
                        writeLe64(bos, r.start);
                        writeLe64(bos, r.pos);
                        writeLe64(bos, r.end);
                    }
                    bos.write(fingerprint);
                    byte[] payload = bos.toByteArray();
                    File tmp = new File(recordPath + ".tmp");
                    FileOutputStream out = new FileOutputStream(tmp);
                    try {
                        out.write(payload);
                        out.flush();
                        out.getFD().sync();
                    } finally {
                        out.close();
                    }
                    File dst = new File(recordPath);
                    if (!tmp.renameTo(dst)) {
                        dst.delete();
                        if (!tmp.renameTo(dst)) {
                            tmp.delete();
                        }
                    }
                } catch (IOException e) {
                    // A resume record is a cache; never fail the download.
                } catch (SecurityException e) {
                    // ditto
                }
            }
        }
    }

    // ------------------------------------------------------------------ //
    // Resume record
    // ------------------------------------------------------------------ //

    /** Parsed {@code .oldl} record: fingerprint + one triple per range. */
    static final class ResumeRecord {
        byte[] fingerprint = new byte[0];
        int count;
        long[] starts = new long[0];
        long[] positions = new long[0];
        long[] ends = new long[0];
    }

    /**
     * {@code OLDL1\0} + little-endian {@code <6sQ} header + {@code <QQQ}
     * triples + fingerprint. Corrupt input returns null (clean restart).
     */
    static ResumeRecord loadRecord(String path) {
        File file = new File(path);
        if (!file.isFile()) {
            return null;
        }
        byte[] data;
        FileInputStream in = null;
        try {
            in = new FileInputStream(file);
            data = readFully(in, (int) Math.min(file.length(), 64L * 1024 * 1024));
        } catch (IOException e) {
            return null;
        } finally {
            closeQuietly(in);
        }
        int headerSize = RECORD_MAGIC.length() + 8;
        if (data.length < headerSize) {
            return null;
        }
        for (int i = 0; i < RECORD_MAGIC.length(); i++) {
            if (data[i] != (byte) RECORD_MAGIC.charAt(i)) {
                return null;
            }
        }
        long count = readLe64(data, RECORD_MAGIC.length());
        if (count < 0 || count > 1_000_000) {
            return null;
        }
        long need = headerSize + count * 24L;
        if (need > data.length) {
            return null;
        }
        ResumeRecord record = new ResumeRecord();
        record.count = (int) count;
        record.starts = new long[record.count];
        record.positions = new long[record.count];
        record.ends = new long[record.count];
        int offset = headerSize;
        for (int i = 0; i < record.count; i++) {
            long start = readLe64(data, offset);
            long pos = readLe64(data, offset + 8);
            long end = readLe64(data, offset + 16);
            offset += 24;
            if (end < 0 || start < 0 || end < start || pos < start || pos > end + 1) {
                return null; // corrupt → force a clean restart
            }
            record.starts[i] = start;
            record.positions[i] = pos;
            record.ends[i] = end;
        }
        record.fingerprint = Arrays.copyOfRange(data, (int) need, data.length);
        return record;
    }

    /** {@code "{size}|{etag}|{lastModified}" — a changed value invalidates. */
    static byte[] fingerprint(ProbeResult probe, long size) {
        String joined = size + "|" + probe.etag + "|" + probe.lastModified;
        return joined.getBytes(UTF8);
    }

    /** Split {@code [0, size)} into {@code count} contiguous ranges. */
    static void buildRanges(long size, int count, List<Range> out) {
        if (size <= 0) {
            out.add(new Range(0, 0, 0, -1));
            return;
        }
        int workers = Math.max(1, (int) Math.min(count, size));
        long step = size / workers;
        long start = 0;
        for (int i = 0; i < workers; i++) {
            long end = i == workers - 1 ? size - 1 : start + step - 1;
            out.add(new Range(i, start, start, end));
            start = end + 1;
        }
    }

    /** One contiguous slice: {@code [start, end]} inclusive, cursor {@code pos}. */
    static final class Range {
        final int index;
        final long start;
        volatile long end; // -1 == EOF
        volatile long pos;

        /**
         * Whether the origin proved it honours {@code Range}. Only then may a
         * single stream resume with an open-ended {@code bytes=N-} request; an
         * origin that ignores it would replay the body from 0.
         */
        volatile boolean resumable;

        Range(int index, long start, long pos, long end) {
            this.index = index;
            this.start = start;
            this.pos = pos;
            this.end = end;
        }

        boolean isDone() {
            return end >= 0 && pos > end;
        }

        long received() {
            long value = pos - start;
            return value > 0 ? value : 0;
        }
    }

    // ------------------------------------------------------------------ //
    // Networking helpers
    // ------------------------------------------------------------------ //

    /**
     * Open a GET connection following redirects manually (cross-scheme hops
     * are not followed by {@link HttpURLConnection}), preserving headers so a
     * {@code Range} survives 301/302/307/308.
     */
    static HttpURLConnection openFollowing(String url, Map<String, String> headers, int timeoutMs)
            throws TaskException, IOException {
        return openFollowing(url, headers, timeoutMs, "GET");
    }

    /**
     * As {@link #openFollowing(String, Map, int)}, for a chosen method. Only
     * {@code GET} is followed across a 303 (a HEAD must stay a HEAD so the
     * server keeps describing the body instead of returning it).
     */
    static HttpURLConnection openFollowing(
            String url, Map<String, String> headers, int timeoutMs, String method)
            throws TaskException, IOException {
        String current = url;
        for (int hop = 0; hop <= MAX_REDIRECTS; hop++) {
            HttpURLConnection conn = (HttpURLConnection) new URL(current).openConnection();
            conn.setConnectTimeout(timeoutMs);
            conn.setReadTimeout(timeoutMs);
            conn.setInstanceFollowRedirects(false);
            conn.setRequestMethod(method);
            for (Map.Entry<String, String> e : headers.entrySet()) {
                if (e.getKey() != null && e.getValue() != null) {
                    conn.setRequestProperty(e.getKey(), e.getValue());
                }
            }
            int code = conn.getResponseCode();
            if (code == 301 || code == 302 || code == 303 || code == 307 || code == 308) {
                String location = header(conn, "Location");
                conn.disconnect();
                if (location == null || location.isEmpty()) {
                    throw new TaskException(
                            "HTTP " + code + " redirect without Location for " + current, false);
                }
                if (code == 303 && !method.equals("HEAD")) {
                    method = "GET";
                }
                try {
                    current = new URL(new URL(current), location).toString();
                } catch (MalformedURLException e) {
                    throw new TaskException("Bad redirect Location: " + location, false);
                }
                continue;
            }
            return conn;
        }
        throw new TaskException("Too many redirects for " + url, false);
    }

    /** Headers every attempt sends: UA, Accept and identity encoding. */
    private static Map<String, String> baseHeaders(Map<String, String> extra) {
        Map<String, String> headers = new LinkedHashMap<String, String>();
        if (extra != null) {
            for (Map.Entry<String, String> e : extra.entrySet()) {
                if (e.getKey() != null && !e.getKey().isEmpty() && e.getValue() != null) {
                    headers.put(e.getKey(), e.getValue());
                }
            }
        }
        if (!containsIgnoreCase(headers, "User-Agent")) {
            headers.put("User-Agent", Settings.DEFAULT_USER_AGENT);
        }
        if (!containsIgnoreCase(headers, "Accept")) {
            headers.put("Accept", "*/*");
        }
        // Critical: transparent content-encoding breaks byte offsets.
        headers.put("Accept-Encoding", "identity");
        headers.remove("Range");
        return headers;
    }

    /** Per-attempt header set: settings UA, task headers, forced identity. */
    private Map<String, String> engineHeaders(Map<String, String> taskHeaders) {
        Map<String, String> headers = new LinkedHashMap<String, String>();
        headers.put("User-Agent", settings.getUserAgent());
        headers.put("Accept", "*/*");
        if (taskHeaders != null) {
            for (Map.Entry<String, String> e : taskHeaders.entrySet()) {
                if (e.getKey() == null || e.getKey().isEmpty() || e.getValue() == null) {
                    continue;
                }
                if (e.getKey().equalsIgnoreCase("Range")) {
                    continue;
                }
                if (e.getKey().equalsIgnoreCase("Accept-Encoding")) {
                    continue; // forced below
                }
                headers.put(e.getKey(), e.getValue());
            }
        }
        // Critical: transparent content-encoding breaks byte offsets.
        headers.put("Accept-Encoding", "identity");
        return headers;
    }

    static boolean containsIgnoreCase(Map<String, String> map, String name) {
        for (String key : map.keySet()) {
            if (key != null && key.equalsIgnoreCase(name)) {
                return true;
            }
        }
        return false;
    }

    /** Case-insensitive header lookup (the platform map is not guaranteed). */
    static String header(HttpURLConnection conn, String name) {
        Map<String, List<String>> fields;
        try {
            fields = conn.getHeaderFields();
        } catch (RuntimeException e) {
            return null;
        }
        if (fields == null) {
            return null;
        }
        for (Map.Entry<String, List<String>> e : fields.entrySet()) {
            if (e.getKey() != null && e.getKey().equalsIgnoreCase(name)) {
                List<String> values = e.getValue();
                if (values != null && !values.isEmpty()) {
                    return values.get(values.size() - 1);
                }
            }
        }
        return null;
    }

    /** Retryability matrix: permanent 4xx never, 5xx and friends do. */
    static TaskException statusError(int status, String url, HttpURLConnection conn) {
        boolean retryable = !PERMANENT.contains(status) && status >= 500;
        TaskException error = new TaskException("HTTP " + status + " for " + url, retryable);
        if (conn != null) {
            error.withRetryAfter(parseRetryAfter(header(conn, "Retry-After")));
        }
        return error;
    }

    static boolean isRetryableStatus(int status) {
        return !PERMANENT.contains(status) && status >= 500;
    }

    /**
     * Exponential backoff with <b>full jitter</b>:
     * {@code uniform(0, min(10.0, 0.5 * 2**attempt))}.
     */
    static double backoffDelay(int attempt) {
        double ceiling = Math.min(10.0, 0.5 * Math.pow(2.0, Math.max(0, attempt)));
        return Math.random() * ceiling;
    }

    /** Seconds to wait from a {@code Retry-After} header, capped at 60. */
    static double parseRetryAfter(String value) {
        if (value == null) {
            return -1;
        }
        String v = value.trim();
        if (v.isEmpty()) {
            return -1;
        }
        if (DIGITS.matcher(v).matches()) {
            try {
                return Math.min(Double.parseDouble(v), 60.0);
            } catch (NumberFormatException e) {
                return -1;
            }
        }
        String[] patterns = {
            "EEE, dd MMM yyyy HH:mm:ss zzz",
            "EEEE, dd-MMM-yy HH:mm:ss zzz",
            "EEE MMM d HH:mm:ss yyyy",
        };
        for (String pattern : patterns) {
            try {
                SimpleDateFormat format = new SimpleDateFormat(pattern, Locale.US);
                format.setTimeZone(TimeZone.getTimeZone("GMT"));
                format.setLenient(false);
                Date when = format.parse(v);
                double delta = (when.getTime() - System.currentTimeMillis()) / 1000.0;
                if (delta < 0) {
                    delta = 0;
                }
                return Math.min(delta, 60.0);
            } catch (ParseException e) {
                // try the next shape
            }
        }
        return -1;
    }

    // ------------------------------------------------------------------ //
    // Naming helpers (port of model/naming.py)
    // ------------------------------------------------------------------ //

    private static final Set<String> RESERVED = buildReserved();

    private static Set<String> buildReserved() {
        Set<String> out = new HashSet<String>();
        out.add("CON");
        out.add("PRN");
        out.add("AUX");
        out.add("NUL");
        for (int i = 1; i <= 9; i++) {
            out.add("COM" + i);
            out.add("LPT" + i);
        }
        return out;
    }

    /** Make a name safe on every supported filesystem (200 char ceiling). */
    static String sanitizeName(String name) {
        String out = name == null ? "" : name;
        out = out.replaceAll("[<>:\"/\\\\|?*\\x00-\\x1f]", "_");
        int begin = 0;
        int end = out.length();
        while (begin < end && (out.charAt(begin) == ' ' || out.charAt(begin) == '.')) {
            begin++;
        }
        while (end > begin && (out.charAt(end - 1) == ' ' || out.charAt(end - 1) == '.')) {
            end--;
        }
        out = out.substring(begin, end);
        if (out.isEmpty()) {
            return "untitled";
        }
        int dot = out.lastIndexOf('.');
        String stem = dot > 0 ? out.substring(0, dot) : "";
        if (dot > 0 && RESERVED.contains(stem.toUpperCase(Locale.US))) {
            out = "_" + out;
        }
        if (out.length() > 200) {
            int lastDot = out.lastIndexOf('.');
            String ext = lastDot > 0 ? out.substring(lastDot + 1) : "";
            if (lastDot > 0 && ext.length() <= 12) {
                out = out.substring(0, 200 - ext.length() - 1) + "." + ext;
            } else {
                out = out.substring(0, 200);
            }
        }
        return out;
    }

    /** Content-Disposition first, then the URL path, else {@code download}. */
    static String guessFileName(String url, String contentDisposition) {
        if (contentDisposition != null && !contentDisposition.isEmpty()) {
            Matcher m = FILENAME_PARAM.matcher(contentDisposition);
            if (m.find()) {
                String raw = m.group(1) != null ? m.group(1) : m.group(2);
                if (raw != null) {
                    String candidate = percentDecode(raw.trim());
                    if (!candidate.isEmpty()) {
                        return sanitizeName(candidate);
                    }
                }
            }
        }
        try {
            String path = new URL(url).getPath();
            String decoded = percentDecode(path);
            int slash = decoded.lastIndexOf('/');
            String base = slash >= 0 ? decoded.substring(slash + 1) : decoded;
            if (!base.isEmpty() && !base.equals(".") && !base.equals("/")) {
                return sanitizeName(base);
            }
        } catch (MalformedURLException e) {
            // fall through
        }
        return "download";
    }

    /** Python ``unquote``: percent escapes only, ``+`` stays literal. */
    static String percentDecode(String value) {
        if (value == null || value.indexOf('%') < 0) {
            return value == null ? "" : value;
        }
        StringBuilder out = new StringBuilder(value.length());
        for (int i = 0; i < value.length(); i++) {
            char c = value.charAt(i);
            if (c == '%' && i + 2 < value.length()) {
                String hex = value.substring(i + 1, i + 3);
                try {
                    out.append((char) Integer.parseInt(hex, 16));
                    i += 2;
                    continue;
                } catch (NumberFormatException e) {
                    // keep the literal '%'
                }
            }
            out.append(c);
        }
        return out.toString();
    }

    /** A path that does not exist yet ({@code name (1).ext} fallback). */
    static String deduplicate(String path, String taskId) {
        File file = new File(path);
        if (!file.exists()) {
            return path;
        }
        String parent = file.getParent() == null ? "" : file.getParent();
        String name = file.getName();
        int dot = name.lastIndexOf('.');
        String stem = dot > 0 ? name.substring(0, dot) : name;
        String ext = dot > 0 ? name.substring(dot) : "";
        for (int i = 1; i < 10000; i++) {
            File candidate = new File(parent, stem + " (" + i + ")" + ext);
            if (!candidate.exists()) {
                return candidate.getAbsolutePath();
            }
        }
        String suffix = taskId.length() >= 8 ? taskId.substring(0, 8) : taskId;
        return new File(parent, stem + " (" + suffix + ")" + ext).getAbsolutePath();
    }

    static String fileNameOnly(String path) {
        int slash = Math.max(path.lastIndexOf('/'), path.lastIndexOf('\\'));
        return slash >= 0 ? path.substring(slash + 1) : path;
    }

    // ------------------------------------------------------------------ //
    // Small IO helpers
    // ------------------------------------------------------------------ //

    /** RandomAccessFile wrapper: open, positioned write, close. */
    static final class RandomAccessFileAccess implements Closeable {

        private final java.io.RandomAccessFile raf;

        RandomAccessFileAccess(String path) throws IOException {
            this.raf = new java.io.RandomAccessFile(path, "rw");
        }

        /** Preallocate the final file to {@code size} (0 truncates to empty). */
        static void preallocate(String path, long size) throws IOException {
            java.io.RandomAccessFile raf = new java.io.RandomAccessFile(path, "rw");
            try {
                raf.setLength(size);
            } finally {
                raf.close();
            }
        }

        void seek(long position) throws IOException {
            raf.seek(position);
        }

        void write(byte[] buf, int offset, int length) throws IOException {
            raf.write(buf, offset, length);
        }

        @Override
        public void close() throws IOException {
            raf.close();
        }

        void closeQuietly() {
            try {
                raf.close();
            } catch (IOException e) {
                // ignored
            }
        }
    }

    static void writeLe64(ByteArrayOutputStream out, long value) {
        long v = value;
        for (int i = 0; i < 8; i++) {
            out.write((int) (v & 0xFFL));
            v >>>= 8;
        }
    }

    static long readLe64(byte[] data, int offset) {
        long v = 0;
        for (int i = 0; i < 8; i++) {
            v |= (data[offset + i] & 0xFFL) << (8 * i);
        }
        return v;
    }

    static byte[] readFully(InputStream in, int maxBytes) throws IOException {
        ByteArrayOutputStream bos = new ByteArrayOutputStream();
        byte[] buf = new byte[8192];
        int total = 0;
        int n;
        while ((n = in.read(buf)) >= 0) {
            if (n == 0) {
                continue;
            }
            total += n;
            if (total > maxBytes) {
                throw new IOException("record too large");
            }
            bos.write(buf, 0, n);
        }
        return bos.toByteArray();
    }

    /** Read a few bytes so the connection can be released cleanly. */
    static void drainQuietly(HttpURLConnection conn) {
        InputStream in = null;
        try {
            in = conn.getInputStream();
            if (in != null) {
                in.read(new byte[16]);
            }
        } catch (IOException e) {
            // ignored
        } catch (RuntimeException e) {
            // ignored
        } finally {
            closeQuietly(in);
        }
    }

    static void deleteQuietly(String path) {
        if (path == null || path.isEmpty()) {
            return;
        }
        try {
            File file = new File(path);
            if (file.exists()) {
                file.delete();
            }
        } catch (SecurityException e) {
            // ignored
        }
    }

    static void closeQuietly(Closeable closeable) {
        if (closeable != null) {
            try {
                closeable.close();
            } catch (IOException e) {
                // ignored
            }
        }
    }

    static String nvl(String value) {
        return value == null ? "" : value;
    }

    static long parseLongSafe(String value) {
        try {
            return Long.parseLong(value.trim());
        } catch (NumberFormatException e) {
            return 0;
        } catch (NullPointerException e) {
            return 0;
        }
    }
}
