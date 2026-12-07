/* Screen recorder — injected on demand into one tab (ISOLATED world).
 *
 * It draws its own small control surface in a shadow root, so the page's CSS
 * cannot move it, hide it, or restyle the buttons. Nothing starts recording
 * until the user presses Start: getDisplayMedia requires a real gesture, and
 * it is the user's own picker that decides whether a tab, a window or the
 * whole screen is shared.
 *
 * The file is written through a blob URL the page triggers; the bytes never
 * leave the machine and are not sent to the app.
 */

(function () {
  if (window.__oldownlScreenRecorder) {
    window.__oldownlScreenRecorder.toggle();
    return;
  }

  const HOST_ID = "oldownl-screen-recorder-host";
  const host = document.createElement("div");
  host.id = HOST_ID;
  host.style.cssText = "all:initial;position:fixed;z-index:2147483647;right:18px;bottom:18px";
  const root = host.attachShadow({ mode: "open" });

  root.innerHTML = `
    <style>
      :host { all: initial; }
      .panel {
        font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
        background: #0f172a; color: #e2e8f0; border-radius: 12px;
        box-shadow: 0 12px 32px rgba(8, 12, 24, .38); padding: 12px 14px;
        display: flex; flex-direction: column; gap: 10px; width: 232px;
        border: 1px solid rgba(148, 163, 184, .22);
      }
      .head { display: flex; align-items: center; justify-content: space-between; }
      .title { font-size: 12px; letter-spacing: .02em; color: #94a3b8; }
      .close {
        all: unset; cursor: pointer; color: #64748b; font-size: 14px;
        line-height: 1; padding: 2px 4px; border-radius: 4px;
      }
      .close:hover { color: #e2e8f0; background: rgba(148, 163, 184, .14); }
      .row { display: flex; gap: 8px; }
      button {
        all: unset; cursor: pointer; flex: 1; text-align: center;
        font-size: 12px; font-weight: 600; padding: 8px 10px; border-radius: 8px;
        background: #1e293b; color: #e2e8f0; transition: background .15s ease;
      }
      button:hover { background: #27364b; }
      button.primary { background: #2563eb; color: #fff; }
      button.primary:hover { background: #1d4ed8; }
      button.danger { background: #b91c1c; color: #fff; }
      button.danger:hover { background: #991b1b; }
      button[disabled] { opacity: .45; cursor: default; }
      .status { font-size: 11px; color: #94a3b8; font-variant-numeric: tabular-nums; }
      .dot { display: inline-block; width: 7px; height: 7px; border-radius: 50%; background: #ef4444; margin-right: 6px; animation: pulse 1.4s ease-in-out infinite; }
      @keyframes pulse { 0%, 100% { opacity: 1 } 50% { opacity: .3 } }
    </style>
    <div class="panel">
      <div class="head">
        <span class="title">OLdownloader</span>
        <button class="close" title="Close">&#215;</button>
      </div>
      <div class="status">Ready</div>
      <div class="row">
        <button class="start primary">Start</button>
        <button class="stop" disabled>Stop</button>
      </div>
    </div>
  `;

  const statusEl = root.querySelector(".status");
  const startBtn = root.querySelector(".start");
  const stopBtn = root.querySelector(".stop");
  const closeBtn = root.querySelector(".close");

  let stream = null;
  let recorder = null;
  let chunks = [];
  let startedAt = 0;
  let ticker = 0;
  let visible = true;

  function setStatus(text, recording) {
    statusEl.innerHTML = recording
      ? '<span class="dot"></span>' + text
      : text;
  }

  function fmt(seconds) {
    const total = Math.max(0, Math.floor(seconds));
    const mm = String(Math.floor(total / 60)).padStart(2, "0");
    const ss = String(total % 60).padStart(2, "0");
    return mm + ":" + ss;
  }

  function pickMime() {
    const candidates = [
      "video/webm;codecs=vp9,opus",
      "video/webm;codecs=vp8,opus",
      "video/webm",
    ];
    for (const mime of candidates) {
      try {
        if (MediaRecorder.isTypeSupported(mime)) {
          return mime;
        }
      } catch (_err) {
        // Try the next candidate.
      }
    }
    return "";
  }

  function stopTracks() {
    if (stream) {
      for (const track of stream.getTracks()) {
        try {
          track.stop();
        } catch (_err) {
          // Already ended.
        }
      }
    }
    stream = null;
  }

  async function start() {
    if (recorder) {
      return;
    }
    try {
      stream = await navigator.mediaDevices.getDisplayMedia({
        video: { frameRate: 30 },
        audio: true,
      });
    } catch (_err) {
      setStatus("Cancelled", false);
      return;
    }

    // A user who presses the browser's own "stop sharing" must end the
    // recording too, otherwise the recorder keeps writing black frames.
    const videoTrack = stream.getVideoTracks()[0];
    if (videoTrack) {
      videoTrack.addEventListener("ended", () => stop(false));
    }

    const mime = pickMime();
    try {
      recorder = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream);
    } catch (_err) {
      stopTracks();
      setStatus("Recording unsupported", false);
      return;
    }

    chunks = [];
    recorder.addEventListener("dataavailable", (event) => {
      if (event.data && event.data.size > 0) {
        chunks.push(event.data);
      }
    });
    recorder.addEventListener("stop", finish);
    recorder.start(1000);

    startedAt = Date.now();
    startBtn.disabled = true;
    stopBtn.disabled = false;
    setStatus("Recording 00:00", true);
    ticker = setInterval(() => {
      setStatus("Recording " + fmt((Date.now() - startedAt) / 1000), true);
    }, 500);
  }

  function stop(save) {
    if (ticker) {
      clearInterval(ticker);
      ticker = 0;
    }
    startBtn.disabled = false;
    stopBtn.disabled = true;
    if (recorder && recorder.state !== "inactive") {
      recorder.__oldownlSave = save !== false;
      recorder.stop();
    } else {
      stopTracks();
      setStatus("Ready", false);
    }
  }

  function finish() {
    const shouldSave = recorder ? recorder.__oldownlSave !== false : true;
    const mime = recorder && recorder.mimeType ? recorder.mimeType : "video/webm";
    recorder = null;
    stopTracks();
    if (!shouldSave || !chunks.length) {
      chunks = [];
      setStatus("Ready", false);
      return;
    }
    const blob = new Blob(chunks, { type: mime });
    chunks = [];
    const stamp = new Date().toISOString().replace(/[:.]/g, "-");
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = "screen-" + stamp + ".webm";
    anchor.rel = "noopener";
    anchor.style.display = "none";
    document.documentElement.appendChild(anchor);
    anchor.click();
    anchor.remove();
    setTimeout(() => URL.revokeObjectURL(url), 60000);
    setStatus("Saved " + Math.round(blob.size / 1048576) + " MB", false);
  }

  startBtn.addEventListener("click", () => {
    start();
  });
  stopBtn.addEventListener("click", () => {
    stop(true);
  });
  closeBtn.addEventListener("click", () => {
    visible = false;
    host.remove();
  });

  document.documentElement.appendChild(host);

  window.__oldownlScreenRecorder = {
    toggle: function () {
      if (visible) {
        stop(false);
        host.remove();
        visible = false;
        return;
      }
      document.documentElement.appendChild(host);
      visible = true;
    },
  };
})();
