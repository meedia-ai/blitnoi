import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const source = name => readFileSync(new URL(`../python/blitnoi/_browser_assets/${name}.js`, import.meta.url), "utf8");
const runtime = () => {
  const context = vm.createContext({ self: {}, URL, Headers, Uint8Array, TextEncoder });
  vm.runInContext(source("worker"), context);
  return context;
};
const first = runtime(), second = runtime();
const bounded = runtime();
vm.runInContext("mediaMaxBytes = 8192", bounded);
const small = new Uint8Array([1]);
bounded.keepLocalMedia("one", small, "text/plain", null, {});
bounded.keepLocalMedia("one", small, "text/plain", null, {});
bounded.keepLocalMedia("two", small, "text/plain", null, {});
assert.throws(() => bounded.keepLocalMedia("three", small, "text/plain", null, {}), /local_media_budget_exhausted/);
assert.equal(vm.runInContext("mediaBytes", bounded), 8192);
bounded.clearLocalMedia();
assert.equal(vm.runInContext("mediaBytes", bounded), 0);
assert.equal(vm.runInContext("sessionMedia.size", bounded), 0);
assert.throws(() => bounded.keepLocalMedia("large", new Uint8Array(8193), "text/plain", null, {}), /local_media_budget_exhausted/);
bounded.keepLocalMedia("after", small, "text/plain", null, {});
for (const value of [0, 4095, 1073741825, true]) {
  await assert.rejects(runtime().init({local_media_max_bytes: value}), /Invalid local media byte budget/);
}
for (const config of [
  {payload_cache_policy: "unknown"}, {payload_cache_max_age_secs: -1},
  {payload_cache_max_age_secs: 31536001}, {payload_cache_max_age_secs: true},
]) {
  await assert.rejects(runtime().init(config), /Invalid local protocol cache/);
}
const url = "https://app.test/nested/media/session-a/" + "a".repeat(64) + ".bin";
first.url = url;
vm.runInContext(`sessionMedia.set(url, {data: new Uint8Array([0, 1, 2, 3, 4]), headers: {"Content-Type": "application/octet-stream"}})`, first);
const request = (headers = {}, method = "GET", reference = url) => ({ url: reference, method, headers });
const get = (headers, method, reference) => first.mediaResponse(request(headers, method, reference));
const etag = get().headers.ETag;
for (const [range, status, bytes] of [
  ["bytes=1-3", 206, [1, 2, 3]], ["bytes=3-", 206, [3, 4]],
  ["bytes=-2", 206, [3, 4]], ["bytes=0-999", 206, [0, 1, 2, 3, 4]],
  ["bytes=5-", 416, []], ["bytes=-0", 416, []], ["bytes=3-1", 416, []],
  ["bytes=0-1,3-4", 200, [0, 1, 2, 3, 4]],
]) {
  const response = get({Range: range});
  assert.equal(response.status, status);
  assert.deepEqual(Array.from(response.body || []), bytes);
}
assert.equal(get({Range: "bytes=1-2", "If-Range": '"old"'}).status, 200);
assert.equal(get({Range: "bytes=1-2", "If-Range": etag}).status, 206);
assert.equal(get({"If-None-Match": `"old", W/${etag}`}).status, 304);
const head = get({Range: "bytes=1-2"}, "HEAD");
assert.equal(head.status, 200);
assert.equal(head.body, null);
assert.equal(head.headers["Content-Length"], "5");
// Failed possession must be checked before every variant, including a 304.
for (const method of ["GET", "HEAD"]) {
  for (const headers of [{}, {Range: "bytes=1-2"}, {"If-None-Match": etag}]) {
    const denied = second.mediaResponse(request(headers, method));
    assert.equal(denied.status, 404);
    assert.equal(denied.headers["Cache-Control"], "no-store");
  }
}
assert.equal(get({}, "GET", url + "?alias=1").status, 404);
for (const [policy, cache] of [
  ["private", "private, no-cache"], ["sensitive", "no-store"],
  ["private-fresh", "private, max-age=73, immutable"], ["public", "public, max-age=73, immutable"],
]) {
  first.policy = policy;
  vm.runInContext("mediaPolicy = policy; mediaMaxAge = 73", first);
  for (const [headers, method] of [[{}, "GET"], [{}, "HEAD"], [{Range: "bytes=1-2"}, "GET"], [{"If-None-Match": etag}, "GET"]]) {
    assert.equal(get(headers, method).headers["Cache-Control"], cache);
  }
  assert.equal(first.mediaResponse({...request(), publicOnly: true}).status, policy === "public" ? 200 : 404);
}
vm.runInContext('mediaPolicy = "private"', first);

const timers = new Map(), ports = [];
let nextTimer = 0, hold = false;
const clients = new Map();
// A page of the runtime `worker`, which answers at once unless `hold` is set.
/**
 * @param {string} id
 * @param {vm.Context} worker
 */
const client = (id, worker) => ({ id, postMessage(message, [port]) {
  ports.push(port);
  if (!hold) { port.postMessage(worker.mediaResponse(message)); port.close(); }
}});
for (const [id, worker] of /** @type {[string, vm.Context][]} */ ([["first", first], ["second", second]])) {
  clients.set(id, client(id, worker));
}
const sw = vm.createContext({
  URL, Request, Response, MessageChannel, File,
  setTimeout(fn) { timers.set(++nextTimer, fn); return nextTimer; },
  clearTimeout(id) { timers.delete(id); },
  self: { addEventListener() {}, clients: {
    async get(id) { return clients.get(id); }, async matchAll() { return [...clients.values()]; },
  } },
});
vm.runInContext(source("sw"), sw);
const fetch = (clientId = "first", headers = {}) => sw.serveLocalMedia({clientId, request: new Request(url, {headers})});
const own = await fetch();
assert.equal(own.status, 200);
assert.deepEqual(Array.from(new Uint8Array(await own.arrayBuffer())), [0, 1, 2, 3, 4]);
assert.equal((await fetch("second", {"If-None-Match": etag})).status, 404);
assert.equal((await fetch("gone")).status, 404);
assert.equal((await fetch("")).status, 404);
const publicUrl = url.replace("session-a", "public-" + "b".repeat(32));
first.publicUrl = publicUrl;
vm.runInContext('sessionMedia.set(publicUrl, sessionMedia.get(url))', first);
const publicFetch = headers => sw.serveLocalMedia({clientId: "second", request: new Request(publicUrl, {headers})});
// A public-looking scope cannot bypass the producer's actual private policy.
assert.equal((await publicFetch()).status, 404);
vm.runInContext('mediaPolicy = "public"', first);
assert.equal((await publicFetch()).status, 200);
assert.equal((await publicFetch({"If-None-Match": etag})).status, 304);
assert.equal((await publicFetch({Range: "bytes=1-2"})).status, 206);
const producer = clients.get("first");
clients.delete("first");
assert.equal((await publicFetch()).status, 404);
clients.set("first", producer);
vm.runInContext('mediaPolicy = "private"', first);
for (let i = 0; i < 15; i++) clients.set(`extra-${i}`, {id: `extra-${i}`});
assert.equal((await publicFetch()).status, 503);
for (let i = 0; i < 15; i++) clients.delete(`extra-${i}`);
// Bound pending work and release slots and ports even when the runtime stalls.
hold = true;
const pending = Array.from({length: 16}, () => fetch());
assert.equal((await fetch()).status, 503);
for (const timer of [...timers.values()]) timer();
assert.ok((await Promise.all(pending)).every(response => response.status === 503));
assert.equal(timers.size, 0);
hold = false;
assert.equal((await fetch()).status, 200);
// The global cap bounds a public lookup's fan-out across many pages, too.
hold = true;
const globalPending = [];
for (let i = 0; i < 4; i++) {
  const id = `global-${i}`;
  clients.set(id, {...producer, id});
  for (let j = 0; j < 16; j++) globalPending.push(fetch(id));
}
assert.equal((await fetch()).status, 503);
for (const timer of [...timers.values()]) timer();
assert.ok((await Promise.all(globalPending)).every(response => response.status === 503));
for (let i = 0; i < 4; i++) clients.delete(`global-${i}`);
assert.equal(timers.size, 0);
hold = false;
assert.equal((await fetch()).status, 200);
clients.get("first").postMessage = () => { throw new Error("client closed"); };
assert.equal((await fetch()).status, 503);
assert.equal(timers.size, 0);
// An upload is answered once its page has handed the file to the worker:
// the frontend sends the rerun that names the file on that answer, and the
// rerun must not reach the worker first.
/** @type {string[]} */
const handed = [];
/** @type {((port: MessagePort) => void)[]} */
const takers = [];
clients.set("uploader", { id: "uploader", postMessage(message, [port]) {
  ports.push(port);
  handed.push(message.type);
  takers.shift()?.(port);
}});
/** @returns {Promise<MessagePort>} the reply port of the page's next message */
const nextMessage = () => new Promise(resolve => { takers.push(resolve); });
const settle = () => new Promise(resolve => { setImmediate(resolve); });
const uploadUrl = "https://app.test/nested/_stcore/upload_file/session-a/file-1";
/** @param {string} method */
const upload = method => {
  const form = new FormData();
  form.append("file", new File([new Uint8Array([7, 8])], "notes.txt", { type: "text/plain" }));
  let answered = false;
  const response = sw.handleUpload({
    clientId: "uploader",
    request: new Request(uploadUrl, method === "DELETE" ? { method } : { method, body: form }),
  }).then((/** @type {Response} */ answer) => { answered = true; return answer; });
  return { response, answered: () => answered };
};
for (const [method, type] of [["PUT", "blitnoi-upload"], ["DELETE", "blitnoi-upload-delete"]]) {
  const taken = nextMessage();
  const sent = upload(method);
  const port = await taken;
  for (let i = 0; i < 5; i++) await settle();
  assert.equal(sent.answered(), false, `${method} answered before the page took it`);
  assert.equal(handed.at(-1), type);
  port.postMessage(null);
  port.close();
  assert.equal((await sent.response).status, 204);
}
assert.equal(timers.size, 0);
// A page that never takes the file fails the upload rather than lose it.
const taken = nextMessage();
const unanswered = upload("PUT");
await taken;
for (const timer of [...timers.values()]) timer();
assert.equal((await unanswered.response).status, 503);
assert.equal(timers.size, 0);
for (const port of ports) port.close();
console.log("Local media ranges, isolation, routing, admission and upload hand-over passed");
