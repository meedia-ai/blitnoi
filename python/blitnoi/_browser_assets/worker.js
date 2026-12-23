// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
// Blitnoï in the browser (docs/specs/wasm_spike.md): the module worker that
// holds Pyodide and the app's session. The page's shim sends it `{type:
// "init", config}` once, then session protocol frames as `{type: "back",
// socketId, data}`; it answers `{type: "ready"}`, then `{type: "forward",
// socketId, data}`, and `{type: "log" | "error" | "fatal", text}`. The
// uploads the Service Worker took come as `{type: "upload", …}`, and
// `{type: "reset"}` puts the persisted folders back to their first state.
//
// `config` is blitnoi-app.json, which `blitnoi pack` writes: where Pyodide
// is, the packages and wheels to load, the app's files (one by one, or an
// archive unpacked at `root`), the folders on `sys.path`, a prelude to run
// first, the script, and the folders kept in the browser between visits
// (`persist`).

"use strict";

/**
 * blitnoi-app.json, as `blitnoi pack` writes it.
 *
 * @typedef {object} AppConfig
 * @property {string} pyodide
 * @property {string[]} packages
 * @property {string[]} wheels
 * @property {string} script
 * @property {string[]} [micropip]
 * @property {string[]} [micropip_no_deps]
 * @property {string} [root]
 * @property {string} [archive]
 * @property {Record<string, string>} [files]
 * @property {string[]} [persist]
 * @property {string} [prelude]
 * @property {string[]} [sys_path]
 * @property {string} [payload_cache_policy]
 * @property {number} [payload_cache_max_age_secs]
 * @property {number} [local_media_max_bytes]
 */
/**
 * The emscripten file system, as far as the worker uses it.
 *
 * @typedef {object} PyodideFS
 * @property {(path: string) => void} mkdirTree
 * @property {(path: string, data: Uint8Array) => void} writeFile
 * @property {(path: string) => {exists: boolean}} analyzePath
 * @property {(from: string, to: string) => void} rename
 * @property {(type: unknown, options: object, path: string) => void} mount
 * @property {{IDBFS: unknown}} filesystems
 * @property {(populate: boolean, done: (error: unknown) => void) => void} syncfs
 */
/**
 * Pyodide, as far as the worker uses it; what Python returns is a proxy.
 *
 * @typedef {object} Pyodide
 * @property {string} version
 * @property {PyodideFS} FS
 * @property {{set: (name: string, value: unknown) => void}} globals
 * @property {(value: unknown) => unknown} toPy
 * @property {(names: string[], options: {messageCallback: () => void}) => Promise<unknown>} loadPackage
 * @property {(code: string) => Promise<unknown>} runPythonAsync
 * @property {(code: string) => unknown} runPython
 * @property {(data: Uint8Array, format: string, options: {extractDir: string}) => void} unpackArchive
 */
/**
 * The app's session, blitnoi._browser's, behind its proxy.
 *
 * @typedef {object} Session
 * @property {(data: Uint8Array) => boolean} handle
 * @property {(fileId: string, name: string, mime: string, data: Uint8Array) => void} upload
 * @property {(fileId: string) => void} remove_upload
 */
/** @typedef {{data: Uint8Array, headers: Record<string, string>, charge: number}} LocalMedia */
/** @typedef {{status: number, headers: Record<string, string>, body: Uint8Array | null}} MediaReply */

/** @type {Session | null} */
let session = null;
/** @type {{pyodide: Pyodide, persisted: string[]} | null} */
let runtime = null;
let socketId = 0;
let mediaPolicy = "private";
let mediaMaxAge = 300;
let mediaMaxBytes = 67108864;
let mediaBytes = 0;
/** @type {(Uint8Array | (() => void))[]} */
const queued = [];
// Media belong to this page's live runtime, not origin-wide disk
// CacheStorage. Full scoped references are the keys, independent of dedup IDs.
/** @type {Map<string, LocalMedia>} */
const sessionMedia = new Map();

/**
 * @param {string} reference
 * @param {Uint8Array} data
 * @param {string} mime
 * @param {string | null | undefined} downloadName
 * @param {Record<string, string>} headers
 */
function keepLocalMedia(reference, data, mime, downloadName, headers) {
  if (sessionMedia.has(reference)) return;
  const encoder = new TextEncoder();
  const charge = Math.max(4096, data.byteLength + encoder.encode(mime).length
    + 4 * encoder.encode(downloadName || "").length);
  if (mediaBytes + charge > mediaMaxBytes) throw new Error("local_media_budget_exhausted");
  sessionMedia.set(reference, { data: data.slice(), headers, charge });
  mediaBytes += charge;
}

/** @param {string} url */
function removeLocalMedia(url) {
  const reference = new URL(url.replace(/^\//, ""), new URL("./", self.location.href)).href;
  const entry = sessionMedia.get(reference);
  if (!entry) return;
  sessionMedia.delete(reference);
  mediaBytes -= entry.charge;
}

function clearLocalMedia() {
  sessionMedia.clear();
  mediaBytes = 0;
}

/**
 * @param {object} message
 * @param {Transferable[]} [transfer]
 */
function post(message, transfer) {
  self.postMessage(message, transfer || []);
}

/** @param {unknown} text */
function log(text) {
  post({ type: "log", text: String(text) });
}

/**
 * @param {string} url
 * @returns {Promise<Uint8Array>}
 */
async function fetchBytes(url) {
  const response = await fetch(url);
  if (!response.ok) throw new Error(`cannot fetch ${url}: ${response.status}`);
  return new Uint8Array(await response.arrayBuffer());
}

/** @param {AppConfig} config */
async function init(config) {
  mediaPolicy = config.payload_cache_policy ?? "private";
  mediaMaxAge = config.payload_cache_max_age_secs ?? 300;
  mediaMaxBytes = config.local_media_max_bytes ?? 67108864;
  if (!["private", "sensitive", "public", "private-fresh"].includes(mediaPolicy)
      || !Number.isInteger(mediaMaxAge) || mediaMaxAge < 0 || mediaMaxAge > 31536000) {
    throw new Error("Invalid local protocol cache policy or maximum age");
  }
  if (!Number.isInteger(mediaMaxBytes) || mediaMaxBytes < 4096 || mediaMaxBytes > 1073741824) {
    throw new Error("Invalid local media byte budget");
  }
  const t0 = Date.now();
  const here = self.location.href;
  const indexURL = new URL(config.pyodide, here).href;
  const { loadPyodide } = /** @type {{loadPyodide: (options: {indexURL: string}) => Promise<Pyodide>}} */ (
    await import(indexURL + "pyodide.mjs")
  );
  const pyodide = await loadPyodide({ indexURL });
  log(`Pyodide ${pyodide.version} ready in ${Date.now() - t0} ms`);
  const packages = [...config.packages];
  const micropip = config.micropip || [];
  const micropipNoDeps = config.micropip_no_deps || [];
  if (micropip.length || micropipNoDeps.length) packages.push("micropip");
  const wheels = config.wheels.map((wheel) => new URL(wheel, here).href);
  await pyodide.loadPackage([...packages, ...wheels], { messageCallback: () => {} });
  log(`packages loaded in ${Date.now() - t0} ms`);
  if (micropip.length || micropipNoDeps.length) {
    pyodide.globals.set("_blitnoi_micropip", pyodide.toPy(micropip));
    pyodide.globals.set("_blitnoi_micropip_no_deps", pyodide.toPy(micropipNoDeps));
    await pyodide.runPythonAsync(`
import micropip
if _blitnoi_micropip:
    await micropip.install(list(_blitnoi_micropip))
if _blitnoi_micropip_no_deps:
    await micropip.install(list(_blitnoi_micropip_no_deps), deps=False)
`);
    log(`micropip done in ${Date.now() - t0} ms`);
  }
  // The app's files, at their paths.
  const root = config.root || "/app";
  pyodide.FS.mkdirTree(root);
  if (config.archive) {
    const bytes = await fetchBytes(new URL(config.archive, here).href);
    pyodide.unpackArchive(bytes, "zip", { extractDir: root });
  }
  for (const [path, url] of Object.entries(config.files || {})) {
    const dir = path.slice(0, path.lastIndexOf("/"));
    if (dir) pyodide.FS.mkdirTree(dir);
    pyodide.FS.writeFile(path, await fetchBytes(new URL(url, here).href));
  }
  // The folders kept in the browser (IndexedDB): what the archive holds
  // is their first state, copied aside for a reset.
  const persisted = (config.persist || []).map((folder) => `${root}/${folder}`);
  for (const folder of persisted) {
    const initial = folder + ".initial";
    if (pyodide.FS.analyzePath(folder).exists) pyodide.FS.rename(folder, initial);
    else pyodide.FS.mkdirTree(initial);
    pyodide.FS.mkdirTree(folder);
    pyodide.FS.mount(pyodide.FS.filesystems.IDBFS, {}, folder);
  }
  if (persisted.length) {
    await syncFS(pyodide, true);
    pyodide.globals.set("_blitnoi_persisted", pyodide.toPy(persisted));
    const fresh = /** @type {{toJs: () => string[]}} */ (pyodide.runPython(`
import os, shutil
fresh = []
for folder in _blitnoi_persisted:
    if not os.listdir(folder):
        shutil.copytree(folder + ".initial", folder, dirs_exist_ok=True)
        fresh.append(folder)
fresh
`)).toJs();
    if (fresh.length) await syncFS(pyodide, false);
    post({ type: "persist", state: fresh.length ? "fresh" : "restored", folders: persisted });
  }
  let prelude = "";
  if (config.prelude) {
    prelude = new TextDecoder().decode(await fetchBytes(new URL(config.prelude, here).href));
  }
  // What Python calls with each session frame's bytes, a Uint8Array.
  pyodide.globals.set("_blitnoi_post", (/** @type {Uint8Array} */ data) => {
    const bytes = data.slice();
    post({ type: "forward", socketId, data: bytes }, [bytes.buffer]);
  });
  // What Python calls with each media file the script registers: their
  // bodies stay in this runtime.
  pyodide.globals.set("_blitnoi_media", (
    /** @type {string} */ url,
    /** @type {Uint8Array} */ data,
    /** @type {string} */ mime,
    /** @type {string | null} */ downloadName,
  ) => {
    /** @type {Record<string, string>} */
    const headers = { "Content-Type": mime };
    if (downloadName) {
      // As the server writes it: the plain form the frontend reads, and
      // the encoded one for a name beyond ASCII.
      const ascii = downloadName.replace(/[^\x20-\x7e]/g, "_").replace(/["\\]/g, "_");
      headers["Content-Disposition"] =
        `attachment; filename="${ascii}"; filename*=UTF-8''${encodeURIComponent(downloadName)}`;
    }
    const reference = new URL(url.replace(/^\//, ""), new URL("./", here)).href;
    keepLocalMedia(reference, data, mime, downloadName, headers);
  });
  pyodide.globals.set("_blitnoi_script", config.script);
  pyodide.globals.set("_blitnoi_media_policy", mediaPolicy);
  pyodide.globals.set("_blitnoi_media_max_age", mediaMaxAge);
  pyodide.globals.set("_blitnoi_media_max_bytes", mediaMaxBytes);
  pyodide.globals.set("_blitnoi_media_reset", clearLocalMedia);
  pyodide.globals.set("_blitnoi_media_remove", removeLocalMedia);
  pyodide.globals.set("_blitnoi_root", root);
  pyodide.globals.set("_blitnoi_sys_path", pyodide.toPy(config.sys_path || []));
  pyodide.globals.set("_blitnoi_prelude", prelude);
  session = /** @type {Session} */ (pyodide.runPython(`
import os, sys
from pyodide.ffi import to_js

os.chdir(_blitnoi_root)
sys.path[:0] = list(_blitnoi_sys_path)
if _blitnoi_prelude:
    exec(compile(_blitnoi_prelude, "blitnoi-prelude.py", "exec"), {"__name__": "blitnoi_prelude"})

from blitnoi import _browser

def _send(data):
    _blitnoi_post(to_js(data))

def _media(url, data, mimetype, download_name):
    _blitnoi_media(url, to_js(data), mimetype, download_name)

_browser.start(_blitnoi_script, _send, media=_media,
               media_cache_policy=str(_blitnoi_media_policy),
               media_cache_max_age=int(_blitnoi_media_max_age),
               media_max_bytes=int(_blitnoi_media_max_bytes),
               media_reset=_blitnoi_media_reset, media_remove=_blitnoi_media_remove)
`));
  runtime = { pyodide, persisted };
  log(`session ready in ${Date.now() - t0} ms`);
  post({ type: "ready" });
  for (const item of queued.splice(0)) {
    if (typeof item === "function") item();
    else handle(item);
  }
}

/**
 * @param {Pyodide} pyodide
 * @param {boolean} populate
 * @returns {Promise<void>}
 */
function syncFS(pyodide, populate) {
  return new Promise((resolve, reject) => {
    pyodide.FS.syncfs(populate, (error) => (error ? reject(error) : resolve()));
  });
}

// What changed in the persisted folders goes to IndexedDB after each run.
let persistSync = Promise.resolve();
let persistDirty = false;
let persisting = false;
function persist() {
  if (runtime === null || !runtime.persisted.length) return;
  persistDirty = true;
  if (persisting) return;
  persisting = true;
  persistSync = (async () => {
    try {
      while (persistDirty) {
        persistDirty = false;
        await syncFS(runtime.pyodide, false);
      }
    } catch (error) {
      post({ type: "error", text: `cannot persist: ${String(error)}` });
    } finally {
      persisting = false;
    }
  })();
}

// The persisted folders back to their first state, then the page reloads.
async function resetPersisted() {
  if (runtime === null) return;
  await persistSync;
  runtime.pyodide.runPython(`
import os, shutil
for folder in _blitnoi_persisted:
    for name in os.listdir(folder):
        path = os.path.join(folder, name)
        shutil.rmtree(path) if os.path.isdir(path) else os.remove(path)
    shutil.copytree(folder + ".initial", folder, dirs_exist_ok=True)
`);
  await syncFS(runtime.pyodide, false);
  post({ type: "reset-done" });
}

/**
 * @param {Uint8Array} data
 * @param {number} [connectionId]
 */
function handle(data, connectionId = 0) {
  socketId = connectionId;
  try {
    if (session?.handle(data)) persist();
  } catch (error) {
    post({ type: "fatal", text: String(error) });
  }
}

/**
 * The answer to a media request the Service Worker relays.
 *
 * @param {{url: string, method: string, headers: Record<string, string>, publicOnly: boolean}} message
 * @returns {MediaReply}
 */
function mediaResponse(message) {
  /** @returns {MediaReply} */
  const missing = (status = 404) => ({ status, headers: { "Cache-Control": "no-store" }, body: null });
  if (message.publicOnly && mediaPolicy !== "public") return missing();
  const entry = sessionMedia.get(message.url);
  if (!entry) return missing();
  if (message.method !== "GET" && message.method !== "HEAD") return missing(405);
  const id = (new URL(message.url).pathname.split("/").pop() ?? "").split(".")[0];
  const etag = `"${id}"`;
  const cache = mediaPolicy === "sensitive" ? "no-store"
    : mediaPolicy === "private" ? "private, no-cache"
    : `${mediaPolicy === "public" ? "public" : "private"}, max-age=${mediaMaxAge}, immutable`;
  /** @type {Record<string, string>} */
  const headers = { ...entry.headers, "Cache-Control": cache, ETag: etag,
    "Accept-Ranges": "bytes", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer" };
  const request = new Headers(message.headers);
  const condition = request.get("If-None-Match");
  if (condition && condition.split(",").some((part) => {
    const tag = part.trim();
    return tag === "*" || tag.replace(/^W\//, "") === etag;
  })) return { status: 304, headers, body: null };
  const length = entry.data.byteLength;
  let start = 0, end = length - 1, status = 200;
  const range = request.get("Range");
  const ifRange = request.get("If-Range");
  if (message.method === "GET" && range && (!ifRange || ifRange === etag)) {
    const match = /^bytes=(\d*)-(\d*)$/.exec(range);
    // Ignore unsupported/malformed/multiple ranges; reject valid unsatisfiable ones.
    if (match && (match[1] || match[2])) {
      if (match[1]) {
        start = Number(match[1]);
        if (match[2]) end = Math.min(Number(match[2]), end);
      } else {
        start = Math.max(0, length - Number(match[2]));
      }
      if (!Number.isSafeInteger(start) || start > end || start >= length) {
        return { status: 416, headers: { ...headers, "Content-Range": `bytes */${length}` }, body: null };
      }
      status = 206;
      headers["Content-Range"] = `bytes ${start}-${end}/${length}`;
    }
  }
  headers["Content-Length"] = String(end - start + 1);
  return { status, headers, body: message.method === "HEAD" ? null : entry.data.slice(start, end + 1) };
}

self.onmessage = (event) => {
  const message = event.data;
  if (message.type === "blitnoi-media-request" && event.ports[0]) {
    const response = mediaResponse(message);
    event.ports[0].postMessage(response, response.body ? [response.body.buffer] : []);
    event.ports[0].close();
  } else if (message.type === "init") {
    init(message.config).catch((error) => {
      post({ type: "fatal", text: `cannot start: ${String((error && error.stack) || error)}` });
    });
  } else if (message.type === "back") {
    if (session === null) queued.push(message.data);
    else handle(message.data, message.socketId);
  } else if (message.type === "upload") {
    const upload = () => session?.upload(message.fileId, message.name, message.mime, message.data);
    if (session === null) queued.push(upload);
    else upload();
  } else if (message.type === "upload-delete") {
    const remove = () => session?.remove_upload(message.fileId);
    if (session === null) queued.push(remove);
    else remove();
  } else if (message.type === "reset") {
    resetPersisted().catch((error) => post({ type: "error", text: `cannot reset: ${String(error)}` }));
  }
};
