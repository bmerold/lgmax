// Run with `node --test sync/worker.test.mjs`. Drives the Worker's fetch with an in-memory KV.
import test from "node:test";
import assert from "node:assert/strict";
import worker from "./worker.js";

const KEY = "testkey-0001";

// A KV stand-in that counts calls, plus optional rate limiters.
function makeEnv(limits = {}) {
  const rows = new Map(), calls = { get: 0, put: 0 };
  const limiter = max => {
    const seen = new Map();
    return { limit: async ({ key }) => {
      seen.set(key, (seen.get(key) || 0) + 1);
      return { success: seen.get(key) <= max };
    } };
  };
  const env = { LGMAX: {
    get: async k => { calls.get++; return rows.get(k) ?? null; },
    put: async (k, v) => { calls.put++; rows.set(k, v); },
  } };
  if (limits.key) env.KEY_LIMIT = limiter(limits.key);
  if (limits.ip) env.IP_LIMIT = limiter(limits.ip);
  return { env, rows, calls };
}

const send = (env, method, body, key = KEY, ip = "192.0.2.1") =>
  worker.fetch(new Request("https://sync.test/?key=" + key, {
    method, headers: { "CF-Connecting-IP": ip, Origin: "http://localhost:8000" },
    body: body && JSON.stringify(body) }), env);

const bundle = (over = {}) => ({
  v: 1, done: ["a", "b"], play: { sec: 1, leg: 0, node: 2 }, starter: "Squirtle",
  trading: false, approach: "max", version: "lg", dex: { Abra: true, Mew: false }, ts: 1000, ...over });

test("an unchanged PUT does not write, whatever the key and array order", async () => {
  const { env, calls } = makeEnv();
  await send(env, "PUT", bundle());
  assert.equal(calls.put, 1);
  await send(env, "PUT", bundle());
  const r = await send(env, "PUT", bundle({ done: ["b", "a"], dex: { Mew: false, Abra: true },
                                            play: { node: 2, leg: 0, sec: 1 } }));
  await send(env, "PUT", bundle({ done: ["b"], dex: { Mew: false }, ts: 900 }));
  assert.equal(calls.put, 1);
  assert.equal(r.status, 200);
  assert.deepEqual((await r.json()).done.sort(), ["a", "b"]);
});

test("a row in another order is left alone", async () => {
  const { env, rows, calls } = makeEnv();
  await send(env, "PUT", bundle());
  const row = JSON.parse(rows.get(KEY));
  rows.set(KEY, JSON.stringify(Object.fromEntries(
    Object.entries({ ...row, done: ["b", "a"], dex: { Mew: false, Abra: true } }).reverse())));
  await send(env, "PUT", bundle());
  assert.equal(calls.put, 1);
});

test("every real change writes, a newer ts alone included", async () => {
  const { env, rows, calls } = makeEnv();
  let puts = 0;
  for (const over of [{}, { ts: 1001 }, { ts: 1001, done: ["c"] }, { ts: 1002, trading: true },
                      { ts: 1003, dex: { Abra: false } }, { ts: 1004, play: { sec: 2, leg: 0, node: 0 } }]) {
    await send(env, "PUT", bundle(over));
    assert.equal(calls.put, ++puts, JSON.stringify(over));
  }
  assert.equal(JSON.parse(rows.get(KEY)).ts, 1004);
});

test("a malformed row and a far-future ts are repaired by one write", async () => {
  const { env, rows, calls } = makeEnv();
  for (const raw of ["not json", "null", "[]", JSON.stringify(bundle({ ts: 9e15 }))]) {
    rows.set(KEY, raw);
    const before = calls.put;
    await send(env, "PUT", bundle());
    assert.equal(calls.put, before + 1, raw);
    assert.ok(JSON.parse(rows.get(KEY)).ts <= Date.now());
  }
});

test("two devices converge", async () => {
  const { env } = makeEnv();
  await send(env, "PUT", bundle({ done: ["a", "b"], dex: { Abra: true, Mew: false }, ts: 2000 }));
  // the older device pushes last: its stops and new dex keys count, its choices don't
  await send(env, "PUT", bundle({ done: ["b", "c"], dex: { Abra: false, Onix: true },
                                  starter: "Bulbasaur", trading: true, ts: 1500 }));
  const a = await (await send(env, "GET")).json();
  assert.deepEqual(a.done.sort(), ["a", "b", "c"]);
  assert.deepEqual(a.dex, { Abra: true, Onix: true, Mew: false });
  assert.deepEqual([a.starter, a.trading, a.ts], ["Squirtle", false, 2000]);
});

test("a push of only the new stops keeps the stored ones", async () => {
  const { env } = makeEnv();
  await send(env, "PUT", bundle());
  const r = await send(env, "PUT", bundle({ done: ["c"], ts: 1100 }));
  assert.deepEqual((await r.json()).done.sort(), ["a", "b", "c"]);
});

test("PUTs are limited per key and per address, before any KV call", async () => {
  const byKey = makeEnv({ key: 2 });
  for (let i = 0; i < 2; i++) await send(byKey.env, "PUT", bundle({ ts: 1000 + i }));
  const calls = { ...byKey.calls };
  const r = await send(byKey.env, "PUT", bundle({ ts: 5000 }));
  assert.equal(r.status, 429);
  assert.equal(r.headers.get("Access-Control-Allow-Origin"), "http://localhost:8000");
  assert.deepEqual(byKey.calls, calls);
  assert.equal((await send(byKey.env, "PUT", bundle(), "otherkey-1")).status, 200);
  assert.equal((await send(byKey.env, "GET")).status, 200);

  const byIp = makeEnv({ ip: 3 });
  const codes = [];
  for (let i = 0; i < 5; i++) codes.push((await send(byIp.env, "PUT", bundle(), "randomkey-" + i)).status);
  assert.deepEqual(codes, [200, 200, 200, 429, 429]);
  assert.equal(byIp.calls.put, 3);
  assert.equal((await send(byIp.env, "PUT", bundle(), "randomkey-9", "192.0.2.2")).status, 200);
});

test("a failing limiter does not block sync", async () => {
  const { env } = makeEnv();
  env.KEY_LIMIT = { limit: async () => { throw new Error("down"); } };
  assert.equal((await send(env, "PUT", bundle())).status, 200);
});
