package com.oldownloader.app;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.ServiceInfo;
import android.net.ConnectivityManager;
import android.net.NetworkInfo;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;

import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

/**
 * The Android stand-in for Python's ``TaskService`` + UI loop: owns the
 * {@link TaskQueue}, the {@link HttpEngine} workers and the persisted task
 * list, runs as a sticky service and promotes itself to a
 * {@code dataSync} foreground service while bytes are moving.
 *
 * <p>Threading: a single pump thread owns dispatch (queue.pump → spawn
 * worker → reap completions), worker threads run {@code engine.download},
 * and the main thread only marshals UI verbs. All queue mutations that
 * matter for scheduling happen on the pump thread; UI verbs are atomic
 * against the queue's internal lock.</p>
 */
public class DownloadService extends Service implements ProgressListener {

    /** Notification ids. */
    private static final int NOTIF_FOREGROUND = 1;
    private static final int NOTIF_COMPLETED = 2;

    private static volatile DownloadService instance;

    /** Task submissions made before {@code onCreate} has run. */
    private static final Object pendingLock = new Object();
    private static final List<Task> pending = new ArrayList<Task>();

    /** UI refresh hook (MainActivity registers while resumed). */
    private static volatile Runnable uiTick;

    private Settings settings;
    private SpeedMeter meter;
    private TaskStore store;
    private TaskQueue queue;
    private HttpEngine engine;

    private Handler mainHandler;
    private Thread pumpThread;
    private volatile boolean pumping;

    private final Object activeLock = new Object();
    private final Set<String> activeIds = new HashSet<String>();

    private final Object doneLock = new Object();
    private final List<String> doneIds = new ArrayList<String>();

    private final Object fgLock = new Object();
    private boolean inFg;
    private long lastNotifMs;

    private ConnectivityManager connectivity;
    private BroadcastReceiver networkReceiver;

    // ------------------------------------------------------------------ //
    // Static API (safe before the service exists)
    // ------------------------------------------------------------------ //

    public static DownloadService getInstance() {
        return instance;
    }

    /** MainActivity registers a 500 ms UI refresh while resumed. */
    public static void setUiTick(Runnable tick) {
        uiTick = tick;
    }

    /** Queue a new task and make sure the service is up (START_STICKY). */
    public static void submit(Context context, Task task) {
        synchronized (pendingLock) {
            pending.add(task);
        }
        DownloadService live = instance;
        if (live != null) {
            live.syncPending();
        }
        try {
            context.startService(new Intent(context, DownloadService.class));
        } catch (IllegalStateException e) {
            // Background start restriction: the task stays in `pending`
            // and is drained the next time the service comes up.
        }
    }

    /** Make sure the pump is running (used after UI verbs). */
    public static void ensureStarted(Context context) {
        try {
            context.startService(new Intent(context, DownloadService.class));
        } catch (IllegalStateException e) {
            // ignored: sticky restart will pick it up
        }
    }

    // ------------------------------------------------------------------ //
    // Lifecycle
    // ------------------------------------------------------------------ //

    @Override
    public void onCreate() {
        super.onCreate();
        instance = this;
        mainHandler = new Handler(Looper.getMainLooper());
        settings = new Settings(this);
        meter = new SpeedMeter();
        meter.start();
        store = new TaskStore(this);
        queue = new TaskQueue(settings.getMaxTaskNum());
        engine = new HttpEngine(settings, meter);
        connectivity = (ConnectivityManager) getSystemService(Context.CONNECTIVITY_SERVICE);

        for (Task task : store.load()) {
            task.recoverInterrupted();
            queue.add(task);
            if (task.getStatus() == TaskStatus.PAUSED) {
                queue.pause(task.getId());
            }
        }

        networkReceiver = new BroadcastReceiver() {
            @Override
            public void onReceive(Context context, Intent intent) {
                kick();
            }
        };
        try {
            registerReceiver(networkReceiver,
                    new IntentFilter(ConnectivityManager.CONNECTIVITY_ACTION));
        } catch (RuntimeException e) {
            networkReceiver = null;
        }

        pumping = true;
        pumpThread = new Thread(new Runnable() {
            @Override
            public void run() {
                pumpLoop();
            }
        }, "oldl-pump");
        pumpThread.start();
        syncPending();
        updateForeground();
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        syncPending();
        applySettings();
        kick();
        updateForeground();
        return START_STICKY;
    }

    @Override
    public void onDestroy() {
        pumping = false;
        if (pumpThread != null) {
            pumpThread.interrupt();
            pumpThread = null;
        }
        if (networkReceiver != null) {
            try {
                unregisterReceiver(networkReceiver);
            } catch (RuntimeException e) {
                // ignored
            }
            networkReceiver = null;
        }
        engine.shutdown();
        persistNow();
        store.close();
        meter.stop();
        instance = null;
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    // ------------------------------------------------------------------ //
    // Pump loop (single owner of dispatch)
    // ------------------------------------------------------------------ //

    private void pumpLoop() {
        while (pumping) {
            try {
                syncPending();
                reapFinished();
                if (networkAllowed()) {
                    dispatch(queue.pump());
                }
                updateForeground();
                refreshNotificationThrottled();
                Thread.sleep(300L);
            } catch (InterruptedException e) {
                // Either onDestroy (leave) or kick() waking us up (loop on).
                if (!pumping) {
                    break;
                }
            } catch (RuntimeException e) {
                // The loop must survive anything (Python ``_pump`` is wrapped
                // the same way): log to logcat and keep going.
                android.util.Log.e("OLdownloader", "pump error", e);
            }
        }
    }

    /** Move finished workers out of the running slot. */
    private void reapFinished() {
        List<String> done;
        synchronized (doneLock) {
            if (doneIds.isEmpty()) {
                return;
            }
            done = new ArrayList<String>(doneIds);
            doneIds.clear();
        }
        for (String id : done) {
            synchronized (activeLock) {
                activeIds.remove(id);
            }
            queue.finish(id, false);
        }
    }

    /** Start workers for the tasks the queue just handed out. */
    private void dispatch(List<Task> toStart) {
        for (Task task : toStart) {
            String id = task.getId();
            TaskStatus status = task.getStatus();
            if (status == TaskStatus.COMPLETED || status == TaskStatus.PAUSED
                    || (status == TaskStatus.FAILED && !task.isErrorRetryable())) {
                // Not schedulable right now (pause/cancel raced the pump).
                queue.finish(id, false);
                continue;
            }
            boolean spawn;
            synchronized (activeLock) {
                spawn = activeIds.add(id);
            }
            if (!spawn) {
                // Previous run still unwinding: back to the waiting list.
                queue.finish(id, true);
                continue;
            }
            startWorker(task);
        }
    }

    private void startWorker(final Task task) {
        Thread thread = new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    engine.download(task, DownloadService.this);
                } catch (Throwable t) {
                    task.setError(String.valueOf(t.getMessage()), false);
                    task.markStepsFailed();
                } finally {
                    synchronized (doneLock) {
                        doneIds.add(task.getId());
                    }
                    persist();
                    notifyUi();
                }
            }
        }, "oldl-task-" + task.getId());
        thread.start();
    }

    // ------------------------------------------------------------------ //
    // Verbs (called from the UI thread)
    // ------------------------------------------------------------------ //

    /** Add a validated task; starts immediately when the queue has room. */
    public void addTask(Task task) {
        if (task == null || !queue.add(task)) {
            return;
        }
        persist();
        notifyUi();
        kick();
        updateForeground();
    }

    /** Pause a live or waiting task (``TaskService.pause``). */
    public void pauseTask(String taskId) {
        Task task = queue.get(taskId);
        if (task == null) {
            return;
        }
        TaskStatus status = task.getStatus();
        if (status != TaskStatus.RUNNING && status != TaskStatus.WAITING) {
            return;
        }
        // Order matters: flip the status first so a download thread that has
        // not entered the engine yet bails out at the entry guard.
        task.markStepsPaused();
        queue.pause(taskId);
        engine.pause(taskId);
        persist();
        notifyUi();
        updateForeground();
    }

    /** Start / resume / retry (``TaskService.start``). */
    public void startTask(String taskId) {
        Task task = queue.get(taskId);
        if (task == null) {
            return;
        }
        TaskStatus status = task.getStatus();
        if (status == TaskStatus.COMPLETED) {
            return;
        }
        if (status == TaskStatus.FAILED) {
            // Fresh attempt counters; the .oldl record still resumes bytes.
            task.reset();
        }
        task.markStepsRunning();
        queue.resume(taskId);
        persist();
        notifyUi();
        kick();
        updateForeground();
    }

    /** Stop a task and drop it from the list (``TaskService.delete``). */
    public void removeTask(String taskId) {
        Task task = queue.get(taskId);
        if (task == null) {
            return;
        }
        engine.cancel(taskId);
        queue.remove(taskId);
        persist();
        notifyUi();
        updateForeground();
    }

    /**
     * Full redownload: stop any live run, delete the output file and its
     * resume record, reset the task and re-queue it.
     */
    public void redownloadTask(final String taskId) {
        final Task task = queue.get(taskId);
        if (task == null) {
            return;
        }
        queue.pause(taskId);
        engine.cancel(taskId);
        Thread cleaner = new Thread(new Runnable() {
            @Override
            public void run() {
                long deadline = System.currentTimeMillis() + 30000L;
                while (engine.isRunning(taskId) && System.currentTimeMillis() < deadline) {
                    try {
                        Thread.sleep(100L);
                    } catch (InterruptedException e) {
                        Thread.currentThread().interrupt();
                        break;
                    }
                }
                String out = task.getOutputPath();
                if (!out.isEmpty()) {
                    HttpEngine.deleteQuietly(out);
                    HttpEngine.deleteQuietly(out + ".oldl");
                }
                task.reset();
                queue.resume(taskId);
                persist();
                notifyUi();
                kick();
                updateForeground();
            }
        }, "oldl-redownload");
        cleaner.start();
    }

    /** Remove every COMPLETED task from the list (``clear_completed``). */
    public int clearCompleted() {
        int removed = 0;
        for (Task task : queue.all()) {
            if (task.getStatus() == TaskStatus.COMPLETED) {
                queue.remove(task.getId());
                removed++;
            }
        }
        if (removed > 0) {
            persist();
            notifyUi();
        }
        return removed;
    }

    /** Push settings (concurrency, speed limit) into the live engine. */
    public void applySettings() {
        queue.setMaxTaskNum(settings.getMaxTaskNum());
        meter.setLimit(settings.getSpeedLimit());
        notifyUi();
    }

    // ------------------------------------------------------------------ //
    // Queries
    // ------------------------------------------------------------------ //

    public List<Task> getTasks() {
        return queue.all();
    }

    public Task getTask(String taskId) {
        return queue.get(taskId);
    }

    public Settings getSettings() {
        return settings;
    }

    /** Aggregate speed of the global meter (bytes/sec). */
    public double getTotalSpeed() {
        return meter.getSpeed();
    }

    public int getActiveCount() {
        synchronized (activeLock) {
            return activeIds.size();
        }
    }

    // ------------------------------------------------------------------ //
    // ProgressListener (engine callbacks, worker threads)
    // ------------------------------------------------------------------ //

    @Override
    public void onProgress(Task task) {
        // MainActivity polls at 2 Hz; no per-tick work here.
    }

    @Override
    public void onStatusChanged(Task task, TaskStatus status) {
        persist();
        notifyUi();
    }

    @Override
    public void onCompleted(Task task) {
        persist();
        notifyUi();
        notifyCompleted(task);
    }

    @Override
    public void onFailed(Task task, String error) {
        persist();
        notifyUi();
    }

    // ------------------------------------------------------------------ //
    // Internals
    // ------------------------------------------------------------------ //

    /** Drain tasks submitted before the service was alive. */
    private void syncPending() {
        List<Task> add;
        synchronized (pendingLock) {
            if (pending.isEmpty()) {
                return;
            }
            add = new ArrayList<Task>(pending);
            pending.clear();
        }
        boolean changed = false;
        for (Task task : add) {
            if (queue.add(task)) {
                changed = true;
            }
        }
        if (changed) {
            persist();
            notifyUi();
        }
    }

    /** Nudge the pump out of its sleep (any thread). */
    private void kick() {
        Thread thread = pumpThread;
        if (thread != null) {
            thread.interrupt();
        }
    }

    private void persist() {
        store.save(queue.all());
    }

    private void persistNow() {
        store.save(queue.all());
        store.flushNow();
    }

    private void notifyUi() {
        Runnable tick = uiTick;
        if (tick != null && mainHandler != null) {
            mainHandler.post(tick);
        }
    }

    /** Wi-Fi-only gate: WAITING tasks stay parked until a network appears. */
    private boolean networkAllowed() {
        if (!settings.isWifiOnly()) {
            return true;
        }
        ConnectivityManager cm = connectivity;
        if (cm == null) {
            return true;
        }
        try {
            NetworkInfo info = cm.getActiveNetworkInfo();
            if (info == null || !info.isConnected()) {
                return false;
            }
            int type = info.getType();
            return type == ConnectivityManager.TYPE_WIFI
                    || type == ConnectivityManager.TYPE_ETHERNET;
        } catch (RuntimeException e) {
            return true;
        }
    }

    // ------------------------------------------------------------------ //
    // Notifications
    // ------------------------------------------------------------------ //

    private void ensureChannel(String id, String name, int importance) {
        if (Build.VERSION.SDK_INT < 26) {
            return;
        }
        NotificationManager nm = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        if (nm == null || nm.getNotificationChannel(id) != null) {
            return;
        }
        nm.createNotificationChannel(new NotificationChannel(id, name, importance));
    }

    /** Promote to / demote from the dataSync foreground service. */
    private void updateForeground() {
        boolean wants = settings.isForegroundService() && getActiveCount() > 0;
        if (!wants && settings.isForegroundService()) {
            for (Task task : queue.all()) {
                if (task.getStatus() == TaskStatus.RUNNING) {
                    wants = true;
                    break;
                }
            }
        }
        synchronized (fgLock) {
            if (wants && !inFg) {
                try {
                    Notification notification = buildForegroundNotification();
                    if (Build.VERSION.SDK_INT >= 34) {
                        startForeground(NOTIF_FOREGROUND, notification,
                                ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC);
                    } else {
                        startForeground(NOTIF_FOREGROUND, notification);
                    }
                    inFg = true;
                } catch (RuntimeException e) {
                    // Not allowed right now (background-start restriction);
                    // downloads continue without the foreground boost.
                }
            } else if (!wants && inFg) {
                stopForeground(true);
                inFg = false;
            }
        }
    }

    private Notification buildForegroundNotification() {
        ensureChannel("downloads", getString(R.string.notif_channel_downloads),
                NotificationManager.IMPORTANCE_LOW);
        Notification.Builder builder = Build.VERSION.SDK_INT >= 26
                ? new Notification.Builder(this, "downloads")
                : new Notification.Builder(this);
        builder.setSmallIcon(R.drawable.ic_stat_download)
                .setContentTitle(getString(R.string.notif_title))
                .setContentText(notifBody())
                .setOngoing(true)
                .setOnlyAlertOnce(true)
                .setShowWhen(false);
        builder.setContentIntent(mainPendingIntent());
        return builder.build();
    }

    private String notifBody() {
        int active = getActiveCount();
        double speed = meter.getSpeed();
        if (active <= 0) {
            return getString(R.string.notif_idle);
        }
        return getString(R.string.notif_active, active, Format.speed(speed));
    }

    private PendingIntent mainPendingIntent() {
        Intent intent = new Intent(this, MainActivity.class);
        int flags = PendingIntent.FLAG_UPDATE_CURRENT;
        if (Build.VERSION.SDK_INT >= 23) {
            flags |= PendingIntent.FLAG_IMMUTABLE;
        }
        return PendingIntent.getActivity(this, 0, intent, flags);
    }

    private void refreshNotificationThrottled() {
        synchronized (fgLock) {
            if (!inFg) {
                return;
            }
            long now = System.currentTimeMillis();
            if (now - lastNotifMs < 1000L) {
                return;
            }
            lastNotifMs = now;
            try {
                NotificationManager nm =
                        (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
                if (nm != null) {
                    nm.notify(NOTIF_FOREGROUND, buildForegroundNotification());
                }
            } catch (RuntimeException e) {
                // ignored
            }
        }
    }

    /** One-shot "download complete" ping (settings toggle). */
    private void notifyCompleted(Task task) {
        if (!settings.isNotifyOnComplete()) {
            return;
        }
        try {
            ensureChannel("done", getString(R.string.notif_channel_done),
                    NotificationManager.IMPORTANCE_DEFAULT);
            Notification.Builder builder = Build.VERSION.SDK_INT >= 26
                    ? new Notification.Builder(this, "done")
                    : new Notification.Builder(this);
            builder.setSmallIcon(R.drawable.ic_stat_download)
                    .setContentTitle(getString(R.string.notif_done_title))
                    .setContentText(task.getName())
                    .setAutoCancel(true)
                    .setContentIntent(mainPendingIntent());
            NotificationManager nm =
                    (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
            if (nm != null) {
                nm.notify(NOTIF_COMPLETED + (task.getId().hashCode() & 0xFFFFF),
                        builder.build());
            }
        } catch (RuntimeException e) {
            // ignored
        }
    }
}
