package com.oldownloader.app;

import android.content.Context;
import android.graphics.Color;
import android.view.LayoutInflater;
import android.view.View;
import android.view.ViewGroup;
import android.widget.BaseAdapter;
import android.widget.ProgressBar;
import android.widget.TextView;

import java.util.List;

/**
 * One row per task: name, status chip, progress bar and a
 * speed / byte-counter / error line. Reads the live {@link Task} objects —
 * the service mutates them in place, so the adapter never copies.
 */
public final class TaskAdapter extends BaseAdapter {

    private final Context context;
    private final LayoutInflater inflater;
    private List<Task> tasks;

    public TaskAdapter(Context context) {
        this.context = context;
        this.inflater = LayoutInflater.from(context);
        this.tasks = DownloadService.getInstance() != null
                ? DownloadService.getInstance().getTasks()
                : java.util.Collections.emptyList();
    }

    /** Re-read the live list (the service may have been (re)created). */
    private void syncTasks() {
        DownloadService service = DownloadService.getInstance();
        List<Task> current = service != null
                ? service.getTasks()
                : java.util.Collections.<Task>emptyList();
        if (current != tasks) {
            tasks = current;
        }
    }

    @Override
    public int getCount() {
        syncTasks();
        return tasks.size();
    }

    @Override
    public Task getItem(int position) {
        syncTasks();
        return tasks.get(position);
    }

    @Override
    public long getItemId(int position) {
        return position;
    }

    @Override
    public View getView(int position, View convertView, ViewGroup parent) {
        View view = convertView;
        Holder holder;
        if (view == null) {
            view = inflater.inflate(R.layout.item_task, parent, false);
            holder = new Holder();
            holder.name = (TextView) view.findViewById(R.id.item_name);
            holder.status = (TextView) view.findViewById(R.id.item_status);
            holder.bar = (ProgressBar) view.findViewById(R.id.item_progress);
            holder.detail = (TextView) view.findViewById(R.id.item_detail);
            view.setTag(holder);
        } else {
            holder = (Holder) view.getTag();
        }

        Task task = getItem(position);
        TaskStatus status = task.getStatus();
        double pct = task.getProgress();
        long received = task.getReceived();
        long total = task.getTotalSize();
        double speed = task.getSpeed();

        holder.name.setText(task.getName());
        holder.status.setText(statusLabel(status));
        holder.status.setTextColor(statusColor(status));
        holder.bar.setProgress(Format.progressBar(pct));

        StringBuilder detail = new StringBuilder();
        detail.append(Format.percent(pct));
        if (total > 0) {
            detail.append("  ·  ")
                    .append(Format.bytes(received))
                    .append(" / ")
                    .append(Format.bytes(total));
        } else if (received > 0) {
            detail.append("  ·  ").append(Format.bytes(received));
        }
        if (status == TaskStatus.RUNNING) {
            detail.append("  ·  ").append(Format.speed(speed))
                    .append("  ·  ETA ")
                    .append(Format.eta(total - received, speed));
        }
        String error = task.getError();
        if (status == TaskStatus.FAILED && error != null && !error.isEmpty()) {
            detail.append('\n').append(error);
            holder.detail.setTextColor(Color.parseColor("#D32F2F"));
        } else {
            holder.detail.setTextColor(Color.parseColor("#666666"));
        }
        holder.detail.setText(detail.toString());
        return view;
    }

    private String statusLabel(TaskStatus status) {
        switch (status) {
            case WAITING:
                return context.getString(R.string.status_waiting);
            case RUNNING:
                return context.getString(R.string.status_running);
            case PAUSED:
                return context.getString(R.string.status_paused);
            case COMPLETED:
                return context.getString(R.string.status_completed);
            case FAILED:
                return context.getString(R.string.status_failed);
            default:
                return status.name();
        }
    }

    private int statusColor(TaskStatus status) {
        switch (status) {
            case RUNNING:
                return Color.parseColor("#1565C0");
            case PAUSED:
                return Color.parseColor("#EF6C00");
            case COMPLETED:
                return Color.parseColor("#2E7D32");
            case FAILED:
                return Color.parseColor("#C62828");
            default:
                return Color.parseColor("#555555");
        }
    }

    private static final class Holder {
        TextView name;
        TextView status;
        ProgressBar bar;
        TextView detail;
    }
}
