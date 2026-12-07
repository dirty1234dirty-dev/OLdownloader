package com.oldownloader.app;

import android.content.Context;
import android.content.SharedPreferences;
import android.os.Environment;

import java.io.File;
import java.io.IOException;

/**
 * SharedPreferences-backed configuration. Key names are byte-identical to
 * ``ol_downloader.core.config.cfg`` so the two apps stay conceptually the
 * same product: {@code max_task_num}, {@code subworker_count},
 * {@code speed_limit}, {@code download_folder}, {@code user_agent},
 * {@code notify_on_complete}, {@code foreground_service}, {@code wifi_only}...
 */
public final class Settings {

    public static final String PREFS_NAME = "ol_settings";

    // -- downloads ---------------------------------------------------------- //
    public static final String KEY_MAX_TASK_NUM = "max_task_num";
    public static final String KEY_SUBWORKER_COUNT = "subworker_count";
    public static final String KEY_MAX_RETRIES = "max_retries";
    public static final String KEY_TIMEOUT = "timeout";
    public static final String KEY_SPEED_LIMIT = "speed_limit";

    // -- output ------------------------------------------------------------- //
    public static final String KEY_DOWNLOAD_FOLDER = "download_folder";

    // -- network ------------------------------------------------------------ //
    public static final String KEY_USER_AGENT = "user_agent";

    // -- behaviour ---------------------------------------------------------- //
    public static final String KEY_NOTIFY_ON_COMPLETE = "notify_on_complete";
    public static final String KEY_WIFI_ONLY = "wifi_only";
    public static final String KEY_FOREGROUND_SERVICE = "foreground_service";

    /** Same default UA as the Python engine. */
    public static final String DEFAULT_USER_AGENT =
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    + "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36";

    private final SharedPreferences prefs;

    public Settings(Context context) {
        this.prefs = context.getApplicationContext()
                .getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE);
    }

    // -- downloads ---------------------------------------------------------- //

    public int getMaxTaskNum() {
        return clamp(prefs.getInt(KEY_MAX_TASK_NUM, 3), 1, 64);
    }

    public void setMaxTaskNum(int value) {
        prefs.edit().putInt(KEY_MAX_TASK_NUM, clamp(value, 1, 64)).apply();
    }

    public int getSubworkerCount() {
        return clamp(prefs.getInt(KEY_SUBWORKER_COUNT, 8), 1, 64);
    }

    public void setSubworkerCount(int value) {
        prefs.edit().putInt(KEY_SUBWORKER_COUNT, clamp(value, 1, 64)).apply();
    }

    public int getMaxRetries() {
        return clamp(prefs.getInt(KEY_MAX_RETRIES, 8), 0, 100);
    }

    public void setMaxRetries(int value) {
        prefs.edit().putInt(KEY_MAX_RETRIES, clamp(value, 0, 100)).apply();
    }

    public int getTimeoutMs() {
        double seconds = prefs.getFloat(KEY_TIMEOUT, 15.0f);
        if (seconds < 1.0) {
            seconds = 15.0;
        }
        if (seconds > 300.0) {
            seconds = 300.0;
        }
        return (int) (seconds * 1000.0);
    }

    public void setTimeoutSeconds(double value) {
        prefs.edit().putFloat(KEY_TIMEOUT, (float) value).apply();
    }

    /** Bytes per second, 0 = unlimited (Python ``speed_limit``). */
    public double getSpeedLimit() {
        double limit = prefs.getFloat(KEY_SPEED_LIMIT, 0.0f);
        return limit < 0 ? 0.0 : limit;
    }

    public void setSpeedLimit(double bytesPerSecond) {
        prefs.edit().putFloat(KEY_SPEED_LIMIT, (float) Math.max(0.0, bytesPerSecond)).apply();
    }

    // -- output ------------------------------------------------------------- //

    /** Empty = resolved default (system Downloads dir when writable). */
    public String getDownloadFolderRaw() {
        return prefs.getString(KEY_DOWNLOAD_FOLDER, "");
    }

    public void setDownloadFolder(String value) {
        prefs.edit().putString(KEY_DOWNLOAD_FOLDER, value == null ? "" : value).apply();
    }

    public String resolveDownloadFolder(Context context) {
        String raw = getDownloadFolderRaw();
        if (raw != null && !raw.isEmpty()) {
            return raw;
        }
        return defaultDownloadFolder(context);
    }

    /**
     * Public Downloads when the process can actually write there, otherwise
     * the app-specific external dir (always writable, no permission needed).
     */
    public static String defaultDownloadFolder(Context context) {
        File pub = Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS);
        if (isWritable(pub)) {
            return pub.getAbsolutePath();
        }
        File ext = context.getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS);
        if (ext != null && isWritable(ext)) {
            return ext.getAbsolutePath();
        }
        File fallback = new File(context.getFilesDir(), "Downloads");
        fallback.mkdirs();
        return fallback.getAbsolutePath();
    }

    /** Probe the directory with a real create/delete — access() lies on scoped storage. */
    public static boolean isWritable(File dir) {
        if (dir == null) {
            return false;
        }
        try {
            if (!dir.isDirectory() && !dir.mkdirs()) {
                return false;
            }
            File probe = new File(dir, ".oldownloader-probe");
            if (probe.exists() && !probe.delete()) {
                return false;
            }
            if (!probe.createNewFile()) {
                return false;
            }
            return probe.delete();
        } catch (IOException e) {
            return false;
        } catch (SecurityException e) {
            return false;
        }
    }

    // -- network ------------------------------------------------------------ //

    public String getUserAgent() {
        String ua = prefs.getString(KEY_USER_AGENT, DEFAULT_USER_AGENT);
        if (ua == null || ua.trim().isEmpty()) {
            return DEFAULT_USER_AGENT;
        }
        return ua;
    }

    public void setUserAgent(String value) {
        prefs.edit().putString(KEY_USER_AGENT,
                value == null || value.trim().isEmpty() ? DEFAULT_USER_AGENT : value).apply();
    }

    // -- behaviour ---------------------------------------------------------- //

    public boolean isNotifyOnComplete() {
        return prefs.getBoolean(KEY_NOTIFY_ON_COMPLETE, true);
    }

    public void setNotifyOnComplete(boolean value) {
        prefs.edit().putBoolean(KEY_NOTIFY_ON_COMPLETE, value).apply();
    }

    public boolean isWifiOnly() {
        return prefs.getBoolean(KEY_WIFI_ONLY, false);
    }

    public void setWifiOnly(boolean value) {
        prefs.edit().putBoolean(KEY_WIFI_ONLY, value).apply();
    }

    public boolean isForegroundService() {
        return prefs.getBoolean(KEY_FOREGROUND_SERVICE, true);
    }

    public void setForegroundService(boolean value) {
        prefs.edit().putBoolean(KEY_FOREGROUND_SERVICE, value).apply();
    }

    private static int clamp(int value, int min, int max) {
        if (value < min) {
            return min;
        }
        return Math.min(value, max);
    }
}
