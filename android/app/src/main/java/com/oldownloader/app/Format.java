package com.oldownloader.app;

import java.util.Locale;

/** Human-readable byte / speed / percentage formatting (``format.py`` port). */
public final class Format {

    private static final String[] UNITS = {"B", "KB", "MB", "GB", "TB"};

    private Format() {
    }

    /** {@code 1536 -> "1.5 KB"}. Negative values report {@code "0 B"}. */
    public static String bytes(long value) {
        if (value <= 0) {
            return "0 B";
        }
        double v = value;
        int unit = 0;
        while (v >= 1024.0 && unit < UNITS.length - 1) {
            v /= 1024.0;
            unit++;
        }
        if (unit == 0) {
            return String.format(Locale.US, "%d B", (long) v);
        }
        if (v >= 100.0) {
            return String.format(Locale.US, "%.0f %s", v, UNITS[unit]);
        }
        if (v >= 10.0) {
            return String.format(Locale.US, "%.1f %s", v, UNITS[unit]);
        }
        return String.format(Locale.US, "%.2f %s", v, UNITS[unit]);
    }

    /** {@code 1536.0 -> "1.5 KB/s"}; zero reports {@code "--"}. */
    public static String speed(double bytesPerSecond) {
        if (bytesPerSecond <= 0 || Double.isNaN(bytesPerSecond)) {
            return "--";
        }
        return bytes(Math.round(bytesPerSecond)) + "/s";
    }

    /** {@code 12.34 -> "12%"}. */
    public static String percent(double pct) {
        if (pct <= 0 || Double.isNaN(pct)) {
            return "0%";
        }
        if (pct >= 100.0) {
            return "100%";
        }
        return String.format(Locale.US, "%.0f%%", pct);
    }

    /** {@code 45.7 -> "46%"} for progress bars (0..100, clamped). */
    public static int progressBar(double pct) {
        if (pct <= 0 || Double.isNaN(pct)) {
            return 0;
        }
        if (pct >= 100.0) {
            return 100;
        }
        return (int) Math.round(pct);
    }

    /**
     * Remaining-time guess: {@code remaining / speed} rendered as
     * {@code 1h 02m} / {@code 3m 10s} / {@code 12s}; unknown reports {@code --}.
     */
    public static String eta(long remainingBytes, double bytesPerSecond) {
        if (remainingBytes <= 0 || bytesPerSecond <= 0 || Double.isNaN(bytesPerSecond)) {
            return "--";
        }
        long seconds = (long) (remainingBytes / bytesPerSecond);
        if (seconds < 1) {
            seconds = 1;
        }
        if (seconds >= 3600) {
            return String.format(Locale.US, "%dh %02dm", seconds / 3600, (seconds % 3600) / 60);
        }
        if (seconds >= 60) {
            return String.format(Locale.US, "%dm %02ds", seconds / 60, seconds % 60);
        }
        return seconds + "s";
    }

    /** Epoch seconds to a local {@code yyyy-MM-dd HH:mm}; 0 reports {@code --}. */
    public static String timestamp(double epochSeconds) {
        if (epochSeconds <= 0) {
            return "--";
        }
        java.text.SimpleDateFormat fmt =
                new java.text.SimpleDateFormat("yyyy-MM-dd HH:mm", Locale.US);
        return fmt.format(new java.util.Date((long) (epochSeconds * 1000.0)));
    }

    /** Shorten a path to {@code max} chars keeping the tail. */
    public static String ellipsize(String value, int max) {
        if (value == null || value.length() <= max) {
            return value == null ? "" : value;
        }
        if (max <= 3) {
            return "...";
        }
        return "..." + value.substring(value.length() - (max - 3));
    }
}
