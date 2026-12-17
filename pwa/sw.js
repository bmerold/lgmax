/* LeafGreen Maximizer service worker: makes the app installable and usable
   offline. The whole app is one self-contained index.html (~12 MB).

   The PAGE itself is served network-first AND revalidating: the navigation fetch
   is issued with {cache: "no-cache"} so it always makes a conditional request to
   the origin instead of being answered from the browser's HTTP cache inside its
   max-age window (GitHub Pages sends Cache-Control: max-age=600, which otherwise
   lets a plain refresh replay a 10-minute-old build with no network hit -- the
   bug behind "I deployed a fix but a refresh still shows the old page"). When the
   deploy is unchanged the origin answers the conditional request with a fast 304,
   so this stays cheap; offline, it falls back to the cached copy. The shell assets
   (manifest, icons) rarely change and are served cache-first for an instant
   install. Only same-origin GETs are touched; the sync Worker and Google Fonts
   (cross-origin) pass straight through.

   Every navigation is stored under the one key "./": GitHub Pages serves the
   same index.html for any query string, so keying by full URL kept a fresh
   ~39 MB copy per link (?utm_source=…, ?a=1, ?a=2, …) until the origin's quota
   filled and the browser could evict its storage, saved progress included.
   The cache name was bumped from v3 so activate drops those per-URL copies. */
const CACHE = "lgmax-v4";
const PAGE = "./";
const SHELL = [PAGE, "./manifest.webmanifest", "./icon-192.png", "./icon-512.png", "./icon-180.png"];

self.addEventListener("install", e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", e => {
  e.waitUntil(caches.keys()
    .then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});

function cachePut(req, res) {
  if (res && res.ok && res.type === "basic") {
    const copy = res.clone();
    caches.open(CACHE).then(c => c.put(req, copy));
  }
  return res;
}

function isHtml(res) {
  return (res.headers.get("content-type") || "").startsWith("text/html");
}

self.addEventListener("fetch", e => {
  const req = e.request;
  if (req.method !== "GET") return;
  if (new URL(req.url).origin !== self.location.origin) return;   // fonts, sync Worker
  // The page load: network-first so fixes show on a normal refresh, cache only
  // as the offline fallback, from the one stored copy whatever the query string.
  if (req.mode === "navigate") {
    // {cache:"no-cache"} forces a conditional request to the origin every time,
    // so a refresh after a deploy always gets the new build (a 304 when it hasn't
    // changed), never a still-fresh copy out of the browser's HTTP cache.
    // Only an HTML answer is the page: a direct visit to /manifest.webmanifest
    // or an icon must not overwrite the stored copy.
    e.respondWith(fetch(req, {cache: "no-cache"}).then(res => isHtml(res) ? cachePut(PAGE, res) : res)
      .catch(() => caches.match(PAGE)));
    return;
  }
  // Shell assets: cache-first, refreshed in the background (stale-while-revalidate).
  e.respondWith(caches.match(req).then(cached => {
    const network = fetch(req).then(res => cachePut(req, res)).catch(() => cached);
    return cached || network;
  }));
});
