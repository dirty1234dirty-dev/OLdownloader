package com.oldownloader.app;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.ActivityNotFoundException;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.DialogInterface;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.text.InputType;
import android.view.Menu;
import android.view.MenuItem;
import android.view.View;
import android.widget.AdapterView;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ListView;
import android.widget.Toast;

import java.io.File;

/**
 * Task list screen: add / start / pause / redownload / remove, plus the
 * settings entry point. Polls the {@link DownloadService} twice a second
 * while resumed (the engine is the source of truth; the UI only reads).
 */
public class MainActivity extends Activity {

    private static final int REQ_PERMISSIONS = 101;

    private ListView list;
    private TaskAdapter adapter;
    private final Handler handler = new Handler();

    // -- card-key license -------------------------------------------------- //
    private static final long LICENSE_INTERVAL_MS = 5L * 60L * 1000L;
    private final Handler licenseHandler = new Handler();
    private volatile boolean licenseLocked = true;
    private AlertDialog lockDialog;

    private final Runnable licenseTick = new Runnable() {
        @Override
        public void run() {
            checkLicense();
            licenseHandler.postDelayed(this, LICENSE_INTERVAL_MS);
        }
    };

    private final Runnable tick = new Runnable() {
        @Override
        public void run() {
            refresh();
            handler.postDelayed(this, 500L);
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);
        list = (ListView) findViewById(R.id.list_tasks);
        adapter = new TaskAdapter(this);
        list.setAdapter(adapter);
        list.setOnItemClickListener(new AdapterView.OnItemClickListener() {
            @Override
            public void onItemClick(AdapterView<?> parent, View view, int position, long id) {
                Task task = adapter.getItem(position);
                if (task != null) {
                    showTaskActions(task);
                }
            }
        });
        requestNeededPermissions();
        DownloadService.ensureStarted(this);
        // Start locked and verify immediately, so there is never a window where
        // the app is usable before the first check answers.
        licenseLocked = true;
        showLockDialog(getString(R.string.license_checking));
        checkLicense();
        scheduleLicense();
    }

    @Override
    protected void onResume() {
        super.onResume();
        DownloadService.setUiTick(new Runnable() {
            @Override
            public void run() {
                adapter.notifyDataSetChanged();
                updateSubtitle();
            }
        });
        handler.removeCallbacks(tick);
        handler.post(tick);
        DownloadService.ensureStarted(this);
        checkLicense();
        scheduleLicense();
    }

    @Override
    protected void onPause() {
        handler.removeCallbacks(tick);
        DownloadService.setUiTick(null);
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        licenseHandler.removeCallbacks(licenseTick);
        super.onDestroy();
    }

    private void refresh() {
        adapter.notifyDataSetChanged();
        updateSubtitle();
    }

    private void updateSubtitle() {
        android.app.ActionBar bar = getActionBar();
        if (bar == null) {
            return;
        }
        DownloadService service = DownloadService.getInstance();
        if (service == null) {
            bar.setSubtitle(null);
            return;
        }
        int active = service.getActiveCount();
        if (active <= 0) {
            bar.setSubtitle(null);
        } else {
            bar.setSubtitle(getString(R.string.subtitle_speed,
                    active, Format.speed(service.getTotalSpeed())));
        }
    }

    // -- menu ------------------------------------------------------------- //

    @Override
    public boolean onCreateOptionsMenu(Menu menu) {
        getMenuInflater().inflate(R.menu.main, menu);
        return true;
    }

    @Override
    public boolean onOptionsItemSelected(MenuItem item) {
        int id = item.getItemId();
        if (id == R.id.menu_add) {
            if (licenseLocked) {
                promptLicense();
            } else {
                AddTaskDialog.show(this);
            }
            return true;
        }
        if (id == R.id.menu_license) {
            promptLicense();
            return true;
        }
        if (id == R.id.menu_settings) {
            startActivity(new Intent(this, SettingsActivity.class));
            return true;
        }
        if (id == R.id.menu_clear_completed) {
            DownloadService service = DownloadService.getInstance();
            if (service != null) {
                int removed = service.clearCompleted();
                Toast.makeText(this,
                        getString(R.string.cleared_completed, removed),
                        Toast.LENGTH_SHORT).show();
            }
            return true;
        }
        return super.onOptionsItemSelected(item);
    }

    // -- task actions ------------------------------------------------------ //

    private void showTaskActions(final Task task) {
        TaskStatus status = task.getStatus();
        final DownloadService service = DownloadService.getInstance();
        if (service == null) {
            DownloadService.ensureStarted(this);
            return;
        }
        final boolean canPause = status == TaskStatus.RUNNING || status == TaskStatus.WAITING;
        final boolean canStart = status == TaskStatus.PAUSED || status == TaskStatus.FAILED;
        java.util.List<String> labels = new java.util.ArrayList<String>();
        final java.util.List<Integer> actions = new java.util.ArrayList<Integer>();
        if (canStart) {
            labels.add(getString(status == TaskStatus.FAILED ? R.string.action_retry
                    : R.string.action_resume));
            actions.add(1);
        }
        if (canPause) {
            labels.add(getString(R.string.action_pause));
            actions.add(2);
        }
        if (status == TaskStatus.COMPLETED || status == TaskStatus.FAILED) {
            labels.add(getString(R.string.action_redownload));
            actions.add(3);
        }
        labels.add(getString(R.string.action_open_folder));
        actions.add(4);
        labels.add(getString(R.string.action_copy_path));
        actions.add(5);
        labels.add(getString(R.string.action_remove));
        actions.add(6);

        final String[] items = labels.toArray(new String[0]);
        new AlertDialog.Builder(this)
                .setTitle(task.getName())
                .setItems(items, new DialogInterface.OnClickListener() {
                    @Override
                    public void onClick(DialogInterface dialog, int which) {
                        handleAction(service, task, actions.get(which));
                    }
                })
                .setNegativeButton(android.R.string.cancel, null)
                .show();
    }

    private void handleAction(DownloadService service, Task task, int action) {
        switch (action) {
            case 1:
                service.startTask(task.getId());
                break;
            case 2:
                service.pauseTask(task.getId());
                break;
            case 3:
                confirmRedownload(service, task);
                break;
            case 4:
                openFolder(task);
                break;
            case 5:
                copyToClipboard(task.getOutputPath());
                break;
            case 6:
                confirmRemove(service, task);
                break;
            default:
                break;
        }
    }

    private void confirmRedownload(final DownloadService service, final Task task) {
        new AlertDialog.Builder(this)
                .setTitle(R.string.action_redownload)
                .setMessage(getString(R.string.confirm_redownload, task.getName()))
                .setPositiveButton(android.R.string.ok,
                        new DialogInterface.OnClickListener() {
                            @Override
                            public void onClick(DialogInterface dialog, int which) {
                                service.redownloadTask(task.getId());
                            }
                        })
                .setNegativeButton(android.R.string.cancel, null)
                .show();
    }

    private void confirmRemove(final DownloadService service, final Task task) {
        new AlertDialog.Builder(this)
                .setTitle(R.string.action_remove)
                .setMessage(getString(R.string.confirm_remove, task.getName()))
                .setPositiveButton(android.R.string.ok,
                        new DialogInterface.OnClickListener() {
                            @Override
                            public void onClick(DialogInterface dialog, int which) {
                                service.removeTask(task.getId());
                            }
                        })
                .setNegativeButton(android.R.string.cancel, null)
                .show();
    }

    /**
     * Best-effort "reveal in file manager"; anything that fails (no handler,
     * file:// exposure on API 24+) falls back to clipboard + toast.
     */
    private void openFolder(Task task) {
        String path = task.getOutputPath();
        if (path == null || path.isEmpty()) {
            Toast.makeText(this, R.string.no_output_path, Toast.LENGTH_SHORT).show();
            return;
        }
        File parent = new File(path).getParentFile();
        if (parent == null) {
            return;
        }
        try {
            Intent intent = new Intent(Intent.ACTION_VIEW);
            intent.setDataAndType(Uri.fromFile(parent), "vnd.android.document/directory");
            startActivity(intent);
        } catch (ActivityNotFoundException e) {
            fallbackFolder(parent);
        } catch (RuntimeException e) {
            fallbackFolder(parent);
        }
    }

    private void fallbackFolder(File parent) {
        copyToClipboard(parent.getAbsolutePath());
        Toast.makeText(this,
                getString(R.string.folder_fallback, parent.getAbsolutePath()),
                Toast.LENGTH_LONG).show();
    }

    private void copyToClipboard(String value) {
        if (value == null || value.isEmpty()) {
            return;
        }
        ClipboardManager clip =
                (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
        if (clip != null) {
            clip.setPrimaryClip(ClipData.newPlainText("OLdownloader", value));
            Toast.makeText(this, R.string.copied, Toast.LENGTH_SHORT).show();
        }
    }

    // -- card-key license --------------------------------------------------- //

    private void scheduleLicense() {
        licenseHandler.removeCallbacks(licenseTick);
        licenseHandler.postDelayed(licenseTick, LICENSE_INTERVAL_MS);
    }

    /** Verify the saved key on a worker thread; never blocks the UI. */
    private void checkLicense() {
        new Thread(new Runnable() {
            @Override
            public void run() {
                final License.Result result = License.check(MainActivity.this);
                runOnUiThread(new Runnable() {
                    @Override
                    public void run() {
                        applyLicense(result);
                    }
                });
            }
        }).start();
    }

    private void doActivate(final String token) {
        if (token == null || token.trim().isEmpty()) {
            Toast.makeText(this, R.string.license_need_key, Toast.LENGTH_SHORT).show();
            return;
        }
        Toast.makeText(this, R.string.license_activating, Toast.LENGTH_SHORT).show();
        new Thread(new Runnable() {
            @Override
            public void run() {
                final License.Result result = License.activate(MainActivity.this, token);
                runOnUiThread(new Runnable() {
                    @Override
                    public void run() {
                        applyLicense(result);
                    }
                });
            }
        }).start();
    }

    /** Apply a check/activate result: dismiss the lock, or raise it. */
    private void applyLicense(License.Result result) {
        if (result != null && result.unlocked()) {
            licenseLocked = false;
            if (lockDialog != null && lockDialog.isShowing()) {
                lockDialog.dismiss();
            }
            lockDialog = null;
            return;
        }
        licenseLocked = true;
        String reason = (result != null && result.message != null && !result.message.isEmpty())
                ? result.message : getString(R.string.license_locked);
        showLockDialog(getString(R.string.license_lock_message, reason));
    }

    /** A non-cancelable overlay: covers the whole UI until the key is valid. */
    private void showLockDialog(String message) {
        if (lockDialog != null && lockDialog.isShowing()) {
            lockDialog.setMessage(message);
            return;
        }
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        int pad = (int) (16 * getResources().getDisplayMetrics().density);
        box.setPadding(pad, pad / 2, pad, 0);
        final EditText input = new EditText(this);
        input.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
        input.setHint(R.string.license_key_hint);
        input.setText(License.key(this));
        box.addView(input);

        lockDialog = new AlertDialog.Builder(this)
                .setTitle(R.string.license_lock_title)
                .setMessage(message)
                .setView(box)
                .setCancelable(false)
                .setPositiveButton(R.string.license_activate, null)
                .create();
        lockDialog.setCanceledOnTouchOutside(false);
        lockDialog.show();
        lockDialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(
                new View.OnClickListener() {
                    @Override
                    public void onClick(View v) {
                        doActivate(input.getText().toString().trim());
                    }
                });
    }

    /** Manual "enter / change card key" from the menu (cancelable). */
    private void promptLicense() {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        int pad = (int) (16 * getResources().getDisplayMetrics().density);
        box.setPadding(pad, pad / 2, pad, 0);
        final EditText input = new EditText(this);
        input.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
        input.setHint(R.string.license_key_hint);
        input.setText(License.key(this));
        box.addView(input);
        new AlertDialog.Builder(this)
                .setTitle(R.string.menu_license)
                .setView(box)
                .setPositiveButton(R.string.license_activate,
                        new DialogInterface.OnClickListener() {
                            @Override
                            public void onClick(DialogInterface dialog, int which) {
                                doActivate(input.getText().toString().trim());
                            }
                        })
                .setNegativeButton(android.R.string.cancel, null)
                .show();
    }

    // -- permissions -------------------------------------------------------- //

    private void requestNeededPermissions() {
        if (Build.VERSION.SDK_INT >= 33) {
            if (!hasPermission("android.permission.POST_NOTIFICATIONS")) {
                requestPermissions(new String[] {"android.permission.POST_NOTIFICATIONS"},
                        REQ_PERMISSIONS);
                return;
            }
        }
        if (Build.VERSION.SDK_INT >= 23 && Build.VERSION.SDK_INT <= 28) {
            if (!hasPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE)) {
                requestPermissions(new String[] {Manifest.permission.WRITE_EXTERNAL_STORAGE},
                        REQ_PERMISSIONS);
            }
        }
    }

    private boolean hasPermission(String permission) {
        if (Build.VERSION.SDK_INT < 23) {
            return true;
        }
        return checkSelfPermission(permission) == PackageManager.PERMISSION_GRANTED;
    }
}
