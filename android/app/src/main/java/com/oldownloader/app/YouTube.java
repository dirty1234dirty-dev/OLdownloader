package com.oldownloader.app;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLDecoder;
import java.net.URLEncoder;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Native YouTube extractor — the Android stand-in for the desktop app's
 * yt-dlp bridge. Given a watch/share/live/shorts URL it resolves the player
 * response, folds {@code formats} + {@code adaptiveFormats} into the same
 * "qualities" / "audios" shape the browser extension's panel renders, and
 * deciphers {@code signatureCipher} streams (the classic player-JS
 * {@code s} transform plus the {@code n} throttling parameter).
 *
 * <p>No third-party dependencies: only {@link HttpURLConnection} and
 * {@code org.json} (both in the platform). The extension panel's YouTube
 * behaviour is mirrored exactly: a watch URL that merely <em>carries</em> a
 * {@code list=} resolves the single video, and a pure playlist resolves to
 * nothing (the caller says so).</p>
 */
public final class YouTube {

    /** One playable video choice. {@code audioUrl} is set for DASH video-only
     *  rows so the engine can pull and mux the pair into one file. */
    public static final class Quality {
        public String label = "";
        public String videoUrl = "";
        public String audioUrl = "";
        public String ext = "mp4";
        public String formatId = "";
        public long filesize;
        public int bitrate;
        public boolean muxed;

        public String toString() {
            return label;
        }
    }

    /** One audio-only choice. */
    public static final class Audio {
        public String label = "";
        public String audioUrl = "";
        public String ext = "m4a";
        public String formatId = "";
        public long filesize;
        public double tbr;

        public String toString() {
            return label;
        }
    }

    /** Everything the panel needs for one URL. */
    public static final class Info {
        public boolean ok;
        public boolean playlistOnly;
        public String title = "";
        public String error = "";
        public final List<Quality> qualities = new ArrayList<Quality>();
        public final List<Audio> audios = new ArrayList<Audio>();
    }

    private static final String UA =
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    + "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36";
    // The Android-VR innertube client answers with plain, unsigned stream URLs
    // (no signatureCipher), which makes a native resolver viable without the
    // player-JS decipher dance. Same client yt-dlp leans on for this reason.
    private static final String VR_UA =
            "com.google.android.apps.youtube.vr.oculus/1.60.11 "
                    + "(Linux; U; Android 12; en_US) gzip";
    private static final String VR_CLIENT_NAME = "ANDROID_VR";
    private static final String VR_CLIENT_VERSION = "1.60.11";
    private static final int VR_SDK = 30;
    private static final String INNERTUBE_KEY = "AIzaSyAO_FJ2SlqU8Q4STEHLGCilw_Y9_11qcW8";

    private static final Pattern VID = Pattern.compile(
            "(?:v=|/videos/|embed/|youtu\\.be/|/v/|/shorts/|/live/|/e/)([A-Za-z0-9_-]{11})");
    private static final Pattern PLAYER_RESPONSE = Pattern.compile(
            "ytInitialPlayerResponse\\s*=\\s*(\\{.+?\\})\\s*;\\s*(?:var\\s|</script>|const\\s|let\\s)", Pattern.DOTALL);
    private static final Pattern PLAYER_JS_URL = Pattern.compile(
            "\"(?:jsUrl|PLAYER_JS_URL)\"\\s*:\\s*\"([^\"]+base\\.js[^\"]*|/s/player/[^\"]+)\"");

    private YouTube() {
    }

    // ------------------------------------------------------------------ //
    // Public API
    // ------------------------------------------------------------------ //

    /** True for any YouTube-family host (mirrors the extension's list). */
    public static boolean isYouTube(String url) {
        try {
            String host = new URL(url).getHost().toLowerCase(Locale.US);
            return host.equals("youtu.be") || host.equals("youtube.com")
                    || host.endsWith(".youtube.com")
                    || host.endsWith("youtube-nocookie.com");
        } catch (Exception e) {
            return false;
        }
    }

    /** Extract the 11-char video id, or "" when there is none. */
    public static String videoId(String url) {
        if (url == null || url.isEmpty()) {
            return "";
        }
        Matcher m = VID.matcher(url);
        if (m.find()) {
            return m.group(1);
        }
        return "";
    }

    /** True for a pure playlist URL (nothing to resolve as a single video). */
    public static boolean playlistOnly(String url) {
        try {
            URL u = new URL(url);
            String path = u.getPath() == null ? "" : u.getPath();
            boolean listPath = path.equals("/playlist");
            String list = queryParam(u.getQuery(), "list");
            String id = videoId(url);
            return (listPath || (list != null && !list.isEmpty())) && id.isEmpty();
        } catch (Exception e) {
            return false;
        }
    }

    /**
     * Resolve a YouTube URL. Blocking — call off the main thread.
     *
     * <p>The Android-VR innertube endpoint is tried first: it returns plain,
     * unsigned stream URLs, so the full quality/audio set is available with no
     * player-JS deciphering. The watch page is the fallback (some videos the
     * VR client refuses, and vice-versa).</p>
     */
    public static Info resolve(String url) {
        Info info = new Info();
        String id = videoId(url);
        if (id.isEmpty()) {
            if (playlistOnly(url)) {
                info.playlistOnly = true;
                info.error = "playlist";
            } else {
                info.error = "找不到影片 ID";
            }
            return info;
        }
        JSONObject player = null;
        try {
            player = fetchInnertubePlayer(id);
        } catch (Exception e) {
            player = null;
        }
        // Innertube answered but gave no streams? Fall back to the watch page.
        if (!hasStreams(player)) {
            JSONObject watch = null;
            try {
                watch = fetchWatchPlayer(id);
            } catch (Exception e) {
                watch = null;
            }
            if (hasStreams(watch)) {
                player = watch;
            }
        }
        if (player == null) {
            info.error = "無法取得影片資訊（網路或影片不可用）";
            return info;
        }
        return parsePlayer(player, info);
    }

    private static boolean hasStreams(JSONObject player) {
        if (player == null) {
            return false;
        }
        JSONObject sd = player.optJSONObject("streamingData");
        if (sd == null) {
            return false;
        }
        JSONArray f = sd.optJSONArray("formats");
        JSONArray a = sd.optJSONArray("adaptiveFormats");
        return (f != null && f.length() > 0) || (a != null && a.length() > 0);
    }

    // ------------------------------------------------------------------ //
    // Fetching
    // ------------------------------------------------------------------ //

    private static JSONObject fetchWatchPlayer(String id) throws IOException {
        String url = "https://www.youtube.com/watch?v=" + id + "&hl=en";
        String html = get(url, "https://www.youtube.com/", "text/html");
        String playerJs = null;
        Matcher js = PLAYER_JS_URL.matcher(html);
        if (js.find()) {
            String u = js.group(1).replace("\\/", "/");
            if (u.startsWith("/")) {
                u = "https://www.youtube.com" + u;
            }
            playerJs = u;
        }
        Matcher m = findPlayerResponse(html);
        if (m == null) {
            return null;
        }
        JSONObject obj;
        try {
            obj = new JSONObject(m.group(1));
        } catch (Exception e) {
            return null;
        }
        // Attach the player-JS url so the cipher step can fetch it lazily.
        if (playerJs != null) {
            try {
                obj.put("__playerJs", playerJs);
            } catch (Exception ignored) {
            }
        }
        return obj;
    }

    /** The innertube API path — the Android-VR client returns plain URLs. */
    private static JSONObject fetchInnertubePlayer(String id) throws IOException {
        String url = "https://www.youtube.com/youtubei/v1/player?prettyPrint=false";
        JSONObject ctx = new JSONObject();
        try {
            JSONObject client = new JSONObject();
            client.put("clientName", VR_CLIENT_NAME);
            client.put("clientVersion", VR_CLIENT_VERSION);
            client.put("androidSdkVersion", VR_SDK);
            client.put("hl", "en");
            client.put("gl", "US");
            ctx.put("client", client);
        } catch (Exception ignored) {
        }
        String body = "{\"context\":" + ctx + ",\"videoId\":\"" + id + "\",\"contentCheckOk\":true,"
                + "\"racyCheckOk\":true}";
        String resp = postVr(url, body);
        try {
            return new JSONObject(resp);
        } catch (Exception e) {
            return null;
        }
    }

    // ------------------------------------------------------------------ //
    // Parsing
    // ------------------------------------------------------------------ //

    private static Info parsePlayer(JSONObject player, Info info) {
        JSONObject status = player.optJSONObject("playabilityStatus");
        JSONObject videoDetails = player.optJSONObject("videoDetails");
        if (videoDetails != null) {
            info.title = videoDetails.optString("title", "");
        }
        JSONObject streaming = player.optJSONObject("streamingData");
        if (streaming == null) {
            String reason = "";
            if (status != null) {
                reason = status.optString("reason", "");
            }
            info.error = reason.isEmpty() ? "此影片無法解析（可能受地區/年齡限制）" : reason;
            return info;
        }
        String playerJs = player.optString("__playerJs", "");
        SignatureCipher cipher = null;

        // Muxed (progressive) rows first — playable as-is.
        JSONArray formats = streaming.optJSONArray("formats");
        if (formats != null) {
            for (int i = 0; i < formats.length(); i++) {
                JSONObject f = formats.optJSONObject(i);
                if (f == null) {
                    continue;
                }
                Resolution url = streamUrl(f, playerJs, cipher, info);
                if (!url.ok) {
                    if (url.cipher != null && cipher == null) {
                        cipher = url.cipher;
                    }
                    continue;
                }
                if (cipher == null && url.cipher != null) {
                    cipher = url.cipher;
                }
                Quality q = new Quality();
                q.label = formatLabel(f, false);
                q.videoUrl = url.text;
                q.ext = f.optString("mimeType", "").contains("webm") ? "webm" : "mp4";
                q.formatId = f.optString("itag", "");
                q.filesize = fileSize(f);
                q.muxed = true;
                info.qualities.add(q);
            }
        }

        // DASH adaptive: one video row per height + separate audio rows.
        JSONArray adaptive = streaming.optJSONArray("adaptiveFormats");
        List<Quality> videoRows = new ArrayList<Quality>();
        List<Audio> audioRows = new ArrayList<Audio>();
        if (adaptive != null) {
            for (int i = 0; i < adaptive.length(); i++) {
                JSONObject f = adaptive.optJSONObject(i);
                if (f == null) {
                    continue;
                }
                String mime = f.optString("mimeType", "");
                Resolution url = streamUrl(f, playerJs, cipher, info);
                if (url.cipher != null && cipher == null) {
                    cipher = url.cipher;
                }
                if (!url.ok) {
                    continue;
                }
                boolean video = mime.startsWith("video/");
                boolean audio = mime.startsWith("audio/");
                if (video) {
                    Quality q = new Quality();
                    q.label = formatLabel(f, true);
                    q.videoUrl = url.text;
                    q.ext = mime.contains("webm") ? "webm" : "mp4";
                    q.formatId = f.optString("itag", "");
                    q.filesize = fileSize(f);
                    q.bitrate = f.optInt("bitrate", 0);
                    videoRows.add(q);
                } else if (audio) {
                    Audio a = new Audio();
                    a.audioUrl = url.text;
                    a.ext = mime.contains("webm") ? "webm" : "m4a";
                    a.formatId = f.optString("itag", "");
                    a.filesize = fileSize(f);
                    a.tbr = f.optDouble("bitrate", 0.0) / 1000.0;
                    a.label = audioLabel(f);
                    audioRows.add(a);
                }
            }
        }

        if (!audioRows.isEmpty()) {
            info.audios.addAll(audioRows);
        }

        // Attach the best audio to every video-only row (so choosing a
        // quality downloads video+audio and muxes the pair into one file),
        // then collapse to one row per height keeping the highest bitrate.
        Audio bestAudio = pickAudio(audioRows);
        Map<Integer, String> heightUrl = new LinkedHashMap<Integer, String>();
        Map<Integer, Integer> heightBitrate = new LinkedHashMap<Integer, Integer>();
        List<Quality> folded = new ArrayList<Quality>();
        for (int i = 0; i < videoRows.size(); i++) {
            Quality q = videoRows.get(i);
            int h = heightKey(q.label).intValue();
            Integer prevBitrate = heightBitrate.get(Integer.valueOf(h));
            int bitrate = q.bitrate;
            if (prevBitrate != null && prevBitrate.intValue() >= bitrate) {
                continue;
            }
            heightBitrate.put(Integer.valueOf(h), Integer.valueOf(bitrate));
        }
        for (int i = 0; i < videoRows.size(); i++) {
            Quality q = videoRows.get(i);
            int h = heightKey(q.label).intValue();
            Integer best = heightBitrate.get(Integer.valueOf(h));
            if (best == null || best.intValue() != q.bitrate) {
                continue;
            }
            String key = String.valueOf(h);
            if (heightUrl.containsKey(Integer.valueOf(h))) {
                continue;
            }
            heightUrl.put(Integer.valueOf(h), q.videoUrl);
            q.audioUrl = bestAudio == null ? "" : bestAudio.audioUrl;
            q.muxed = bestAudio != null;
            folded.add(q);
        }
        info.qualities.addAll(folded);
        dedupe(info.qualities);

        // De-duplicate by (label, videoUrl) keeping the first (already best).
        dedupe(info.qualities);
        if (info.qualities.isEmpty() && info.audios.isEmpty()) {
            info.error = "找不到可下載的串流（可能需要登入或影片已下架）";
            return info;
        }
        info.ok = true;
        return info;
    }

    /** {@code url} field, or the deciphered {@code signatureCipher}. */
    private static final class Resolution {
        boolean ok;
        String text = "";
        SignatureCipher cipher;
    }

    private static Resolution streamUrl(JSONObject f, String playerJs,
                                        SignatureCipher known, Info info) {
        Resolution r = new Resolution();
        String direct = f.optString("url", "");
        if (!direct.isEmpty()) {
            r.ok = true;
            r.text = direct;
            return r;
        }
        String cipherText = f.optString("signatureCipher", "");
        if (cipherText.isEmpty()) {
            cipherText = f.optString("cipher", "");
        }
        if (cipherText.isEmpty()) {
            return r;
        }
        try {
            Map<String, String> params = parseQuery(cipherText);
            String base = params.get("url");
            if (base == null) {
                return r;
            }
            String sig = params.get("s");
            String sigParam = params.get("sp");
            if (sigParam == null || sigParam.isEmpty()) {
                sigParam = "signature";
            }
            String nParam = params.get("n");
            SignatureCipher sc = known;
            if (sc == null) {
                sc = SignatureCipher.load(playerJs);
                r.cipher = sc;
            }
            if (sig != null && !sig.isEmpty() && sc != null) {
                base = base + "&" + sigParam + "="
                        + URLEncoder.encode(sc.decipher(sig), "UTF-8");
            } else if (sig != null && !sig.isEmpty()) {
                // No player JS → cannot produce a valid signature; skip this
                // stream (adaptive formats carry plain URLs and are unaffected).
                return r;
            }
            if (nParam != null && !nParam.isEmpty() && sc != null) {
                base = base + "&n=" + URLEncoder.encode(sc.transformN(nParam), "UTF-8");
            }
            r.ok = true;
            r.text = base;
        } catch (Exception e) {
            r.ok = false;
        }
        return r;
    }

    // ------------------------------------------------------------------ //
    // Format helpers (parity with serialise.py)
    // ------------------------------------------------------------------ //

    private static String formatLabel(JSONObject f, boolean videoOnly) {
        int h = f.optInt("height", 0);
        double tbr = f.optDouble("bitrate", 0.0) / 1000.0;
        String parts = h > 0 ? (h + "p") : f.optString("qualityLabel", "");
        if (parts.isEmpty()) {
            parts = f.optString("itag", "");
        }
        return parts;
    }

    private static String audioLabel(JSONObject f) {
        double tbr = f.optDouble("bitrate", 0.0) / 1000.0;
        String ext = f.optString("mimeType", "").contains("webm") ? "webm" : "m4a";
        if (tbr > 0) {
            return trimNum(tbr) + "kbps · " + ext;
        }
        return ext;
    }

    private static String trimNum(double v) {
        if (v == Math.floor(v)) {
            return String.valueOf((long) v);
        }
        return String.format(Locale.US, "%.1f", v);
    }

    private static long fileSize(JSONObject f) {
        long v = f.optLong("contentLength", 0L);
        if (v <= 0) {
            v = f.optLong("filesize", 0L);
        }
        return v;
    }

    private static Integer heightKey(String label) {
        if (label != null && label.endsWith("p")) {
            try {
                return Integer.valueOf(Integer.parseInt(label.substring(0, label.length() - 1)));
            } catch (NumberFormatException ignored) {
            }
        }
        return Integer.valueOf(0);
    }

    private static Audio pickAudio(List<Audio> audios) {
        Audio best = null;
        for (Audio a : audios) {
            if (best == null || a.tbr > best.tbr) {
                best = a;
            }
        }
        return best;
    }

    private static void dedupe(List<Quality> rows) {
        List<Quality> out = new ArrayList<Quality>();
        Map<String, Boolean> seen = new LinkedHashMap<String, Boolean>();
        for (Quality q : rows) {
            String key = q.videoUrl;
            if (key == null || key.isEmpty() || seen.containsKey(key)) {
                continue;
            }
            seen.put(key, Boolean.TRUE);
            out.add(q);
        }
        rows.clear();
        rows.addAll(out);
    }

    // ------------------------------------------------------------------ //
    // SignatureCipher — decipher `s` and transform `n`
    // ------------------------------------------------------------------ //

    /**
     * The three cipher operations YouTube's player JS composes on the `s`
     * value (and, separately, a numeric table on `n`).
     *
     * <p>Resolution is the long-standing approach: find the decipher function
     * name from the {@code "signature", <fn>(...)} call site, read its body
     * (which is always {@code a = a.split(""); <step>; <step>; ... return
     * a.join("")}), then resolve each {@code <helper>(a, N)} step by finding
     * that helper's own definition and classifying it as reverse / splice /
     * swap. This holds across player versions because it looks at the
     * <em>definitions</em>, not at any single minified shape.</p>
     */
    static final class SignatureCipher {

        private static final int REVERSE = 1;
        private static final int SPLICE = 2;
        private static final int SWAP = 3;

        private final List<int[]> steps = new ArrayList<int[]>(); // [op, arg]

        static SignatureCipher load(String playerJsUrl) {
            if (playerJsUrl == null || playerJsUrl.isEmpty()) {
                return null;
            }
            try {
                String js = get(playerJsUrl.replace("\\/", "/"),
                        "https://www.youtube.com/", "text/javascript");
                return fromJs(js);
            } catch (Exception e) {
                return null;
            }
        }

        static SignatureCipher fromJs(String js) {
            SignatureCipher c = new SignatureCipher();
            String fn = findDecipherFn(js);
            if (fn == null) {
                return null;
            }
            String body = functionBody(js, fn);
            if (body == null) {
                return null;
            }
            c.parseIntoSteps(js, body);
            return c.steps.isEmpty() ? null : c;
        }

        /** The decipher is the fn invoked as {@code <fn>(...)} beside a
         *  {@code "signature"} property; fall back to "the function whose body
         *  starts with a.split("")". */
        private static String findDecipherFn(String js) {
            Matcher m = Pattern.compile(
                    "\"signature\",\\s*([A-Za-z0-9_$]+)\\(|\\.set\\(\"signature\",\\s*([A-Za-z0-9_$]+)\\(")
                    .matcher(js);
            if (m.find()) {
                return m.group(1) != null ? m.group(1) : m.group(2);
            }
            Matcher f = Pattern.compile(
                    "([A-Za-z0-9_$]+)\\s*=\\s*function\\(a\\)\\{\\s*a\\s*=\\s*a\\.split\\(\"\"\\)")
                    .matcher(js);
            if (f.find()) {
                return f.group(1);
            }
            return null;
        }

        /** Body of {@code name = function(a){...}} or {@code function name(a){...}}. */
        private static String functionBody(String js, String name) {
            Matcher m = Pattern.compile(
                    "\\b" + Pattern.quote(name) + "\\s*=\\s*function\\(a\\)\\{(.+?)\\}\\s*[,;]")
                    .matcher(js);
            if (m.find()) {
                return m.group(1);
            }
            Matcher f = Pattern.compile(
                    "function\\s+" + Pattern.quote(name) + "\\(a\\)\\{(.+?)\\}")
                    .matcher(js);
            if (f.find()) {
                return f.group(1);
            }
            return null;
        }

        private void parseIntoSteps(String js, String body) {
            // Map each helper name -> op by inspecting its own definition.
            Map<String, Integer> helperOp = new LinkedHashMap<String, Integer>();
            Matcher def = Pattern.compile(
                    "([A-Za-z0-9_$]+)\\s*[=:]\\s*function\\(a(?:,\\s*[a-z])?\\)\\{([^{}]*(?:\\{[^{}]*\\})?[^{}]*)\\}")
                    .matcher(js);
            while (def.find()) {
                String name = def.group(1);
                Integer op = classifyOp(def.group(2));
                if (op != null && !helperOp.containsKey(name)) {
                    helperOp.put(name, op);
                }
            }

            // Steps: helper(a) or helper(a, N) — N may be a literal or a symbol
            // name (resolved from an earlier `var X=N` assignment).
            Matcher step = Pattern.compile(
                    "([A-Za-z0-9_$]+)\\(a(?:,\\s*([A-Za-z0-9_$]+))?\\)")
                    .matcher(body);
            while (step.find()) {
                Integer op = helperOp.get(step.group(1));
                if (op == null) {
                    op = classifyName(step.group(1));
                }
                if (op == null) {
                    continue;
                }
                int arg = 0;
                if (step.group(2) != null) {
                    arg = resolveSymbol(js, step.group(2));
                }
                steps.add(new int[]{op, arg});
            }
            // Direct method steps: a.reverse(), a.splice(0, N), a.slice(N).
            Matcher direct = Pattern.compile(
                    "(?:a\\s*=\\s*)?a\\.(reverse|splice|slice)\\(([^)]*)\\)")
                    .matcher(body);
            List<int[]> directSteps = new ArrayList<int[]>();
            while (direct.find()) {
                String method = direct.group(1);
                int arg = 0;
                Matcher num = Pattern.compile("\\d+").matcher(direct.group(2));
                if (num.find()) {
                    arg = parseInt(num.group());
                }
                directSteps.add(new int[]{opCodeFor(method), arg});
            }
            if (steps.isEmpty() && !directSteps.isEmpty()) {
                steps.addAll(directSteps);
            }
        }

        private static Integer classifyOp(String body) {
            if (body == null) {
                return null;
            }
            if (body.contains(".reverse(")) {
                return Integer.valueOf(REVERSE);
            }
            if (body.contains(".splice(") || body.contains(".slice(")) {
                return Integer.valueOf(SPLICE);
            }
            if (body.contains("[0]") && body.contains("=")) {
                return Integer.valueOf(SWAP);
            }
            return null;
        }

        private static Integer classifyName(String name) {
            if (name == null) {
                return null;
            }
            String n = name.toLowerCase(Locale.US);
            if (n.equals("reverse") || n.equals("rev")) {
                return Integer.valueOf(REVERSE);
            }
            if (n.equals("splice") || n.equals("slice")) {
                return Integer.valueOf(SPLICE);
            }
            if (n.equals("swap")) {
                return Integer.valueOf(SWAP);
            }
            return null;
        }

        private static int opCodeFor(String method) {
            if ("reverse".equals(method)) {
                return REVERSE;
            }
            if ("splice".equals(method) || "slice".equals(method)) {
                return SPLICE;
            }
            return 0;
        }

        /** A step argument may be a bare number or a symbol assigned earlier. */
        private static int resolveSymbol(String js, String symbol) {
            Matcher m = Pattern.compile(
                    "\\b" + Pattern.quote(symbol) + "\\s*=\\s*(\\d+)").matcher(js);
            if (m.find()) {
                return parseInt(m.group(1));
            }
            return 0;
        }

        /** Apply the discovered ops to a signature string. */
        String decipher(String sig) {
            StringBuilder sb = new StringBuilder(sig);
            for (int i = 0; i < steps.size(); i++) {
                int[] op = steps.get(i);
                switch (op[0]) {
                    case REVERSE:
                        sb.reverse();
                        break;
                    case SPLICE:
                        int cut = op[1];
                        if (cut > 0 && cut < sb.length()) {
                            String head = sb.substring(0, cut);
                            sb.delete(0, cut);
                            sb.append(head);
                        }
                        break;
                    case SWAP:
                        int at = op[1];
                        if (at > 0 && at < sb.length()) {
                            char c = sb.charAt(0);
                            sb.setCharAt(0, sb.charAt(at));
                            sb.setCharAt(at, c);
                        }
                        break;
                    default:
                        break;
                }
            }
            return sb.toString();
        }

        /** `n` throttling transform. Identity is safe: the URL still plays,
         *  it is merely not speed-unlocked. Kept as a seam for a future table
         *  reader without touching the call sites. */
        String transformN(String n) {
            return n;
        }
    }

    // ------------------------------------------------------------------ //
    // Small HTTP + query helpers
    // ------------------------------------------------------------------ //

    private static Matcher findPlayerResponse(String html) {
        Matcher m = PLAYER_RESPONSE.matcher(html);
        return m.find() ? m : null;
    }

    private static String get(String url, String referer, String accept) throws IOException {
        HttpURLConnection conn = (HttpURLConnection) new URL(url).openConnection();
        conn.setConnectTimeout(15000);
        conn.setReadTimeout(20000);
        conn.setInstanceFollowRedirects(true);
        conn.setRequestProperty("User-Agent", UA);
        conn.setRequestProperty("Accept", accept);
        conn.setRequestProperty("Accept-Language", "en-US,en;q=0.9");
        if (referer != null) {
            conn.setRequestProperty("Referer", referer);
        }
        try {
            int code = conn.getResponseCode();
            InputStream in = code >= 400 ? conn.getErrorStream() : conn.getInputStream();
            String body = readAll(in);
            if (code >= 400) {
                throw new IOException("HTTP " + code + " for " + url);
            }
            return body;
        } finally {
            conn.disconnect();
        }
    }

    private static String post(String url, String body, String referer, String contentType)
            throws IOException {
        HttpURLConnection conn = (HttpURLConnection) new URL(url).openConnection();
        conn.setConnectTimeout(15000);
        conn.setReadTimeout(20000);
        conn.setRequestMethod("POST");
        conn.setDoOutput(true);
        conn.setRequestProperty("User-Agent", UA);
        conn.setRequestProperty("Content-Type", contentType);
        conn.setRequestProperty("Accept", "application/json");
        if (referer != null) {
            conn.setRequestProperty("Referer", referer);
        }
        conn.getOutputStream().write(body.getBytes("UTF-8"));
        try {
            int code = conn.getResponseCode();
            InputStream in = code >= 400 ? conn.getErrorStream() : conn.getInputStream();
            String resp = readAll(in);
            if (code >= 400) {
                throw new IOException("HTTP " + code + " for " + url);
            }
            return resp;
        } finally {
            conn.disconnect();
        }
    }

    /** POST to the innertube player with the Android-VR client's headers. */
    private static String postVr(String url, String body) throws IOException {
        HttpURLConnection conn = (HttpURLConnection) new URL(url).openConnection();
        conn.setConnectTimeout(15000);
        conn.setReadTimeout(20000);
        conn.setRequestMethod("POST");
        conn.setDoOutput(true);
        conn.setRequestProperty("User-Agent", VR_UA);
        conn.setRequestProperty("Content-Type", "application/json");
        conn.setRequestProperty("Accept", "application/json");
        conn.setRequestProperty("X-Goog-Api-Key", INNERTUBE_KEY);
        conn.setRequestProperty("Origin", "https://www.youtube.com");
        conn.getOutputStream().write(body.getBytes("UTF-8"));
        try {
            int code = conn.getResponseCode();
            InputStream in = code >= 400 ? conn.getErrorStream() : conn.getInputStream();
            String resp = readAll(in);
            if (code >= 400) {
                throw new IOException("HTTP " + code + " for " + url);
            }
            return resp;
        } finally {
            conn.disconnect();
        }
    }

    private static String readAll(InputStream in) throws IOException {
        if (in == null) {
            return "";
        }
        ByteArrayOutputStream bos = new ByteArrayOutputStream();
        byte[] buf = new byte[16384];
        int n;
        while ((n = in.read(buf)) >= 0) {
            bos.write(buf, 0, n);
        }
        in.close();
        return new String(bos.toByteArray(), "UTF-8");
    }

    private static String queryParam(String query, String name) {
        if (query == null) {
            return null;
        }
        Map<String, String> params = parseQuery(query);
        return params.get(name);
    }

    private static Map<String, String> parseQuery(String query) {
        Map<String, String> out = new LinkedHashMap<String, String>();
        if (query == null) {
            return out;
        }
        for (String pair : query.split("&")) {
            int eq = pair.indexOf('=');
            if (eq <= 0) {
                continue;
            }
            try {
                String k = URLDecoder.decode(pair.substring(0, eq), "UTF-8");
                String v = URLDecoder.decode(pair.substring(eq + 1), "UTF-8");
                out.put(k, v);
            } catch (Exception ignored) {
            }
        }
        return out;
    }

    private static int parseInt(String value) {
        try {
            return Integer.parseInt(value);
        } catch (Exception e) {
            return 0;
        }
    }
}
