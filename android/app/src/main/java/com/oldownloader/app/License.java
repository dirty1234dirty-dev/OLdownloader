package com.oldownloader.app;

import android.content.Context;
import android.content.SharedPreferences;
import android.os.Build;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.security.MessageDigest;
import java.util.Random;

import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;

/**
 * Card-key licensing for the Android build — the same scheme as the desktop
 * client and the backend's {@code /api/oldl} card-management interface:
 *
 * <ul>
 *   <li>the request carries a random {@code nonce};</li>
 *   <li>the server answers with that nonce echoed and an
 *       {@code sig = HMAC-SHA256(key, canonical(...))};</li>
 *   <li>we verify both before trusting {@code valid}/{@code device_ok} — an
 *       intercepted, tampered or replayed response cannot carry a valid
 *       signature without the key.</li>
 * </ul>
 *
 * Device identity is a HWID derived from {@code ANDROID_ID}, the hardware
 * model and a per-install random salt, so copying the app data to another
 * device yields a different HWID. Everything is stdlib + {@code org.json};
 * no third-party dependency.
 */
public final class License {

    /**
     * Free/community edition flag. The build driver
     * ({@code android/build_apk.py --free}) flips this to {@code true}; the app
     * then runs with no card key. Kept as a compile-time constant so the free
     * APK carries no licensing code path at all.
     */
    public static final boolean FREE_BUILD = false;

    /** Card-management interface base (same host the desktop client ships). */
    public static final String SERVER = "https://olithm.eu.cc";

    private static final String KEY_LICENSE = "license_key";
    private static final String KEY_SALT = "license_salt";
    private static final int TIMEOUT_MS = 8000;

    /** Response-signing key, XOR'd (0x5A) — identical to the backend + desktop. */
    private static final String SIGN_KEY_XOR_HEX =
            "6f712ea11a9df8e9fc02191516697bab3a0966e3a5b428d177ea15c2b2bf0ed7";

    private License() {
    }

    // -- stored key ---------------------------------------------------------- //

    public static String key(Context context) {
        return prefs(context).getString(KEY_LICENSE, "");
    }

    public static void setKey(Context context, String token) {
        prefs(context).edit()
                .putString(KEY_LICENSE, token == null ? "" : token.trim()).apply();
    }

    // -- result -------------------------------------------------------------- //

    public static final class Result {
        public boolean valid;
        public boolean deviceOk;
        public String message = "";
        public String product = "";
        public int maxDevices;
        public int boundDevices;
        public String deviceName = "";

        public boolean unlocked() {
            return valid && deviceOk;
        }
    }

    // -- server calls -------------------------------------------------------- //

    public static Result activate(Context context, String token) {
        Result result;
        try {
            JSONObject body = new JSONObject();
            body.put("token", token == null ? "" : token.trim());
            body.put("hwid", deviceHwid(context));
            body.put("device_name", deviceName());
            result = post("/api/oldl/activate", body);
        } catch (Exception e) {
            result = new Result();
            result.message = "無法連線授權伺服器，請檢查網路後再試";
            return result;
        }
        if (result.valid) {
            setKey(context, token);
        }
        return result;
    }

    public static Result check(Context context) {
        if (FREE_BUILD) {
            Result free = new Result();
            free.valid = true;
            free.deviceOk = true;
            return free;
        }
        String token = key(context);
        if (token == null || token.trim().isEmpty()) {
            Result r = new Result();
            r.message = "尚未輸入卡號";
            return r;
        }
        try {
            JSONObject body = new JSONObject();
            body.put("token", token.trim());
            body.put("hwid", deviceHwid(context));
            body.put("device_name", deviceName());
            return post("/api/oldl/check", body);
        } catch (Exception e) {
            Result r = new Result();
            r.message = "無法連線授權伺服器，請檢查網路後再試";
            return r;
        }
    }

    private static Result post(String path, JSONObject body) throws Exception {
        String nonce = randomHex(16);
        body.put("nonce", nonce);
        HttpURLConnection conn =
                (HttpURLConnection) new URL(SERVER + path).openConnection();
        try {
            conn.setRequestMethod("POST");
            conn.setConnectTimeout(TIMEOUT_MS);
            conn.setReadTimeout(TIMEOUT_MS);
            conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type", "application/json");
            conn.setRequestProperty("Accept", "application/json");
            OutputStream os = conn.getOutputStream();
            try {
                os.write(body.toString().getBytes("UTF-8"));
            } finally {
                os.close();
            }
            int code = conn.getResponseCode();
            InputStream in = code >= 400 ? conn.getErrorStream() : conn.getInputStream();
            String text = readAll(in);
            JSONObject data = new JSONObject(text);

            Result result = new Result();
            String gotNonce = data.optString("nonce", "");
            String sig = data.optString("sig", "");
            if (!nonce.equals(gotNonce) || sig.isEmpty()
                    || !constantTimeEquals(hmac256(nonce, data), sig)) {
                result.message = "授權回應未通過驗證（可能遭竄改）";
                return result;
            }
            result.valid = data.optBoolean("valid");
            result.deviceOk = data.optBoolean("device_ok");
            result.message = data.optString("message", "");
            result.product = data.optString("product", "");
            result.maxDevices = data.optInt("max_devices", 0);
            result.boundDevices = data.optInt("bound_devices", 0);
            result.deviceName = data.optString("device_name", "");
            return result;
        } finally {
            conn.disconnect();
        }
    }

    // -- device identity ----------------------------------------------------- //

    public static String deviceHwid(Context context) {
        SharedPreferences p = prefs(context);
        String salt = p.getString(KEY_SALT, null);
        if (salt == null || salt.isEmpty()) {
            salt = randomHex(16);
            p.edit().putString(KEY_SALT, salt).apply();
        }
        String androidId = android.provider.Settings.Secure.getString(
                context.getContentResolver(), android.provider.Settings.Secure.ANDROID_ID);
        String seed = nullToEmpty(androidId) + "|" + Build.MANUFACTURER + "|"
                + Build.MODEL + "|" + Build.DEVICE + "|" + salt;
        return sha256Hex(seed).substring(0, 32);
    }

    public static String deviceName() {
        String name = Build.MANUFACTURER + " " + Build.MODEL;
        return name.length() > 120 ? name.substring(0, 120) : name;
    }

    // -- crypto -------------------------------------------------------------- //

    private static byte[] signKey() {
        byte[] obfuscated = hexToBytes(SIGN_KEY_XOR_HEX);
        byte[] key = new byte[obfuscated.length];
        for (int i = 0; i < obfuscated.length; i++) {
            key[i] = (byte) (obfuscated[i] ^ 0x5A);
        }
        return key;
    }

    /** Must match the backend's {@code _canonical} byte for byte. */
    private static String canonical(String nonce, JSONObject data) {
        return nonce + "|"
                + data.optString("code", "") + "|"
                + (data.optBoolean("valid") ? "1" : "0") + "|"
                + (data.optBoolean("device_ok") ? "1" : "0") + "|"
                + data.optInt("max_devices", 0) + "|"
                + data.optInt("bound_devices", 0) + "|"
                + data.optString("message", "") + "|"
                + data.optString("product", "") + "|"
                + data.optString("device_name", "");
    }

    private static String hmac256(String nonce, JSONObject data) throws Exception {
        Mac mac = Mac.getInstance("HmacSHA256");
        mac.init(new SecretKeySpec(signKey(), "HmacSHA256"));
        byte[] out = mac.doFinal(canonical(nonce, data).getBytes("UTF-8"));
        return bytesToHex(out);
    }

    private static boolean constantTimeEquals(String a, String b) {
        if (a == null || b == null || a.length() != b.length()) {
            return false;
        }
        int diff = 0;
        for (int i = 0; i < a.length(); i++) {
            diff |= a.charAt(i) ^ b.charAt(i);
        }
        return diff == 0;
    }

    private static String sha256Hex(String value) {
        try {
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            return bytesToHex(md.digest(value.getBytes("UTF-8")));
        } catch (Exception e) {
            return "";
        }
    }

    // -- helpers ------------------------------------------------------------- //

    private static SharedPreferences prefs(Context context) {
        return context.getApplicationContext()
                .getSharedPreferences(Settings.PREFS_NAME, Context.MODE_PRIVATE);
    }

    private static String readAll(InputStream in) throws Exception {
        if (in == null) {
            return "";
        }
        ByteArrayOutputStream buffer = new ByteArrayOutputStream();
        byte[] chunk = new byte[4096];
        int n;
        while ((n = in.read(chunk)) != -1) {
            buffer.write(chunk, 0, n);
        }
        in.close();
        return new String(buffer.toByteArray(), "UTF-8");
    }

    private static String randomHex(int bytes) {
        Random random = new Random();
        StringBuilder sb = new StringBuilder(bytes * 2);
        for (int i = 0; i < bytes; i++) {
            sb.append(String.format("%02x", random.nextInt(256)));
        }
        return sb.toString();
    }

    private static byte[] hexToBytes(String hex) {
        int len = hex.length();
        byte[] out = new byte[len / 2];
        for (int i = 0; i < len; i += 2) {
            out[i / 2] = (byte) Integer.parseInt(hex.substring(i, i + 2), 16);
        }
        return out;
    }

    private static String bytesToHex(byte[] bytes) {
        StringBuilder sb = new StringBuilder(bytes.length * 2);
        for (byte b : bytes) {
            sb.append(String.format("%02x", b & 0xff));
        }
        return sb.toString();
    }

    private static String nullToEmpty(String value) {
        return value == null ? "" : value;
    }
}
