package com.oldownloader.app;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.UUID;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/**
 * One download job — the Android mirror of ``ol_downloader.core.model.task.Task``.
 *
 * <p>``status`` is always <em>derived</em> from the per-step statuses whenever a
 * step list exists; persisting a status separately from its steps is what
 * produces "stuck at 99%" bugs after a crash.</p>
 */
public final class Task {

    private String id;
    private String name;
    private String url;
    private String outputPath;
    private String folder;
    private TaskStatus status;
    private final List<TaskStatus> stepStatus = new ArrayList<TaskStatus>();
    private long received;
    private long totalSize;
    private double speed;
    private double createdAt;
    private double completedAt;
    private String error;
    private boolean errorRetryable;
    private final Map<String, String> headers = new LinkedHashMap<String, String>();
    private int subworkerCount;
    /** When set, the audio stream to download and mux into the video's file
     *  (YouTube DASH: video-only + audio-only → one playable MP4). */
    private String mergeAudioUrl = "";

    public Task(String name, String url) {
        this.id = UUID.randomUUID().toString().replace("-", "");
        this.name = name == null ? "" : name;
        this.url = url == null ? "" : url;
        this.outputPath = "";
        this.folder = "";
        this.status = TaskStatus.WAITING;
        this.received = 0;
        this.totalSize = 0;
        this.speed = 0.0;
        this.createdAt = System.currentTimeMillis() / 1000.0;
        this.completedAt = 0.0;
        this.error = "";
        this.errorRetryable = true;
        this.subworkerCount = 8;
    }

    private Task() {
        this("", "");
    }

    // -- identity ------------------------------------------------------------ //

    public synchronized String getId() {
        return id;
    }

    public synchronized void setId(String value) {
        if (value != null && !value.isEmpty()) {
            id = value;
        }
    }

    public synchronized String getName() {
        return name;
    }

    public synchronized void setName(String value) {
        name = value == null ? "" : value;
    }

    public synchronized String getUrl() {
        return url;
    }

    public synchronized void setUrl(String value) {
        url = value == null ? "" : value;
    }

    public synchronized String getOutputPath() {
        return outputPath;
    }

    public synchronized void setOutputPath(String value) {
        outputPath = value == null ? "" : value;
    }

    public synchronized String getFolder() {
        return folder;
    }

    public synchronized void setFolder(String value) {
        folder = value == null ? "" : value;
    }

    // -- status -------------------------------------------------------------- //

    /**
     * Recompute the derived status from the step statuses (when steps exist)
     * and return it. Mirrors Python ``Task.update_status``.
     */
    public synchronized TaskStatus refreshStatus() {
        if (!stepStatus.isEmpty()) {
            status = TaskStatus.derivedFrom(stepStatus);
        }
        return status;
    }

    public synchronized TaskStatus getStatus() {
        return refreshStatus();
    }

    /** Persisted status without recomputation (load path only). */
    public synchronized TaskStatus getStoredStatus() {
        return status;
    }

    public synchronized void setStoredStatus(TaskStatus value) {
        status = value == null ? TaskStatus.WAITING : value;
    }

    /** Snapshot of the per-step statuses (defensive copy). */
    public synchronized List<TaskStatus> getStepStatus() {
        return new ArrayList<TaskStatus>(stepStatus);
    }

    /** Give the task exactly {@code count} steps, all in {@code value}. */
    public synchronized void setAllSteps(TaskStatus value, int count) {
        stepStatus.clear();
        for (int i = 0; i < count; i++) {
            stepStatus.add(value);
        }
        refreshStatus();
    }

    /** gd3 ``mark_running``: revive FAILED/PAUSED steps, promote WAITING ones. */
    public synchronized void markStepsRunning() {
        if (stepStatus.isEmpty()) {
            stepStatus.add(TaskStatus.RUNNING);
        } else {
            for (int i = 0; i < stepStatus.size(); i++) {
                if (stepStatus.get(i) == TaskStatus.FAILED
                        || stepStatus.get(i) == TaskStatus.PAUSED) {
                    stepStatus.set(i, TaskStatus.WAITING);
                }
                if (stepStatus.get(i) == TaskStatus.WAITING) {
                    stepStatus.set(i, TaskStatus.RUNNING);
                }
            }
        }
        refreshStatus();
    }

    public synchronized void setStep(int index, TaskStatus value) {
        while (stepStatus.size() <= index) {
            stepStatus.add(TaskStatus.WAITING);
        }
        stepStatus.set(index, value);
        refreshStatus();
    }

    /**
     * Terminal failure: RUNNING steps become FAILED; if nothing is FAILED
     * yet (the task died before its steps started), everything that is not
     * COMPLETED becomes FAILED so the derived status really reads FAILED.
     */
    public synchronized void markStepsFailed() {
        if (stepStatus.isEmpty()) {
            stepStatus.add(TaskStatus.FAILED);
            refreshStatus();
            return;
        }
        for (int i = 0; i < stepStatus.size(); i++) {
            if (stepStatus.get(i) == TaskStatus.RUNNING) {
                stepStatus.set(i, TaskStatus.FAILED);
            }
        }
        boolean anyFailed = false;
        for (TaskStatus s : stepStatus) {
            if (s == TaskStatus.FAILED) {
                anyFailed = true;
                break;
            }
        }
        if (!anyFailed) {
            for (int i = 0; i < stepStatus.size(); i++) {
                if (stepStatus.get(i) != TaskStatus.COMPLETED) {
                    stepStatus.set(i, TaskStatus.FAILED);
                }
            }
        }
        refreshStatus();
    }

    /**
     * Pause: every step that is not FAILED becomes PAUSED (including
     * COMPLETED ones — the byte positions in the ranges, not the step
     * statuses, decide what still needs downloading on resume).
     */
    public synchronized void markStepsPaused() {
        if (stepStatus.isEmpty()) {
            stepStatus.add(TaskStatus.PAUSED);
            refreshStatus();
            return;
        }
        for (int i = 0; i < stepStatus.size(); i++) {
            if (stepStatus.get(i) != TaskStatus.FAILED) {
                stepStatus.set(i, TaskStatus.PAUSED);
            }
        }
        refreshStatus();
    }

    // -- progress ------------------------------------------------------------ //

    public synchronized long getReceived() {
        return received;
    }

    public synchronized void setReceived(long value) {
        received = Math.max(0, value);
    }

    public synchronized long getTotalSize() {
        return totalSize;
    }

    public void setTotalSize(long value) {
        synchronized (this) {
            totalSize = Math.max(0, value);
        }
    }

    public synchronized double getSpeed() {
        return speed;
    }

    public synchronized void setSpeed(double value) {
        speed = Double.isNaN(value) || Double.isInfinite(value) || value < 0 ? 0.0 : value;
    }

    /** 0..100. Unknown totals report 0 until the probe learns a size. */
    public synchronized double getProgress() {
        if (totalSize > 0) {
            double pct = received * 100.0 / totalSize;
            if (pct > 100.0) {
                pct = 100.0;
            }
            return pct;
        }
        if (status == TaskStatus.COMPLETED) {
            return 100.0;
        }
        return 0.0;
    }

    public synchronized double getCreatedAt() {
        return createdAt;
    }

    public synchronized void setCreatedAt(double value) {
        createdAt = value;
    }

    public synchronized double getCompletedAt() {
        return completedAt;
    }

    public synchronized void setCompletedAt(double value) {
        completedAt = value;
    }

    // -- error --------------------------------------------------------------- //

    public synchronized String getError() {
        return error;
    }

    public synchronized boolean isErrorRetryable() {
        return errorRetryable;
    }

    public synchronized void setError(String message, boolean retryable) {
        error = message == null ? "" : message;
        errorRetryable = retryable;
    }

    public synchronized void clearError() {
        error = "";
        errorRetryable = true;
    }

    // -- options snapshot ---------------------------------------------------- //

    public synchronized Map<String, String> getHeaders() {
        return new LinkedHashMap<String, String>(headers);
    }

    public synchronized void setHeader(String key, String value) {
        if (key == null || key.isEmpty() || value == null) {
            return;
        }
        headers.put(key, value);
    }

    public synchronized void setHeaders(Map<String, String> value) {
        headers.clear();
        if (value != null) {
            for (Map.Entry<String, String> e : value.entrySet()) {
                if (e.getKey() != null && !e.getKey().isEmpty()) {
                    headers.put(e.getKey(), e.getValue() == null ? "" : e.getValue());
                }
            }
        }
    }

    public synchronized int getSubworkerCount() {
        return subworkerCount;
    }

    public synchronized void setSubworkerCount(int value) {
        subworkerCount = Math.max(1, Math.min(64, value));
    }

    public synchronized String getMergeAudioUrl() {
        return mergeAudioUrl;
    }

    public synchronized void setMergeAudioUrl(String value) {
        mergeAudioUrl = value == null ? "" : value;
    }

    // -- lifecycle helpers --------------------------------------------------- //

    /**
     * Prepare for a redownload (Python ``Task.reset``): steps back to
     * WAITING, counters cleared, error dropped. The output path and the
     * resume record are kept — the caller deletes the files it wants gone
     * first, so prepare reuses the same path without re-deduplicating.
     */
    public synchronized void reset() {
        for (int i = 0; i < stepStatus.size(); i++) {
            stepStatus.set(i, TaskStatus.WAITING);
        }
        status = TaskStatus.WAITING;
        received = 0;
        speed = 0.0;
        completedAt = 0.0;
        error = "";
        errorRetryable = true;
    }

    /**
     * Boot recovery (Python ``TaskService.load``): a task that died while
     * RUNNING comes back as WAITING so the queue can resume it from the
     * on-disk record.
     */
    public synchronized void recoverInterrupted() {
        if (stepStatus.isEmpty()) {
            if (status == TaskStatus.RUNNING) {
                status = TaskStatus.WAITING;
            }
            return;
        }
        boolean changed = false;
        for (int i = 0; i < stepStatus.size(); i++) {
            if (stepStatus.get(i) == TaskStatus.RUNNING) {
                stepStatus.set(i, TaskStatus.WAITING);
                changed = true;
            }
        }
        if (changed) {
            refreshStatus();
        }
    }

    /** One-line human summary used in logs. */
    public synchronized String toString() {
        return String.format(Locale.US, "<Task %s %s %.1f%%>", name, status.name(), getProgress());
    }

    // -- serialization ------------------------------------------------------- //

    /**
     * JSON record for tasks.jsonl. Field names follow the Python
     * ``Task.to_dict`` where the concepts line up.
     */
    public synchronized JSONObject toJSON() {
        JSONObject o = new JSONObject();
        try {
            o.put("type", "com.oldownloader.app.Task");
            o.put("task_id", id);
            o.put("name", name);
            o.put("url", url);
            o.put("output_path", outputPath);
            o.put("folder", folder);
            o.put("created_at", createdAt);
            o.put("completed_at", completedAt);
            o.put("received", received);
            o.put("total_size", totalSize);
            o.put("speed", speed);
            o.put("error", error);
            o.put("error_retryable", errorRetryable);
            o.put("subworker_count", subworkerCount);
            o.put("merge_audio_url", mergeAudioUrl);
            o.put("status", refreshStatus().code);
            JSONArray steps = new JSONArray();
            for (TaskStatus s : stepStatus) {
                steps.put(s.code);
            }
            o.put("steps", steps);
            JSONObject hs = new JSONObject();
            for (Map.Entry<String, String> e : headers.entrySet()) {
                hs.put(e.getKey(), e.getValue());
            }
            o.put("headers", hs);
        } catch (JSONException e) {
            // Doubles that are NaN/Inf are the only failure mode; the fields
            // already guard against those, so this is unreachable in practice.
        }
        return o;
    }

    /** Rebuild a task, skipping malformed input instead of throwing. */
    public static Task fromJSON(JSONObject o) {
        if (o == null) {
            return null;
        }
        try {
            Task t = new Task();
            String taskId = o.optString("task_id", "");
            if (!taskId.isEmpty()) {
                t.id = taskId;
            }
            t.name = o.optString("name", "");
            t.url = o.optString("url", "");
            t.outputPath = o.optString("output_path", "");
            t.folder = o.optString("folder", "");
            t.createdAt = o.optDouble("created_at", System.currentTimeMillis() / 1000.0);
            t.completedAt = o.optDouble("completed_at", 0.0);
            t.received = o.optLong("received", 0);
            t.totalSize = o.optLong("total_size", 0);
            t.speed = o.optDouble("speed", 0.0);
            t.error = o.optString("error", "");
            t.errorRetryable = o.optBoolean("error_retryable", true);
            t.subworkerCount = Math.max(1, Math.min(64, o.optInt("subworker_count", 8)));
            t.mergeAudioUrl = o.optString("merge_audio_url", "");
            t.status = TaskStatus.fromCode(o.optInt("status", TaskStatus.WAITING.code));
            t.stepStatus.clear();
            JSONArray steps = o.optJSONArray("steps");
            if (steps != null) {
                for (int i = 0; i < steps.length(); i++) {
                    t.stepStatus.add(TaskStatus.fromCode(steps.optInt(i, TaskStatus.WAITING.code)));
                }
            }
            JSONObject hs = o.optJSONObject("headers");
            if (hs != null) {
                java.util.Iterator<?> it = hs.keys();
                while (it.hasNext()) {
                    String key = String.valueOf(it.next());
                    t.headers.put(key, hs.optString(key, ""));
                }
            }
            t.refreshStatus();
            return t;
        } catch (Exception e) {
            return null;
        }
    }
}
