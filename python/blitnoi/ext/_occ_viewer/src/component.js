// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
// The component of `bn.ext.occ_viewer` (docs/specs/occ_viewer.md, §4): the
// viewer of viewer.js in a components v2 widget.
//
// The component receives, as components v2 give it, `data`, already parsed:
// the widget's ID (`id`), the model's `fingerprint`, its `shapes`, each with
// the URL of its OCV1 mesh and its name, colors, transparency and whether it
// can be picked; the selection (`value`) and its revision (`rev`); the
// options (`selectable`, `selectionMode`, `showEdges`, `showVertices`,
// `showTrihedron`, `showGrid`, `showShadows`, `disabled`, `height`); `label`,
// `labelVisibility`, `help`, `inForm`.
//
// It reports the selection as the state `value`, `{rev, fingerprint, items}`,
// each item a [shape, kind, index] triple, and each change as the trigger
// `select`, `{fingerprint, item, action, point, normal}` (FR-13). Triggers
// are not sent from a form, where the state waits for the submission.
//
// The selection the script gives is taken when its revision grows or the
// model changes; otherwise a rerun keeps the viewer's. Revisions only grow:
// data of a lower one is of an earlier run, and the viewer's selection
// stands, kept by widget for a component mounted again. The camera is kept
// by model, across reruns and across widgets that show the same model (FR-8).

import {Viewer} from "./viewer.js";

/** @import {CameraState, Item, ItemInput, SelectEvent, ShapeSource, ViewerOptions} from "./viewer.js" */
/**
 * A shape as the widget receives it: the URL of its mesh, and its style.
 *
 * @typedef {ShapeSource & {url: string}} ShapeData
 */
/**
 * The component's data (see above).
 *
 * @typedef {object} OccData
 * @property {string} id
 * @property {string} fingerprint
 * @property {ShapeData[]} shapes
 * @property {ItemInput[]} value
 * @property {number} rev
 * @property {ViewerOptions["selectable"]} selectable
 * @property {string} selectionMode
 * @property {boolean} showEdges
 * @property {ViewerOptions["showVertices"]} showVertices
 * @property {boolean} [showTrihedron]
 * @property {boolean} [showGrid]
 * @property {boolean} [showShadows]
 * @property {boolean} [disabled]
 * @property {number | string} height
 * @property {string} [label]
 * @property {string} [labelVisibility]
 * @property {string} [help]
 * @property {boolean} [inForm]
 */
/** @typedef {{bytes: number, request: Promise<ArrayBuffer>}} MeshEntry */
/** @typedef {(name: string, value: unknown) => void} Setter */

/** @type {Map<string, OccWidget>} */
const controllers = new Map();
// The meshes by URL, least recently used first: a rerun that shows the same
// shapes fetches nothing. Those loaded are kept within MESH_BYTES.
/** @type {Map<string, MeshEntry>} */
const meshes = new Map();
const MESH_BYTES = 512 * 1024 * 1024;
// The fetches in flight at most: an assembly of thousands of parts would
// otherwise exhaust the browser's resources (net::ERR_INSUFFICIENT_RESOURCES).
const FETCHES = 6;
/** @type {(() => void)[]} */
const queue = [];
let inFlight = 0;
// The camera by fingerprint, so that a new widget on the same model keeps it.
/** @type {Map<string, CameraState>} */
const cameras = new Map();
// The viewer's selection by widget, with the model and the revision it is
// of, for a component mounted again.
/** @type {Map<string, {fingerprint: string | null, rev: number | null, items: ItemInput[]}>} */
const selections = new Map();
const KEPT = 32;

const HEADER_STYLE = `
.bn-occ { font-family: var(--st-font, "Source Sans Pro", sans-serif); color: var(--st-text-color, #31333f); }
.bn-occ-header { display: flex; align-items: center; gap: 0.35rem; min-height: 1.5rem; margin-bottom: 0.25rem; font-size: 0.875rem; }
.bn-occ-header.bn-hidden { visibility: hidden; }
.bn-occ-header.bn-collapsed { display: none; }
.bn-occ-help { display: inline-flex; align-items: center; justify-content: center; width: 1rem; height: 1rem; border-radius: 50%; border: 1px solid currentColor; font-size: 0.7rem; opacity: 0.6; cursor: help; }
.bn-occ-help[hidden] { display: none; }
.bn-occ-help:focus-visible { outline: 2px solid var(--st-primary-color, #ff4b4b); outline-offset: 1px; }
.bn-occ-status { position: absolute; inset: 0; display: flex; align-items: center; justify-content: center; pointer-events: none; font-size: 0.875rem; opacity: 0.7; }
.bn-occ-status[hidden] { display: none; }
.bn-occ-body { position: relative; }
`;

/**
 * @template {keyof HTMLElementTagNameMap} K
 * @param {K} name
 * @param {Record<string, string>} [attributes]
 * @param {string} [text]
 * @returns {HTMLElementTagNameMap[K]}
 */
function element(name, attributes = {}, text) {
  const node = document.createElement(name);
  for (const [attribute, value] of Object.entries(attributes)) node.setAttribute(attribute, value);
  if (text !== undefined) node.textContent = text;
  return node;
}

// Runs `task` once fewer than FETCHES others run.
/**
 * @template T
 * @param {() => Promise<T>} task
 * @returns {Promise<T>}
 */
function limited(task) {
  return new Promise((resolve, reject) => {
    const run = () => {
      inFlight++;
      task().then(resolve, reject).finally(() => {
        inFlight--;
        queue.shift()?.();
      });
    };
    if (inFlight < FETCHES) run();
    else queue.push(run);
  });
}

function evictMeshes() {
  let total = 0;
  for (const entry of meshes.values()) total += entry.bytes;
  for (const [url, entry] of meshes) {
    if (total <= MESH_BYTES) break;
    if (!entry.bytes) continue;
    total -= entry.bytes;
    meshes.delete(url);
  }
}

/** @param {string} url */
function fetchMesh(url) {
  const cached = meshes.get(url);
  if (cached) {
    // The most recently used last.
    meshes.delete(url);
    meshes.set(url, cached);
    return cached.request;
  }
  /** @type {MeshEntry} */
  const entry = {
    bytes: 0,
    request: limited(() =>
      fetch(url).then((response) => {
        if (!response.ok) throw new Error(`${url}: ${response.status}`);
        return response.arrayBuffer();
      }),
    ).then((buffer) => {
      entry.bytes = buffer.byteLength;
      evictMeshes();
      return buffer;
    }),
  };
  // A failed fetch is tried again by the next rerun.
  entry.request.catch(() => meshes.delete(url));
  meshes.set(url, entry);
  return entry.request;
}

/** @param {ItemInput} item */
function triple(item) {
  return [item.shape, item.kind, item.index];
}

class OccWidget {
  /**
   * @param {HTMLElement | ShadowRoot} root
   * @param {OccData} data
   */
  constructor(root, data) {
    this.root = root;
    // A component in a shadow root is hosted by its element.
    this.host = /** @type {HTMLElement} */ (root && "host" in root && root.host ? root.host : root);
    this.data = data;
    /** @type {string | null} */
    this.fingerprint = null;
    /** @type {number | null} */
    this.rev = null;
    this.loaded = false;
    this.loading = 0;
    this.destroyed = false;
    /** @type {MutationObserver | null} */
    this.themeObserver = null;
    /** @type {Setter | null} */
    this.setStateValue = null;
    /** @type {Setter | null} */
    this.setTriggerValue = null;

    this.figure = element("div", {class: "bn-occ"});
    const style = element("style");
    style.textContent = HEADER_STYLE;
    this.header = element("div", {class: "bn-occ-header"});
    this.title = element("span", {class: "bn-occ-title"});
    this.help = element("span", {class: "bn-occ-help", role: "img", tabindex: "0"}, "?");
    this.header.append(this.title, this.help);
    // Busy until the model is drawn, for assistive technology (and tests).
    this.body = element("div", {class: "bn-occ-body", "aria-busy": "true"});
    this.status = element("div", {class: "bn-occ-status", role: "status"});
    this.figure.append(style, this.header, this.body);
    root.append(this.figure);
    this.viewer = new Viewer(this.body, {onChange: (items, event) => this.changed(items, event)});
    this.body.append(this.status);
    this.viewer.controls.addEventListener("change", () => this.keepCamera());
    this.watchTheme();
  }

  watchTheme() {
    // The theme's variables are set on an ancestor of the component; a new
    // theme changes them without a rerun (FR-23).
    /** @type {HTMLElement | null} */
    let node = this.host;
    while (node && node.nodeType === 1) {
      if (node.style && node.style.getPropertyValue("--st-primary-color")) break;
      node = node.parentElement;
    }
    if (!node || node.nodeType !== 1 || typeof MutationObserver !== "function") return;
    this.themeObserver = new MutationObserver(() => this.applyTheme());
    this.themeObserver.observe(node, {attributes: true, attributeFilter: ["style", "class"]});
  }

  applyTheme() {
    const style = window.getComputedStyle(this.host);
    /**
     * @param {string} name
     * @param {string} fallback
     */
    const get = (name, fallback) => style.getPropertyValue(name).trim() || fallback;
    const background = get("--st-background-color", "#ffffff");
    const text = get("--st-text-color", "#31333f");
    this.viewer.setTheme({
      background,
      textColor: text,
      primaryColor: get("--st-primary-color", "#ff4b4b"),
      toolbarBackground: get("--st-secondary-background-color", "#f0f2f6"),
      borderColor: get("--st-border-color", "rgba(49, 51, 63, 0.2)"),
      font: get("--st-font", "sans-serif"),
      edgeColor: text,
      // The neutral surface: a third of the way from the background to the
      // text, light on a light theme and dark on a dark one.
      faceColor: mix(background, text, 0.3),
    });
  }

  /**
   * @param {OccData} data
   * @param {Setter} setStateValue
   * @param {Setter} setTriggerValue
   */
  update(data, setStateValue, setTriggerValue) {
    this.setStateValue = setStateValue;
    this.setTriggerValue = setTriggerValue;
    this.data = data;
    this.renderHeader();
    this.viewer.setOptions({
      label: data.label || "3D viewer",
      selectable: data.selectable,
      selectionMode: data.selectionMode,
      showEdges: data.showEdges,
      showVertices: data.showVertices,
      showTrihedron: Boolean(data.showTrihedron),
      showGrid: Boolean(data.showGrid),
      showShadows: Boolean(data.showShadows),
      disabled: Boolean(data.disabled),
      height: data.height,
    });
    this.applyTheme();
    if (data.fingerprint !== this.fingerprint) {
      this.keepCamera();
      this.fingerprint = data.fingerprint;
      this.rev = data.rev;
      this.load();
    } else if (this.loaded) {
      this.viewer.setStyles(data.shapes);
      if (data.rev > (this.rev ?? 0)) {
        this.rev = data.rev;
        this.viewer.setSelection(data.value);
        this.announce();
        this.keepSelection();
      }
    }
  }

  async load() {
    const token = ++this.loading;
    const {shapes, fingerprint} = this.data;
    this.loaded = false;
    this.body.setAttribute("aria-busy", "true");
    this.status.hidden = false;
    this.status.textContent = "Loading the model…";
    /** @type {ArrayBuffer[]} */
    let buffers;
    try {
      let loaded = 0;
      buffers = await Promise.all(
        shapes.map((shape) =>
          fetchMesh(shape.url).then((buffer) => {
            loaded++;
            if (shapes.length > 1 && token === this.loading) {
              this.status.textContent = `Loading the model… ${loaded} of ${shapes.length} shapes`;
            }
            return buffer;
          }),
        ),
      );
    } catch (error) {
      if (token === this.loading) {
        this.status.textContent = `The model could not be loaded: ${/** @type {Error} */ (error).message}`;
      }
      return;
    }
    if (token !== this.loading || this.destroyed) return;
    const camera = cameras.get(fingerprint);
    // The data may have changed while the meshes loaded: take the latest.
    this.viewer.setModel(
      this.data.shapes.map((shape, index) => ({...shape, mesh: buffers[index]})),
      {frame: !camera},
    );
    if (camera) this.viewer.setCamera(camera);
    const kept = selections.get(this.data.id);
    if (kept && kept.fingerprint === fingerprint && (kept.rev ?? 0) >= this.data.rev) {
      this.rev = kept.rev;
      this.viewer.setSelection(kept.items);
    } else {
      this.rev = this.data.rev;
      this.viewer.setSelection(this.data.value);
      if (this.rev > 0) this.announce();
      this.keepSelection();
    }
    this.loaded = true;
    this.status.hidden = true;
    // After the frame that draws the model, which the page's user timing
    // marks too, for whoever measures it.
    requestAnimationFrame(() => requestAnimationFrame(() => {
      if (token !== this.loading) return;
      this.body.setAttribute("aria-busy", "false");
      performance.mark("bn-occ-viewer-painted", {detail: {fingerprint}});
    }));
  }

  keepCamera() {
    if (!this.loaded || this.fingerprint === null) return;
    cameras.delete(this.fingerprint);
    cameras.set(this.fingerprint, this.viewer.getCamera());
    // The map is not empty, so its first key is there.
    while (cameras.size > KEPT) cameras.delete(/** @type {string} */ (cameras.keys().next().value));
  }

  // Announces a selection the app set (FR-24).
  announce() {
    const count = this.viewer.selection.length;
    this.viewer.live.textContent = count
      ? `${count} ${count === 1 ? "item" : "items"} selected`
      : "Selection cleared";
  }

  keepSelection() {
    const {id} = this.data;
    selections.delete(id);
    selections.set(id, {
      fingerprint: this.fingerprint,
      rev: this.rev,
      items: this.viewer.selection.map(({shape, kind, index}) => ({shape, kind, index})),
    });
    while (selections.size > KEPT) selections.delete(/** @type {string} */ (selections.keys().next().value));
  }

  renderHeader() {
    const {label, labelVisibility, help} = this.data;
    this.title.textContent = label || "";
    this.header.classList.toggle("bn-hidden", labelVisibility === "hidden");
    this.header.classList.toggle("bn-collapsed", labelVisibility === "collapsed");
    this.help.hidden = !help;
    this.help.setAttribute("title", help || "");
    this.help.setAttribute("aria-label", help || "");
    if (help) this.viewer.canvas.setAttribute("aria-description", help);
    else this.viewer.canvas.removeAttribute("aria-description");
  }

  /**
   * @param {Item[]} items
   * @param {SelectEvent} event
   */
  changed(items, event) {
    const {fingerprint} = this;
    this.keepSelection();
    this.setStateValue?.("value", {rev: this.rev, fingerprint, items: items.map(triple)});
    if (this.data.inForm || typeof this.setTriggerValue !== "function") return;
    this.setTriggerValue("select", {
      fingerprint,
      item: event.item && triple(event.item),
      action: event.action,
      point: event.point,
      normal: event.normal,
    });
  }

  destroy() {
    this.destroyed = true;
    this.keepCamera();
    this.themeObserver?.disconnect();
    this.viewer.destroy();
    this.figure.remove();
  }
}

// `a` moved toward `b` by `amount`, both CSS colors, as an rgb() color.
/**
 * @param {string} a
 * @param {string} b
 * @param {number} amount
 */
function mix(a, b, amount) {
  // A 2D context normalizes a CSS color to #rrggbb, or to rgba() with
  // transparency.
  /** @param {string} color */
  const parse = (color) => {
    const probe = /** @type {CanvasRenderingContext2D} */ (document.createElement("canvas").getContext("2d"));
    probe.fillStyle = "#000";
    probe.fillStyle = color;
    const value = /** @type {string} */ (probe.fillStyle);
    if (value.startsWith("#")) {
      return [1, 3, 5].map((offset) => parseInt(value.slice(offset, offset + 2), 16));
    }
    return /** @type {RegExpMatchArray} */ (value.match(/[\d.]+/g)).slice(0, 3).map(Number);
  };
  const [from, to] = [parse(a), parse(b)];
  const channels = from.map((value, index) => Math.round(value + (/** @type {number} */ (to[index]) - value) * amount));
  return `rgb(${channels.join(", ")})`;
}

/** @param {BlitnoiComponentArgs<OccData>} component */
export default function (component) {
  const given = component.data || /** @type {Partial<OccData>} */ ({});
  const root = component.parentElement;
  if (!root || !given.id) return undefined;
  const data = /** @type {OccData} */ (given);
  let controller = controllers.get(data.id);
  if (!controller || controller.root !== root || !controller.figure.isConnected) {
    controller?.destroy();
    controller = new OccWidget(root, data);
    controllers.set(data.id, controller);
  }
  controller.update(data, component.setStateValue, component.setTriggerValue);
  return () => {
    // Streamlit calls this before the component renders again, and when it
    // goes; only the latter leaves the widget without its controller.
    window.setTimeout(() => {
      if (!controller.figure.isConnected) {
        controller.destroy();
        if (controllers.get(data.id) === controller) controllers.delete(data.id);
      }
    }, 0);
  };
}
