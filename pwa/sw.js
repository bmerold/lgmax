/* LeafGreen Maximizer service worker: makes the app installable and usable
   offline. The app is index.html (~0.3 MB) plus the data files it names,
   app-data/<part>.<content hash>.json (split_payload.py).

   The PAGE is served network-first AND revalidating: the navigation fetch
   is issued with {cache: "no-cache"} so it always makes a conditional request to
   the origin instead of being answered from the browser's HTTP cache inside its
   max-age window (GitHub Pages sends Cache-Control: max-age=600, which otherwise
   lets a plain refresh replay a 10-minute-old build with no network hit -- the
   bug behind "I deployed a fix but a refresh still shows the old page"). When the
   deploy is unchanged the origin answers the conditional request with a fast 304,
   so this stays cheap; offline, it falls back to the stored copy.

   A stored page is only useful with its own data files, so the two are kept as a
   set: store() runs once a page has loaded, fetches the data the visit used, and only
   then replaces the stored page and drops the last build's files. Until that point
   the previous page and its files stay usable offline. The rest of the guide (the
   other version, the core sixes, the League) follows in the background.

   Data files are cache-first with no refresh: a name's content never changes. The
   shell assets (manifest, icons) are cache-first, refreshed in the background. Only
   same-origin GETs are touched; the sync Worker and Google Fonts (cross-origin) pass
   straight through.

   The page is stored under the one key "./": GitHub Pages serves the same
   index.html for any query string, so keying by full URL kept a fresh copy per link
   (?utm_source=…, ?a=1, ?a=2, …) until the origin's quota filled and the browser
   could evict its storage, saved progress included. */
const CACHE = "lgmax-v5";
const PAGE = "./";
const SHELL = ["./manifest.webmanifest", "./icon-192.png", "./icon-512.png", "./icon-180.png"];
const DATA_FILES = /app-data\/[\w-]+\.[0-9a-f]+\.json/g;
const isData = url => new URL(url).pathname.includes("/app-data/");
const partOf = file => file.split("/").pop().split(".")[0];

self.addEventListener("install", e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

/* An older worker's cache stays until store() has a full replacement for it. */
self.addEventListener("activate", e => e.waitUntil(self.clients.claim()));

function cachePut(e, res) {
  if (res && res.ok && res.type === "basic") {
    const copy = res.clone();
    const put = caches.open(CACHE).then(c => c.put(e.request, copy)).catch(() => {});
    try { e.waitUntil(put); } catch (_) {}   /* too late to ask after a background refresh */
  }
  return res;
}

const typeIs = (res, type) => (res.headers.get("content-type") || "").startsWith(type);
const isHtml = res => typeIs(res, "text/html");
/* cached for good, so never a captive portal's "200, please log in" page */
const isGoodData = res => res.ok && typeIs(res, "application/json");

async function keep(cache, file) {
  if (await cache.match(file)) return;
  const res = await fetch(file);
  if (!isGoodData(res)) throw new Error("no " + file);
  await cache.put(file, res);
}

async function store(used) {
  const res = await fetch(PAGE, {cache: "no-cache"});
  if (!res.ok || !isHtml(res)) return;
  const files = [...new Set((await res.clone().text()).match(DATA_FILES) || [])];
  const cache = await caches.open(CACHE);
  /* matched by part, not by name: this page may be newer than the one that asked */
  const needed = files.filter(f => used.includes(partOf(f)));
  if (!needed.length) return;
  for (const f of needed) await keep(cache, f);   /* one fails: the old set stays */
  await cache.put(PAGE, res);
  const current = new Set(files.map(f => new URL(f, self.registration.scope).href));
  for (const req of await cache.keys())
    if (isData(req.url) && !current.has(req.url)) await cache.delete(req);
  for (const name of await caches.keys()) if (name !== CACHE) await caches.delete(name);
  /* Data Saver: keep only what the player opens */
  if (self.navigator.connection && self.navigator.connection.saveData) return;
  for (const f of files) await keep(cache, f);
}

/* one at a time, so two tabs can't interleave a swap */
let storing = Promise.resolve();
self.addEventListener("message", e => {
  if (!e.data || !Array.isArray(e.data.store)) return;
  storing = storing.then(() => store(e.data.store)).catch(() => {});   /* offline: next visit */
  e.waitUntil(storing);
});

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
    // The stored copy is replaced by store(), together with its data.
    e.respondWith(fetch(req, {cache: "no-cache"}).catch(() => caches.match(PAGE)));
    return;
  }
  if (isData(req.url)) {
    e.respondWith(caches.match(req).then(cached => cached ||
      fetch(req).then(res => isGoodData(res) ? cachePut(e, res) : res)));
    return;
  }
  // Shell assets: cache-first, refreshed in the background (stale-while-revalidate).
  e.respondWith(caches.match(req).then(cached => {
    const network = fetch(req).then(res => cachePut(e, res)).catch(() => cached);
    return cached || network;
  }));
});
