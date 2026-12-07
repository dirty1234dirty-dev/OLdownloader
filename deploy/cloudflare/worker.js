/**
 * OLdownloader bundle gate (Cloudflare Worker + R2).
 *
 * GET /bundle?token=<card>&hwid=<hwid>&ver=<version>
 *   1. validates the card against the license server (VPS) — same /api/oldl/check
 *      the desktop uses, including its HMAC response signature;
 *   2. on success returns a short-lived signed download URL + the AES key.
 * GET /download?token=..&hwid=..&exp=..&sig=..
 *   verifies the signed token, then streams the encrypted bundle from R2.
 *
 * The AES key only leaves the Worker for a card that validated, so leaking the
 * R2 object URL alone is not enough to run the application.
 *
 * Secrets / vars (wrangler secret put ...):
 *   LICENSE_SERVER      e.g. https://olithm.eu.cc
 *   LICENSE_SIGN_KEY    64-hex, the backend's configs.license_sign_key
 *   BUNDLE_KEY          64-hex AES-256 key (same one build_bundle.py used)
 *   DOWNLOAD_SECRET     any long random string (signs download URLs)
 *   BUNDLE_SHA256       plaintext sha256 printed by build_bundle.py
 *   BUNDLE_VERSION      "1"
 * Vars:
 *   BUNDLE_OBJECT       R2 object key (default olapp.bin)
 * Binding:
 *   BUNDLE              R2 bucket
 */

const enc = new TextEncoder();

function toHex(buf) {
  return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

async function hmacHex(secret, msg) {
  const key = await crypto.subtle.importKey(
    "raw", enc.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const sig = await crypto.subtle.sign("HMAC", key, enc.encode(msg));
  return toHex(sig);
}

function hexToBytes(hex) {
  const out = new Uint8Array(hex.length / 2);
  for (let i = 0; i < out.length; i++) out[i] = parseInt(hex.substr(i * 2, 2), 16);
  return out;
}

async function hmacHexBytes(keyBytes, msg) {
  const key = await crypto.subtle.importKey(
    "raw", keyBytes, { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const sig = await crypto.subtle.sign("HMAC", key, enc.encode(msg));
  return toHex(sig);
}

function timingSafeEqual(a, b) {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

function nonce(len = 32) {
  const bytes = crypto.getRandomValues(new Uint8Array(len / 2));
  return toHex(bytes);
}

// Mirror the backend/desktop canonical form so the Worker can verify the
// license server's response signature too.
function canonical(n, d) {
  return [n, String(d.code ?? ""), d.valid ? "1" : "0", d.device_ok ? "1" : "0",
    String(parseInt(d.max_devices ?? 0, 10) || 0), String(parseInt(d.bound_devices ?? 0, 10) || 0),
    String(d.message ?? ""), String(d.product ?? ""), String(d.device_name ?? "")].join("|");
}

async function checkLicense(env, token, hwid) {
  const n = nonce();
  const resp = await fetch(env.LICENSE_SERVER.replace(/\/$/, "") + "/api/oldl/check", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ token, hwid, nonce: n, device_name: "cloudflare" }),
  });
  if (!resp.ok) return false;
  const data = await resp.json();
  if (env.LICENSE_SIGN_KEY) {
    // The key is a 64-hex string; HMAC must use its 32 raw bytes (the backend
    // signs with bytes.fromhex, so a string key would never match).
    const expected = await hmacHexBytes(hexToBytes(env.LICENSE_SIGN_KEY), canonical(n, data));
    if (String(data.nonce) !== n || !timingSafeEqual(expected, String(data.sig || ""))) {
      return false;
    }
  }
  return Boolean(data.valid && data.device_ok);
}

async function handleBundle(url, env) {
  const token = url.searchParams.get("token") || "";
  const hwid = url.searchParams.get("hwid") || "";
  if (!token || !hwid) return json({ error: "缺少 token/hwid" }, 400);

  if (!(await checkLicense(env, token, hwid))) {
    return json({ error: "卡號無效或裝置未綁定" }, 403);
  }
  const exp = Math.floor(Date.now() / 1000) + 300;
  const sig = await hmacHex(env.DOWNLOAD_SECRET, `${token}|${hwid}|${exp}`);
  const dl = `${url.origin}/download?token=${encodeURIComponent(token)}` +
    `&hwid=${encodeURIComponent(hwid)}&exp=${exp}&sig=${sig}`;
  return json({
    url: dl,
    key: env.BUNDLE_KEY,
    sha256: env.BUNDLE_SHA256 || "",
    version: env.BUNDLE_VERSION || "1",
  });
}

async function handleDownload(url, env) {
  const token = url.searchParams.get("token") || "";
  const hwid = url.searchParams.get("hwid") || "";
  const exp = url.searchParams.get("exp") || "";
  const sig = url.searchParams.get("sig") || "";
  if (!token || !hwid || !exp || !sig) return json({ error: "連結不完整" }, 400);
  if (parseInt(exp, 10) < Math.floor(Date.now() / 1000)) return json({ error: "連結已過期" }, 403);

  const expected = await hmacHex(env.DOWNLOAD_SECRET, `${token}|${hwid}|${exp}`);
  if (!timingSafeEqual(expected, sig)) return json({ error: "連結簽章錯誤" }, 403);

  // Source preference: R2 (if enabled) → KV → GH_URL fallback.
  if (env.BUNDLE) {
    const object = await env.BUNDLE.get(env.BUNDLE_OBJECT || "olapp.bin");
    if (object === null) return json({ error: "找不到應用檔案" }, 404);
    const headers = new Headers();
    object.writeHttpMetadata(headers);
    headers.set("Content-Type", "application/octet-stream");
    if (object.httpEtag) headers.set("ETag", object.httpEtag);
    return new Response(object.body, { headers });
  }
  if (env.KV) {
    const buf = await env.KV.get(env.BUNDLE_OBJECT || "olapp.bin", "arrayBuffer");
    if (buf === null) return json({ error: "找不到應用檔案" }, 404);
    return new Response(buf, { headers: { "Content-Type": "application/octet-stream" } });
  }
  if (env.GH_URL) {
    const upstream = await fetch(env.GH_URL, {
      headers: { "Accept": "application/octet-stream" },
      redirect: "follow",
    });
    if (!upstream.ok) return json({ error: "上游取得失敗" }, 502);
    const headers = new Headers();
    headers.set("Content-Type", "application/octet-stream");
    const len = upstream.headers.get("Content-Length");
    if (len) headers.set("Content-Length", len);
    return new Response(upstream.body, { headers });
  }
  return json({ error: "未設定應用檔案來源" }, 500);
}

function json(obj, status = 200) {
  return new Response(JSON.stringify(obj), {
    status,
    headers: { "Content-Type": "application/json; charset=utf-8" },
  });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === "/bundle") return handleBundle(url, env);
    if (url.pathname === "/download") return handleDownload(url, env);
    if (url.pathname === "/healthz") return json({ ok: true });
    return json({ error: "not found" }, 404);
  },
};
