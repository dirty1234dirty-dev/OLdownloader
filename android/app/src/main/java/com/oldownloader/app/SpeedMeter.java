package com.oldownloader.app;

import android.os.Handler;
import android.os.Looper;

/**
 * Byte counter + 1 Hz tick, plus a cooperative speed limit — the Android port
 * of ``ol_downloader.core.engine.speed.SpeedMeter``.
 *
 * <p>{@link #acquire(long)} sleeps when the current tick is already over
 * budget, so download workers pace themselves instead of being throttled by a
 * global lock (gd3 ``speedMeter.waitForSpeedLimit``).</p>
 */
public final class SpeedMeter {

    /** One tick of the meter. */
    private static final long TICK_MS = 1000L;

    /** Always allow one burst so small writes do not spin. */
    private static final long MIN_BURST = 256L * 1024L;

    private final Object lock = new Object();
    private final Handler handler = new Handler(Looper.getMainLooper());

    private long bytesThisTick;
    private long windowStartMs;
    private double speed;
    private double limitBps;
    private boolean started;
    private volatile boolean closed;

    private final Runnable tick = new Runnable() {
        @Override
        public void run() {
            if (closed) {
                return;
            }
            long now = System.currentTimeMillis();
            synchronized (SpeedMeter.this.lock) {
                long elapsed = Math.max(1L, now - SpeedMeter.this.windowStartMs);
                SpeedMeter.this.windowStartMs = now;
                SpeedMeter.this.speed = SpeedMeter.this.bytesThisTick * 1000.0 / elapsed;
                SpeedMeter.this.bytesThisTick = 0;
            }
            handler.postDelayed(this, TICK_MS);
        }
    };

    /** Begin the 1 Hz tick. Safe to call more than once. */
    public void start() {
        synchronized (lock) {
            if (started || closed) {
                return;
            }
            started = true;
            windowStartMs = System.currentTimeMillis();
        }
        handler.postDelayed(tick, TICK_MS);
    }

    public void stop() {
        closed = true;
        handler.removeCallbacks(tick);
    }

    /** Count {@code n} bytes into the current tick. */
    public void add(long n) {
        if (n <= 0) {
            return;
        }
        synchronized (lock) {
            bytesThisTick += n;
        }
    }

    /** Bytes per second averaged over the last tick. */
    public double getSpeed() {
        synchronized (lock) {
            return speed;
        }
    }

    /** Bytes per second, 0 = unlimited. */
    public double getLimit() {
        synchronized (lock) {
            return limitBps;
        }
    }

    public void setLimit(double bps) {
        synchronized (lock) {
            limitBps = bps < 0 ? 0.0 : bps;
        }
    }

    /**
     * Cooperative limiter: sleep until the global speed limit allows another
     * burst. Returns immediately when unlimited. Interruptible so pause and
     * cancel wake the worker at once.
     */
    public void acquire(long n) throws InterruptedException {
        double limit = getLimit();
        if (limit <= 0) {
            return;
        }
        long allowance = Math.max((long) limit, MIN_BURST);
        while (true) {
            synchronized (lock) {
                if (bytesThisTick < allowance) {
                    return;
                }
            }
            Thread.sleep(Math.max(10L, TICK_MS / 2));
            limit = getLimit();
            if (limit <= 0) {
                return;
            }
            allowance = Math.max((long) limit, MIN_BURST);
        }
    }

    /** Drop all counters (used when a task restarts from zero). */
    public void reset() {
        synchronized (lock) {
            bytesThisTick = 0;
            speed = 0.0;
            windowStartMs = System.currentTimeMillis();
        }
    }
}
