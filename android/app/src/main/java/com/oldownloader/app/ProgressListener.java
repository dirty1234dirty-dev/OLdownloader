package com.oldownloader.app;

/**
 * Callback surface the download engine pushes onto its host
 * (the foreground {@link DownloadService}).
 *
 * <p>Every method may be invoked from a worker thread — implementations must
 * marshal onto the main thread before touching views.</p>
 */
public interface ProgressListener {

    /** Bytes landed for this task (throttled to a few Hz by the engine). */
    void onProgress(Task task);

    /** The task reached PAUSED (pause, or a cancelled queue entry). */
    void onStatusChanged(Task task, TaskStatus status);

    /** Terminal success: record removed, completedAt stamped. */
    void onCompleted(Task task);

    /** Terminal failure: error message recorded on the task. */
    void onFailed(Task task, String error);
}
