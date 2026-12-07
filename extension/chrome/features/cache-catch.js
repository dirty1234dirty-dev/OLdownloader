/* Cache catch — injected on demand into one tab (ISOLATED world).
 *
 * A page that already downloaded something serves it from the HTTP cache with
 * no network transfer. Resource timing still lists the entry, and its
 * `transferSize === 0` together with a non-zero `decodedBodySize` is the
 * browser's own way of saying "this came from cache". That is what this
 * reports: the URLs you can re-download without the site having to serve them
 * again, which is exactly the set a user cannot find in DevTools' Network tab
 * after a reload.
 *
 * It reads timings only. It does not open the Cache API, does not enumerate
 * stored responses, and never sends page content anywhere.
 */

(function () {
  if (window.__oldownlCacheCatch) {
    window.__oldownlCacheCatchRun();
    return;
  }
  window.__oldownlCacheCatch = true;

  const MEDIA = /\.(mp4|m4v|mkv|webm|mov|flv|avi|3gp|ts|m4s|m3u8|mpd|mp3|m4a|flac|wav|ogg|opus|aac|jpg|jpeg|png|gif|webp|avif|svg|pdf|zip|rar|7z|gz|tar|iso|apk|exe|msi)([?#].*)?$/i;

  function collect() {
    const items = [];
    const seen = new Set();
    let entries = [];
    try {
      entries = performance.getEntriesByType("resource");
    } catch (_err) {
      entries = [];
    }

    for (const entry of entries) {
      const url = String(entry.name || "");
      if (!url || !/^https?:/i.test(url) || seen.has(url)) {
        continue;
      }
      const encoded = Number(entry.encodedBodySize) || 0;
      const decoded = Number(entry.decodedBodySize) || 0;
      const transferred = Number(entry.transferSize) || 0;
      const fromCache = transferred === 0 && (decoded > 0 || encoded > 0);
      if (!fromCache) {
        continue;
      }
      if (!MEDIA.test(url) && !String(entry.initiatorType || "").match(/video|audio|xmlhttprequest|fetch/)) {
        continue;
      }
      seen.add(url);
      items.push({
        url: url,
        kind: "cache",
        size: decoded || encoded,
        title: document.title || "",
        page_url: location.href,
      });
    }
    return items;
  }

  function run() {
    const items = collect();
    if (items.length) {
      chrome.runtime.sendMessage({ type: "oldownl:media", items: items }, () => {
        void chrome.runtime.lastError;
      });
    }
    return items;
  }

  window.__oldownlCacheCatchRun = run;
  run();
})();
