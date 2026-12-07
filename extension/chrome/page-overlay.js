/* In-page download button — top frame only, document_idle.
 *
 * Hovering a <video> shows one small button in its corner; pressing it hands
 * the element's current source to the app. Nothing else on the page changes:
 * the button lives in a shadow root (so the site's CSS cannot restyle or hide
 * it), it is fixed-positioned over the video, and it never auto-downloads.
 *
 * Videos smaller than a thumbnail are skipped — those are decorative
 * backgrounds, not what a user means when they hover a player.
 */

(function () {
  if (window.__oldownlOverlay) {
    return;
  }
  window.__oldownlOverlay = true;

  // The overlay now runs in every frame, so a 300x250 ad slot must not grow a
  // download button of its own.
  if (window.innerWidth < 320 || window.innerHeight < 240) {
    return;
  }

  const MIN_WIDTH = 220;
  const MIN_HEIGHT = 120;

  const host = document.createElement("div");
  host.id = "oldownl-overlay-host";
  host.style.cssText =
    "all:initial;position:fixed;z-index:2147483646;pointer-events:none;display:none;";
  const root = host.attachShadow({ mode: "open" });
  root.innerHTML = `
    <style>
      :host { all: initial; }
      .btn {
        pointer-events: auto;
        display: inline-flex; align-items: center; gap: 6px;
        font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
        font-size: 12px; font-weight: 600; line-height: 1;
        color: #fff; background: rgba(15, 23, 42, .86);
        border: 1px solid rgba(148, 163, 184, .35);
        border-radius: 999px; padding: 8px 12px;
        box-shadow: 0 6px 18px rgba(8, 12, 24, .32);
        cursor: pointer; backdrop-filter: blur(6px);
        transition: background .15s ease, transform .15s ease;
        white-space: nowrap;
      }
      .btn:hover { background: #2563eb; border-color: #2563eb; }
      .btn:active { transform: scale(.97); }
      .btn svg { width: 14px; height: 14px; display: block; }
      .toast {
        margin-top: 6px; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
        font-size: 11px; color: #dbeafe; background: rgba(37, 99, 235, .92);
        border-radius: 8px; padding: 6px 10px; display: none;
      }
    </style>
    <div>
      <button class="btn" type="button">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"
             stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="M12 3v12"/><path d="m7 10 5 5 5-5"/><path d="M5 21h14"/>
        </svg>
        <span class="label">Download</span>
      </button>
      <div class="toast"></div>
    </div>
  `;

  const button = root.querySelector(".btn");
  const label = root.querySelector(".label");
  const toast = root.querySelector(".toast");

  let current = null;
  //: Last source seen, so a click still works if `current` was cleared.
  let lastUrl = "";
  let hideTimer = 0;
  let toastTimer = 0;
  //: True while the pointer is over the button, so the video's `pointerout`
  //: does not tear the overlay down before the click lands.
  let hovering = false;

  const labels = {
    "zh-CN": "下载此视频",
    "zh-TW": "下載此影片",
    en: "Download video",
    ru: "Скачать видео",
  };

  function language() {
    try {
      const stored = localStorage.getItem("oldownl:lang");
      if (stored && labels[stored]) {
        return stored;
      }
    } catch (_err) {
      // Storage may be blocked on a sandboxed page.
    }
    const nav = String(navigator.language || "en");
    if (nav.indexOf("zh") === 0) {
      return nav.indexOf("TW") >= 0 || nav.indexOf("HK") >= 0 ? "zh-TW" : "zh-CN";
    }
    return nav.indexOf("ru") === 0 ? "ru" : "en";
  }

  label.textContent = labels[language()] || labels.en;

  function sourceOf(video) {
    if (!video) {
      return "";
    }
    const direct = String(video.currentSrc || video.src || "");
    if (direct) {
      return direct;
    }
    const source = video.querySelector("source[src]");
    return source ? String(source.src || "") : "";
  }

  function filenameOf(url) {
    try {
      const parsed = new URL(url);
      const last = parsed.pathname.split("/").filter(Boolean).pop() || "";
      return decodeURIComponent(last);
    } catch (_err) {
      return "";
    }
  }

  function place(video) {
    const rect = video.getBoundingClientRect();
    if (rect.width < MIN_WIDTH || rect.height < MIN_HEIGHT) {
      return false;
    }
    if (rect.bottom < 0 || rect.top > window.innerHeight) {
      return false;
    }
    // Anchor inside the video's top-right corner, but never outside the
    // viewport. `host` is position:fixed, so these are viewport coordinates —
    // mixing in scroll offsets was what pushed the button off the player.
    host.style.display = "block";
    const box = host.getBoundingClientRect();
    const width = box.width || 140;
    const height = box.height || 34;
    const top = Math.min(
      Math.max(8, rect.top + 10),
      Math.max(8, window.innerHeight - height - 8)
    );
    const right = Math.min(
      Math.max(8, window.innerWidth - rect.right + 10),
      Math.max(8, window.innerWidth - width - 8)
    );
    host.style.top = top + "px";
    host.style.right = right + "px";
    host.style.left = "auto";
    return true;
  }

  function show(video) {
    const url = sourceOf(video);
    if (!url || !/^https?:/i.test(url)) {
      return;
    }
    if (!place(video)) {
      return;
    }
    current = video;
    lastUrl = url;
    if (hideTimer) {
      clearTimeout(hideTimer);
      hideTimer = 0;
    }
  }

  function scheduleHide() {
    if (hideTimer) {
      clearTimeout(hideTimer);
    }
    hideTimer = setTimeout(() => {
      // Keep `current` while the pointer is on the button: moving from the
      // video onto the overlay fires `pointerout` on the video, and clearing
      // the target here is what made the button look dead — the click handler
      // then had no video to read a source from. `host` itself is
      // pointer-events:none, so only the button can report hover.
      if (hovering) {
        return;
      }
      host.style.display = "none";
      current = null;
    }, 600);
  }

  document.addEventListener("pointerover", (event) => {
    const target = event.target;
    if (!(target instanceof HTMLVideoElement)) {
      return;
    }
    show(target);
  }, true);

  document.addEventListener("pointerout", (event) => {
    const target = event.target;
    if (!(target instanceof HTMLVideoElement)) {
      return;
    }
    scheduleHide();
  }, true);

  // The page may scroll the player out from under the button; keeping it
  // anchored costs one rect read per event and avoids a floating orphan.
  window.addEventListener("scroll", () => {
    if (current) {
      place(current);
    }
  }, { passive: true, capture: true });

  window.addEventListener("resize", () => {
    if (current) {
      place(current);
    }
  }, { passive: true });

  button.addEventListener("pointerenter", () => {
    hovering = true;
    if (hideTimer) {
      clearTimeout(hideTimer);
      hideTimer = 0;
    }
  });
  button.addEventListener("pointerleave", () => {
    hovering = false;
    scheduleHide();
  });

  button.addEventListener("click", () => {
    // Fall back to the element the button was last placed over: by the time a
    // click arrives `current` can already be null if the hide timer won a race
    // with a slow pointer move.
    const url = sourceOf(current) || lastUrl;
    if (!url) {
      return;
    }
    chrome.runtime.sendMessage({
      type: "overlay:send",
      url: url,
      referer: location.href,
      filename: filenameOf(url),
    }, (reply) => {
      if (chrome.runtime.lastError) {
        return;
      }
      toast.textContent = reply && reply.id
        ? (language() === "zh-CN" ? "已送到 OLdownloader" :
          language() === "zh-TW" ? "已送到 OLdownloader" :
            language() === "ru" ? "Отправлено в OLdownloader" : "Sent to OLdownloader")
        : (reply && reply.message ? String(reply.message) : "OLdownloader");
      toast.style.display = "block";
      if (toastTimer) {
        clearTimeout(toastTimer);
      }
      toastTimer = setTimeout(() => {
        toast.style.display = "none";
      }, 2200);
    });
  });

  function mount() {
    if (!document.documentElement) {
      return;
    }
    document.documentElement.appendChild(host);
  }

  if (document.documentElement) {
    mount();
  } else {
    document.addEventListener("DOMContentLoaded", mount, { once: true });
  }
})();
