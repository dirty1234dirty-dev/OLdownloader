package com.oldownloader.app;

import java.util.List;

/**
 * The five persisted task states, identical in meaning to the Python
 * ``ol_downloader.core.model.status.TaskStatus``.
 *
 * <p>Keep the ordinal/code order stable: it is part of the tasks.jsonl file
 * format (WAITING=1 ... FAILED=5).</p>
 */
public enum TaskStatus {
    WAITING(1),
    RUNNING(2),
    PAUSED(3),
    COMPLETED(4),
    FAILED(5);

    /** Stable numeric code persisted in tasks.jsonl. */
    public final int code;

    TaskStatus(int code) {
        this.code = code;
    }

    /** Map a persisted code back to the enum (unknown codes fall back to WAITING). */
    public static TaskStatus fromCode(int code) {
        for (TaskStatus s : values()) {
            if (s.code == code) {
                return s;
            }
        }
        return WAITING;
    }

    /** Map a persisted name back to the enum (tolerant loader). */
    public static TaskStatus fromName(String name) {
        if (name != null) {
            for (TaskStatus s : values()) {
                if (s.name().equalsIgnoreCase(name)) {
                    return s;
                }
            }
        }
        return WAITING;
    }

    /** COMPLETED or FAILED: the task will not move again on its own. */
    public boolean isTerminal() {
        return this == COMPLETED || this == FAILED;
    }

    /** RUNNING or PAUSED: the task is (or was recently) alive. */
    public boolean isActive() {
        return this == RUNNING || this == PAUSED;
    }

    /**
     * Derivation rule (gd3 ``Task.updateStatus``), in order:
     * any FAILED -&gt; FAILED; all COMPLETED -&gt; COMPLETED;
     * any RUNNING -&gt; RUNNING; all PAUSED -&gt; PAUSED; else WAITING.
     *
     * <p>An empty step list derives to WAITING, exactly like the Python
     * engine treats a task whose steps have not been built yet.</p>
     */
    public static TaskStatus derivedFrom(List<TaskStatus> steps) {
        if (steps == null || steps.isEmpty()) {
            return WAITING;
        }
        boolean anyFailed = false;
        boolean allCompleted = true;
        boolean anyRunning = false;
        boolean allPaused = true;
        for (TaskStatus s : steps) {
            if (s == null) {
                s = WAITING;
            }
            if (s == FAILED) {
                anyFailed = true;
            }
            if (s != COMPLETED) {
                allCompleted = false;
            }
            if (s == RUNNING) {
                anyRunning = true;
            }
            if (s != PAUSED) {
                allPaused = false;
            }
        }
        if (anyFailed) {
            return FAILED;
        }
        if (allCompleted) {
            return COMPLETED;
        }
        if (anyRunning) {
            return RUNNING;
        }
        if (allPaused) {
            return PAUSED;
        }
        return WAITING;
    }
}
