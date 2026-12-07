package com.oldownloader.app;

import android.app.Activity;
import android.app.AlertDialog;
import android.view.LayoutInflater;
import android.view.View;
import android.widget.ArrayAdapter;
import android.widget.EditText;
import android.widget.Spinner;
import android.widget.Toast;

/**
 * The "add URL" dialog. Keeps validation friendly: a missing scheme gets
 * {@code https://} prepended, a missing name falls back to the filename the
 * probe discovers later.
 */
public final class AddTaskDialog {

    private static final int[] WORKER_CHOICES = {1, 2, 4, 8, 16};

    private AddTaskDialog() {
    }

    public static void show(final Activity activity) {
        View view = LayoutInflater.from(activity).inflate(R.layout.dialog_add_task, null);
        final EditText urlField = (EditText) view.findViewById(R.id.et_url);
        final EditText nameField = (EditText) view.findViewById(R.id.et_name);
        final Spinner workerSpinner = (Spinner) view.findViewById(R.id.sp_subworkers);

        String[] labels = new String[WORKER_CHOICES.length];
        for (int i = 0; i < WORKER_CHOICES.length; i++) {
            labels[i] = String.valueOf(WORKER_CHOICES[i]);
        }
        ArrayAdapter<String> adapter = new ArrayAdapter<String>(
                activity, android.R.layout.simple_spinner_dropdown_item, labels);
        workerSpinner.setAdapter(adapter);

        Settings settings = new Settings(activity);
        int desired = settings.getSubworkerCount();
        int best = 0;
        int bestDelta = Integer.MAX_VALUE;
        for (int i = 0; i < WORKER_CHOICES.length; i++) {
            int delta = Math.abs(WORKER_CHOICES[i] - desired);
            if (delta < bestDelta) {
                bestDelta = delta;
                best = i;
            }
        }
        workerSpinner.setSelection(best);

        AlertDialog dialog = new AlertDialog.Builder(activity)
                .setTitle(R.string.add_title)
                .setView(view)
                .setPositiveButton(R.string.add_start, null)
                .setNegativeButton(android.R.string.cancel, null)
                .create();
        dialog.show();
        dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(
                new View.OnClickListener() {
                    @Override
                    public void onClick(View v) {
                        String url = urlField.getText().toString().trim();
                        if (url.isEmpty()) {
                            urlField.setError(activity.getString(R.string.err_url_empty));
                            return;
                        }
                        if (!url.contains("://")) {
                            url = "https://" + url;
                        }
                        if (!url.startsWith("http://") && !url.startsWith("https://")) {
                            urlField.setError(activity.getString(R.string.err_url_scheme));
                            return;
                        }
                        // YouTube needs a resolver + merge panel, not the
                        // plain segmented downloader (its CDN links are
                        // signed and split across video/audio).
                        if (YouTube.isYouTube(url)) {
                            dialog.dismiss();
                            YouTubeDialog.show(activity, url);
                            return;
                        }
                        String name = nameField.getText().toString().trim();
                        Task task = new Task(name, url);
                        Settings settings = new Settings(activity);
                        task.setFolder(settings.resolveDownloadFolder(activity));
                        task.setSubworkerCount(WORKER_CHOICES[
                                Math.max(0, workerSpinner.getSelectedItemPosition())]);
                        DownloadService.submit(activity, task);
                        Toast.makeText(activity, R.string.added, Toast.LENGTH_SHORT).show();
                        dialog.dismiss();
                    }
                });
    }
}
