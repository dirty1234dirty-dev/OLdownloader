/**
 * Always-on media probe (MAIN world, document_start, every frame).
 *
 * The "recorder" toggle can only act on a document that is already running, so
 * anything the page requested while loading is gone by the time the user flips
 * it. Upstream solves this with a probe that is always present; this is the same
 * idea kept deliberately small: hook the places a page can name a media URL and
 * report what looks like media, nothing else.
 */
(() => {
  if (window.__oldownlProbe) {
    return;
  }
  window.__oldownlProbe = true;

  const MASTER = /\.(m3u8|mpd)(?:$|[?#])/i;
  const SEGMENT = /\.(m4s|ts)(?:$|[?#])/i;
  const MEDIA = /\.(mp4|webm|mkv|mov|flv|m4a|mp3|aac|ogg|opus|wav|weba|avi|wmv|3gp)(?:$|[?#])/i;
  const seen = new Set();

  function classify(href) {
    if (MASTER.test(href)) {
      return "master";
    }
    if (SEGMENT.test(href)) {
      return "segment";
    }
    if (MEDIA.test(href)) {
      return "media";
    }
    return "";
  }

  function report(raw, kind) {
    if (typeof raw !== "string" || !raw) {
      return;
    }
    let url;
    try {
      url = new URL(raw, location.href);
    } catch (err) {
      return;
    }
    if (url.protocol !== "http:" && url.protocol !== "https:") {
      return;
    }
    const resolved = kind || classify(url.pathname);
    if (!resolved) {
      return;
    }
    const href = url.href;
    if (seen.has(href) || seen.size > 200) {
      return;
    }
    seen.add(href);
    window.postMessage({
      source: "oldownl",
      type: "stream",
      payload: {
        url: href,
        kind: resolved,
        mime: "",
        title: document.title || "",
        frame: window === window.top ? "top" : "child",
      },
    }, "*");
  }

  function guard(fn) {
    return function guarded() {
      try {
        return fn.apply(this, arguments);
      } catch (err) {
        /* a probe failure must never break the page */
        return undefined;
      }
    };
  }

  const srcDescriptor = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, "src");
  if (srcDescriptor && srcDescriptor.set && srcDescriptor.get) {
    Object.defineProperty(HTMLMediaElement.prototype, "src", {
      configurable: true,
      enumerable: srcDescriptor.enumerable,
      get: srcDescriptor.get,
      set: guard(function setSrc(value) {
        report(String(value));
        return srcDescriptor.set.call(this, value);
      }),
    });
  }

  if (typeof window.fetch === "function") {
    const nativeFetch = window.fetch;
    window.fetch = guard(function probedFetch(input) {
      if (typeof input === "string") {
        report(input);
      } else if (input && typeof input.url === "string") {
        report(input.url);
      }
      return nativeFetch.apply(this, arguments);
    });
  }

  const nativeOpen = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = guard(function probedOpen(method, url) {
    report(typeof url === "string" ? url : "");
    return nativeOpen.apply(this, arguments);
  });

  /* A stream assembled from segments never shows up above as one URL, but its
   * segments do land in the resource timing buffer. */
  function scanPerformance() {
    let entries;
    try {
      entries = performance.getEntriesByType("resource");
    } catch (err) {
      return;
    }
    for (const entry of entries) {
      if (entry && typeof entry.name === "string") {
        report(entry.name);
      }
    }
  }

  if (document.readyState === "complete") {
    scanPerformance();
  } else {
    window.addEventListener("load", () => {
      scanPerformance();
      setTimeout(scanPerformance, 3000);
    }, { once: true });
  }

  window.__oldownlProbeScan = scanPerformance;
})();
