/* OLdownloader bridge client — the background service worker.
 *
 * Why a plain HTTP client instead of native messaging (the reasoning is
 * written down in full in docs/ARCHITECTURE_RESEARCH.md, and mirrors
 * Ghost-Downloader-3's ADR-0013):
 *
 *   - one protocol serves the popup, this worker AND the web console;
 *   - no registry key / NativeMessagingHosts manifest to get subtly wrong;
 *   - the app may not be running, and "probe 24 loopback ports" degrades to a
 *     clear "not connected" badge instead of a browser error dialog.
 *
 * This file is intentionally dependency-free: it is loaded unpacked by Chrome
 * and Edge alike, with no build step, so what ships is what you read.
 *
 * Security: every state-mutating call carries X-OL-Token; the token only ever
 * comes from POST /api/v1/pair with the six digit code the app shows in
 * Settings → Browser. Nothing here ever talks to a non-loopback host.
 */

"use strict";

const DEFAULT_PORT = 9876;
const PORT_SPAN = 24;
const PROTOCOL_VERSION = 1;

const ALARM_KEEPALIVE = "oldownl:keepalive";
const ALARM_POLL = "oldownl:poll";

const CAPTURE_LIMIT = 120;
const RESOURCE_LIMIT = 300;

const MEDIA_EXT = /\.(mp4|m4v|mkv|webm|mov|flv|avi|3gp|ts|m3u8|mpd|mp3|m4a|flac|wav|ogg|opus|aac|jpg|jpeg|png|gif|webp|svg|pdf|zip|rar|7z|gz|tar|iso|apk|exe|msi)([?#].*)?$/i;

const MIN_TAKE_SIZE_KEY = "minTakeSizeKB";
const TAKE_UNKNOWN_SIZE_KEY = "takeUnknownSize";
const SKIP_EXTENSIONS_KEY = "skipExtensions";
const SKIP_DOMAINS_KEY = "skipDomains";
const OPEN_POPUP_ON_SENT_KEY = "openPopupOnSent";
const BYPASS_SHORTCUT_KEY = "bypassShortcut";
const FEATURE_TABS_KEY = "featureTabs";
const THEME_KEY = "themePreference";
const SHOULD_OPEN_WHEN_DONE_KEY = "openWhenDone";

const MOBILE_USER_AGENT =
  "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 " +
  "(KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1";

/** `world` matters: the two that must see the page's own objects (MediaSource,
 *  RTCPeerConnection) run in MAIN; the rest stay in ISOLATED where they keep
 *  their chrome.* APIs. Services are listed as literals, so a feature name
 *  from a message can never turn into a path the browser will load. */
const FEATURE_SCRIPTS = {
  // Mirrors upstream cat-catch: every page-hooking script runs in all frames, and
  // the ones that capture at document_start need a reload to take effect.
  recorder: { file: "features/recorder.js", allFrames: true, world: "MAIN", reloadRequired: false },
  webrtc: { file: "features/webrtc.js", allFrames: true, world: "MAIN", reloadRequired: true },
  recorder2: { file: "features/screen-recorder.js", allFrames: false, world: "ISOLATED", reloadRequired: false },
  mobileUserAgent: { file: "", allFrames: false, world: "ISOLATED", reloadRequired: true },
  search: { file: "features/deep-search.js", allFrames: true, world: "ISOLATED", reloadRequired: true },
  catch: { file: "features/cache-catch.js", allFrames: true, world: "ISOLATED", reloadRequired: true },
};
const FEATURE_KEYS = Object.keys(FEATURE_SCRIPTS);

const LOOPBACK_HOSTS = ["127.0.0.1", "localhost", "[::1]"];

const state = {
  base: null,
  origin: "",
  port: 0,
  token: "",
  connected: false,
  probing: true,
  intercept: false,
  tasks: [],
  captures: [],
  resources: [],
  lastError: "",
  appVersion: "",
  speed: 0,
  speedLimit: 0,
  speedHistory: [],
  queue: { max: 0, running: 0, waiting: 0 },
  featureTabs: {},
  settings: {
    minTakeSizeKB: 0,
    takeUnknownSize: true,
    skipExtensions: "",
    skipDomains: [],
    openPopupOnSent: true,
    bypassShortcut: null,
    themePreference: "system",
    openWhenDone: false,
  },
  tabInfo: { id: null, url: "", title: "", domain: "" },
};

// --------------------------------------------------------------------------- //
// storage
// --------------------------------------------------------------------------- //

function storageGet(keys) {
  return new Promise((resolve) => chrome.storage.local.get(keys, resolve));
}

function storageSet(values) {
  return new Promise((resolve) => chrome.storage.local.set(values, resolve));
}

async function loadState() {
  const data = await storageGet([
    "bridgePort", "bridgeToken", "interceptDownloads", "captures", "resources",
    MIN_TAKE_SIZE_KEY, TAKE_UNKNOWN_SIZE_KEY, SKIP_EXTENSIONS_KEY, SKIP_DOMAINS_KEY,
    OPEN_POPUP_ON_SENT_KEY, BYPASS_SHORTCUT_KEY, FEATURE_TABS_KEY, THEME_KEY,
    SHOULD_OPEN_WHEN_DONE_KEY,
  ]);
  state.port = Number(data.bridgePort) || 0;
  state.token = String(data.bridgeToken || "");
  state.intercept = !!data.interceptDownloads;
  state.captures = Array.isArray(data.captures) ? data.captures : [];
  state.resources = Array.isArray(data.resources) ? data.resources : [];
  state.featureTabs = data[FEATURE_TABS_KEY] || {};
  state.settings.minTakeSizeKB = Number(data[MIN_TAKE_SIZE_KEY]) || 0;
  state.settings.takeUnknownSize = data[TAKE_UNKNOWN_SIZE_KEY] !== false;
  state.settings.skipExtensions = String(data[SKIP_EXTENSIONS_KEY] || "");
  state.settings.skipDomains = Array.isArray(data[SKIP_DOMAINS_KEY]) ? data[SKIP_DOMAINS_KEY] : [];
  state.settings.openPopupOnSent = data[OPEN_POPUP_ON_SENT_KEY] !== false;
  state.settings.bypassShortcut = data[BYPASS_SHORTCUT_KEY] || null;
  state.settings.themePreference = String(data[THEME_KEY] || "system");
  state.settings.openWhenDone = data[SHOULD_OPEN_WHEN_DONE_KEY] === true;
}

async function saveCaptures() {
  await storageSet({ captures: state.captures.slice(-CAPTURE_LIMIT) });
}

async function saveResources() {
  await storageSet({ resources: state.resources.slice(-RESOURCE_LIMIT) });
}

// --------------------------------------------------------------------------- //
// loopback URL construction
// --------------------------------------------------------------------------- //

/** A loopback base URL for one port. Assigning host/port fields (instead of
 *  building a string) keeps the value structurally an http URL and pins the
 *  host to the loopback literal — the bridge must never be reachable
 *  elsewhere. */
function loopbackBase(port) {
  const url = new URL("http://127.0.0.1/");
  url.port = String(port);
  return url;
}

function endpoint(base, path) {
  const url = new URL(base.toString());
  url.pathname = path;
  url.search = "";
  url.hash = "";
  return url;
}

function isLoopback(url) {
  return url.protocol === "http:" && LOOPBACK_HOSTS.indexOf(url.hostname) >= 0;
}

// --------------------------------------------------------------------------- //
// bridge HTTP
// --------------------------------------------------------------------------- //

class BridgeError extends Error {
  constructor(message, status, data) {
    super(message);
    this.status = status || 0;
    this.data = data || {};
  }
}

async function bridgeFetch(path, opts) {
  const options = opts || {};
  if (!state.base && options.auth !== false) {
    throw new BridgeError("OLdownloader was not found", 0, {});
  }
  const base = state.base || loopbackBase(DEFAULT_PORT);
  const target = endpoint(base, path);
  if (!isLoopback(target)) {
    throw new BridgeError("non_loopback_host", 403, {});
  }
  const headers = { "Content-Type": "application/json" };
  if (options.auth !== false && state.token) {
    headers["X-OL-Token"] = state.token;
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), options.timeout || 5000);
  let response;
  try {
    response = await fetch(target, {
      method: options.method || "GET",
      headers,
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
      signal: controller.signal,
    });
  } catch (err) {
    clearTimeout(timer);
    throw new BridgeError("OLdownloader is not responding", 0, { cause: String(err) });
  }
  clearTimeout(timer);

  let data = {};
  const text = await response.text();
  if (text) {
    try {
      data = JSON.parse(text);
    } catch (_err) {
      data = {};
    }
  }
  if (response.status === 401) {
    state.connected = false;
    throw new BridgeError("Pairing required", 401, data);
  }
  if (!response.ok) {
    throw new BridgeError(data.message || data.error || ("HTTP " + response.status),
      response.status, data);
  }
  return data;
}

/** Find the app: remembered port first, then the documented sweep. */
async function probe() {
  const order = [];
  if (state.port) {
    order.push(state.port);
  }
  for (let p = DEFAULT_PORT; p < DEFAULT_PORT + PORT_SPAN; p += 1) {
    if (order.indexOf(p) < 0) {
      order.push(p);
    }
  }

  state.probing = true;
  for (const port of order) {
    const base = loopbackBase(port);
    const ping = endpoint(base, "/api/v1/ping");
    let ok = false;
    try {
      const res = await fetch(ping, {
        method: "GET",
        signal: AbortSignal.timeout(1500),
      });
      ok = res.ok;
    } catch (_err) {
      ok = false;
    }
    if (!ok) {
      continue;
    }
    const changed = state.origin !== base.origin;
    state.base = base;
    state.origin = base.origin;
    state.port = port;
    if (changed) {
      await storageSet({ bridgePort: port });
    }
    state.probing = false;
    await reconcile();
    return state.origin;
  }

  state.base = null;
  state.origin = "";
  state.connected = false;
  state.probing = false;
  return "";
}

async function reconcile() {
  if (!state.base) {
    state.connected = false;
    return false;
  }
  try {
    const snapshot = await bridgeFetch("/api/v1/state");
    applyState(snapshot);
    state.connected = true;
    state.lastError = "";
    return true;
  } catch (err) {
    if (err instanceof BridgeError && err.status === 401) {
      state.connected = false;
    } else {
      state.connected = false;
      state.lastError = err.message;
    }
    return false;
  }
}

// --------------------------------------------------------------------------- //
// live state over WebSocket
// --------------------------------------------------------------------------- //

/* The bridge already pushes a `state` frame every tick on /api/v1/ws. Polling
 * /api/v1/state was the only consumer, so the popup saw a snapshot every three
 * seconds while the meter ticks every one — two of every three samples were
 * thrown away and the number appeared to jump around. Subscribing makes the
 * readout follow the real rate, and costs one idle socket instead of a request
 * per second.
 *
 * MV3 workers are killed after ~30 s idle, which closes the socket; the
 * reconnect below is therefore normal, not an error path. */
let liveSocket = null;
let liveRetry = 0;
let liveTimer = 0;

function liveUrl() {
  if (!state.base || !state.token) {
    return null;
  }
  const url = new URL(state.base.toString());
  url.protocol = "ws:";
  url.pathname = "/api/v1/ws";
  url.search = "";
  url.hash = "";
  return url;
}

function stopLive() {
  if (liveTimer) {
    clearTimeout(liveTimer);
    liveTimer = 0;
  }
  if (liveSocket) {
    try {
      liveSocket.close();
    } catch (_err) {
      // Already closing.
    }
    liveSocket = null;
  }
}

function scheduleLive() {
  if (liveTimer || !state.token || !state.base) {
    return;
  }
  // 1s, 2s, 4s … capped at 30s, so a stopped app is not hammered.
  const delay = Math.min(30000, 1000 * Math.pow(2, Math.min(liveRetry, 5)));
  liveTimer = setTimeout(() => {
    liveTimer = 0;
    openLive();
  }, delay);
}

function openLive() {
  const url = liveUrl();
  if (!url || liveSocket) {
    return;
  }
  let socket;
  try {
    socket = new WebSocket(url.toString());
  } catch (_err) {
    liveRetry += 1;
    scheduleLive();
    return;
  }
  liveSocket = socket;

  socket.addEventListener("open", () => {
    liveRetry = 0;
    state.connected = true;
    state.lastError = "";
  });

  socket.addEventListener("message", (event) => {
    let frame;
    try {
      frame = JSON.parse(String(event.data || ""));
    } catch (_err) {
      return;
    }
    if (frame && frame.type === "state" && frame.data) {
      applyState(frame.data);
      state.connected = true;
      // Tell an open popup to repaint now rather than on its own timer.
      broadcast({ type: "state:push" });
    }
  });

  const drop = () => {
    if (liveSocket === socket) {
      liveSocket = null;
    }
    liveRetry += 1;
    scheduleLive();
  };
  socket.addEventListener("close", drop);
  socket.addEventListener("error", drop);
}

/** Send a message to every open extension view, ignoring "no receiver". */
function broadcast(message) {
  try {
    chrome.runtime.sendMessage(message, () => {
      void chrome.runtime.lastError;
    });
  } catch (_err) {
    // No listener (popup closed) — nothing to do.
  }
}

function applyState(snapshot) {
  if (!snapshot) {
    return;
  }
  if (Array.isArray(snapshot.tasks)) {
    state.tasks = snapshot.tasks;
    updateIconForTasks(state.tasks);
  }
  if (snapshot.version) {
    state.appVersion = String(snapshot.version);
  }
  state.speed = Number(snapshot.speed) || 0;
  state.speedLimit = Number(snapshot.speed_limit) || 0;
  state.speedHistory = Array.isArray(snapshot.speed_history) ? snapshot.speed_history : [];
  if (snapshot.queue) {
    state.queue = {
      max: Number(snapshot.queue.max) || 0,
      running: Number(snapshot.queue.running) || 0,
      waiting: Number(snapshot.queue.waiting) || 0,
    };
  }
}

async function pair(code) {
  const data = await bridgeFetch("/api/v1/pair", {
    method: "POST",
    auth: false,
    body: { code: String(code || "").trim() },
  });
  if (!data.token) {
    throw new BridgeError(data.error || "bad_code", 403, data);
  }
  state.token = String(data.token);
  await storageSet({ bridgeToken: state.token });
  state.connected = true;
  await reconcile();
  // A fresh token invalidates any socket opened with the old one.
  stopLive();
  openLive();
  return true;
}

// --------------------------------------------------------------------------- //
// icon progress ring
// --------------------------------------------------------------------------- //

let baseIcons = null;
let indeterminateTimer = null;
let indeterminateAngle = 0;
let showingProgress = false;
const ICON_FRAME_MS = 90;
const ICON_ANGLE_STEP = Math.PI / 12;

async function loadBaseIcons() {
  if (baseIcons) {
    return;
  }
  try {
    const response = await fetch(chrome.runtime.getURL("icons/icon48.png"));
    const blob = await response.blob();
    baseIcons = {
      16: await createImageBitmap(blob, { resizeWidth: 16, resizeHeight: 16 }),
      32: await createImageBitmap(blob, { resizeWidth: 32, resizeHeight: 32 }),
    };
  } catch (_err) {
    baseIcons = null;
  }
}

function drawIcon(size, bitmap, start, end) {
  const canvas = new OffscreenCanvas(size, size);
  const ctx = canvas.getContext("2d");
  ctx.drawImage(bitmap, 0, 0, size, size);
  const lineWidth = size >= 32 ? 2 : 1.5;
  const center = size / 2;
  const radius = center - lineWidth / 2 - 0.5;
  ctx.lineWidth = lineWidth;
  ctx.lineCap = "round";
  ctx.beginPath();
  ctx.arc(center, center, radius, 0, Math.PI * 2);
  ctx.strokeStyle = "rgba(0,0,0,.14)";
  ctx.stroke();
  ctx.beginPath();
  ctx.arc(center, center, radius, start, end);
  ctx.strokeStyle = "#2563eb";
  ctx.stroke();
  return ctx.getImageData(0, 0, size, size);
}

function pushIcon(start, end) {
  if (!baseIcons) {
    return;
  }
  chrome.action.setIcon({
    imageData: {
      16: drawIcon(16, baseIcons[16], start, end),
      32: drawIcon(32, baseIcons[32], start, end),
    },
  });
}

function stopIndeterminate() {
  if (indeterminateTimer !== null) {
    clearInterval(indeterminateTimer);
    indeterminateTimer = null;
  }
  indeterminateAngle = 0;
}

function resetIcon() {
  if (!showingProgress) {
    return;
  }
  stopIndeterminate();
  showingProgress = false;
  chrome.action.setIcon({
    path: {
      16: "icons/icon16.png",
      32: "icons/icon32.png",
      48: "icons/icon48.png",
      128: "icons/icon128.png",
    },
  });
  chrome.action.setBadgeText({ text: "" });
}

function updateIconForTasks(tasks) {
  const running = (tasks || []).filter((task) => task.status === "RUNNING");
  if (!running.length) {
    resetIcon();
    return;
  }
  showingProgress = true;
  let knownTotal = 0;
  let knownReceived = 0;
  for (const task of running) {
    if (task.size > 0) {
      knownTotal += task.size;
      knownReceived += task.received;
    }
  }
  if (knownTotal > 0) {
    stopIndeterminate();
    const progress = Math.min(knownReceived / knownTotal, 1);
    const start = -Math.PI / 2;
    pushIcon(start, start + progress * Math.PI * 2);
  } else if (indeterminateTimer === null) {
    indeterminateTimer = setInterval(() => {
      indeterminateAngle = (indeterminateAngle + ICON_ANGLE_STEP) % (Math.PI * 2);
      pushIcon(indeterminateAngle, indeterminateAngle + Math.PI / 2);
    }, ICON_FRAME_MS);
  }
  chrome.action.setBadgeBackgroundColor({ color: "#2563eb" });
  chrome.action.setBadgeText({ text: String(running.length) });
}

// --------------------------------------------------------------------------- //
// captures / resources
// --------------------------------------------------------------------------- //

function filenameFromUrl(rawUrl) {
  try {
    const parsed = new URL(rawUrl);
    const last = parsed.pathname.split("/").filter(Boolean).pop() || "";
    return decodeURIComponent(last).slice(0, 160);
  } catch (_err) {
    return "";
  }
}

function recordCapture(entry) {
  const url = String(entry && entry.url ? entry.url : "");
  if (!/^https?:/i.test(url)) {
    return false;
  }
  const known = state.captures.find((item) => item.url === url);
  if (known) {
    if (entry.size && !known.size) {
      known.size = Number(entry.size) || 0;
      saveCaptures();
    }
    return false;
  }
  const record = {
    url: url,
    title: String(entry.title || "").slice(0, 300),
    page_url: String(entry.page_url || ""),
    kind: String(entry.kind || "resource"),
    size: Number(entry.size) || 0,
    at: Date.now(),
  };
  state.captures.push(record);
  if (state.captures.length > CAPTURE_LIMIT) {
    state.captures.splice(0, state.captures.length - CAPTURE_LIMIT);
  }
  recordResource(record);
  saveCaptures();
  flushCaptures();
  return true;
}

function recordResource(entry) {
  const url = String(entry && entry.url ? entry.url : "");
  if (!/^https?:/i.test(url)) {
    return;
  }
  const existing = state.resources.find((item) => item.url === url);
  if (!existing) {
    state.resources.push({
      id: url,
      url: url,
      filename: filenameFromUrl(url),
      title: String(entry.title || ""),
      pageUrl: String(entry.page_url || ""),
      pageTitle: String(entry.title || ""),
      mime: String(entry.mime || ""),
      kind: String(entry.kind || "resource"),
      size: Number(entry.size) || 0,
      supportsRange: entry.supportsRange !== false,
      requestHeaders: entry.headers || {},
      tabId: state.tabInfo.id,
      capturedAt: Date.now(),
    });
  } else {
    if (entry.size && !existing.size) {
      existing.size = Number(entry.size) || 0;
    }
    if (entry.mime && !existing.mime) {
      existing.mime = String(entry.mime);
    }
    if (entry.headers && Object.keys(entry.headers).length) {
      existing.requestHeaders = entry.headers;
    }
  }
  if (state.resources.length > RESOURCE_LIMIT) {
    state.resources.splice(0, state.resources.length - RESOURCE_LIMIT);
  }
  saveResources();
}

let flushTimer = 0;
let flushChain = Promise.resolve();

function flushCaptures() {
  if (flushTimer) {
    return;
  }
  flushTimer = setTimeout(() => {
    flushTimer = 0;
    flushChain = flushChain.then(pushCaptures).catch(() => undefined);
  }, 1000);
}

async function pushCaptures() {
  if (!state.base || !state.connected) {
    return;
  }
  const items = state.captures.slice(-10);
  if (!items.length) {
    return;
  }
  try {
    await bridgeFetch("/api/v1/captures", { method: "POST", body: { items } });
  } catch (_err) {
    // Offline is normal: the list stays in storage and the next flush pushes it.
  }
}

// --------------------------------------------------------------------------- //
// task hand-off
// --------------------------------------------------------------------------- //

/** Only http(s) ever reaches the app. The bridge re-checks the scheme, so this
 *  is the first of two gates rather than the only one — but a data:/blob: URL
 *  captured from a page must be dropped here, before it becomes a request. */
function safeUrl(raw) {
  try {
    const parsed = new URL(String(raw || ""));
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
      return null;
    }
    return parsed;
  } catch (_err) {
    return null;
  }
}

/* ------------------------------------------------------------ resolution */

// Instagram and TikTok serve one track as byte ranges over a single signed URL.
// The range keys rotate per chunk, so dropping them yields the whole track.
const RANGE_PARAM_KEYS = ["bytestart", "byteend", "_nc_rmd"];
const MASTER_URL = /\.(m3u8|m3u|mpd)(?:$|[?#])/i;
const SEGMENT_URL = /\.(m4s|ts)(?:$|[?#])/i;
const AUDIO_URL = /\.(m4a|mp3|aac|acc|ogg|opus|wav|weba|wma)(?:$|[?#])/i;
const VIDEO_URL = /\.(mp4|webm|mkv|mov|flv|avi|wmv|3gp|f4v|mpeg|mpg|divx|asf|ogv)(?:$|[?#])/i;

function stripRangeParams(raw) {
  try {
    const parsed = new URL(raw);
    let touched = false;
    for (const key of RANGE_PARAM_KEYS) {
      if (parsed.searchParams.has(key)) {
        parsed.searchParams.delete(key);
        touched = true;
      }
    }
    return touched ? parsed.toString() : raw;
  } catch (err) {
    return raw;
  }
}

function trackRole(raw) {
  const lower = String(raw).toLowerCase();
  if (/([\/_.-])audio([\/_.-]|$)/.test(lower) || AUDIO_URL.test(lower)) {
    return "audio";
  }
  if (/([\/_.-])video([\/_.-]|$)/.test(lower) || VIDEO_URL.test(lower)) {
    return "video";
  }
  return "unknown";
}

function newestOf(list) {
  return list.reduce((best, item) => (!best || (item.capturedAt || 0) >= (best.capturedAt || 0) ? item : best), null);
}

function candidatesFor(tabId) {
  const wanted = tabId || state.tabInfo.id;
  const pool = state.resources.filter((item) => !wanted || item.tabId === wanted);
  return (pool.length ? pool : state.resources).filter((item) => /^https?:/i.test(item.url));
}

/**
 * Pick the best downloadable form of the media on a page, the same shape the
 * desktop app understands: a single file, a stream, or a video/audio pair that
 * the downloader merges after transfer.
 */
function resolveMedia(tabId) {
  const list = candidatesFor(tabId);
  if (!list.length) {
    return { kind: "none", reason: "no_media" };
  }
  const host = (() => {
    try {
      return new URL(list[0].url).hostname;
    } catch (err) {
      return "";
    }
  })();

  const muxed = list.filter((item) => !MASTER_URL.test(item.url) && !SEGMENT_URL.test(item.url)
    && trackRole(item.url) !== "audio");
  const masters = list.filter((item) => MASTER_URL.test(item.url));

  // A progressive file is always the safest download: one request, no segments.
  const direct = newestOf(muxed.filter((item) => VIDEO_URL.test(item.url)));
  if (direct) {
    return {
      kind: "single",
      url: stripRangeParams(direct.url),
      filename: direct.filename,
      referer: direct.pageUrl || "",
      headers: direct.requestHeaders || {},
      host: host,
    };
  }
  const master = newestOf(masters);
  if (master) {
    return {
      kind: "stream",
      url: stripRangeParams(master.url),
      filename: master.filename,
      referer: master.pageUrl || "",
      headers: master.requestHeaders || {},
      host: host,
    };
  }
  const video = newestOf(list.filter((item) => SEGMENT_URL.test(item.url) && trackRole(item.url) === "video"));
  const audio = newestOf(list.filter((item) => SEGMENT_URL.test(item.url) && trackRole(item.url) === "audio"));
  if (video && audio) {
    return {
      kind: "merge",
      url: stripRangeParams(video.url),
      audioUrl: stripRangeParams(audio.url),
      filename: video.filename,
      referer: video.pageUrl || "",
      headers: video.requestHeaders || {},
      host: host,
    };
  }
  const only = newestOf(muxed.concat(masters));
  if (only) {
    return {
      kind: "single",
      url: stripRangeParams(only.url),
      filename: only.filename,
      referer: only.pageUrl || "",
      headers: only.requestHeaders || {},
      host: host,
    };
  }
  return { kind: "none", reason: "waiting_for_media" };
}

async function createTask(payload) {
  const parsed = safeUrl(payload && payload.url);
  if (!parsed) {
    throw new BridgeError("unsupported_url", 400, {});
  }
  const body = {
    url: parsed.toString(),
    filename: String(payload.filename || ""),
    referer: String(payload.referer || ""),
    headers: payload.headers && typeof payload.headers === "object" ? payload.headers : {},
    resolved: payload.resolved === true,
    start: payload.start !== false,
  };
  if (payload.mergeAudioUrl) {
    body.merge_audio_url = String(payload.mergeAudioUrl);
  }
  const created = await bridgeFetch("/api/v1/tasks", { method: "POST", body });
  await reconcile();
  return created;
}

/** One fixed endpoint for every verb, so no task id is ever spliced into a
 *  path. `open_file` and `open_folder` are the two the popup needs but the
 *  HTTP console reaches through the same call. */
async function taskAction(id, action) {
  const result = await bridgeFetch("/api/v1/task-action", {
    method: "POST",
    body: { id: String(id || ""), action: String(action || "") },
  });
  await reconcile();
  return result;
}

// --------------------------------------------------------------------------- //
// download interception
// --------------------------------------------------------------------------- //

const reissued = new Set();

function hostOf(raw) {
  try {
    return new URL(String(raw || "")).hostname.toLowerCase();
  } catch (_err) {
    return "";
  }
}

function extensionOf(raw) {
  try {
    const parsed = new URL(String(raw || ""));
    const last = parsed.pathname.split("/").filter(Boolean).pop() || "";
    const dot = last.lastIndexOf(".");
    if (dot <= 0 || dot === last.length - 1) {
      return "";
    }
    return last.slice(dot + 1).toLowerCase();
  } catch (_err) {
    return "";
  }
}

function skipExtensions() {
  return String(state.settings.skipExtensions || "")
    .split(/[\s,;]+/)
    .map((item) => item.trim().replace(/^\./, "").toLowerCase())
    .filter(Boolean);
}

/** Domain match is suffix-aware (example.com covers cdn.example.com) but never
 *  substring-based, so "notexample.com" cannot ride on "example.com". */
function domainBlocked(host) {
  if (!host) {
    return false;
  }
  for (const entry of state.settings.skipDomains || []) {
    const domain = String(entry || "").trim().toLowerCase().replace(/^\./, "");
    if (!domain) {
      continue;
    }
    if (host === domain) {
      return true;
    }
    const start = host.length - domain.length;
    if (start > 0 && host.endsWith(domain) && host.charAt(start - 1) === ".") {
      return true;
    }
  }
  return false;
}

/** The four rules Ghost-Downloader-3 ships in its popup: minimum size, unknown
 *  size policy, extension allow/deny list and per-domain bypass. */
function shouldSkipDownload(item) {
  const url = String(item.finalUrl || item.url || "");
  if (!safeUrl(url)) {
    return true;
  }
  if (domainBlocked(hostOf(url))) {
    return true;
  }
  const ext = extensionOf(url);
  if (ext && skipExtensions().indexOf(ext) >= 0) {
    return true;
  }
  const size = Number(item.fileSize) || Number(item.totalBytes) || 0;
  const minimum = Number(state.settings.minTakeSizeKB) || 0;
  if (minimum > 0 && size > 0 && size < minimum * 1024) {
    return true;
  }
  if (minimum > 0 && size <= 0 && !state.settings.takeUnknownSize) {
    return true;
  }
  return false;
}

async function adoptDownload(item) {
  const url = String(item.finalUrl || item.url || "");
  reissued.add(item.id);
  try {
    await chrome.downloads.cancel(item.id);
    await chrome.downloads.erase({ id: item.id });
  } catch (_err) {
    // The browser may have finished the download between the event and this
    // call; the hand-off below is still worth attempting.
  }
  try {
    await createTask({
      url: url,
      referer: String(item.referrer || ""),
      filename: String(item.filename || ""),
      resolved: true,
    });
  } catch (err) {
    state.lastError = err.message;
    // Hand the bytes back to the browser instead of losing the file: the app
    // is down or refused the URL, and a silent failure would look like theft.
    try {
      await chrome.downloads.download({ url: url, saveAs: false });
    } catch (_again) {
      // Nothing else to try; the capture list still records the URL.
    }
  } finally {
    reissued.delete(item.id);
  }
}

function onDownloadCreated(item) {
  if (!state.intercept || !state.connected) {
    return;
  }
  if (item.byExtensionId === chrome.runtime.id) {
    return;
  }
  if (reissued.has(item.id) || shouldSkipDownload(item)) {
    return;
  }
  adoptDownload(item).catch(() => undefined);
}

// --------------------------------------------------------------------------- //
// resource discovery (webRequest)
// --------------------------------------------------------------------------- //

const pendingHeaders = new Map();
const HEADER_WANTED = ["referer", "origin", "user-agent", "cookie"];

function mediaLike(details) {
  if (details.tabId < 0) {
    return false;
  }
  if (!safeUrl(details.url)) {
    return false;
  }
  if (details.type === "media") {
    return true;
  }
  return MEDIA_EXT.test(details.url);
}

function onBeforeRequest(details) {
  if (!mediaLike(details)) {
    return;
  }
  pendingHeaders.set(details.requestId, {
    url: details.url,
    tabId: details.tabId,
    type: details.type,
    headers: {},
    at: Date.now(),
  });
  if (pendingHeaders.size > 400) {
    const cutoff = Date.now() - 60000;
    for (const [key, value] of pendingHeaders) {
      if (value.at < cutoff) {
        pendingHeaders.delete(key);
      }
    }
  }
}

function onSendHeaders(details) {
  const pending = pendingHeaders.get(details.requestId);
  if (!pending) {
    return;
  }
  for (const header of details.requestHeaders || []) {
    const name = String(header.name || "").toLowerCase();
    if (HEADER_WANTED.indexOf(name) >= 0) {
      pending.headers[name] = String(header.value || "");
    }
  }
}

function onHeadersReceived(details) {
  const pending = pendingHeaders.get(details.requestId);
  if (!pending) {
    return;
  }
  pendingHeaders.delete(details.requestId);

  let size = 0;
  let mime = "";
  let ranges = false;
  for (const header of details.responseHeaders || []) {
    const name = String(header.name || "").toLowerCase();
    const value = String(header.value || "");
    if (name === "content-length") {
      size = Number(value) || 0;
    } else if (name === "content-type") {
      mime = value.split(";")[0].trim();
    } else if (name === "accept-ranges") {
      ranges = /bytes/i.test(value);
    }
  }
  if (!mime && details.type !== "media" && !MEDIA_EXT.test(pending.url)) {
    return;
  }
  recordCapture({
    url: pending.url,
    title: String(details.tabId >= 0 ? state.tabInfo.title : ""),
    page_url: String(state.tabInfo.url || ""),
    kind: details.type === "media" ? "media" : "resource",
    size: size,
    mime: mime,
    supportsRange: ranges,
    headers: pending.headers,
  });
  recordResource({
    url: pending.url,
    title: String(state.tabInfo.title || ""),
    page_url: String(state.tabInfo.url || ""),
    kind: details.type === "media" ? "media" : "resource",
    size: size,
    mime: mime,
    supportsRange: ranges,
    headers: pending.headers,
  });
}

// --------------------------------------------------------------------------- //
// per-tab advanced features
// --------------------------------------------------------------------------- //

function featuresOf(tabId) {
  const key = String(tabId);
  return Object.assign({}, state.featureTabs[key] || {});
}

function featureEnabled(tabId, name) {
  return featuresOf(tabId)[name] === true;
}

const DNR_RULE_BASE = 9000;
const DNR_RULE_SPAN = 900;

function ruleIdFor(tabId) {
  return DNR_RULE_BASE + (Math.abs(Number(tabId) || 0) % DNR_RULE_SPAN);
}

/** A per-tab UA override is a session rule, not a global one: the user asking
 *  for a mobile layout on one tab must not change every other tab, and session
 *  rules vanish when the browser closes — nothing to clean up later. */
async function setMobileUserAgent(tabId, on) {
  const ruleId = ruleIdFor(tabId);
  const addRules = on
    ? [{
      id: ruleId,
      priority: 1,
      action: {
        type: "modifyHeaders",
        requestHeaders: [
          { header: "user-agent", operation: "set", value: MOBILE_USER_AGENT },
        ],
      },
      condition: {
        tabIds: [tabId],
        resourceTypes: [
          "main_frame", "sub_frame", "xmlhttprequest", "media",
          "script", "image", "stylesheet", "font", "other",
        ],
      },
    }]
    : [];
  await chrome.declarativeNetRequest.updateSessionRules({
    removeRuleIds: [ruleId],
    addRules: addRules,
  });
}

async function injectFeature(tabId, name) {
  const config = FEATURE_SCRIPTS[name];
  if (!config || !config.file) {
    return false;
  }
  const target = { tabId: tabId, allFrames: config.allFrames === true };
  const options = config.world === "MAIN"
    ? { target: target, files: [config.file], world: "MAIN", injectImmediately: true }
    : { target: target, files: [config.file], injectImmediately: true };
  try {
    await chrome.scripting.executeScript(options);
    return true;
  } catch (err) {
    state.lastError = String(err && err.message ? err.message : err);
    return false;
  }
}

async function setFeature(tabId, name, on) {
  if (!(name in FEATURE_SCRIPTS)) {
    return { ok: false, message: "" };
  }
  const config = FEATURE_SCRIPTS[name];
  const key = String(tabId);
  const current = featuresOf(tabId);
  current[name] = on === true;
  state.featureTabs[key] = current;
  await storageSet({ [FEATURE_TABS_KEY]: state.featureTabs });

  if (name === "mobileUserAgent") {
    await setMobileUserAgent(tabId, on === true);
    await reloadTab(tabId);
    return { ok: true, reloaded: true };
  }
  // A script that hooks the page at document_start cannot act on a document that
  // is already running, so the only honest answer is a reload.
  if (config.reloadRequired) {
    await reloadTab(tabId);
    return { ok: true, reloaded: true };
  }
  if (!on) {
    await tabMessage(tabId, { type: "oldownl:feature", feature: name, on: false });
    return { ok: true, reloaded: false };
  }
  return { ok: await injectFeature(tabId, name), reloaded: false };
}

async function reloadTab(tabId) {
  if (!tabId) {
    return;
  }
  try {
    await chrome.tabs.reload(tabId);
  } catch (err) {
    state.lastError = String(err && err.message ? err.message : err);
  }
}

/** Re-inject after a service-worker restart: MV3 drops nothing that is running
 *  in the page, but the worker's own memory is gone, so the popup's toggles and
 *  the page must be brought back in step. */
async function applyFeaturesOnLoad() {
  for (const key of Object.keys(state.featureTabs)) {
    const tabId = Number(key);
    if (!tabId) {
      continue;
    }
    for (const name of FEATURE_KEYS) {
      if (state.featureTabs[key][name] !== true) {
        continue;
      }
      if (name === "mobileUserAgent") {
        await setMobileUserAgent(tabId, true).catch(() => undefined);
      } else {
        await injectFeature(tabId, name).catch(() => undefined);
      }
    }
  }
}

async function clearFeaturesForTab(tabId) {
  const key = String(tabId);
  if (!state.featureTabs[key]) {
    return;
  }
  delete state.featureTabs[key];
  await storageSet({ [FEATURE_TABS_KEY]: state.featureTabs });
  await chrome.declarativeNetRequest.updateSessionRules({
    removeRuleIds: [ruleIdFor(tabId)],
  }).catch(() => undefined);
}

// --------------------------------------------------------------------------- //
// tab messaging
// --------------------------------------------------------------------------- //

function tabMessage(tabId, message) {
  return new Promise((resolve) => {
    if (!tabId) {
      resolve(null);
      return;
    }
    chrome.tabs.sendMessage(tabId, message, (reply) => {
      if (chrome.runtime.lastError) {
        resolve(null);
        return;
      }
      resolve(reply === undefined ? null : reply);
    });
  });
}

async function readTabInfo(tabId) {
  let tab = null;
  try {
    tab = await chrome.tabs.get(tabId);
  } catch (_err) {
    tab = null;
  }
  if (!tab) {
    return { id: tabId || null, url: "", title: "", domain: "" };
  }
  let domain = "";
  try {
    domain = new URL(tab.url || "").hostname;
  } catch (_err) {
    domain = "";
  }
  state.tabInfo = {
    id: tab.id,
    url: String(tab.url || ""),
    title: String(tab.title || ""),
    domain: domain,
  };
  return state.tabInfo;
}

async function sendImage(tabId, image) {
  const url = String(image && image.url ? image.url : "");
  if (!safeUrl(url)) {
    return { error: "unsupported_url" };
  }
  const referer = String(image.referer || state.tabInfo.url || "");
  const headers = {};
  if (referer) {
    headers.Referer = referer;
  }
  return createTask({
    url: url,
    filename: String(image.filename || filenameFromUrl(url)),
    referer: referer,
    headers: headers,
    resolved: true,
  });
}

async function sendResource(id) {
  const item = state.resources.find((entry) => entry.id === id || entry.url === id);
  if (!item) {
    return { error: "unknown_resource" };
  }
  return createTask({
    url: item.url,
    filename: item.filename || filenameFromUrl(item.url),
    referer: item.pageUrl || "",
    headers: item.requestHeaders || {},
    resolved: true,
  });
}

/** Sends every discovered resource for one page. Skips duplicates against the
 *  app's own task list so a second press does not double the queue. */
async function sendResources(ids) {
  const known = new Set((state.tasks || []).map((task) => String(task.url || "")));
  const wanted = Array.isArray(ids) && ids.length
    ? state.resources.filter((item) => ids.indexOf(item.id) >= 0)
    : state.resources;
  const result = { added: 0, skipped: 0, failed: 0 };
  for (const item of wanted) {
    if (known.has(item.url)) {
      result.skipped += 1;
      continue;
    }
    try {
      await sendResource(item.id);
      known.add(item.url);
      result.added += 1;
    } catch (_err) {
      result.failed += 1;
    }
  }
  return result;
}

function mergeResources() {
  const seen = new Map();
  for (const item of state.resources) {
    const existing = seen.get(item.url);
    if (!existing) {
      seen.set(item.url, item);
      continue;
    }
    if (item.size && !existing.size) {
      existing.size = item.size;
    }
    if (item.mime && !existing.mime) {
      existing.mime = item.mime;
    }
    if (item.requestHeaders && Object.keys(item.requestHeaders).length) {
      existing.requestHeaders = item.requestHeaders;
    }
  }
  state.resources = Array.from(seen.values());
  saveResources();
  return state.resources.length;
}

// --------------------------------------------------------------------------- //
// context menus
// --------------------------------------------------------------------------- //

const FEATURE_MENUS = {
  recorder: "oldownl-feat-recorder",
  webrtc: "oldownl-feat-webrtc",
  recorder2: "oldownl-feat-recorder2",
  mobileUserAgent: "oldownl-feat-mobile",
  search: "oldownl-feat-search",
  catch: "oldownl-feat-catch",
};

const FEATURE_TITLES = {
  recorder: "featRecorder",
  webrtc: "featWebrtc",
  recorder2: "featRecorder2",
  mobileUserAgent: "featMobileUa",
  search: "featSearch",
  catch: "featCatch",
};

const FEATURE_FALLBACK = {
  recorder: "Record network streams (HLS/DASH)",
  webrtc: "Capture WebRTC streams",
  recorder2: "Screen recorder",
  mobileUserAgent: "Mobile user agent",
  search: "Deep search for media",
  catch: "Catch from browser cache",
};

function msg(key, fallback) {
  try {
    return chrome.i18n.getMessage(key) || fallback;
  } catch (_err) {
    return fallback;
  }
}

function featureTitle(name) {
  return msg(FEATURE_TITLES[name], FEATURE_FALLBACK[name] || name);
}

/* Context menus are global, not per-tab, so building them twice throws
 * "Cannot create item with duplicate id". boot() runs from module load,
 * onInstalled and onStartup, and those can overlap on a cold start — so the
 * build is serialised through one promise and every create ignores a duplicate
 * instead of reporting it. */
let menuChain = Promise.resolve();

function createMenuItem(options) {
  return new Promise((resolve) => {
    chrome.contextMenus.create(options, () => {
      // A concurrent build already made this id: that is the desired end state,
      // not an error worth logging.
      void chrome.runtime.lastError;
      resolve();
    });
  });
}

function buildContextMenus() {
  menuChain = menuChain.then(() => new Promise((resolve) => {
    chrome.contextMenus.removeAll(() => {
      const contexts = ["page", "link", "video", "audio", "image"];
      const items = [
        { id: "oldownl-link", title: msg("ctxLink", "Download with OLdownloader"),
          contexts: ["link"] },
        { id: "oldownl-media", title: msg("ctxMedia", "Download this media"),
          contexts: ["video", "audio", "image"] },
        { id: "oldownl-page", title: msg("ctxPage", "Send this page to OLdownloader"),
          contexts: ["page"] },
        { id: "oldownl-selection", title: msg("ctxSelection", "Send the selected link"),
          contexts: ["selection"] },
        { id: "oldownl-adv", title: msg("ctxAdvanced", "Advanced"), contexts: contexts },
      ];
      for (const name of FEATURE_KEYS) {
        items.push({
          id: FEATURE_MENUS[name],
          parentId: "oldownl-adv",
          title: featureTitle(name),
          type: "checkbox",
          checked: false,
          contexts: contexts,
        });
      }
      // Await each create so the parent exists before its children are added.
      items.reduce(
        (chain, item) => chain.then(() => createMenuItem(item)),
        Promise.resolve(),
      ).then(resolve);
    });
  })).catch(() => undefined);
  return menuChain;
}

function firstUrlIn(text) {
  const match = String(text || "").match(/https?:\/\/[^\s"'<>]+/i);
  return match ? match[0] : "";
}

async function onContextMenu(info, tab) {
  const tabId = tab && tab.id ? tab.id : 0;
  if (tab) {
    await readTabInfo(tabId);
  }
  const featureNames = Object.keys(FEATURE_MENUS);
  for (const name of featureNames) {
    if (FEATURE_MENUS[name] !== info.menuItemId) {
      continue;
    }
    const next = !featureEnabled(tabId, name);
    const ok = await setFeature(tabId, name, next);
    chrome.contextMenus.update(info.menuItemId, { checked: ok ? next : !next });
    return;
  }

  let target = "";
  if (info.menuItemId === "oldownl-link") {
    target = String(info.linkUrl || "");
  } else if (info.menuItemId === "oldownl-media") {
    target = String(info.srcUrl || "");
  } else if (info.menuItemId === "oldownl-page") {
    target = String(info.pageUrl || (tab ? tab.url : "") || "");
  } else if (info.menuItemId === "oldownl-selection") {
    target = firstUrlIn(info.selectionText);
  }
  if (!target) {
    return;
  }
  try {
    await createTask({
      url: target,
      referer: String(tab && tab.url ? tab.url : ""),
      resolved: false,
    });
  } catch (err) {
    state.lastError = err.message;
  }
}

// --------------------------------------------------------------------------- //
// settings
// --------------------------------------------------------------------------- //

const SETTING_STORAGE = {
  minTakeSizeKB: MIN_TAKE_SIZE_KEY,
  takeUnknownSize: TAKE_UNKNOWN_SIZE_KEY,
  skipExtensions: SKIP_EXTENSIONS_KEY,
  skipDomains: SKIP_DOMAINS_KEY,
  openPopupOnSent: OPEN_POPUP_ON_SENT_KEY,
  bypassShortcut: BYPASS_SHORTCUT_KEY,
  themePreference: THEME_KEY,
  openWhenDone: SHOULD_OPEN_WHEN_DONE_KEY,
};

function normaliseSetting(name, value) {
  if (name === "minTakeSizeKB") {
    const size = Number(value);
    return Number.isFinite(size) && size > 0 ? Math.floor(size) : 0;
  }
  if (name === "skipDomains") {
    if (Array.isArray(value)) {
      return value.map((item) => String(item || "").trim()).filter(Boolean);
    }
    return String(value || "")
      .split(/[\s,;]+/)
      .map((item) => item.trim())
      .filter(Boolean);
  }
  if (name === "skipExtensions") {
    return String(value || "").trim();
  }
  if (name === "themePreference") {
    const theme = String(value || "system");
    return ["system", "light", "dark"].indexOf(theme) >= 0 ? theme : "system";
  }
  if (name === "bypassShortcut") {
    return value ? String(value) : null;
  }
  return value === true;
}

async function applySettings(patch) {
  const changed = {};
  const applied = {};
  for (const name of Object.keys(SETTING_STORAGE)) {
    if (!Object.prototype.hasOwnProperty.call(patch || {}, name)) {
      continue;
    }
    const value = normaliseSetting(name, patch[name]);
    state.settings[name] = value;
    applied[name] = value;
    changed[SETTING_STORAGE[name]] = value;
  }
  if (Object.keys(changed).length) {
    await storageSet(changed);
  }
  return applied;
}

// --------------------------------------------------------------------------- //
// small actions
// --------------------------------------------------------------------------- //

async function downloadDataUrl(dataUrl, filename) {
  const value = String(dataUrl || "");
  if (value.indexOf("data:image/") !== 0) {
    return { error: "unsupported_data" };
  }
  const cleaned = String(filename || "screenshot.png")
    .replace(/[\\/:*?"<>|]+/g, "_")
    .slice(0, 120) || "screenshot.png";
  const id = await chrome.downloads.download({ url: value, filename: cleaned, saveAs: false });
  return { ok: true, id: id };
}

async function openConsole() {
  const base = state.base || loopbackBase(state.port || DEFAULT_PORT);
  const target = endpoint(base, "/");
  await chrome.tabs.create({ url: target.toString() });
}

async function setIntercept(on) {
  state.intercept = on === true;
  await storageSet({ interceptDownloads: state.intercept });
  chrome.action.setTitle({
    title: state.intercept
      ? msg("actionOn", "OLdownloader — taking downloads")
      : msg("actionOff", "OLdownloader"),
  });
  return state.intercept;
}

async function statusPayload(tabId) {
  const info = await readTabInfo(tabId || state.tabInfo.id);
  return {
    connected: state.connected,
    probing: state.probing,
    port: state.port,
    origin: state.origin,
    version: state.appVersion,
    lastError: state.lastError,
    intercept: state.intercept,
    tasks: state.tasks,
    queue: state.queue,
    speed: state.speed,
    speedLimit: state.speedLimit,
    speedHistory: state.speedHistory,
    captures: state.captures.slice().reverse().slice(0, 80),
    resources: state.resources.slice().reverse(),
    settings: Object.assign({}, state.settings),
    features: featuresOf(info.id),
    tab: info,
  };
}

// --------------------------------------------------------------------------- //
// feature events (MAIN-world scripts relay through the content script)
// --------------------------------------------------------------------------- //

function handleFeatureEvent(event, payload, sender) {
  const tab = sender && sender.tab ? sender.tab : null;
  if (event === "stream") {
    const url = String(payload.url || "");
    if (!safeUrl(url)) {
      return { ok: false };
    }
    return {
      ok: recordCapture({
        url: url,
        title: String(payload.title || (tab ? tab.title : "") || ""),
        page_url: String(tab ? tab.url : ""),
        kind: "stream",
        size: 0,
        mime: String(payload.mime || ""),
      }),
    };
  }
  // Recordings are saved by the page itself (a blob URL anchored to a download);
  // the worker only needs to know the feature ran, not to hold the bytes.
  return { ok: true, event: event };
}

// --------------------------------------------------------------------------- //
// message router
// --------------------------------------------------------------------------- //

function handleMessage(message, sender, sendResponse) {
  const type = String((message && message.type) || "");
  const tabIdFromSender = sender && sender.tab ? sender.tab.id : 0;

  const run = async () => {
    switch (type) {
      case "status":
        return statusPayload(message.tabId);
      case "probe":
        await probe();
        return statusPayload(message.tabId);
      case "pair":
        await pair(message.code);
        return statusPayload(message.tabId);
      case "unpair":
        state.token = "";
        state.connected = false;
        await storageSet({ bridgeToken: "" });
        return statusPayload(message.tabId);
      case "intercept:set":
        await setIntercept(message.value);
        return statusPayload(message.tabId);
      case "task:create":
        return createTask(message.payload || message);
      case "task:action":
        return taskAction(message.id, message.action);
      case "tasks:refresh":
        await reconcile();
        return statusPayload(message.tabId);
      case "settings:get":
        return { settings: Object.assign({}, state.settings) };
      case "settings:set":
        return { settings: await applySettings(message.patch || {}) };
      case "captures:list":
        return { captures: state.captures.slice().reverse() };
      case "captures:clear":
        state.captures = [];
        await saveCaptures();
        return { ok: true };
      case "resources:list":
        return { resources: state.resources.slice().reverse() };
      case "resources:clear":
        state.resources = [];
        await saveResources();
        return { ok: true };
      case "resources:merge":
        return { ok: true, count: mergeResources() };
      case "resources:send":
        return sendResource(String(message.id || message.url || ""));
      case "resources:send-all":
        return sendResources(message.ids);
      case "images:scan": {
        const res = await tabMessage(message.tabId || state.tabInfo.id,
          { type: "oldownl:images" });
        return { items: (res && (res.items || res.images)) || [] };
      }
      case "image:send":
        return sendImage(message.tabId || state.tabInfo.id, message.image || {});
      case "media:list": {
        const res = await tabMessage(message.tabId || state.tabInfo.id,
          { type: "oldownl:media-list" });
        return { items: (res && (res.items || res.media)) || [] };
      }
      case "media:state":
        return await tabMessage(message.tabId || state.tabInfo.id,
          { type: "oldownl:media-state" }) || { available: false };
      case "media:action":
        return await tabMessage(message.tabId || state.tabInfo.id, {
          type: "oldownl:media-action",
          action: String(message.action || ""),
          index: Number(message.index) || 0,
          value: message.value,
        }) || { ok: false };
      case "page:info":
        return await tabMessage(message.tabId || state.tabInfo.id,
          { type: "oldownl:page-info" }) || {};
      case "deep:search":
        return await tabMessage(message.tabId || state.tabInfo.id,
          { type: "oldownl:deep-search" }) || { items: [] };
      case "download:data":
        return downloadDataUrl(message.dataUrl, message.filename);
      case "feature:set":
        return setFeature(message.tabId || state.tabInfo.id,
          String(message.name || ""), message.value === true);
      case "app:open":
        await openConsole();
        return { ok: true };
      case "media:resolve": {
        const picked = resolveMedia(message.tabId || state.tabInfo.id);
        if (message.send !== true || picked.kind === "none") {
          return picked;
        }
        const created = await createTask({
          url: picked.url,
          filename: picked.filename || "",
          referer: picked.referer || "",
          headers: picked.headers || {},
          mergeAudioUrl: picked.audioUrl || "",
          resolved: true,
        });
        return { ...picked, ok: true, task: created };
      }
      case "overlay:send":
        return createTask({
          url: String(message.url || ""),
          referer: String(message.referer || (sender && sender.tab ? sender.tab.url : "") || ""),
          filename: String(message.filename || ""),
          headers: message.headers || {},
          resolved: true,
        });
      case "oldownl:media": {
        const items = Array.isArray(message.items) ? message.items : [];
        let added = 0;
        for (const item of items) {
          if (recordCapture(item)) {
            added += 1;
          }
        }
        return { ok: true, added: added };
      }
      case "oldownl:capture":
        return { ok: recordCapture(message.item || {}) };
      case "oldownl:feature-event":
        return handleFeatureEvent(message.event, message.payload || {}, sender);
      case "theme:set":
        return { settings: await applySettings({ themePreference: message.value }) };
      default:
        return { error: "unknown_message", type: type };
    }
  };

  run().then(sendResponse).catch((err) => {
    sendResponse({
      error: "failed",
      message: String(err && err.message ? err.message : err),
      status: err && err.status ? err.status : 0,
    });
  });
  if (tabIdFromSender === -1) {
    return true;
  }
  return true;
}

// --------------------------------------------------------------------------- //
// alarms and lifecycle
// --------------------------------------------------------------------------- //

function ensureAlarms() {
  chrome.alarms.create(ALARM_KEEPALIVE, { periodInMinutes: 1 });
  chrome.alarms.create(ALARM_POLL, { periodInMinutes: 1 });
}

async function onAlarm(alarm) {
  if (alarm.name === ALARM_KEEPALIVE) {
    if (!state.base) {
      await probe();
    } else {
      await reconcile();
    }
    return;
  }
  if (alarm.name === ALARM_POLL) {
    if (state.base) {
      await reconcile();
    }
  }
}

async function boot() {
  await loadState();
  ensureAlarms();
  loadBaseIcons();
  buildContextMenus();
  if (state.intercept) {
    await setIntercept(true).catch(() => undefined);
  }
  await probe();
  // Subscribe after the probe has resolved the port and restored the token.
  openLive();
  await applyFeaturesOnLoad().catch(() => undefined);
}

// --------------------------------------------------------------------------- //
// wiring
// --------------------------------------------------------------------------- //

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (!message || typeof message.type !== "string") {
    return false;
  }
  return handleMessage(message, sender, sendResponse);
});

chrome.runtime.onInstalled.addListener(() => {
  boot().catch(() => undefined);
});

chrome.runtime.onStartup.addListener(() => {
  boot().catch(() => undefined);
});

chrome.alarms.onAlarm.addListener((alarm) => {
  onAlarm(alarm).catch(() => undefined);
});

chrome.contextMenus.onClicked.addListener((info, tab) => {
  onContextMenu(info, tab).catch(() => undefined);
});

chrome.downloads.onCreated.addListener((item) => {
  try {
    onDownloadCreated(item);
  } catch (_err) {
    // A throwing listener would abort the rest of the download event chain.
  }
});

chrome.webRequest.onBeforeRequest.addListener(
  onBeforeRequest,
  { urls: ["http://*/*", "https://*/*"] },
);

chrome.webRequest.onSendHeaders.addListener(
  onSendHeaders,
  { urls: ["http://*/*", "https://*/*"] },
  ["requestHeaders"],
);

chrome.webRequest.onHeadersReceived.addListener(
  onHeadersReceived,
  { urls: ["http://*/*", "https://*/*"] },
  ["responseHeaders"],
);

chrome.tabs.onRemoved.addListener((tabId) => {
  clearFeaturesForTab(tabId).catch(() => undefined);
});

chrome.tabs.onUpdated.addListener((tabId, changeInfo, tab) => {
  if (!changeInfo.url) {
    return;
  }
  readTabInfo(tabId).catch(() => undefined);
  const active = featuresOf(tabId);
  for (const name of FEATURE_KEYS) {
    if (active[name] !== true) {
      continue;
    }
    if (name === "mobileUserAgent") {
      setMobileUserAgent(tabId, true).catch(() => undefined);
    } else {
      injectFeature(tabId, name).catch(() => undefined);
    }
  }
});

chrome.commands.onCommand.addListener((command) => {
  if (command === "toggle-intercept") {
    setIntercept(!state.intercept).catch(() => undefined);
  }
});

boot().catch(() => undefined);
