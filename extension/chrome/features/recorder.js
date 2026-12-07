/* Stream recorder — runs in the page's own world (MAIN).
 *
 * Why MAIN: MediaSource, ManagedMediaSource, RTCPeerConnection and the page's
 * own fetch/XHR live there. An isolated content script gets a different
 * `window`, so patching it would intercept nothing.
 *
 * What it does, and nothing more: it reports the URLs a page is actually
 * feeding its player. It never rewrites a response, never touches
 * MediaSource.prototype.appendBuffer's data, and every finding goes through
 * window.postMessage to the isolated content script, which is the only side
 * that can reach the service worker.
 *
 * Idempotent: the popup may inject this more than once per tab (toggle off/on,
 * navigation, worker restart), so the guard makes the second run a no-op.
 */

(function () {
  if (window.__oldownlRecorder) {
    return;
  }
  window.__oldownlRecorder = true;

  const STREAM_HINT = /\.(m3u8|mpd|ts|m4s|mp4|m4a|webm)([?#].*)?$/i;
  const seen = Object.create(null);
  let enabled = true;

  function report(url, kind, mime) {
    const value = String(url || "");
    if (!value || seen[value]) {
      return;
    }
    if (!/^https?:/i.test(value)) {
      return;
    }
    seen[value] = true;
    window.postMessage({
      source: "oldownl",
      type: "stream",
      payload: {
        url: value,
        kind: kind,
        mime: String(mime || ""),
        title: document.title || "",
      },
    }, "*");
  }

  function looksLikeStream(url, mime) {
    const type = String(mime || "").toLowerCase();
    if (type.indexOf("mpegurl") >= 0 || type.indexOf("dash+xml") >= 0) {
      return true;
    }
    return STREAM_HINT.test(String(url || ""));
  }

  // --- fetch ------------------------------------------------------------- //
  const originalFetch = window.fetch;
  if (typeof originalFetch === "function") {
    window.fetch = function (input, init) {
      const result = originalFetch.apply(this, arguments);
      if (enabled) {
        try {
          const url = typeof input === "string" ? input : (input && input.url) || "";
          if (looksLikeStream(url, "")) {
            report(url, "fetch", "");
          }
          result.then((response) => {
            if (!response || !enabled) {
              return;
            }
            const type = response.headers.get("content-type") || "";
            if (looksLikeStream(response.url, type)) {
              report(response.url, "fetch", type);
            }
          }).catch(() => undefined);
        } catch (_err) {
          // A non-string, non-Request input must not break the page's call.
        }
      }
      return result;
    };
  }

  // --- XHR --------------------------------------------------------------- //
  const xhrOpen = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function (method, url) {
    try {
      if (enabled && looksLikeStream(url, "")) {
        report(url, "xhr", "");
      }
    } catch (_err) {
      // Ignore: the page's own open() must always run.
    }
    return xhrOpen.apply(this, arguments);
  };

  // --- MediaSource ------------------------------------------------------- //
  function wrapMediaSource(ctor) {
    if (typeof ctor !== "function" || !ctor.prototype) {
      return;
    }
    const addSourceBuffer = ctor.prototype.addSourceBuffer;
    if (typeof addSourceBuffer !== "function" || addSourceBuffer.__oldownl) {
      return;
    }
    const wrapped = function (mime) {
      try {
        if (enabled) {
          report(location.href, "mediasource", String(mime || ""));
        }
      } catch (_err) {
        // Reporting is best-effort; source buffer creation must still work.
      }
      return addSourceBuffer.apply(this, arguments);
    };
    wrapped.__oldownl = true;
    ctor.prototype.addSourceBuffer = wrapped;
  }

  wrapMediaSource(window.MediaSource);
  wrapMediaSource(window.ManagedMediaSource);
  wrapMediaSource(window.WebKitMediaSource);

  // --- src assignment on <video>/<audio> --------------------------------- //
  try {
    const descriptor = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, "src");
    if (descriptor && typeof descriptor.set === "function" && !descriptor.set.__oldownl) {
      const originalSet = descriptor.set;
      const setter = function (value) {
        try {
          if (enabled && looksLikeStream(value, "")) {
            report(value, "src", "");
          }
        } catch (_err) {
          // Fall through to the original setter regardless.
        }
        return originalSet.call(this, value);
      };
      setter.__oldownl = true;
      Object.defineProperty(HTMLMediaElement.prototype, "src", {
        configurable: true,
        enumerable: descriptor.enumerable,
        get: descriptor.get,
        set: setter,
      });
    }
  } catch (_err) {
    // Some sites freeze the descriptor; the fetch/XHR hooks still cover them.
  }

  window.addEventListener("message", (event) => {
    if (event.source !== window || !event.data || event.data.source !== "oldownl-cmd") {
      return;
    }
    if (event.data.feature === "recorder") {
      enabled = event.data.on !== false;
    }
  });
})();
