package com.oldownloader.app;

import android.app.Activity;
import android.os.Bundle;
import android.view.View;
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.EditText;
import android.widget.Toast;

/**
 * Settings screen mirroring the Python config page: concurrency, retries,
 * timeout, speed limit, folder, user agent and behaviour toggles. Saves on
 * {@code Apply} and pushes the changes into the live service.
 */
public class SettingsActivity extends Activity {

    private EditText maxTasks;
    private EditText subworkers;
    private EditText retries;
    private EditText timeout;
    private EditText speedLimit;
    private EditText folder;
    private EditText userAgent;
    private CheckBox notifyDone;
    private CheckBox wifiOnly;
    private CheckBox foreground;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_settings);

        maxTasks = (EditText) findViewById(R.id.et_max_tasks);
        subworkers = (EditText) findViewById(R.id.et_subworkers);
        retries = (EditText) findViewById(R.id.et_retries);
        timeout = (EditText) findViewById(R.id.et_timeout);
        speedLimit = (EditText) findViewById(R.id.et_speed_limit);
        folder = (EditText) findViewById(R.id.et_folder);
        userAgent = (EditText) findViewById(R.id.et_user_agent);
        notifyDone = (CheckBox) findViewById(R.id.cb_notify);
        wifiOnly = (CheckBox) findViewById(R.id.cb_wifi_only);
        foreground = (CheckBox) findViewById(R.id.cb_foreground);

        load();

        Button defaultFolder = (Button) findViewById(R.id.btn_folder_default);
        defaultFolder.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                folder.setText(Settings.defaultDownloadFolder(SettingsActivity.this));
            }
        });
        Button appFolder = (Button) findViewById(R.id.btn_folder_app);
        appFolder.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                java.io.File dir =
                        getExternalFilesDir(android.os.Environment.DIRECTORY_DOWNLOADS);
                if (dir != null) {
                    folder.setText(dir.getAbsolutePath());
                }
            }
        });
        Button save = (Button) findViewById(R.id.btn_save);
        save.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View v) {
                save();
            }
        });
    }

    private void load() {
        Settings s = new Settings(this);
        maxTasks.setText(String.valueOf(s.getMaxTaskNum()));
        subworkers.setText(String.valueOf(s.getSubworkerCount()));
        retries.setText(String.valueOf(s.getMaxRetries()));
        timeout.setText(String.valueOf(Math.round(s.getTimeoutMs() / 1000.0)));
        speedLimit.setText(String.valueOf(Math.round(s.getSpeedLimit() / 1024.0)));
        folder.setText(s.getDownloadFolderRaw());
        userAgent.setText(s.getUserAgent());
        notifyDone.setChecked(s.isNotifyOnComplete());
        wifiOnly.setChecked(s.isWifiOnly());
        foreground.setChecked(s.isForegroundService());
    }

    private void save() {
        Settings s = new Settings(this);
        s.setMaxTaskNum(parseInt(maxTasks, s.getMaxTaskNum()));
        s.setSubworkerCount(parseInt(subworkers, s.getSubworkerCount()));
        s.setMaxRetries(parseInt(retries, s.getMaxRetries()));
        s.setTimeoutSeconds(parseDouble(timeout, s.getTimeoutMs() / 1000.0));
        s.setSpeedLimit(parseDouble(speedLimit, s.getSpeedLimit() / 1024.0) * 1024.0);
        s.setDownloadFolder(folder.getText().toString().trim());
        s.setUserAgent(userAgent.getText().toString().trim());
        s.setNotifyOnComplete(notifyDone.isChecked());
        s.setWifiOnly(wifiOnly.isChecked());
        s.setForegroundService(foreground.isChecked());

        DownloadService service = DownloadService.getInstance();
        if (service != null) {
            service.applySettings();
        }
        Toast.makeText(this, R.string.settings_saved, Toast.LENGTH_SHORT).show();
        finish();
    }

    private int parseInt(EditText field, int fallback) {
        try {
            return Integer.parseInt(field.getText().toString().trim());
        } catch (NumberFormatException e) {
            return fallback;
        }
    }

    private double parseDouble(EditText field, double fallback) {
        try {
            return Double.parseDouble(field.getText().toString().trim());
        } catch (NumberFormatException e) {
            return fallback;
        }
    }
}
