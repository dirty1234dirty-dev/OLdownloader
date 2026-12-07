package com.oldownloader.app;

import android.content.Context;
import android.os.Handler;
import android.os.HandlerThread;

import java.io.BufferedReader;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStreamReader;
import java.nio.charset.Charset;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

import org.json.JSONObject;

/**
 * ``tasks.jsonl`` persistence — one JSON object per line, debounced (200 ms)
 * atomic rewrite through a temp file + rename, exactly like the Python
 * ``ol_downloader.core.engine.store.TaskStore``.
 *
 * <p>Writes are coalesced on a background {@link HandlerThread} so a burst of
 * mutations costs a single disk write, and a crash mid-write can never destroy
 * more than one record.</p>
 */
public final class TaskStore {

    private static final String FILE_NAME = "tasks.jsonl";
    private static final long DEBOUNCE_MS = 200;
    private static final Charset UTF8 = Charset.forName("UTF-8");

    private final File file;
    private final HandlerThread thread;
    private final Handler handler;
    private final Object lock = new Object();

    private List<Task> pending = new ArrayList<Task>();
    private boolean dirty;
    private boolean scheduled;

    private final Runnable flushRunnable = new Runnable() {
        @Override
        public void run() {
            flush();
        }
    };

    public TaskStore(Context context) {
        this.file = new File(context.getFilesDir(), FILE_NAME);
        this.thread = new HandlerThread("TaskStore");
        this.thread.start();
        this.handler = new Handler(thread.getLooper());
    }

    // -- loading ------------------------------------------------------------ //

    /**
     * Read every record, skipping lines that fail to parse. One corrupt line
     * must not cost the user every other task.
     */
    public List<Task> load() {
        List<Task> tasks = new ArrayList<Task>();
        if (!file.exists()) {
            return tasks;
        }
        Set<String> seen = new HashSet<String>();
        BufferedReader reader = null;
        try {
            reader = new BufferedReader(new InputStreamReader(new FileInputStream(file), UTF8));
            String line;
            while ((line = reader.readLine()) != null) {
                line = line.trim();
                if (line.isEmpty()) {
                    continue;
                }
                try {
                    Task task = Task.fromJSON(new JSONObject(line));
                    if (task == null || task.getId().isEmpty() || seen.contains(task.getId())) {
                        continue;
                    }
                    seen.add(task.getId());
                    tasks.add(task);
                } catch (Exception e) {
                    // Keep the rest of the file.
                }
            }
        } catch (IOException e) {
            return new ArrayList<Task>();
        } finally {
            closeQuietly(reader);
        }
        return tasks;
    }

    // -- saving ------------------------------------------------------------- //

    /** Debounced save (Python ``save(tasks)`` without immediate=True). */
    public void save(List<Task> tasks) {
        synchronized (lock) {
            pending = new ArrayList<Task>(tasks);
            dirty = true;
            if (scheduled) {
                return;
            }
            scheduled = true;
            handler.postDelayed(flushRunnable, DEBOUNCE_MS);
        }
    }

    /** Force an immediate write (shutdown, or the first add). */
    public void flushNow() {
        synchronized (lock) {
            handler.removeCallbacks(flushRunnable);
            scheduled = false;
        }
        flush();
    }

    private void flush() {
        List<Task> snapshot;
        synchronized (lock) {
            if (!dirty) {
                scheduled = false;
                return;
            }
            dirty = false;
            scheduled = false;
            snapshot = new ArrayList<Task>(pending);
        }
        StringBuilder sb = new StringBuilder();
        for (Task task : snapshot) {
            try {
                sb.append(task.toJSON().toString()).append('\n');
            } catch (Exception e) {
                // Skip a task that cannot serialise rather than losing the file.
            }
        }
        byte[] payload = sb.toString().getBytes(UTF8);
        File tmp = new File(file.getParentFile(), FILE_NAME + ".tmp");
        FileOutputStream out = null;
        try {
            File parent = file.getParentFile();
            if (parent != null && !parent.isDirectory()) {
                parent.mkdirs();
            }
            out = new FileOutputStream(tmp);
            out.write(payload);
            out.flush();
            out.getFD().sync();
            out.close();
            out = null;
            if (!tmp.renameTo(file)) {
                // POSIX rename replaces atomically; be tolerant where it does not.
                file.delete();
                if (!tmp.renameTo(file)) {
                    tmp.delete();
                }
            }
        } catch (IOException e) {
            // A failed persist must never crash the service.
            tmp.delete();
        } finally {
            closeQuietly(out);
        }
    }

    /** Stop the background thread after a final flush. */
    public void close() {
        flushNow();
        thread.quit();
    }

    public File getFile() {
        return file;
    }

    private static void closeQuietly(java.io.Closeable closeable) {
        if (closeable != null) {
            try {
                closeable.close();
            } catch (IOException e) {
                // ignored
            }
        }
    }
}
