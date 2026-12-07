/* OLdownloader content script — what the page is actually showing.
 *
 * Runs at document_start in every http(s) frame. It never injects into the
 * page's own world: everything here reads the DOM and the shared
 * PerformanceTimeline, both of which the isolated world can see without
 * executing the site's JavaScript.
 *
 * Sources, in descending order of reliability:
 *   1. <video>/<audio> and their <source> children — the URL a user is
 *      looking at right now, which is the one they want;
 *   2. resource timing — everything the page has already fetched, catching
 *      media created by scripts we cannot see;
 *   3. the MutationObserver — media that appears after this script ran
 *      (single-page apps replacing the player without a navigation).
 *
 * It also exposes a small media-control surface (play/pause/seek/volume/
 * speed/PiP/fullscreen/screenshot) so the popup can drive the <video> the
 * user is actually watching, and an image scan for the Images tab.
 *
 * Findings are batched and deduplicated here, then handed to the background
 * worker, which owns storage, the loopback socket and the rate limits.
 */

"use strict";

(function () {
  if (window.__oldownlInstalled) {
    return;
  }
  window.__oldownlInstalled = true;

  const MEDIA_EXT = /\.(mp4|m4v|mkv|webm|mov|flv|avi|3gp|ts|m3u8|mpd|mp3|m4a|flac|wav|ogg|opus|aac)([?#].*)?$/i;
  const ANY_EXT = /\.(mp4|m4v|mkv|webm|mov|flv|avi|3gp|ts|m3u8|mpd|mp3|m4a|flac|wav|ogg|opus|aac|jpg|jpeg|png|gif|webp|avif|svg|pdf|zip|rar|7z|gz|tar|iso|apk|exe|msi|dmg|epub|mobi|doc|docx|xls|xlsx|ppt|pptx|txt)([?#].*)?$/i;
  const IMAGE_EXT = /\.(png|jpe?g|gif|webp|avif|svg|bmp|ico|heic|tiff?)([?#].*)?$/i;

  /** url -> entry; survives the debounce window so a re-scan is free. */
  const seen = new Map();
  let queue = [];
  let timer = 0;

  function absUrl(value) {
    if (!value || typeof value !== "string") {
      return "";
    }
    const raw = value.trim();
    if (!raw || raw.indexOf("blob:") === 0 || raw.indexOf("data:") === 0) {
      // blob: URLs are per-document and already expired by the time the app
      // would fetch them; data: URLs would be tens of megabytes of JSON.
      return "";
    }
    try {
      return new URL(raw, document.baseURI).toString();
    } catch (_err) {
      return "";
    }
  }

  function enqueue(url, kind) {
    const clean = absUrl(url);
    if (!clean || seen.has(clean)) {
      return;
    }
    const entry = {
      url: clean,
      title: document.title || "",
      page_url: location.href,
      kind: kind || "media",
      size: 0,
    };
    seen.set(clean, entry);
    queue.push(entry);
    if (!timer) {
      timer = setTimeout(flush, 700);
    }
  }

  function flush() {
    timer = 0;
    if (!queue.length) {
      return;
    }
    const items = queue;
    queue = [];
    try {
      chrome.runtime.sendMessage({ type: "oldownl:media", items: items }, () => {
        void chrome.runtime.lastError; // receiver may be asleep; not an error
      });
    } catch (_err) {
      // Extension reloaded or page torn down: drop, the next scan recovers.
    }
  }

  // -- media elements ------------------------------------------------------- //

  function mediaNodes() {
    const out = [];
    for (const node of document.querySelectorAll("video, audio")) {
      out.push(node);
    }
    return out;
  }

  function mediaLabel(node, index) {
    const src = node.currentSrc || node.src || "";
    let name = "";
    try {
      const path = new URL(src).pathname;
      name = decodeURIComponent(path.split("/").filter(Boolean).pop() || "");
    } catch (_err) {
      name = src.slice(-60);
    }
    if (!name) {
      name = "media-" + (index + 1);
    }
    const kind = node.tagName === "AUDIO" ? "audio" : "video";
    const dims = node.videoWidth && node.videoHeight
      ? " · " + node.videoWidth + "×" + node.videoHeight
      : "";
    return { label: name.slice(0, 64), kind: kind, dims: dims };
  }

  function scanElements(root) {
    const scope = root || document;
    const nodes = [];
    if (scope.querySelectorAll) {
      const found = scope.querySelectorAll("video, audio, source, embed[type*='video'], embed[type*='audio']");
      for (const node of found) {
        nodes.push(node);
      }
      if (scope.tagName && /^(VIDEO|AUDIO)$/.test(scope.tagName)) {
        nodes.push(scope);
      }
    }
    for (const node of nodes) {
      if (node.currentSrc) {
        enqueue(node.currentSrc, "element");
      }
      if (node.src) {
        enqueue(node.src, "element");
      }
      if (node.data) {
        enqueue(node.data, "element");
      }
    }
  }

  // -- resource timing ------------------------------------------------------ //

  function scanPerformance() {
    let entries;
    try {
      entries = performance.getEntriesByType("resource");
    } catch (_err) {
      return;
    }
    for (const entry of entries) {
      if (entry && entry.name && MEDIA_EXT.test(entry.name)) {
        enqueue(entry.name, "performance");
      }
    }
    const nav = performance.getEntriesByType("navigation")[0];
    if (nav && MEDIA_EXT.test(nav.name || "")) {
      enqueue(nav.name, "performance");
    }
  }

  // -- mutations ------------------------------------------------------------ //

  function observe() {
    if (typeof MutationObserver !== "function") {
      return;
    }
    const observer = new MutationObserver((mutations) => {
      let interesting = false;
      for (const mutation of mutations) {
        if (mutation.type === "attributes") {
          interesting = true;
          break;
        }
        for (const node of mutation.addedNodes) {
          if (node.nodeType === 1) {
            interesting = true;
            break;
          }
        }
        if (interesting) {
          break;
        }
      }
      if (interesting) {
        scanElements(document);
        scanPerformance();
      }
    });
    observer.observe(document.documentElement || document, {
      subtree: true,
      childList: true,
      attributes: true,
      attributeFilter: ["src", "data", "currentSrc"],
    });
  }

  // -- media control -------------------------------------------------------- //

  function currentMedia(index) {
    const nodes = mediaNodes();
    if (!nodes.length) {
      return null;
    }
    const i = Number.isInteger(index) && index >= 0 && index < nodes.length ? index : 0;
    return nodes[i];
  }

  function mediaState(node) {
    if (!node) {
      return { available: false };
    }
    const duration = Number(node.duration);
    const current = Number(node.currentTime);
    return {
      available: true,
      currentTime: Number.isFinite(current) ? current : 0,
      duration: Number.isFinite(duration) ? duration : 0,
      progress: Number.isFinite(duration) && duration > 0 ? current / duration : 0,
      volume: Number(node.volume),
      isPaused: Boolean(node.paused),
      shouldLoop: Boolean(node.loop),
      isMuted: Boolean(node.muted),
      speed: Number(node.playbackRate) || 1,
      src: node.currentSrc || node.src || "",
      poster: node.poster || "",
      width: node.videoWidth || 0,
      height: node.videoHeight || 0,
    };
  }

  async function applyMediaAction(node, action, value) {
    if (!node) {
      throw new Error("no_media");
    }
    switch (action) {
      case "toggle_play":
        if (node.paused) {
          await node.play();
        } else {
          node.pause();
        }
        break;
      case "set_time":
        node.currentTime = Math.max(0, Number(value) || 0);
        break;
      case "set_volume":
        node.volume = Math.min(1, Math.max(0, Number(value)));
        node.muted = false;
        break;
      case "set_speed":
        node.playbackRate = Math.min(4, Math.max(0.25, Number(value) || 1));
        break;
      case "toggle_loop":
        node.loop = !node.loop;
        break;
      case "toggle_muted":
        node.muted = !node.muted;
        break;
      case "pip":
        if (document.pictureInPictureElement) {
          await document.exitPictureInPicture();
        } else if (typeof node.requestPictureInPicture === "function") {
          await node.requestPictureInPicture();
        }
        break;
      case "fullscreen":
        if (document.fullscreenElement) {
          await document.exitFullscreen();
        } else {
          await (node.requestFullscreen ? node.requestFullscreen() : Promise.resolve());
        }
        break;
      case "screenshot":
        return screenshot(node);
      default:
        throw new Error("unknown_action");
    }
    return null;
  }

  /** Grab the current video frame as a PNG data URL (no page script needed). */
  function screenshot(node) {
    if (!node || node.tagName !== "VIDEO" || !node.videoWidth) {
      throw new Error("no_frame");
    }
    const canvas = document.createElement("canvas");
    canvas.width = node.videoWidth;
    canvas.height = node.videoHeight;
    canvas.getContext("2d").drawImage(node, 0, 0, canvas.width, canvas.height);
    return canvas.toDataURL("image/png");
  }

  // -- deep search ---------------------------------------------------------- //

  /** Everything the page has fetched or referenced, not just media. Used by
   *  the Advanced tab's "deep search" toggle. */
  function deepSearch() {
    const found = new Map();
    const add = (url, kind) => {
      const clean = absUrl(url);
      if (!clean) {
        return;
      }
      if (!found.has(clean)) {
        found.set(clean, {
          url: clean,
          title: document.title || "",
          page_url: location.href,
          kind: kind || "resource",
          size: 0,
        });
      }
    };
    try {
      for (const entry of performance.getEntriesByType("resource")) {
        if (entry && entry.name) {
          add(entry.name, ANY_EXT.test(entry.name) ? "resource" : "other");
        }
      }
    } catch (_err) {
      /* ignore */
    }
    for (const node of document.querySelectorAll("a[href], img[src], video[src], audio[src], source[src], iframe[src], link[href]")) {
      const url = node.href || node.src || "";
      if (url) {
        add(url, node.tagName === "IMG" ? "image" : "resource");
      }
    }
    for (const node of mediaNodes()) {
      add(node.currentSrc || node.src, "media");
    }
    return Array.from(found.values());
  }

  // -- images --------------------------------------------------------------- //

  function scanImages() {
    const seenSrc = new Set();
    const results = [];
    const add = (src, w, h, alt) => {
      const clean = absUrl(src);
      if (!clean || seenSrc.has(clean)) {
        return;
      }
      seenSrc.add(clean);
      results.push({ src: clean, width: w || 0, height: h || 0, alt: alt || "" });
    };

    for (const img of document.querySelectorAll("img")) {
      add(img.currentSrc || img.src, img.naturalWidth, img.naturalHeight, img.alt);
    }
    for (const node of document.querySelectorAll("picture source[srcset]")) {
      const first = String(node.getAttribute("srcset") || "").split(",")[0].trim().split(" ")[0];
      add(first, 0, 0, "");
    }
    // CSS backgrounds, including pseudo elements.
    const bgUrlRe = /url\(\s*['"]?\s*(\S+?)\s*['"]?\s*\)/i;
    for (const el of document.querySelectorAll("*")) {
      for (const pseudo of [null, "::before", "::after"]) {
        let bg = "";
        try {
          bg = getComputedStyle(el, pseudo).getPropertyValue("background-image");
        } catch (_err) {
          continue;
        }
        if (!bg || bg === "none") {
          continue;
        }
        const match = bgUrlRe.exec(bg);
        if (match && match[1]) {
          add(match[1], 0, 0, "");
        }
      }
    }
    // Inline HTML may carry image URLs that never became <img> nodes.
    const html = document.documentElement.outerHTML;
    const urlRe = /https?:\/\/[-a-zA-Z0-9@:%._+~#=]{2,256}\.[a-z]{2,6}\b[-a-zA-Z0-9@:%_+.~#?&/=]*/gi;
    const urls = html.match(urlRe);
    if (urls) {
      for (const raw of new Set(urls)) {
        const cleaned = raw.replace(/&(quot|lt|gt|amp);?$/i, "");
        if (IMAGE_EXT.test(cleaned)) {
          add(cleaned, 0, 0, "");
        }
      }
    }
    return results;
  }

  // -- messages ------------------------------------------------------------- //

  chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
    if (!message || typeof message.type !== "string") {
      return false;
    }
    try {
      switch (message.type) {
        case "oldownl:scan":
          scanElements(document);
          scanPerformance();
          flush();
          sendResponse({ items: Array.from(seen.values()) });
          return false;

        case "oldownl:media-list": {
          const nodes = mediaNodes();
          const items = nodes.map((node, index) => {
            const info = mediaLabel(node, index);
            const state = mediaState(node);
            return {
              index: index,
              label: info.label,
              kind: info.kind,
              dims: info.dims,
              src: state.src || "",
              duration: state.duration || 0,
              width: state.width || 0,
              height: state.height || 0,
            };
          });
          sendResponse({ items: items, count: items.length });
          return false;
        }

        case "oldownl:media-state": {
          const node = currentMedia(Number(message.index));
          sendResponse(mediaState(node));
          return false;
        }

        case "oldownl:media-action": {
          const node = currentMedia(Number(message.index));
          applyMediaAction(node, message.action, message.value)
            .then((extra) => sendResponse({ ok: true, extra: extra, state: mediaState(node) }))
            .catch((err) => sendResponse({ ok: false, error: String(err && err.message ? err.message : err), state: mediaState(node) }));
          return true; // async
        }

        case "oldownl:deep-search":
          sendResponse({ items: deepSearch() });
          return false;

        case "oldownl:images":
          sendResponse({ items: scanImages() });
          return false;

        case "oldownl:page-info":
          sendResponse({
            url: location.href,
            title: document.title || "",
            domain: location.hostname,
          });
          return false;

        case "oldownl:overlay-state":
          sendResponse({
            installed: true,
            media: mediaNodes().length,
          });
          return false;

        case "oldownl:feature":
          // The MAIN-world features keep their handles on `window`; the
          // messages are advisory, so a page that has navigated away is not
          // an error.
          window.postMessage({
            source: "oldownl-cmd",
            feature: message.feature,
            on: message.on !== false,
          }, "*");
          sendResponse({ ok: true });
          return false;

        default:
          return false;
      }
    } catch (err) {
      sendResponse({ error: String(err && err.message ? err.message : err) });
      return false;
    }
  });

  // -- MAIN-world relay ----------------------------------------------------- //

  // Advanced features run in the page's own world (they must see MediaSource
  // and RTCPeerConnection), and that world has no chrome.* APIs. They post
  // here; this isolated script is the only thing that can talk to the worker.
  window.addEventListener("message", (event) => {
    if (event.source !== window || !event.data || event.data.source !== "oldownl") {
      return;
    }
    const data = event.data;
    if (data.type === "stream") {
      chrome.runtime.sendMessage({
        type: "oldownl:capture",
        item: data.payload || {},
      }, () => void chrome.runtime.lastError);
      return;
    }
    chrome.runtime.sendMessage({
      type: "oldownl:feature-event",
      event: String(data.type || ""),
      payload: data.payload || {},
    }, () => void chrome.runtime.lastError);
  });

  function start() {
    scanElements(document);
    scanPerformance();
    observe();
    // Resource timing is filled in as the page keeps loading; one more pass
    // after load catches everything the initial scan raced past.
    window.addEventListener("load", () => {
      scanElements(document);
      scanPerformance();
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start, { once: true });
  } else {
    start();
  }
})();
