package com.oldownloader.app;

import android.app.Activity;
import android.app.AlertDialog;
import android.app.ProgressDialog;
import android.content.DialogInterface;
import android.view.LayoutInflater;
import android.view.View;
import android.widget.ArrayAdapter;
import android.widget.Spinner;
import android.widget.TextView;
import android.widget.Toast;

import java.util.ArrayList;
import java.util.List;

/**
 * The APK's equivalent of the browser extension's YouTube panel: resolve the
 * video off the UI thread, then offer the same choices — a quality (the app
 * pulls and muxes the paired audio), a video-only, or an audio-only file.
 *
 * <p>One deliberate deviation from the popup: Android has no ffmpeg, so the
 * merge is done by {@link Mp4Muxer} in-process; the copy under the button
 * says so rather than promising the desktop's behaviour.</p>
 */
public final class YouTubeDialog {

    private YouTubeDialog() {
    }

    /** Entry point: resolve {@code url} and, if it yields anything, present
     *  the panel. {@code url} is already known to be a YouTube link. */
    public static void show(final Activity activity, final String url) {
        if (YouTube.playlistOnly(url)) {
            Toast.makeText(activity, R.string.yt_playlist, Toast.LENGTH_LONG).show();
            return;
        }
        final ProgressDialog progress = new ProgressDialog(activity);
        progress.setMessage(activity.getString(R.string.yt_resolving));
        progress.setCancelable(false);
        progress.show();

        new Thread(new Runnable() {
            @Override
            public void run() {
                final YouTube.Info info = YouTube.resolve(url);
                activity.runOnUiThread(new Runnable() {
                    @Override
                    public void run() {
                        if (progress.isShowing()) {
                            progress.dismiss();
                        }
                        if (!info.ok) {
                            Toast.makeText(activity,
                                    info.error.isEmpty()
                                            ? activity.getString(R.string.yt_failed)
                                            : info.error,
                                    Toast.LENGTH_LONG).show();
                            return;
                        }
                        present(activity, info);
                    }
                });
            }
        }).start();
    }

    private static void present(final Activity activity, final YouTube.Info info) {
        View view = LayoutInflater.from(activity).inflate(R.layout.dialog_youtube, null);
        final TextView title = (TextView) view.findViewById(R.id.tv_yt_title);
        final TextView hint = (TextView) view.findViewById(R.id.tv_yt_hint);
        final View videoBox = view.findViewById(R.id.ll_yt_video);
        final View audioBox = view.findViewById(R.id.ll_yt_audio);
        final Spinner videoSpinner = (Spinner) view.findViewById(R.id.sp_yt_video);
        final Spinner audioSpinner = (Spinner) view.findViewById(R.id.sp_yt_audio);

        title.setText(info.title.isEmpty() ? activity.getString(R.string.yt_title) : info.title);

        final List<YouTube.Quality> qualities = info.qualities;
        final List<YouTube.Audio> audios = info.audios;

        if (!qualities.isEmpty()) {
            videoBox.setVisibility(View.VISIBLE);
            List<String> labels = new ArrayList<String>();
            for (YouTube.Quality q : qualities) {
                String size = q.filesize > 0 ? " · " + Format.bytes(q.filesize) : "";
                labels.add(q.label + size);
            }
            videoSpinner.setAdapter(new ArrayAdapter<String>(
                    activity, android.R.layout.simple_spinner_dropdown_item, labels));
        }
        if (!audios.isEmpty()) {
            audioBox.setVisibility(View.VISIBLE);
            List<String> labels = new ArrayList<String>();
            for (YouTube.Audio a : audios) {
                labels.add(a.label);
            }
            audioSpinner.setAdapter(new ArrayAdapter<String>(
                    activity, android.R.layout.simple_spinner_dropdown_item, labels));
        }
        if (qualities.isEmpty() && audios.isEmpty()) {
            Toast.makeText(activity, R.string.yt_empty, Toast.LENGTH_LONG).show();
            return;
        }
        hint.setText(R.string.yt_mux_hint);

        final AlertDialog dialog = new AlertDialog.Builder(activity)
                .setTitle(R.string.yt_title)
                .setView(view)
                .setPositiveButton(R.string.yt_download, null)
                .setNeutralButton(R.string.yt_video_only, null)
                .setNegativeButton(R.string.yt_audio_only, null)
                .create();
        dialog.show();

        dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(
                new View.OnClickListener() {
                    @Override
                    public void onClick(View v) {
                        if (qualities.isEmpty()) {
                            // No video rows: the primary action becomes audio.
                            enqueueAudio(activity, info, audios, audioSpinner, dialog);
                            return;
                        }
                        YouTube.Quality q = qualities.get(
                                Math.max(0, videoSpinner.getSelectedItemPosition()));
                        YouTube.Audio a = audios.isEmpty() ? null : audios.get(
                                Math.max(0, audioSpinner.getSelectedItemPosition()));
                        enqueue(activity, info, q, a, true);
                        dialog.dismiss();
                    }
                });
        dialog.getButton(AlertDialog.BUTTON_NEUTRAL).setOnClickListener(
                new View.OnClickListener() {
                    @Override
                    public void onClick(View v) {
                        if (qualities.isEmpty()) {
                            Toast.makeText(activity, R.string.yt_empty, Toast.LENGTH_SHORT).show();
                            return;
                        }
                        YouTube.Quality q = qualities.get(
                                Math.max(0, videoSpinner.getSelectedItemPosition()));
                        enqueue(activity, info, q, null, false);
                        dialog.dismiss();
                    }
                });
        dialog.getButton(AlertDialog.BUTTON_NEGATIVE).setOnClickListener(
                new View.OnClickListener() {
                    @Override
                    public void onClick(View v) {
                        enqueueAudio(activity, info, audios, audioSpinner, dialog);
                    }
                });
    }

    private static void enqueueAudio(Activity activity, YouTube.Info info,
                                     List<YouTube.Audio> audios, Spinner audioSpinner,
                                     AlertDialog dialog) {
        if (audios.isEmpty()) {
            Toast.makeText(activity, R.string.yt_empty, Toast.LENGTH_SHORT).show();
            return;
        }
        YouTube.Audio a = audios.get(Math.max(0, audioSpinner.getSelectedItemPosition()));
        Task task = buildTask(activity, info, a.audioUrl, withExt(info.title, a.ext));
        DownloadService.submit(activity, task);
        Toast.makeText(activity, R.string.added, Toast.LENGTH_SHORT).show();
        dialog.dismiss();
    }

    /** Build a task: video url (+ audio to merge) or audio-only. */
    private static void enqueue(Activity activity, YouTube.Info info, YouTube.Quality q,
                                YouTube.Audio audio, boolean merge) {
        String videoUrl = q.videoUrl;
        String audioUrl = merge ? (audio != null ? audio.audioUrl : q.audioUrl) : "";
        String ext = (!audioUrl.isEmpty() || q.muxed) ? "mp4"
                : (q.ext.isEmpty() ? "mp4" : q.ext);
        Task task = buildTask(activity, info, videoUrl, withExt(info.title, ext));
        if (audioUrl != null && !audioUrl.isEmpty()) {
            task.setMergeAudioUrl(audioUrl);
        }
        DownloadService.submit(activity, task);
        Toast.makeText(activity, R.string.added, Toast.LENGTH_SHORT).show();
    }

    /** Build a task with the shared folder/worker/referer defaults. */
    private static Task buildTask(Activity activity, YouTube.Info info, String url,
                                  String name) {
        Task task = new Task(name, url);
        Settings settings = new Settings(activity);
        task.setFolder(settings.resolveDownloadFolder(activity));
        task.setSubworkerCount(settings.getSubworkerCount());
        // YouTube CDN links expect the watch page as their Referer.
        task.setHeader("Referer", "https://www.youtube.com/");
        return task;
    }

    /** Append a file extension when the title does not already carry one. */
    private static String withExt(String title, String ext) {
        String base = title == null || title.isEmpty() ? "youtube" : title;
        String suffix = "." + (ext == null || ext.isEmpty() ? "mp4" : ext);
        return base.toLowerCase().endsWith(suffix.toLowerCase()) ? base : base + suffix;
    }
}
