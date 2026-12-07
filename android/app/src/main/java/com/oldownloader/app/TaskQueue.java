package com.oldownloader.app;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * FIFO waiting list + running map — the scheduling half of the engine,
 * mirrored from ``ol_downloader.core.engine.queue.TaskQueue``.
 *
 * <ul>
 *   <li>At most {@code max_task_num} tasks run at once; the rest wait.</li>
 *   <li>When the limit <em>shrinks</em>, surplus RUNNING tasks are demoted
 *       back to WAITING rather than killed (gd3 {@code _rebalance}).</li>
 *   <li>Dispatch is fair FIFO, but COMPLETED and permanently FAILED tasks are
 *       skipped so a resume loop cannot spin.</li>
 * </ul>
 */
public final class TaskQueue {

    private final Object lock = new Object();
    private int max;
    private final List<String> waiting = new ArrayList<String>();
    private final LinkedHashMap<String, String> running = new LinkedHashMap<String, String>();
    private final Map<String, Task> tasks = new LinkedHashMap<String, Task>();

    public TaskQueue(int maxTaskNum) {
        this.max = Math.max(1, maxTaskNum);
    }

    // -- configuration ------------------------------------------------------ //

    public int getMaxTaskNum() {
        synchronized (lock) {
            return max;
        }
    }

    /** Shrinking the limit demotes surplus RUNNING tasks (Python setter). */
    public void setMaxTaskNum(int value) {
        synchronized (lock) {
            max = Math.max(1, value);
        }
        rebalance();
    }

    // -- registration ------------------------------------------------------- //

    public boolean add(Task task) {
        synchronized (lock) {
            if (task == null || tasks.containsKey(task.getId())) {
                return false;
            }
            tasks.put(task.getId(), task);
            if (!running.containsKey(task.getId())) {
                waiting.add(task.getId());
            }
        }
        return true;
    }

    public Task remove(String taskId) {
        Task task;
        synchronized (lock) {
            waiting.remove(taskId);
            running.remove(taskId);
            task = tasks.remove(taskId);
        }
        return task;
    }

    public Task get(String taskId) {
        synchronized (lock) {
            return tasks.get(taskId);
        }
    }

    public List<Task> all() {
        synchronized (lock) {
            return new ArrayList<Task>(tasks.values());
        }
    }

    // -- inspection --------------------------------------------------------- //

    public int getRunningCount() {
        synchronized (lock) {
            return running.size();
        }
    }

    public int getWaitingCount() {
        synchronized (lock) {
            return waiting.size();
        }
    }

    public boolean isRunning(String taskId) {
        synchronized (lock) {
            return running.containsKey(taskId);
        }
    }

    public List<String> runningIds() {
        synchronized (lock) {
            return new ArrayList<String>(running.keySet());
        }
    }

    // -- scheduling --------------------------------------------------------- //

    /**
     * Return the tasks that should be started right now. Performs no I/O —
     * the caller actually runs them, which keeps this class testable.
     */
    public List<Task> pump() {
        List<Task> toStart = new ArrayList<Task>();
        synchronized (lock) {
            while (running.size() < max && !waiting.isEmpty()) {
                String taskId = waiting.remove(0);
                Task task = tasks.get(taskId);
                if (task == null) {
                    continue;
                }
                TaskStatus status = task.getStatus();
                if (status == TaskStatus.COMPLETED) {
                    continue;
                }
                if (status == TaskStatus.FAILED && task.getError() != null
                        && !task.getError().isEmpty() && !task.isErrorRetryable()) {
                    continue;
                }
                running.put(taskId, "");
                toStart.add(task);
            }
        }
        return toStart;
    }

    /** Demote surplus RUNNING tasks back to WAITING (gd3 ``_rebalance``). */
    public List<Task> rebalance() {
        List<Task> demoted = new ArrayList<Task>();
        synchronized (lock) {
            while (running.size() > max) {
                // LinkedHashMap: pop the most recently started task first
                // (Python ``OrderedDict.popitem`` default is LIFO on the end).
                List<String> keys = new ArrayList<String>(running.keySet());
                String taskId = keys.get(keys.size() - 1);
                running.remove(taskId);
                if (!waiting.contains(taskId)) {
                    waiting.add(taskId);
                }
                Task task = tasks.get(taskId);
                if (task != null) {
                    demoted.add(task);
                }
            }
        }
        return demoted;
    }

    /** Mark a dispatched task as no longer running. */
    public void finish(String taskId, boolean requeue) {
        synchronized (lock) {
            if (running.remove(taskId) == null) {
                return;
            }
            if (requeue && !waiting.contains(taskId)) {
                waiting.add(taskId);
            }
        }
    }

    /** Remove from both lists (Python ``pause``). */
    public boolean pause(String taskId) {
        synchronized (lock) {
            running.remove(taskId);
            waiting.remove(taskId);
        }
        return true;
    }

    /** Re-enter the waiting list (Python ``resume``). */
    public boolean resume(String taskId) {
        synchronized (lock) {
            if (!tasks.containsKey(taskId)) {
                return false;
            }
            if (running.containsKey(taskId) || waiting.contains(taskId)) {
                return true;
            }
            waiting.add(taskId);
        }
        return true;
    }

    public void clear() {
        synchronized (lock) {
            waiting.clear();
            running.clear();
            tasks.clear();
        }
    }

    public Map<String, int[]> stats() {
        synchronized (lock) {
            Map<String, int[]> out = new LinkedHashMap<String, int[]>();
            out.put("total", new int[] {tasks.size()});
            out.put("running", new int[] {running.size()});
            out.put("waiting", new int[] {waiting.size()});
            out.put("max", new int[] {max});
            return out;
        }
    }

    public int size() {
        synchronized (lock) {
            return tasks.size();
        }
    }
}
