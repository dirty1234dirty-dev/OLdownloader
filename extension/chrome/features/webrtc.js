/* WebRTC capture — runs in the page's own world (MAIN).
 *
 * A remote peer's media never passes through fetch or an <video src>: it
 * arrives on an RTCPeerConnection track, so the only place to see it is the
 * constructor itself. This wraps the constructor, keeps every returned peer
 * connection behaving exactly as before, and — when the toggle is on — records
 * each inbound stream locally with MediaRecorder.
 *
 * The recording never leaves the machine and is saved through a blob URL the
 * user started; nothing is uploaded, and the worker only learns that the
 * feature is running.
 */

(function () {
  if (window.__oldownlWebrtc) {
    return;
  }
  window.__oldownlWebrtc = true;

  const Original = window.RTCPeerConnection || window.webkitRTCPeerConnection;
  if (typeof Original !== "function") {
    return;
  }

  let enabled = true;
  const active = new Map();
  let counter = 0;

  function pickMime() {
    const candidates = [
      "video/webm;codecs=vp9,opus",
      "video/webm;codecs=vp8,opus",
      "video/webm",
      "audio/webm",
    ];
    for (const mime of candidates) {
      try {
        if (MediaRecorder.isTypeSupported(mime)) {
          return mime;
        }
      } catch (_err) {
        // isTypeSupported can throw on exotic builds; try the next one.
      }
    }
    return "";
  }

  function save(blob, label) {
    try {
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = label;
      anchor.rel = "noopener";
      anchor.style.display = "none";
      document.documentElement.appendChild(anchor);
      anchor.click();
      anchor.remove();
      setTimeout(() => URL.revokeObjectURL(url), 60000);
    } catch (_err) {
      // A page with a strict CSP may refuse the anchor; the recording is still
      // in memory until the tab closes.
    }
  }

  function record(stream) {
    if (typeof MediaRecorder !== "function") {
      return;
    }
    let recorder;
    try {
      const mime = pickMime();
      recorder = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
    } catch (_err) {
      return;
    }
    const id = ++counter;
    const chunks = [];
    active.set(id, recorder);

    recorder.addEventListener("dataavailable", (event) => {
      if (event.data && event.data.size > 0) {
        chunks.push(event.data);
      }
    });

    recorder.addEventListener("stop", () => {
      active.delete(id);
      if (!chunks.length) {
        return;
      }
      const type = recorder.mimeType || "video/webm";
      const blob = new Blob(chunks, { type: type });
      const stamp = new Date().toISOString().replace(/[:.]/g, "-");
      save(blob, "webrtc-" + stamp + ".webm");
      window.postMessage({
        source: "oldownl",
        type: "webrtc-recorded",
        payload: { bytes: blob.size, mime: type },
      }, "*");
    });

    try {
      recorder.start(1000);
    } catch (_err) {
      active.delete(id);
    }
  }

  function Wrapped() {
    const pc = Reflect.construct(Original, arguments, Wrapped);
    try {
      pc.addEventListener("track", (event) => {
        if (!enabled) {
          return;
        }
        const stream = event.streams && event.streams[0];
        if (stream) {
          record(stream);
        } else if (event.track) {
          record(new MediaStream([event.track]));
        }
      });
    } catch (_err) {
      // A peer connection that cannot be observed must still be returned.
    }
    return pc;
  }

  Wrapped.prototype = Original.prototype;
  Object.setPrototypeOf(Wrapped, Original);

  if (window.RTCPeerConnection) {
    window.RTCPeerConnection = Wrapped;
  } else {
    window.webkitRTCPeerConnection = Wrapped;
  }

  window.addEventListener("message", (event) => {
    if (event.source !== window || !event.data || event.data.source !== "oldownl-cmd") {
      return;
    }
    if (event.data.feature !== "webrtc") {
      return;
    }
    enabled = event.data.on !== false;
    if (!enabled) {
      for (const recorder of active.values()) {
        try {
          recorder.stop();
        } catch (_err) {
          // Already stopped; nothing to do.
        }
      }
      active.clear();
    }
  });
})();
