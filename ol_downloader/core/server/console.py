"""The web console served at ``/`` by :mod:`ol_downloader.core.server.bridge`.

One self-contained HTML document: inline CSS, inline JS, no fetches for
assets. That is a packaging decision as much as a design one — PyInstaller
has no data-file plumbing to get wrong (the same reasoning that made
:mod:`ol_downloader.translations` a Python module rather than a folder of
``.po`` files), the console loads on the first request even from a onefile
exe, and the extension can treat ``GET /`` as a liveness probe.

Everything the console knows arrives over ``/api/v1/ws``; there is no second
data path to keep in sync.
"""

from __future__ import annotations

__all__ = ["CONSOLE_HTML"]

CONSOLE_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>Multi-Function Downloader</title>
<style>
:root{
  --bg:#f6f7f9; --panel:#fff; --line:#e2e5ea; --text:#1b1f27; --muted:#6b7280;
  --accent:#2563eb; --accent-fg:#fff; --ok:#16a34a; --warn:#d97706; --bad:#dc2626;
}
@media (prefers-color-scheme:dark){
  :root{ --bg:#0f1115; --panel:#161a21; --line:#262b34; --text:#e6e8ec;
         --muted:#9aa3b2; --accent:#4f8cff; --accent-fg:#08111f; }
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);
  font:14px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",sans-serif}
header{display:flex;align-items:center;gap:16px;padding:14px 20px;
  background:var(--panel);border-bottom:1px solid var(--line);position:sticky;top:0;z-index:5}
h1{font-size:15px;margin:0;font-weight:650;letter-spacing:.2px}
.sp{flex:1}
.meter{font-variant-numeric:tabular-nums;color:var(--muted);font-size:13px}
.meter b{color:var(--text);font-weight:600}
main{max-width:1100px;margin:0 auto;padding:20px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;
  padding:16px;margin-bottom:16px}
.card h2{font-size:12px;text-transform:uppercase;letter-spacing:.08em;
  color:var(--muted);margin:0 0 12px;font-weight:600}
.row{display:flex;gap:8px;flex-wrap:wrap}
input[type=text],input[type=password]{flex:1;min-width:180px;padding:9px 11px;
  border:1px solid var(--line);border-radius:8px;background:var(--bg);
  color:var(--text);font:inherit;outline:none}
input:focus{border-color:var(--accent)}
button{padding:9px 14px;border:1px solid var(--line);border-radius:8px;
  background:var(--panel);color:var(--text);font:inherit;cursor:pointer}
button:hover{border-color:var(--accent)}
button.primary{background:var(--accent);border-color:var(--accent);color:var(--accent-fg)}
button.ghost{border-color:transparent;background:transparent;color:var(--muted)}
button.ghost:hover{color:var(--text);border-color:var(--line)}
table{width:100%;border-collapse:collapse}
th{text-align:left;font-size:11px;text-transform:uppercase;letter-spacing:.07em;
  color:var(--muted);font-weight:600;padding:0 8px 8px}
td{padding:9px 8px;border-top:1px solid var(--line);vertical-align:middle}
td.name{max-width:340px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
td.num{font-variant-numeric:tabular-nums;white-space:nowrap;color:var(--muted)}
.bar{height:6px;border-radius:3px;background:var(--line);overflow:hidden;min-width:90px}
.bar i{display:block;height:100%;background:var(--accent);transition:width .25s}
.tag{display:inline-block;padding:1px 7px;border-radius:999px;font-size:11px;
  border:1px solid var(--line);color:var(--muted)}
.tag.RUNNING{color:var(--accent);border-color:var(--accent)}
.tag.COMPLETED{color:var(--ok);border-color:var(--ok)}
.tag.FAILED{color:var(--bad);border-color:var(--bad)}
.tag.PAUSED{color:var(--warn);border-color:var(--warn)}
.actions{display:flex;gap:4px;justify-content:flex-end}
.acts button{padding:4px 8px;font-size:12px}
#empty{color:var(--muted);text-align:center;padding:24px 0}
#toast{position:fixed;left:50%;bottom:24px;transform:translateX(-50%);
  background:var(--text);color:var(--bg);padding:10px 16px;border-radius:8px;
  opacity:0;pointer-events:none;transition:opacity .2s;z-index:20}
#toast.on{opacity:1}
#auth{position:fixed;inset:0;background:var(--bg);display:none;
  align-items:center;justify-content:center;z-index:30}
#auth .card{width:min(420px,92vw)}
.hint{color:var(--muted);font-size:12.5px;margin-top:8px}
.err{color:var(--bad);font-size:12.5px;margin-top:8px;min-height:1em}
code{background:var(--bg);border:1px solid var(--line);border-radius:4px;
  padding:1px 5px;font-size:12px}
.preview{margin-top:10px;font-size:13px;color:var(--muted);display:none}
.preview.on{display:block}
</style>
</head>
<body>
<header>
  <h1>Multi-Function Downloader</h1>
  <span class="tag" id="conn">connecting</span>
  <span class="sp"></span>
  <span class="meter">speed <b id="speed">–</b></span>
  <span class="meter">queue <b id="queue">–</b></span>
  <span class="meter">v<b id="ver">–</b></span>
</header>

<main>
  <div class="card">
    <h2>Add download</h2>
    <div class="row">
      <input type="text" id="url" placeholder="https://example.com/file.zip" spellcheck="false">
      <input type="text" id="fname" placeholder="file name (optional)" spellcheck="false" style="flex:0 1 220px">
      <button class="primary" id="add">Add</button>
    </div>
    <div class="preview" id="preview"></div>
    <div class="err" id="adderr"></div>
    <div class="hint">Press <code>Enter</code> to add. The URL is parsed first so the
      shown name matches what lands on disk.</div>
  </div>

  <div class="card">
    <h2>Tasks</h2>
    <table>
      <thead><tr>
        <th>Name</th><th>Status</th><th style="width:140px">Progress</th>
        <th class="num">Size</th><th class="num">Speed</th><th></th>
      </tr></thead>
      <tbody id="tasks"></tbody>
    </table>
    <div id="empty">No tasks yet.</div>
  </div>

  <div class="card">
    <h2>Captured by the extension</h2>
    <table>
      <thead><tr><th>Resource</th><th>Page</th><th class="num">Size</th><th></th></tr></thead>
      <tbody id="caps"></tbody>
    </table>
    <div id="capempty" class="hint">Nothing captured yet. Load the Multi-Function Downloader
      extension and browse; detected media shows up here.</div>
  </div>
</main>

<div id="auth">
  <div class="card">
    <h2>Pair with Multi-Function Downloader</h2>
    <div class="hint" id="authtext">
      Open Multi-Function Downloader → Settings → Browser, then enter the six digit code.
    </div>
    <div class="row" style="margin-top:12px">
      <input type="text" id="code" inputmode="numeric" maxlength="6" placeholder="123456">
      <button class="primary" id="connect">Connect</button>
    </div>
    <div class="err" id="autherr"></div>
  </div>
</div>

<div id="toast"></div>

<script>
"use strict";
(function () {
  const $ = (id) => document.getElementById(id);
  let token = "";
  let ws = null;
  let retry = 0;

  // --- helpers -------------------------------------------------------------
  const fmtBytes = (n) => {
    if (!n) return "--";
    const u = ["B", "KB", "MB", "GB", "TB"];
    let i = 0, v = Number(n);
    while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
    return (i ? v.toFixed(v < 10 ? 2 : 1) : v) + " " + u[i];
  };
  const esc = (s) => String(s == null ? "" : s)
    .replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;",
      '"': "&quot;", "'": "&#39;" }[c]));

  function toast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.add("on");
    clearTimeout(toast._t);
    toast._t = setTimeout(() => el.classList.remove("on"), 2200);
  }

  // --- token ---------------------------------------------------------------
  const hash = location.hash || "";
  const fromHash = (hash.match(/token=([^&]+)/) || [])[1];
  if (fromHash) {
    token = decodeURIComponent(fromHash);
    try { localStorage.setItem("oldl.token", token); } catch (e) {}
    history.replaceState(null, "", location.pathname + location.search);
  } else {
    try { token = localStorage.getItem("oldl.token") || ""; } catch (e) {}
  }

  async function api(path, opts) {
    opts = opts || {};
    opts.headers = Object.assign({}, opts.headers);
    if (token) opts.headers["X-OL-Token"] = token;
    if (opts.body && !opts.headers["Content-Type"]) {
      opts.headers["Content-Type"] = "application/json";
    }
    const res = await fetch(path, opts);
    if (res.status === 401) { showAuth(""); throw new Error("unauthorized"); }
    const text = await res.text();
    let data = {};
    try { data = text ? JSON.parse(text) : {}; } catch (e) {}
    if (!res.ok) {
      const err = new Error(data.message || data.error || res.statusText);
      err.status = res.status;
      err.data = data;
      throw err;
    }
    return data;
  }

  function showAuth(msg) {
    $("auth").style.display = "flex";
    $("autherr").textContent = msg || "";
    $("code").focus();
  }
  function hideAuth() { $("auth").style.display = "none"; }

  async function pair() {
    const code = $("code").value.trim();
    if (!/^[0-9]{6}$/.test(code)) { $("autherr").textContent = "Enter the six digit code."; return; }
    try {
      const data = await fetch("/api/v1/pair", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ code: code })
      }).then((r) => r.json());
      if (!data.token) { $("autherr").textContent = data.error || "Wrong code"; return; }
      token = data.token;
      try { localStorage.setItem("oldl.token", token); } catch (e) {}
      hideAuth();
      openSocket();
      refresh();
    } catch (e) {
      $("autherr").textContent = "Could not pair: " + e.message;
    }
  }

  // --- websocket -----------------------------------------------------------
  function openSocket() {
    try { if (ws) ws.close(); } catch (e) {}
    const proto = location.protocol === "https:" ? "wss" : "ws";
    ws = new WebSocket(proto + "://" + location.host + "/api/v1/ws?token=" +
      encodeURIComponent(token));
    ws.onopen = () => { retry = 0; $("conn").textContent = "connected";
      $("conn").className = "tag COMPLETED"; };
    ws.onmessage = (ev) => {
      let msg; try { msg = JSON.parse(ev.data); } catch (e) { return; }
      if (msg.type === "state") render(msg.data);
    };
    ws.onclose = () => {
      $("conn").textContent = "reconnecting";
      $("conn").className = "tag PAUSED";
      const wait = Math.min(8000, 400 * Math.pow(2, retry++));
      setTimeout(() => { if (token) openSocket(); }, wait);
    };
    ws.onerror = () => { try { ws.close(); } catch (e) {} };
  }

  // --- render --------------------------------------------------------------
  let current = { tasks: [], captures: [] };

  function render(state) {
    current = state;
    $("ver").textContent = state.version || "?";
    $("speed").textContent = fmtBytes(state.speed) + "/s";
    const q = state.queue || {};
    $("queue").textContent = (q.running || 0) + " / " + (q.max || 0);

    const rows = (state.tasks || []).map((t) => {
      const pct = Math.max(0, Math.min(100, Number(t.progress) || 0));
      const err = t.error ? '<div class="hint" style="color:var(--bad)">' + esc(t.error) + "</div>" : "";
      return "<tr>" +
        '<td class="name" title="' + esc(t.name) + '">' + esc(t.name) +
          (t.url ? '<div class="hint" title="' + esc(t.url) + '">' + esc(t.url) + "</div>" : "") + err + "</td>" +
        '<td><span class="tag ' + esc(t.status) + '">' + esc(t.status) + "</span></td>" +
        '<td><div class="bar"><i style="width:' + pct.toFixed(1) + '%"></i></div>' +
          '<span class="num">' + pct.toFixed(1) + "%</span></td>" +
        '<td class="num">' + fmtBytes(t.received) + (t.size ? " / " + fmtBytes(t.size) : "") + "</td>" +
        '<td class="num">' + (t.status === "RUNNING" ? fmtBytes(t.speed) + "/s" : "–") + "</td>" +
        '<td><div class="acts actions">' + actionButtons(t) + "</div></td>" +
        "</tr>";
    }).join("");
    $("tasks").innerHTML = rows;
    $("empty").style.display = (state.tasks || []).length ? "none" : "block";

    const caps = (state.captures || []).slice().reverse().map((c) =>
      "<tr>" +
        '<td class="name" title="' + esc(c.url) + '">' + esc(c.title || c.url) + "</td>" +
        '<td class="name hint" title="' + esc(c.page_url) + '">' + esc(host(c.page_url)) + "</td>" +
        '<td class="num">' + (c.size ? fmtBytes(c.size) : "--") + "</td>" +
        '<td><div class="acts actions"><button data-capture="' + esc(c.url) + '">Download</button></div></td>' +
      "</tr>"
    ).join("");
    $("caps").innerHTML = caps;
    $("capempty").style.display = (state.captures || []).length ? "none" : "block";
  }

  function host(u) { try { return new URL(u).host; } catch (e) { return u || ""; } }

  function actionButtons(t) {
    const id = esc(t.id);
    const out = [];
    if (t.status === "RUNNING") out.push('<button data-act="pause" data-id="' + id + '">Pause</button>');
    else if (t.status === "PAUSED" || t.status === "WAITING")
      out.push('<button data-act="start" data-id="' + id + '">Resume</button>');
    if (t.status === "FAILED")
      out.push('<button data-act="start" data-id="' + id + '">Retry</button>');
    if (t.status === "COMPLETED")
      out.push('<button data-act="open_folder" data-id="' + id + '">Folder</button>');
    out.push('<button class="ghost" data-act="redownload" data-id="' + id + '">Again</button>');
    out.push('<button class="ghost" data-act="remove" data-id="' + id + '">Remove</button>');
    return out.join("");
  }

  // --- actions -------------------------------------------------------------
  async function action(act, id) {
    try {
      await api("/api/v1/tasks/" + encodeURIComponent(id) + "/action", {
        method: "POST", body: JSON.stringify({ action: act })
      });
      refresh();
    } catch (e) {
      if (e.status !== 401) toast("Failed: " + e.message);
    }
  }

  async function addTask(url, name) {
    $("adderr").textContent = "";
    if (!/^https?:\\/\\//i.test(url)) {
      $("adderr").textContent = "Enter an http:// or https:// URL.";
      return;
    }
    try {
      const res = await api("/api/v1/tasks", {
        method: "POST",
        body: JSON.stringify({ url: url, filename: name || "" })
      });
      toast("Added " + (res.name || url));
      $("url").value = ""; $("fname").value = ""; $("preview").classList.remove("on");
      refresh();
    } catch (e) {
      if (e.status !== 401) $("adderr").textContent = e.message;
    }
  }

  async function preview(url) {
    if (!/^https?:\\/\\//i.test(url)) { $("preview").classList.remove("on"); return; }
    try {
      const info = await api("/api/v1/parse", {
        method: "POST", body: JSON.stringify({ url: url })
      });
      const el = $("preview");
      if (info.found) {
        el.textContent = (info.title || "Untitled") + " · " +
          (info.formats || []).length + " format(s) · " +
          (info.format_labels || []).slice(0, 3).join(" | ");
        el.classList.add("on");
      } else {
        el.textContent = "No media detected on that page — the URL will be downloaded as a file.";
        el.classList.add("on");
      }
    } catch (e) { /* preview is best effort */ }
  }

  async function refresh() {
    try {
      const state = await api("/api/v1/state");
      render(state);
    } catch (e) {
      if (e.status !== 401) $("conn").textContent = "offline";
    }
  }

  // --- wiring --------------------------------------------------------------
  document.addEventListener("click", (ev) => {
    const b = ev.target.closest("button");
    if (!b) return;
    if (b.id === "add") { addTask($("url").value.trim(), $("fname").value.trim()); return; }
    if (b.id === "connect") { pair(); return; }
    if (b.dataset.act && b.dataset.id) { action(b.dataset.act, b.dataset.id); return; }
    if (b.dataset.capture) { addTask(b.dataset.capture, ""); return; }
  });

  $("url").addEventListener("keydown", (e) => {
    if (e.key === "Enter") addTask($("url").value.trim(), $("fname").value.trim());
  });
  $("code").addEventListener("keydown", (e) => { if (e.key === "Enter") pair(); });
  let previewTimer = 0;
  $("url").addEventListener("input", () => {
    clearTimeout(previewTimer);
    previewTimer = setTimeout(() => preview($("url").value.trim()), 500);
  });

  async function boot() {
    try {
      const ping = await fetch("/api/v1/ping").then((r) => r.json());
      $("ver").textContent = ping.version || "?";
    } catch (e) {
      $("conn").textContent = "offline";
      $("conn").className = "tag FAILED";
      return;
    }
    if (!token) { showAuth(); return; }
    // Validate the stored token before opening a socket that will just close.
    try { await api("/api/v1/state"); hideAuth(); openSocket(); refresh(); }
    catch (e) { if (e.status === 401) { token = ""; showAuth("Stored code is stale."); } }
  }

  boot();
  setInterval(() => { if (token && (!ws || ws.readyState !== 1)) return; }, 5000);
})();
</script>
</body>
</html>
"""
