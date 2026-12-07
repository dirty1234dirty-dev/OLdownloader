/* Deep search — injected on demand into one tab (ISOLATED world).
 *
 * The normal content script reads media elements and resource timing. Some
 * pages keep the real URL one step further away: inside a JSON-LD block, a
 * data attribute, an inline <script> literal, a shadow root, or a same-origin
 * iframe. This walks those places once and reports what it finds, then stops.
 *
 * Same-origin iframes are the only frames it enters: a cross-origin frame is
 * not ours to read, and the browser would refuse anyway.
 */

(function () {
  if (window.__oldownlDeepSearch) {
    return;
  }
  window.__oldownlDeepSearch = true;

  const MEDIA = /\.(mp4|m4v|mkv|webm|mov|flv|avi|3gp|ts|m4s|m3u8|mpd|mp3|m4a|flac|wav|ogg|opus|aac)([?#].*)?$/i;
  const URL_IN_TEXT = /https?:\/\/[^\s"'<>\\)]+/gi;
  const MAX_RESULTS = 400;

  const found = new Map();

  function add(url, kind, note) {
    const value = String(url || "").replace(/\\\//g, "/").replace(/\\u0026/g, "&");
    if (!value || !/^https?:/i.test(value)) {
      return;
    }
    if (found.size >= MAX_RESULTS || found.has(value)) {
      return;
    }
    if (!MEDIA.test(value) && kind === "text") {
      return;
    }
    found.set(value, {
      url: value,
      kind: kind,
      title: String(note || document.title || ""),
      page_url: location.href,
    });
  }

  function walkText(text, kind) {
    const matches = String(text || "").match(URL_IN_TEXT);
    if (!matches) {
      return;
    }
    for (const match of matches) {
      add(match, kind, document.title);
    }
  }

  function walkScripts(root) {
    const scripts = root.querySelectorAll ? root.querySelectorAll("script") : [];
    for (const script of scripts) {
      const type = String(script.type || "").toLowerCase();
      if (type === "application/ld+json" || type === "application/json" || type === "") {
        walkText(script.textContent, type === "application/ld+json" ? "ldjson" : "script");
      }
    }
  }

  function walkAttributes(root) {
    const nodes = root.querySelectorAll ? root.querySelectorAll("*") : [];
    for (const node of nodes) {
      for (const attribute of node.attributes || []) {
        const name = String(attribute.name || "").toLowerCase();
        if (name === "src" || name === "href" || name === "poster" || name === "data-src" ||
            name === "data-url" || name === "data-video" || name === "data-file" ||
            name === "content") {
          add(attribute.value, "attribute", document.title);
        } else if (attribute.value && attribute.value.indexOf("http") >= 0) {
          walkText(attribute.value, "attribute");
        }
      }
    }
  }

  function walkShadow(root) {
    const nodes = root.querySelectorAll ? root.querySelectorAll("*") : [];
    for (const node of nodes) {
      if (node.shadowRoot) {
        walkShadow(node.shadowRoot);
        walkScripts(node.shadowRoot);
        walkAttributes(node.shadowRoot);
      }
    }
  }

  function walkFrames() {
    const frames = document.querySelectorAll("iframe");
    for (const frame of frames) {
      try {
        const doc = frame.contentDocument;
        if (!doc) {
          continue;
        }
        walkScripts(doc);
        walkAttributes(doc);
        const media = doc.querySelectorAll("video, audio, source");
        for (const node of media) {
          add(node.currentSrc || node.src, "iframe-media", document.title);
        }
      } catch (_err) {
        // Cross-origin: expected, and not an error worth reporting.
      }
    }
  }

  function run() {
    found.clear();
    walkScripts(document);
    walkAttributes(document);
    walkShadow(document);
    walkFrames();
    for (const node of document.querySelectorAll("video, audio, source")) {
      add(node.currentSrc || node.src, "media", document.title);
    }

    const items = Array.from(found.values());
    if (items.length) {
      chrome.runtime.sendMessage({ type: "oldownl:media", items: items }, () => {
        void chrome.runtime.lastError;
      });
    }
    return items;
  }

  run();
  window.__oldownlDeepSearchRun = run;
})();
