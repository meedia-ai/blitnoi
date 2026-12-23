// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
// Blitnoï in the browser (docs/specs/wasm_spike.md): what the page runs
// before the session frontend, so that the frontend's session socket reaches
// the worker that holds Pyodide, through the local transport factory
// `window.__blitnoiCreateSessionSocket` (the browser's WebSocket constructor
// stays intact), and its fetches of `/_stcore/health` and
// `/_stcore/host-config` get their answers here; the Service Worker of
// blitnoi-sw.js serves the rest.

(function () {
  "use strict";

  const worker = new Worker("./blitnoi-worker.js", { type: "module" });
  // The frontend's sockets, given once the session is ready: the page shows
  // its frame while Pyodide loads.
  /** @type {Set<BlitnoiSocket>} */
  const sockets = new Set();
  let socketId = 0;
  /** @type {Error | null} */
  let fatalError = null;
  /** @type {() => void} */
  let readyResolve;
  /** @type {(error: Error) => void} */
  let readyReject;
  /** @type {Promise<void>} */
  const ready = new Promise((resolve, reject) => { readyResolve = resolve; readyReject = reject; });
  // Initialization may fail before the frontend asks for its connection.
  ready.catch(() => {});
  /** @param {string} text */
  function fail(text) {
    fatalError = new Error(text);
    readyReject(fatalError);
    for (const socket of sockets) socket.close(1011, "Local session failed");
    console.error("[blitnoi]", text);
  }
  worker.onerror = (event) => fail(event.message || "Worker failed");

  worker.onmessage = (event) => {
    const message = event.data;
    if (message.type === "ready") {
      readyResolve();
      // eslint-disable-next-line no-console -- the page's console is where the session reports
      console.log("[blitnoi] session ready");
    } else if (message.type === "forward") {
      for (const socket of sockets) {
        if (socket.id === message.socketId) socket._deliver(message.data);
      }
    } else if (message.type === "fatal") {
      fail(message.text);
    } else if (message.type === "persist") {
      showPersistBadge(message.state, message.folders);
    } else if (message.type === "reset-done") {
      location.reload();
    } else if (message.type === "log") {
      // eslint-disable-next-line no-console -- the worker's log, which only the page can print
      console.log("[blitnoi]", message.text);
    } else if (message.type === "error") {
      console.error("[blitnoi]", message.text);
    }
  };
  // The folders the app keeps in this browser, said so on the page, with
  // the way back to their first state: two clicks, no dialog.
  /**
   * @param {string} state
   * @param {string[]} folders
   */
  function showPersistBadge(state, folders) {
    const badge = document.createElement("div");
    badge.id = "blitnoi-persist";
    badge.setAttribute("data-state", state);
    badge.style.cssText =
      "position:fixed;left:12px;bottom:12px;z-index:999999;font:12px/1.4 sans-serif;" +
      "color:#31333f;background:#f0f2f6;border:1px solid #d6d6d9;border-radius:6px;" +
      "padding:6px 10px;box-shadow:0 1px 3px rgba(0,0,0,.15)";
    const text = document.createElement("span");
    text.textContent = `Data kept in this browser (${folders.map((f) => f.split("/").pop()).join(", ")}) · `;
    const reset = document.createElement("a");
    reset.href = "#";
    reset.textContent = "Reset";
    reset.setAttribute("data-testid", "blitnoi-persist-reset");
    let armed = false;
    reset.addEventListener("click", (event) => {
      event.preventDefault();
      if (!armed) {
        armed = true;
        reset.textContent = "Erase the data of this browser and start over?";
        setTimeout(() => {
          armed = false;
          reset.textContent = "Reset";
        }, 8000);
        return;
      }
      reset.textContent = "Resetting…";
      worker.postMessage({ type: "reset" });
    });
    badge.append(text, reset);
    document.body.appendChild(badge);
  }

  /**
   * Tells the Service Worker that its message went on to the worker.
   *
   * @param {MessageEvent} event
   */
  function acknowledge(event) {
    const port = event.ports[0];
    if (!port) return;
    port.postMessage(null);
    port.close();
  }

  // The Service Worker serves the media files and takes the uploads
  // (blitnoi-sw.js); what it takes goes to the worker.
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker
      .register("./blitnoi-sw.js")
      .catch((error) => console.warn("[blitnoi] no Service Worker:", error));
    navigator.serviceWorker.addEventListener("message", (event) => {
      const message = event.data;
      if (message && message.type === "blitnoi-upload") {
        worker.postMessage(
          { type: "upload", fileId: message.fileId, name: message.name, mime: message.mime, data: message.data },
          [message.data.buffer]
        );
        // The worker now has the file before any later rerun: the Service
        // Worker may answer the upload (blitnoi-sw.js, handOver).
        acknowledge(event);
      } else if (message && message.type === "blitnoi-upload-delete") {
        worker.postMessage({ type: "upload-delete", fileId: message.fileId });
        acknowledge(event);
      } else if (message && message.type === "blitnoi-media-request" && event.ports[0]) {
        // The Service Worker selects this page by the fetch's clientId. Pass
        // its reply port directly to this page's runtime, never another tab.
        worker.postMessage(message, [event.ports[0]]);
      }
    });
  } else {
    console.warn("[blitnoi] no Service Worker: media files and uploads need one");
  }
  const realFetch = window.fetch.bind(window);
  // A download button is a link with a `download` attribute, clicked from
  // code without joining the page, and Chromium fetches such a link
  // outside the Service Worker: the file is fetched here, through it, and
  // saved from a blob, under the name its header gives.
  const mediaPath = /(^|\/)media\/[^/]+\/[^/]+$/;
  const realClick = HTMLAnchorElement.prototype.click;
  HTMLAnchorElement.prototype.click = function () {
    if (!this.hasAttribute("download") || !this.href) {
      realClick.call(this);
      return;
    }
    const url = new URL(this.href, location.href);
    if (url.origin !== location.origin || !mediaPath.test(url.pathname)) {
      realClick.call(this);
      return;
    }
    const fallback = this.getAttribute("download") || (url.pathname.split("/").pop() ?? "");
    realFetch(url.href)
      .then(async (response) => {
        if (!response.ok) throw new Error(`${response.status} for ${url.pathname}`);
        const disposition = response.headers.get("content-disposition") || "";
        const encoded = /filename\*=UTF-8''([^;]+)/i.exec(disposition);
        const plain = /filename="([^"]*)"/i.exec(disposition);
        const encodedName = encoded?.[1];
        const name = encodedName !== undefined ? decodeURIComponent(encodedName) : (plain?.[1] ?? fallback);
        const blob = await response.blob();
        const saver = document.createElement("a");
        saver.href = URL.createObjectURL(blob);
        saver.setAttribute("download", name);
        // The blob's link goes through the real click.
        realClick.call(saver);
        setTimeout(() => URL.revokeObjectURL(saver.href), 10000);
      })
      .catch((error) => console.error("[blitnoi] download failed:", error));
  };
  fetch("./blitnoi-app.json")
    .then((response) => {
      if (!response.ok) throw new Error(`cannot read blitnoi-app.json: ${response.status}`);
      return response.json();
    })
    .then((config) => worker.postMessage({ type: "init", config }))
    .catch((error) => fail(String(error)));

  // The socket the frontend's session connection believes it has.
  class BlitnoiSocket extends EventTarget {
    /**
     * @param {string | URL} url
     * @param {string | string[]} [protocols]
     */
    constructor(url, protocols) {
      super();
      this.id = ++socketId;
      this.url = String(url);
      this.protocol = Array.isArray(protocols) ? protocols[0] || "" : protocols || "";
      this.readyState = 0;
      this.binaryType = "blob";
      this.bufferedAmount = 0;
      this.extensions = "";
      sockets.add(this);
      // The asynchronous local factory resolves before listeners are attached.
      setTimeout(() => this._open(), 0);
    }

    _open() {
      if (this.readyState !== 0) return;
      this.readyState = 1;
      this.dispatchEvent(new Event("open"));
    }

    /** @param {Uint8Array<ArrayBuffer>} bytes */
    _deliver(bytes) {
      if (this.readyState !== 1) return;
      const data =
        this.binaryType === "arraybuffer"
          ? bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength)
          : new Blob([bytes]);
      this.dispatchEvent(new MessageEvent("message", { data }));
    }

    /** @param {Uint8Array | ArrayBuffer} data */
    send(data) {
      if (this.readyState !== 1) throw new DOMException("not open", "InvalidStateError");
      const bytes = data instanceof Uint8Array ? data.slice() : new Uint8Array(data);
      worker.postMessage({ type: "back", socketId: this.id, data: bytes }, [bytes.buffer]);
    }

    /**
     * @param {number} [code]
     * @param {string} [reason]
     */
    close(code, reason) {
      if (this.readyState >= 2) return;
      this.readyState = 2;
      sockets.delete(this);
      // As a real socket: the close event comes later, not from the call.
      setTimeout(() => {
        this.readyState = 3;
        this.dispatchEvent(
          new CloseEvent("close", { code: code || 1000, reason: reason || "", wasClean: true })
        );
      }, 0);
    }
  }
  for (const name of ["open", "message", "close", "error"]) {
    Object.defineProperty(BlitnoiSocket.prototype, "on" + name, {
      get() {
        return this["_on" + name] || null;
      },
      set(handler) {
        if (this["_on" + name]) this.removeEventListener(name, this["_on" + name]);
        this["_on" + name] = handler;
        if (handler) this.addEventListener(name, handler);
      },
    });
  }
  Object.assign(BlitnoiSocket, { CONNECTING: 0, OPEN: 1, CLOSING: 2, CLOSED: 3 });

  window.__blitnoiCreateSessionSocket = async (url, protocols) => {
    await ready;
    if (fatalError) throw fatalError;
    return new BlitnoiSocket(url, protocols);
  };

  // The answers of the server's endpoints the frontend fetches before it
  // connects.
  /** @type {Record<string, [string, string]>} */
  const answers = {
    "_stcore/health": ["ok", "text/plain"],
    "_stcore/host-config": [
      JSON.stringify({
        allowedOrigins: [],
        useExternalAuthToken: false,
        enableCustomParentMessages: false,
        enforceDownloadInNewTab: false,
        metricsUrl: "",
        blockErrorDialogs: false,
        resourceCrossOriginMode: null,
        blitnoiSessionProtocol: true,
      }),
      "application/json",
    ],
  };
  // Answered at the site's root only: the frontend tries the endpoints
  // under each folder of the page's URL to find the app's base path, and
  // must find it here, else a page's own URL passes for the base path.
  const script = /** @type {HTMLScriptElement | null} */ (document.currentScript);
  const base = new URL("./", script ? script.src : location.href).pathname;
  window.fetch = (input, init) => {
    // A URL object has no `url`, and passes for the page's own address.
    const request = /** @type {{ url?: string } | null | undefined} */ (/** @type {unknown} */ (input));
    const url = new URL(typeof input === "string" ? input : request?.url || "", location.href);
    for (const [key, [text, type]] of Object.entries(answers)) {
      if (url.origin === location.origin && url.pathname.endsWith(key)) {
        if (url.pathname !== base + key) {
          return Promise.resolve(new Response("", { status: 404 }));
        }
        return Promise.resolve(
          new Response(text, { status: 200, headers: { "Content-Type": type } })
        );
      }
    }
    return realFetch(input, init);
  };
})();
