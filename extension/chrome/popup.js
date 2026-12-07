/* OLdownloader popup — tasks, resources, images, advanced, settings.
 *
 * The popup owns as little state as it can: every render is driven by one
 * `status` round-trip to the background worker, so the badge, the lists and
 * the switches can never disagree with the app. The only local state is what
 * the user is currently looking at (active tab, filters, selection).
 */

"use strict";

const $ = (id) => document.getElementById(id);

/* ------------------------------------------------------------------ i18n */

function t(key, fallback) {
  if (!key) {
    return fallback || "";
  }
  let value = "";
  try {
    value = chrome.i18n.getMessage(key) || "";
  } catch (_err) {
    value = "";
  }
  return value || fallback || key;
}

/** Replace every `data-label` with its translation, keeping the English
 *  markup as the fallback so a missing key degrades to readable text. */
function localise() {
  for (const node of document.querySelectorAll("[data-label]")) {
    const key = node.getAttribute("data-label");
    const fallback = (node.textContent || "").trim();
    const text = t(key, fallback);
    if (text && text !== node.textContent) {
      node.textContent = text;
    }
  }
  for (const node of document.querySelectorAll("[data-placeholder]")) {
    const key = node.getAttribute("data-placeholder");
    node.setAttribute("placeholder", t(key, node.getAttribute("placeholder") || ""));
  }
  document.documentElement.setAttribute("lang", (chrome.i18n.getUILanguage() || "en").slice(0, 5));
}

/* --------------------------------------------------------------- helpers */

function send(message) {
  return new Promise((resolve) => {
    try {
      chrome.runtime.sendMessage(message, (response) => {
        // Reading lastError keeps a closed port from logging a warning.
        void chrome.runtime.lastError;
        resolve(response || {});
      });
    } catch (_err) {
      resolve({ error: "no_background" });
    }
  });
}

function sendTab(tabId, message) {
  return new Promise((resolve) => {
    try {
      chrome.tabs.sendMessage(tabId, message, (response) => {
        void chrome.runtime.lastError;
        resolve(response || {});
      });
    } catch (_err) {
      resolve({});
    }
  });
}

function fmtBytes(bytes) {
  const n = Number(bytes) || 0;
  if (n <= 0) {
    return "—";
  }
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = n;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value >= 100 || unit === 0 ? Math.round(value) : value.toFixed(1)} ${units[unit]}`;
}

function fmtSpeed(bytes) {
  const n = Number(bytes) || 0;
  return n > 0 ? `${fmtBytes(n)}/s` : "—";
}

function fmtTime(seconds) {
  const total = Math.max(0, Math.floor(Number(seconds) || 0));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const pad = (v) => String(v).padStart(2, "0");
  return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${m}:${pad(s)}`;
}

function hostOf(url) {
  try {
    return new URL(url).host;
  } catch (_err) {
    return "";
  }
}

function fileNameFrom(url) {
  try {
    const path = new URL(url).pathname;
    const name = path.slice(path.lastIndexOf("/") + 1);
    return decodeURIComponent(name) || url;
  } catch (_err) {
    return url;
  }
}

let toastTimer = 0;
function toast(message, bad) {
  const node = $("toast");
  if (!node) {
    return;
  }
  node.textContent = message;
  node.classList.toggle("bad", Boolean(bad));
  node.classList.add("show");
  window.clearTimeout(toastTimer);
  toastTimer = window.setTimeout(() => node.classList.remove("show"), 2200);
}

const ICONS = {
  pause: "M9 5v14M15 5v14",
  play: "M8 5l11 7-11 7z",
  refresh: "M20 11a8 8 0 1 0-2.3 5.7M20 5v6h-6",
  file: "M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8zM14 3v5h5",
  folder: "M3 8a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z",
  remove: "M5 12h14",
  trash: "M4 7h16M9 7V5h6v2M6 7l1 13h10l1-13",
  download: "M12 4v11M7 12l5 5 5-5M5 20h14",
};

function iconButton(name, title, onClick, extraClass) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = `icon-btn${extraClass ? ` ${extraClass}` : ""}`;
  button.title = title;
  button.setAttribute("aria-label", title);
  button.innerHTML =
    `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" ` +
    `stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${ICONS[name]}"/></svg>`;
  button.addEventListener("click", onClick);
  return button;
}

/* ----------------------------------------------------------- view state */

const view = {
  status: null,
  tab: "tasks",
  taskFilter: "all",
  resFilter: "all",
  resQuery: "",
  resources: [],
  resSelected: new Set(),
  images: [],
  imgSelected: new Set(),
  imgMin: 0,
  media: [],
  mediaIndex: 0,
  mediaState: { available: false },
  busy: false,
};

const ACTIVE_STATUSES = new Set(["RUNNING"]);

/* Bridge status names -> catalogue keys. Written out rather than built from
 * the status string so the four catalogues stay greppable. */
const STATE_LABELS = {
  WAITING: ["stateWaiting", "Waiting"],
  RUNNING: ["stateRunning", "Running"],
  PAUSED: ["statePaused", "Paused"],
  COMPLETED: ["stateCompleted", "Done"],
  FAILED: ["stateFailed", "Failed"],
};

function stateLabel(status) {
  const entry = STATE_LABELS[status];
  if (!entry) {
    return status;
  }
  return t(entry[0], entry[1]);
}

/* ------------------------------------------------------------- rendering */

function setConnection(status) {
  const dot = $("connDot");
  const label = $("connState");
  const connected = Boolean(status && status.connected);
  dot.className = `dot ${connected ? "online" : "offline"}`;

  if (connected) {
    label.textContent = status.version ? `v${status.version}` : t("connected", "Connected");
    label.title = status.version
      ? `${t("connected", "Connected")} · v${status.version}`
      : t("connected", "Connected");
    label.className = "conn ok";
  } else {
    const why = status && status.lastError ? status.lastError : t("notConnected", "Not connected");
    label.textContent = why;
    label.className = "conn bad";
  }

  const banner = $("pairBanner");
  banner.classList.toggle("hidden", connected);
  if (!connected) {
    $("pairHint").textContent = t("pairHint", "Enter the 6-digit code shown in the app.");
  }

  const running = Number(status && status.queue ? status.queue.running : 0) || 0;
  if (connected && running > 0) {
    dot.className = "dot busy";
  }
}

function taskMatches(task) {
  const status = String(task.status || "").toUpperCase();
  switch (view.taskFilter) {
    case "active":
      return status === "RUNNING" || status === "PAUSED" || status === "WAITING";
    case "done":
      return status === "COMPLETED";
    case "failed":
      return status === "FAILED";
    default:
      return true;
  }
}

function taskCard(task) {
  const status = String(task.status || "").toUpperCase();
  const li = document.createElement("li");
  li.className = "task";

  // One flex row: [text column][actions], with the progress bar absolutely
  // positioned on the card's bottom edge. Four stacked rows (head / meta / bar
  // / actions) made every card ~100px tall — which is why widening the popup
  // changed nothing: the height came from the stacking, not the width.
  // Ghost Downloader 3 fits the same data in about half that.
  const row = document.createElement("div");
  row.className = "task-row";

  const body = document.createElement("div");
  body.className = "task-body";

  const head = document.createElement("div");
  head.className = "task-head";

  const name = document.createElement("span");
  name.className = "task-name";
  name.textContent = task.name || fileNameFrom(task.url || "") || "—";
  name.title = task.url || task.name || "";
  head.append(name);

  const badge = document.createElement("span");
  badge.className = `task-state ${status.toLowerCase()}`;
  badge.textContent = stateLabel(status);
  head.append(badge);
  body.append(head);

  const progress = Math.max(0, Math.min(1, Number(task.progress) || 0));
  const size = Number(task.size) || 0;
  const received = Number(task.received) || 0;

  const meta = document.createElement("div");
  meta.className = "task-meta";
  const parts = [];
  parts.push(size > 0 ? `${fmtBytes(received)} / ${fmtBytes(size)}` : fmtBytes(received));
  if (status === "RUNNING") {
    parts.push(fmtSpeed(task.speed));
    // Time remaining, the field Ghost Downloader 3 shows and this card was
    // missing. Guarded: speed is 0 on the first tick and on a stall, and
    // dividing by it would print "Infinity".
    const remaining = size > 0 ? size - received : 0;
    const speed = Number(task.speed) || 0;
    if (remaining > 0 && speed > 0) {
      parts.push(fmtTime(remaining / speed));
    }
  }
  if (size > 0) {
    parts.push(`${Math.round(progress * 100)}%`);
  }
  for (const part of parts) {
    const span = document.createElement("span");
    span.textContent = part;
    meta.append(span);
  }
  body.append(meta);

  if (task.error) {
    const err = document.createElement("div");
    err.className = "task-error";
    err.textContent = task.error;
    err.title = task.error;
    body.append(err);
  }
  row.append(body);

  const actions = document.createElement("div");
  actions.className = "task-actions";
  const id = task.id || "";

  if (status === "RUNNING" && task.can_pause !== false) {
    actions.append(iconButton("pause", t("pause", "Pause"), () => taskAction(id, "pause")));
  } else if (status === "PAUSED" || status === "WAITING") {
    actions.append(iconButton("play", t("resume", "Resume"), () => taskAction(id, "resume")));
  }
  if (status === "COMPLETED" || status === "FAILED") {
    actions.append(iconButton("refresh", t("redownload", "Download again"),
      () => taskAction(id, "redownload")));
  }
  if (task.output) {
    actions.append(iconButton("file", t("openFile", "Open file"),
      () => taskAction(id, "open_file")));
  }
  actions.append(iconButton("folder", t("openFolder", "Open folder"),
    () => taskAction(id, "open_folder")));
  actions.append(iconButton("remove", t("remove", "Remove from list"),
    () => taskAction(id, "remove")));
  actions.append(iconButton("trash", t("delete", "Delete including the file"),
    () => taskAction(id, "delete"), "danger"));
  row.append(actions);
  li.append(row);

  const bar = document.createElement("div");
  bar.className = "bar";
  const fill = document.createElement("div");
  fill.className = "bar-fill";
  if (status === "COMPLETED") {
    fill.classList.add("done");
    fill.style.width = "100%";
  } else if (status === "FAILED") {
    fill.classList.add("failed");
    fill.style.width = "100%";
  } else {
    fill.style.width = `${Math.round(progress * 100)}%`;
  }
  bar.append(fill);
  li.append(bar);

  return li;
}

function renderTasks() {
  const list = $("taskList");
  const tasks = (view.status && view.status.tasks) || [];
  const shown = tasks.filter(taskMatches);
  list.replaceChildren(...shown.map(taskCard));
  $("taskEmpty").classList.toggle("hidden", shown.length > 0);

  const queue = (view.status && view.status.queue) || {};
  $("statSpeed").textContent = fmtSpeed(view.status && view.status.speed);
  $("statQueue").textContent = `${queue.running || 0}/${queue.max || 0}`;
  $("statWaiting").textContent = String(queue.waiting || 0);
  renderFoot();
}

/* One owner for the footer line: it says what the *current* tab is showing,
 * so a resource count never lingers after switching to another panel. */
function renderFoot() {
  const tasks = (view.status && view.status.tasks) || [];
  const shown = tasks.filter(taskMatches);
  let text;
  if (view.tab === "resources") {
    text = t("resourceCount", `${view.resources.length} captured`)
      .replace("{n}", String(view.resources.length));
  } else if (view.tab === "images") {
    text = t("imagesFound", `${view.images.length} image(s)`)
      .replace("{n}", String(view.images.length));
  } else if (view.tab === "advanced") {
    text = t("mediaFound", "{n} media element(s)")
      .replace("{n}", String(view.media.length));
  } else if (view.tab === "settings") {
    const version = (view.status && view.status.version) || "";
    text = version
      ? `${t("appVersion", "App")} v${version}`
      : t("appVersion", "App");
  } else {
    text = tasks.length
      ? t("taskCount", `${shown.length} of ${tasks.length} shown`)
          .replace("{shown}", String(shown.length))
          .replace("{total}", String(tasks.length))
      : t("idle", "Idle");
  }
  if ($("footInfo").textContent !== text) {
    $("footInfo").textContent = text;
  }
}

function resourceRow(item) {
  const li = document.createElement("li");
  li.className = "res";

  const head = document.createElement("div");
  head.className = "res-head";

  const box = document.createElement("input");
  box.type = "checkbox";
  box.checked = view.resSelected.has(item.id);
  box.addEventListener("change", () => {
    if (box.checked) {
      view.resSelected.add(item.id);
    } else {
      view.resSelected.delete(item.id);
    }
  });
  head.append(box);

  const name = document.createElement("span");
  name.className = "res-name";
  name.textContent = item.filename || fileNameFrom(item.url);
  name.title = item.url;
  head.append(name);

  const kind = document.createElement("span");
  kind.className = `res-kind ${item.kind || ""}`;
  kind.textContent = item.kind || "file";
  head.append(kind);

  head.append(iconButton("download", t("send", "Send"), async () => {
    const result = await send({ type: "resources:send", id: item.id });
    toast(result && result.error ? t("failed", "Failed") : t("sent", "Sent"),
      Boolean(result && result.error));
  }));
  li.append(head);

  const meta = document.createElement("div");
  meta.className = "res-meta";
  const host = hostOf(item.url);
  const bits = [];
  if (item.size) {
    bits.push(fmtBytes(item.size));
  }
  if (item.mime) {
    bits.push(String(item.mime).split(";")[0]);
  }
  if (host) {
    bits.push(host);
  }
  const text = document.createElement("span");
  text.textContent = bits.join(" · ");
  meta.append(text);
  li.append(meta);

  return li;
}

function renderResources() {
  const query = view.resQuery.trim().toLowerCase();
  const rows = view.resources.filter((item) => {
    if (view.resFilter !== "all" && String(item.kind || "") !== view.resFilter) {
      return false;
    }
    if (!query) {
      return true;
    }
    return `${item.filename} ${item.url}`.toLowerCase().includes(query);
  });

  $("resList").replaceChildren(...rows.map(resourceRow));
  $("resEmpty").classList.toggle("hidden", rows.length > 0);

  const all = rows.length > 0 && rows.every((item) => view.resSelected.has(item.id));
  $("resAll").checked = all;
  renderFoot();
}

function renderImages() {
  const grid = $("imgGrid");
  const cells = view.images
    .filter((item) => (Number(item.width) || 0) * (Number(item.height) || 0) >= 0)
    .map((item) => {
      const cell = document.createElement("button");
      cell.type = "button";
      cell.className = `img-cell${view.imgSelected.has(item.src) ? " selected" : ""}`;
      cell.title = item.src;
      const img = document.createElement("img");
      img.loading = "lazy";
      img.src = item.src;
      img.alt = item.alt || "";
      cell.append(img);
      if (item.width && item.height) {
        const label = document.createElement("span");
        label.className = "img-size";
        label.textContent = `${item.width}×${item.height}`;
        cell.append(label);
      }
      cell.addEventListener("click", () => {
        if (view.imgSelected.has(item.src)) {
          view.imgSelected.delete(item.src);
        } else {
          view.imgSelected.add(item.src);
        }
        renderImages();
      });
      return cell;
    });

  grid.replaceChildren(...cells);
  $("imgEmpty").classList.toggle("hidden", cells.length > 0);
  renderFoot();
}

function mediaRow(item, index) {
  const row = document.createElement("button");
  row.type = "button";
  row.className = `media-item${index === view.mediaIndex ? " active" : ""}`;
  const label = document.createElement("span");
  label.className = "media-label";
  const bits = [item.label || item.kind || "media"];
  if (item.dims) {
    bits.push(item.dims);
  }
  if (item.duration) {
    bits.push(fmtTime(item.duration));
  }
  label.textContent = bits.join(" · ");
  row.append(label);
  row.addEventListener("click", async () => {
    view.mediaIndex = index;
    await refreshMediaState();
    renderMedia();
  });
  return row;
}

function renderMedia() {
  const list = $("mediaList");
  if (!view.media.length) {
    const empty = document.createElement("p");
    empty.className = "hint";
    empty.textContent = t("noMedia", "No playable media on this page");
    list.replaceChildren(empty);
  } else {
    list.replaceChildren(...view.media.map(mediaRow));
  }

  const state = view.mediaState || {};
  const seek = $("mediaSeek");
  seek.value = String(Math.round((Number(state.progress) || 0) * 1000));
  $("mediaVolume").value = String(Math.round((Number(state.volume) || 0) * 100));
  $("mediaSpeed").value = String(Number(state.speed) || 1);
  renderFoot();
}

function renderFeatures() {
  const features = (view.status && view.status.features) || {};
  const defs = [
    ["recorder", t("featRecorder", "Catch streams (MSE/HLS)"), false],
    ["webrtc", t("featWebrtc", "Record WebRTC calls"), true],
    ["recorder2", t("featRecorder2", "Screen recorder"), false],
    ["mobileUserAgent", t("featMobileUa", "Mobile user agent"), true],
    ["search", t("featSearch", "Deep link search"), true],
    ["catch", t("featCatch", "Report cached media"), true],
  ];

  const rows = defs.map(([name, label, needsReload]) => {
    const row = document.createElement("label");
    row.className = "feature";

    const text = document.createElement("span");
    text.className = "feature-name";
    text.textContent = label;
    if (needsReload) {
      const badge = document.createElement("span");
      badge.className = "feature-note";
      badge.textContent = t("reloadRequired", "reloads page");
      text.append(" ", badge);
    }

    const box = document.createElement("input");
    box.type = "checkbox";
    box.checked = Boolean(features[name]);
    box.addEventListener("change", async () => {
      const result = await send({
        type: "feature:set",
        name: name,
        value: box.checked,
      });
      if (result && result.error) {
        box.checked = !box.checked;
        toast(t("failed", "Failed"), true);
        return;
      }
      if (result && result.reloaded) {
        toast(t("reloadRequired", "reloads page"));
      }
    });

    const track = document.createElement("span");
    track.className = "switch-track";
    const thumb = document.createElement("span");
    thumb.className = "switch-thumb";
    track.append(thumb);

    row.replaceChildren(text, box, track);
    return row;
  });

  $("featureList").replaceChildren(...rows);
}

function renderSettings() {
  const status = view.status || {};
  const settings = status.settings || {};
  $("setPort").textContent = status.port ? String(status.port) : "—";
  $("setOrigin").textContent = status.origin || "—";
  $("setVersion").textContent = status.version ? `v${status.version}` : "—";

  $("setIntercept").checked = Boolean(status.intercept);
  $("setMinSize").value = String(Number(settings.minTakeSizeKB) || 0);
  $("setUnknownSize").checked = Boolean(settings.takeUnknownSize);
  $("setSkipExt").value = Array.isArray(settings.skipExtensions)
    ? settings.skipExtensions.join(",")
    : String(settings.skipExtensions || "");
  $("setSkipDomains").value = Array.isArray(settings.skipDomains)
    ? settings.skipDomains.join("\n")
    : String(settings.skipDomains || "");
  $("setOpenPopup").checked = Boolean(settings.openPopupOnSent);

  const theme = String(settings.themePreference || "system");
  $("setTheme").value = theme;
  applyTheme(theme);
}

function applyTheme(theme) {
  document.body.dataset.theme = theme === "light" || theme === "dark" ? theme : "system";
}

function render() {
  const status = view.status;
  setConnection(status);
  view.resources = (status && status.resources) || [];
  if (view.tab === "tasks") {
    renderTasks();
  } else if (view.tab === "resources") {
    renderResources();
  } else if (view.tab === "images") {
    renderImages();
  } else if (view.tab === "advanced") {
    renderFeatures();
    renderMedia();
  } else {
    renderSettings();
  }
  renderFoot();
}

/* --------------------------------------------------------------- actions */

async function taskAction(id, action) {
  if (!id) {
    return;
  }
  const result = await send({ type: "task:action", id: id, action: action });
  if (result && result.error) {
    toast(result.error === "not_connected"
      ? t("notConnected", "Not connected")
      : t("failed", "Failed"), true);
  }
  await refresh();
}

async function refresh() {
  // Drop a duplicate request rather than skipping the whole cycle: with the
  // old `return` inside the guard, one slow reply made the popup skip a full
  // poll, which is what made the speed readout look like it was stuttering.
  if (view.busy) {
    return;
  }
  view.busy = true;
  try {
    const status = await send({ type: "status" });
    if (status && !status.error) {
      view.status = status;
      applyTheme(String((status.settings && status.settings.themePreference) || "system"));
      render();
    }
  } finally {
    view.busy = false;
  }
}

async function refreshMediaState() {
  const result = await send({ type: "media:state", index: view.mediaIndex });
  view.mediaState = result && result.available ? result : { available: false };
}

async function refreshMedia() {
  const result = await send({ type: "media:list" });
  view.media = (result && result.items) || [];
  if (view.mediaIndex >= view.media.length) {
    view.mediaIndex = 0;
  }
  $("advHint").textContent = view.media.length
    ? t("mediaFound", "{n} media element(s)").replace("{n}", String(view.media.length))
    : "";
  await refreshMediaState();
  renderMedia();
}

async function runPageInfo() {
  const info = await send({ type: "page:info" });
  $("pageInfoValue").textContent = (info && (info.domain || hostOf(info.url))) || "—";
  $("pageInfoValue").title = (info && info.url) || "";
}

async function mediaAction(action, value) {
  const result = await send({
    type: "media:action",
    action: action,
    index: view.mediaIndex,
    value: value,
  });
  if (result && result.extra && action === "screenshot") {
    const saved = await send({
      type: "download:data",
      dataUrl: result.extra,
      filename: `frame-${Date.now()}.png`,
    });
    toast(saved && saved.ok ? t("saved", "Saved") : t("failed", "Failed"),
      Boolean(saved && saved.error));
  }
  await refreshMediaState();
  renderMedia();
  renderMediaControls();
}

function renderMediaControls() {
  const state = view.mediaState || {};
  const play = document.querySelector('[data-media="toggle_play"]');
  if (play) {
    play.textContent = state.available && state.isPaused
      ? t("play", "Play")
      : t("pause", "Pause");
  }
  const mute = document.querySelector('[data-media="toggle_muted"]');
  if (mute) {
    mute.textContent = state.isMuted ? t("unmute", "Unmute") : t("mute", "Mute");
  }
}

async function scanImages() {
  const result = await send({ type: "images:scan" });
  const items = (result && result.items) || [];
  const minimum = Number(view.imgMin) || 0;
  view.images = items.filter((item) => {
    if (!minimum) {
      return true;
    }
    const pixels = (Number(item.width) || 0) * (Number(item.height) || 0);
    return pixels >= minimum * 1000;
  });
  view.imgSelected = new Set(
    [...view.imgSelected].filter((src) => view.images.some((item) => item.src === src))
  );
  renderImages();
  toast(t("imagesFound", "{n} image(s)").replace("{n}", String(view.images.length)));
}

async function sendSelectedImages() {
  const chosen = view.images.filter((item) => view.imgSelected.has(item.src));
  if (!chosen.length) {
    toast(t("nothingSelected", "Nothing selected"), true);
    return;
  }
  let sent = 0;
  for (const item of chosen) {
    const result = await send({
      type: "image:send",
      image: {
        url: item.src,
        filename: fileNameFrom(item.src),
        referer: (view.status && view.status.tab && view.status.tab.url) || "",
      },
    });
    if (result && !result.error) {
      sent += 1;
    }
  }
  toast(t("sentCount", "{n} sent").replace("{n}", String(sent)),
    sent === 0);
  view.imgSelected.clear();
  renderImages();
}

async function sendSelectedResources() {
  const ids = [...view.resSelected];
  if (!ids.length) {
    toast(t("nothingSelected", "Nothing selected"), true);
    return;
  }
  const result = await send({ type: "resources:send-all", ids: ids });
  const added = Number(result && result.added) || 0;
  toast(t("sentCount", "{n} sent").replace("{n}", String(added)),
    added === 0);
  view.resSelected.clear();
  await refresh();
}

async function deepSearch() {
  $("advHint").textContent = t("working", "Working…");
  const result = await send({ type: "deep:search" });
  const items = (result && result.items) || [];
  if (items.length) {
    await send({ type: "oldownl:media", items: items });
    await send({ type: "resources:merge" });
  }
  $("advHint").textContent = t("deepFound", "{n} link(s) found")
    .replace("{n}", String(items.length));
  await refresh();
}

/* Ask the worker to pick the best form of this page's media — a single file, a
 * master playlist, or a video/audio pair the app merges — and hand it over. */
async function smartDownload() {
  $("advHint").textContent = t("working", "Working…");
  const result = await send({ type: "media:resolve", send: true });
  if (!result || result.error || result.kind === "none") {
    $("advHint").textContent = t("noMedia", "No playable media on this page");
    toast(t("noMedia", "No playable media on this page"), true);
    return;
  }
  const label = result.kind === "merge"
    ? t("resolvedMerge", "video + audio")
    : result.kind === "stream"
      ? t("resolvedStream", "stream")
      : t("resolvedSingle", "file");
  $("advHint").textContent = t("resolved", "Sent: {what}").replace("{what}", label);
  toast(t("sent", "Sent"));
  await refresh();
}

async function downloadAllMedia() {
  if (!view.media.length) {
    toast(t("noMedia", "No playable media on this page"), true);
    return;
  }
  let sent = 0;
  for (const item of view.media) {
    if (!item.src || item.src.startsWith("blob:")) {
      continue;
    }
    const result = await send({
      type: "task:create",
      payload: {
        url: item.src,
        filename: fileNameFrom(item.src),
        referer: (view.status && view.status.tab && view.status.tab.url) || "",
        resolved: true,
        start: true,
      },
    });
    if (result && !result.error) {
      sent += 1;
    }
  }
  toast(t("sentCount", "{n} sent").replace("{n}", String(sent)), sent === 0);
  await refresh();
}

async function applySetting(patch) {
  const result = await send({ type: "settings:set", patch: patch });
  if (result && result.settings) {
    if (view.status) {
      view.status.settings = result.settings;
    }
    applyTheme(String(result.settings.themePreference || "system"));
  }
  if (result && result.error) {
    toast(t("failed", "Failed"), true);
  }
}

/* ----------------------------------------------------------------- wiring */

function switchTab(name) {
  view.tab = name;
  for (const tab of document.querySelectorAll(".tab")) {
    tab.classList.toggle("active", tab.dataset.tab === name);
    tab.setAttribute("aria-selected", tab.dataset.tab === name ? "true" : "false");
  }
  for (const panel of document.querySelectorAll(".panel")) {
    panel.classList.toggle("active", panel.id === `panel-${name}`);
  }
  render();
  if (name === "images" && !view.images.length) {
    scanImages();
  }
  if (name === "advanced") {
    refreshMedia();
    runPageInfo();
  }
  if (name === "resources") {
    loadResources();
  }
}

async function loadResources() {
  const result = await send({ type: "resources:list" });
  view.resources = (result && result.resources) || view.resources;
  renderResources();
}

function wire() {
  for (const tab of document.querySelectorAll(".tab")) {
    tab.addEventListener("click", () => switchTab(tab.dataset.tab));
  }

  $("openConsole").addEventListener("click", () => send({ type: "app:open" }));

  $("pairForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    const code = $("pairCode").value.trim();
    if (!code) {
      return;
    }
    const result = await send({ type: "pair", code: code });
    if (result && result.error) {
      $("pairError").textContent = result.error === "bad_code"
        ? t("badCode", "Wrong code")
        : t("failed", "Failed");
      return;
    }
    $("pairError").textContent = "";
    $("pairCode").value = "";
    await refresh();
  });

  $("addForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    const url = $("addUrl").value.trim();
    if (!/^https?:\/\//i.test(url)) {
      toast(t("badUrl", "Enter an http(s) link"), true);
      return;
    }
    const result = await send({
      type: "task:create",
      payload: { url: url, filename: fileNameFrom(url), resolved: false, start: true },
    });
    if (result && result.error) {
      toast(String(result.error), true);
      return;
    }
    $("addUrl").value = "";
    await refresh();
  });

  $("taskFilter").addEventListener("change", () => {
    view.taskFilter = $("taskFilter").value;
    renderTasks();
  });
  $("tasksRefresh").addEventListener("click", () => refresh());

  $("resFilter").addEventListener("input", () => {
    view.resQuery = $("resFilter").value;
    renderResources();
  });
  $("resKind").addEventListener("change", () => {
    view.resFilter = $("resKind").value;
    renderResources();
  });
  $("resAll").addEventListener("change", () => {
    if ($("resAll").checked) {
      for (const item of view.resources) {
        view.resSelected.add(item.id);
      }
    } else {
      view.resSelected.clear();
    }
    renderResources();
  });
  $("resSend").addEventListener("click", () => sendSelectedResources());
  $("resMerge").addEventListener("click", async () => {
    const result = await send({ type: "resources:merge" });
    toast(t("merged", "{n} merged").replace("{n}", String((result && result.count) || 0)));
    await loadResources();
  });
  $("resClear").addEventListener("click", async () => {
    await send({ type: "resources:clear" });
    view.resources = [];
    view.resSelected.clear();
    renderResources();
  });

  $("imgMin").addEventListener("change", () => {
    view.imgMin = Number($("imgMin").value) || 0;
    scanImages();
  });
  $("imgScan").addEventListener("click", () => scanImages());
  $("imgSend").addEventListener("click", () => sendSelectedImages());

  for (const button of document.querySelectorAll("[data-media]")) {
    button.addEventListener("click", () => mediaAction(button.dataset.media));
  }
  $("mediaSeek").addEventListener("change", () => {
    const duration = Number(view.mediaState.duration) || 0;
    const ratio = (Number($("mediaSeek").value) || 0) / 1000;
    mediaAction("set_time", ratio * duration);
  });
  $("mediaVolume").addEventListener("change", () => {
    mediaAction("set_volume", (Number($("mediaVolume").value) || 0) / 100);
  });
  $("mediaSpeed").addEventListener("change", () => {
    mediaAction("set_speed", Number($("mediaSpeed").value) || 1);
  });

  $("advDeep").addEventListener("click", () => deepSearch());
  $("advPageInfo").addEventListener("click", () => runPageInfo());
  $("advMediaAll").addEventListener("click", () => downloadAllMedia());
  $("advResolve").addEventListener("click", () => smartDownload());

  $("setProbe").addEventListener("click", async () => {
    await send({ type: "probe" });
    await refresh();
    toast(t("reconnected", "Reconnected"));
  });
  $("setUnpair").addEventListener("click", async () => {
    await send({ type: "unpair" });
    await refresh();
  });
  $("setIntercept").addEventListener("change", async () => {
    await send({ type: "intercept:set", value: $("setIntercept").checked });
    await refresh();
  });
  $("setMinSize").addEventListener("change", () => {
    applySetting({ minTakeSizeKB: Number($("setMinSize").value) || 0 });
  });
  $("setUnknownSize").addEventListener("change", () => {
    applySetting({ takeUnknownSize: $("setUnknownSize").checked });
  });
  $("setSkipExt").addEventListener("change", () => {
    applySetting({ skipExtensions: $("setSkipExt").value });
  });
  $("setSkipDomains").addEventListener("change", () => {
    applySetting({ skipDomains: $("setSkipDomains").value });
  });
  $("setOpenPopup").addEventListener("change", () => {
    applySetting({ openPopupOnSent: $("setOpenPopup").checked });
  });
  $("setTheme").addEventListener("change", () => {
    const theme = $("setTheme").value;
    applyTheme(theme);
    applySetting({ themePreference: theme });
  });
  $("setMerge").addEventListener("click", () => $("resMerge").click());
  $("setClearCaps").addEventListener("click", async () => {
    await send({ type: "captures:clear" });
    await send({ type: "resources:clear" });
    view.resources = [];
    view.resSelected.clear();
    view.images = [];
    view.imgSelected.clear();
    toast(t("cleared", "Cleared"));
    await refresh();
  });

  window.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      window.close();
    }
  });
}

/* ------------------------------------------------------------------- boot */

async function boot() {
  localise();
  wire();
  await refresh();
  // The background worker subscribes to the bridge's WebSocket and repaints on
  // every pushed frame; this is the fast path. The timer below is the fallback
  // for when the socket is down (app closed, worker just woke up).
  try {
    chrome.runtime.onMessage.addListener((message) => {
      if (message && message.type === "state:push") {
        refresh();
      }
    });
  } catch (_err) {
    // No runtime (a harness page) — the timer alone is enough.
  }
  // 1 s, not 3: the meter ticks at 1 Hz, so a 3 s poll skips two of every
  // three samples and the number visibly jumps between unrelated moments.
  window.setInterval(refresh, 1000);
}

document.addEventListener("DOMContentLoaded", boot);
