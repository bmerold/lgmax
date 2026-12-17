/*
 * LeafGreen Maximizer — cross-device progress sync.
 *
 * A single anonymous "sync key" is the whole identity: no login, no email, no
 * personal data. The key names a row in KV that holds one JSON progress bundle
 * (the checked-off stops, the play position, starter + trading + approach). Enter
 * the same key on another device and both stay in step.
 *
 * GET  /?key=KEY        -> the stored bundle, or {} if the key is new
 * PUT  /?key=KEY  <json -> merge the sent bundle into the stored one, store it,
 *                          and return the merged result so the caller converges
 *
 * The PUT does a read-merge-write so two devices saving at once cannot clobber
 * each other: the done-list is unioned (progress only ever grows), and the
 * play position / starter / trading / approach are taken from whichever bundle carries the
 * newer timestamp. That keeps the store monotonic without any locking.
 */

// Only these origins may call the worker from a browser. localhost is for
// testing the built app.html straight off disk / a dev server.
const ALLOWED_ORIGINS = new Set([
  "https://lgmax.arcane-collectibles.com",
  "http://localhost:8000",
  "http://127.0.0.1:8000",
]);

const MAX_BODY_BYTES = 256 * 1024; // a full done-list is a few thousand short strings
const KEY_RE = /^[A-Za-z0-9_-]{8,64}$/;

// Bundle limits. Every field is client-supplied, so each gets a type and a size
// bound before it can reach the merge (issue #24). The real values are small:
// `done` holds stop keys like "trainer|TRAINER_X|MAP_Y|12|7|Species" (a few
// thousand of them across every starter/approach), `dex` holds one boolean per
// species name (386 at most), `play` is three small section/leg/node indices.
const MAX_DONE = 20000;           // stop ids; a full run is a few thousand
const MAX_ID_LEN = 512;           // one stop id; real ones are well under 100 chars
const MAX_DEX_KEYS = 1000;        // species overrides; the National Dex is 386
const MAX_DEX_KEY_LEN = 32;       // a species name
const MAX_CHOICE_LEN = 64;        // starter / version
// approach is "core:" plus six full names; six ten-letter names already make 70,
// so it needs more room than the one-word choices
const MAX_APPROACH_LEN = 128;
const MAX_STORED_BYTES = 1024 * 1024; // the merged row; KV allows 25 MiB, a real one is ~100 KiB
// Newest-wins fields (play, starter, trading, approach, version) follow `ts`, so a
// `ts` far ahead of the server clock would win every later merge and freeze those
// fields for the key on every device. Accept a little device clock skew; anything
// further ahead is clamped to the server's now.
const MAX_TS_SKEW_MS = 24 * 60 * 60 * 1000;

function corsHeaders(origin) {
  const h = {
    "Access-Control-Allow-Methods": "GET, PUT, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type",
    "Access-Control-Max-Age": "86400",
    Vary: "Origin",
  };
  if (origin && ALLOWED_ORIGINS.has(origin)) h["Access-Control-Allow-Origin"] = origin;
  return h;
}

function json(body, status, origin) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...corsHeaders(origin) },
  });
}

const isPlainObject = x => x !== null && typeof x === "object" && !Array.isArray(x);
const isIndex = x => Number.isSafeInteger(x) && x >= 0;
const isShortString = (x, max) => typeof x === "string" && x.length > 0 && x.length <= max;

// Keep only the well-formed fields of a bundle, in the shape `merge` reads.
// Returns {bundle, errors}: a PUT with any error is refused outright (400), while
// a stored row (written by an older Worker) is used with its bad fields dropped.
// `ts` is never an error, only clamped, so a device with a fast clock still syncs.
function cleanBundle(b, now) {
  const errors = [];
  const out = {};
  if (!isPlainObject(b)) return { bundle: out, errors: ["bundle must be a JSON object"] };
  const bad = field => errors.push(`bad ${field}`);
  const present = field => b[field] !== undefined && b[field] !== null;

  if (present("done")) {
    if (Array.isArray(b.done) && b.done.length <= MAX_DONE &&
        b.done.every(id => isShortString(id, MAX_ID_LEN))) out.done = b.done;
    else bad("done");
  }
  if (present("dex")) {
    const keys = isPlainObject(b.dex) ? Object.keys(b.dex) : null;
    if (keys && keys.length <= MAX_DEX_KEYS &&
        keys.every(k => isShortString(k, MAX_DEX_KEY_LEN) && typeof b.dex[k] === "boolean"))
      out.dex = b.dex;
    else bad("dex");
  }
  if (present("play")) {
    const p = b.play;
    if (isPlainObject(p) && isIndex(p.sec) &&
        (p.leg === undefined || isIndex(p.leg)) && (p.node === undefined || isIndex(p.node)))
      out.play = { sec: p.sec, leg: p.leg || 0, node: p.node || 0 };
    else bad("play");
  }
  for (const [field, max] of [["starter", MAX_CHOICE_LEN], ["approach", MAX_APPROACH_LEN],
                              ["version", MAX_CHOICE_LEN]]) {
    if (!present(field)) continue;
    if (isShortString(b[field], max)) out[field] = b[field];
    else bad(field);
  }
  if (present("trading")) {
    if (typeof b.trading === "boolean") out.trading = b.trading;
    else bad("trading");
  }
  if (present("ts")) {
    if (typeof b.ts === "number" && Number.isFinite(b.ts) && b.ts >= 0)
      out.ts = b.ts > now + MAX_TS_SKEW_MS ? now : b.ts;
    else bad("ts");
  }
  return { bundle: out, errors };
}

// Fold the incoming bundle into what is already stored: union the checked
// stops, keep the newer play position / choices.
function merge(stored, incoming) {
  const s = stored || {};
  const done = new Set([...(s.done || []), ...(incoming.done || [])]);
  const newer = (incoming.ts || 0) >= (s.ts || 0) ? incoming : s;
  const older = newer === incoming ? s : incoming;
  return {
    v: 1,
    done: [...done],
    play: newer.play || s.play || null,
    starter: newer.starter || s.starter || null,
    trading: typeof newer.trading === "boolean" ? newer.trading : !!s.trading,
    // the guide's approach ("max" | "core:<six>"), an opaque string taken from the newer bundle like
    // starter/trading
    approach: newer.approach || s.approach || null,
    version: newer.version || s.version || null,
    // Dex overrides: union of species keys, the newer device winning a conflict.
    dex: { ...(older.dex || {}), ...(newer.dex || {}) },
    ts: Math.max(s.ts || 0, incoming.ts || 0),
  };
}

// A stored row came from an earlier Worker, which trusted every field: drop what
// is malformed and clamp a far-future `ts` rather than serve or merge it as is.
function readStored(raw, now) {
  let parsed;
  try {
    parsed = JSON.parse(raw);
  } catch (e) {
    return {};
  }
  return cleanBundle(parsed, now).bundle;
}

// The same bundle, whatever order its dex keys and done-list are in (two devices
// list them differently). `ts` counts: a newer one with nothing else changed (a
// choice flipped and flipped back) still has to be stored, or another device's
// older choice would win the next merge.
function canonical(b) {
  const done = Array.isArray(b.done) ? [...b.done].sort() : b.done;
  return JSON.stringify({ ...b, done }, (_, v) =>
    isPlainObject(v) ? Object.fromEntries(Object.entries(v).sort()) : v);
}

// Whether `merged` is what the row already holds. Compares the row as stored, not
// as cleaned, so a malformed field or a clamped `ts` is repaired by the next PUT.
function unchanged(raw, merged) {
  if (!raw) return false;
  try {
    const row = JSON.parse(raw);
    return isPlainObject(row) && canonical(row) === canonical(merged);
  } catch (e) {
    return false;
  }
}

// PUTs are rate limited before any KV call: per address, so a script trying random
// keys can't spend the shared write quota as fast as it likes, and per key, so one
// runaway device can't either. The counters are Cloudflare's rate limiting
// bindings (wrangler.toml): per location and approximate, and nothing is stored.
// A missing or failing binding allows the request: a limiter must not break sync.
async function rateLimited(request, env, key) {
  const over = async (limiter, id) => {
    if (!limiter || !id) return false;
    try {
      return !(await limiter.limit({ key: id })).success;
    } catch (e) {
      return false;
    }
  };
  return (await over(env.IP_LIMIT, request.headers.get("CF-Connecting-IP"))) ||
         (await over(env.KEY_LIMIT, key));
}

export default {
  async fetch(request, env) {
    const origin = request.headers.get("Origin");
    const url = new URL(request.url);
    const key = url.searchParams.get("key");

    if (request.method === "OPTIONS")
      return new Response(null, { status: 204, headers: corsHeaders(origin) });

    // A browser request from an unlisted origin gets no CORS grant, so the
    // response is unreadable to the page — reject it outright to be explicit.
    if (origin && !ALLOWED_ORIGINS.has(origin))
      return json({ error: "origin not allowed" }, 403, origin);

    if (!key || !KEY_RE.test(key))
      return json({ error: "bad or missing key" }, 400, origin);

    const now = Date.now();

    if (request.method === "GET") {
      const raw = await env.LGMAX.get(key);
      // merging into nothing gives the cleaned row the same shape a PUT returns
      return json(raw ? merge(readStored(raw, now), {}) : {}, 200, origin);
    }

    if (request.method === "PUT") {
      // the app keeps the change and tries again after a minute or more
      if (await rateLimited(request, env, key))
        return json({ error: "too many saves, try again in a minute" }, 429, origin);
      const body = await request.text();
      if (body.length > MAX_BODY_BYTES)
        return json({ error: "payload too large" }, 413, origin);
      let parsed;
      try {
        parsed = JSON.parse(body || "{}");
      } catch (e) {
        return json({ error: "invalid json" }, 400, origin);
      }
      const { bundle: incoming, errors } = cleanBundle(parsed, now);
      if (errors.length) return json({ error: errors.join("; ") }, 400, origin);
      const raw = await env.LGMAX.get(key);
      const merged = merge(raw ? readStored(raw, now) : null, incoming);
      const out = JSON.stringify(merged);
      // The done-list only grows by union, so cap the merged row too: many
      // in-limit PUTs to one key must not build an unbounded value.
      if (merged.done.length > MAX_DONE || out.length > MAX_STORED_BYTES)
        return json({ error: "stored bundle too large" }, 413, origin);
      // KV writes are the scarce quota (bmerold/lgmax#5): a PUT that changes
      // nothing (a re-push, a pull-then-push) needn't write.
      if (!unchanged(raw, merged)) await env.LGMAX.put(key, out);
      return json(merged, 200, origin);
    }

    return json({ error: "method not allowed" }, 405, origin);
  },
};
