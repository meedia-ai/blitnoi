// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
// Blitnoï in the browser (docs/specs/wasm_spike.md): the Service Worker that
// serves what the frontend fetches by URL from the app's session, which
// lives in a worker of the page: the media files of `st.image`, `st.audio`,
// `st.video` and the download buttons, whose URLs carry a session scope and
// are answered by the requesting page's live runtime; and the uploads of
// `st.file_uploader`, which the frontend PUTs at
// `/_stcore/upload_file/<session>/<file>` and which go to the page, and
// from it to the worker.

"use strict";

const SCOPED_MEDIA_PATH = /(^|\/)media\/[^/]+\/[^/]+$/;
const PUBLIC_MEDIA_PATH = /(^|\/)media\/public-[a-f0-9]{32}\/[a-f0-9]{64}(?:\.[^/]+)?$/;
/** @type {Map<string, number>} */
const pendingMedia = new Map();
let pendingMediaTotal = 0;
// The script's global scope, which the WebWorker library types as a plain
// worker's.
const worker = /** @type {ServiceWorkerGlobalScope} */ (/** @type {unknown} */ (self));

worker.addEventListener("install", () => {
  worker.skipWaiting();
});

worker.addEventListener("activate", (event) => {
  event.waitUntil(worker.clients.claim());
});

worker.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (url.origin !== worker.location.origin || url.pathname.includes("/static/")) return;
  if (SCOPED_MEDIA_PATH.test(url.pathname)) {
    event.respondWith(serveLocalMedia(event));
    return;
  }
  // A page of a multipage app has a URL of its own, which the static
  // server has no file for: the app's page answers, as the server's would.
  if (event.request.mode === "navigate" && !/\.[a-z0-9]+$/i.test(url.pathname)) {
    event.respondWith(serveApp(event.request));
    return;
  }
  if (url.pathname.includes("/_stcore/upload_file/")) {
    event.respondWith(handleUpload(event));
  }
});

/**
 * @param {number} [status]
 * @returns {Response}
 */
function mediaFailure(status = 404) {
  return new Response(null, { status, headers: { "Cache-Control": "no-store" } });
}

/**
 * @param {FetchEvent} event
 * @returns {Promise<Response>}
 */
async function serveLocalMedia(event) {
  const request = event.request;
  if (request.method !== "GET" && request.method !== "HEAD") return mediaFailure(405);
  if (PUBLIC_MEDIA_PATH.test(new URL(request.url).pathname)) {
    // Public is an explicit producer policy, independently checked by each
    // runtime. Discover live producers without retaining bodies or grants in
    // CacheStorage; restarting the Service Worker needs no restored registry.
    const clients = await worker.clients.matchAll({ type: "window" });
    if (clients.length > 16) return mediaFailure(503);
    if (!clients.length) return mediaFailure();
    let unavailable = false;
    try {
      return await Promise.any(clients.map(async (client) => {
        const response = await askMedia(client, request, true);
        if (response.status === 404 || response.status === 503) {
          unavailable ||= response.status === 503;
          throw new Error("No public media at this runtime");
        }
        return response;
      }));
    } catch (_) {
      return mediaFailure(unavailable ? 503 : 404);
    }
  }
  // A copied URL is not a credential. Only the runtime of the requesting
  // page can answer. This also survives Service Worker suspension/restart.
  if (!event.clientId) return mediaFailure();
  const client = await worker.clients.get(event.clientId);
  if (!client) return mediaFailure();
  return askMedia(client, request, false);
}

/**
 * Asks the page of `client` for a media file, through a MessageChannel.
 *
 * @param {Client} client
 * @param {Request} request
 * @param {boolean} publicOnly
 * @returns {Promise<Response>}
 */
async function askMedia(client, request, publicOnly) {
  const count = pendingMedia.get(client.id) ?? 0;
  if (count >= 16 || pendingMediaTotal >= 64) return mediaFailure(503);
  pendingMedia.set(client.id, count + 1);
  pendingMediaTotal++;
  try {
    return await new Promise((resolve) => {
      const channel = new MessageChannel();
      /** @param {Response} response */
      const finish = (response) => {
        clearTimeout(timeout);
        channel.port1.close();
        resolve(response);
      };
      const timeout = setTimeout(() => finish(mediaFailure(503)), 10000);
      channel.port1.onmessage = ({ data }) => {
        try {
          finish(new Response(data.body, { status: data.status, headers: data.headers }));
        } catch (_) {
          finish(mediaFailure(503));
        }
      };
      try {
        client.postMessage({
          type: "blitnoi-media-request", url: request.url, method: request.method,
          headers: Object.fromEntries(request.headers), publicOnly,
        }, [channel.port2]);
      } catch (_) {
        channel.port2.close();
        finish(mediaFailure(503));
      }
    });
  } finally {
    pendingMediaTotal--;
    const remaining = (pendingMedia.get(client.id) ?? 1) - 1;
    if (remaining) pendingMedia.set(client.id, remaining);
    else pendingMedia.delete(client.id);
  }
}

/**
 * @param {Request} request
 * @returns {Promise<Response>}
 */
async function serveApp(request) {
  const scope = new URL(worker.registration.scope);
  if (request.url.replace(/\?.*$/, "") === scope.href) return fetch(request);
  return fetch(new URL("index.html", scope).href);
}

/**
 * @param {FetchEvent} event
 * @returns {Promise<Response>}
 */
async function handleUpload(event) {
  const request = event.request;
  const parts = new URL(request.url).pathname.split("/");
  const fileId = parts[parts.length - 1];
  const client = await worker.clients.get(event.clientId);
  if (request.method === "DELETE") {
    if (client) await handOver(client, { type: "blitnoi-upload-delete", fileId }, []);
    return new Response(null, { status: 204 });
  }
  if (request.method !== "PUT" && request.method !== "POST") {
    return new Response(null, { status: 405 });
  }
  let file = null;
  try {
    const form = await request.formData();
    for (const value of form.values()) {
      if (value instanceof File) {
        file = value;
        break;
      }
    }
  } catch (error) {
    return new Response(`The upload is not a form: ${error}`, { status: 400 });
  }
  if (file === null) return new Response("The form holds no file.", { status: 400 });
  if (!client) return new Response("No page to hand the file to.", { status: 409 });
  const data = new Uint8Array(await file.arrayBuffer());
  const handed = await handOver(
    client,
    { type: "blitnoi-upload", fileId, name: file.name, mime: file.type || "application/octet-stream", data },
    [data.buffer]
  );
  if (!handed) return new Response("The page did not take the file.", { status: 503 });
  return new Response(null, { status: 204 });
}

/**
 * Hands a message to the page of `client`, and waits until the page has
 * passed it to its worker. The frontend sends the rerun that names an
 * uploaded file once the upload's response comes; answering before the page
 * acknowledges would let that rerun reach the worker first, since a Service
 * Worker's messages and a fetch's response come by different task sources.
 * From the page, the file and then the rerun go to the worker in order.
 *
 * @param {Client} client
 * @param {object} message
 * @param {Transferable[]} transfer
 * @returns {Promise<boolean>} whether the page acknowledged within 10 s
 */
function handOver(client, message, transfer) {
  return new Promise((resolve) => {
    const channel = new MessageChannel();
    /** @param {boolean} handed */
    const finish = (handed) => {
      clearTimeout(timeout);
      channel.port1.close();
      resolve(handed);
    };
    const timeout = setTimeout(() => finish(false), 10000);
    channel.port1.onmessage = () => finish(true);
    try {
      client.postMessage(message, [channel.port2, ...transfer]);
    } catch (_) {
      channel.port2.close();
      finish(false);
    }
  });
}
