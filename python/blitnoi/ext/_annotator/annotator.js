// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
/*
 * The image annotator of `bn.ext.image_annotator`, a Blitnoï extension
 * (docs/specs/speci_issue_875.md). The viewer draws, edits, labels and
 * deletes boxes, polygons, lines and points on an image, in the image's own
 * pixels, with a pointer or with the keyboard alone, zooms and pans, and
 * undoes; each completed operation is reported with `setStateValue`, which
 * reruns the app (inside a form, it waits for the submission).
 *
 * The component receives, as Streamlit's components v2 give it: `data`,
 * already parsed, with the widget's ID (`id`), the image's URL and size
 * (`url`, `width`, `height`, None for a URL until it loads), the value
 * (`value`) and its revision (`rev`), the labels with their colors
 * (`labels`), the drawing tools (`shapeTypes`), `disabled`, `label`,
 * `labelVisibility`, `help`, `displayWidth` and `displayHeight`;
 * `parentElement`, a shadow root, where it draws; and `setStateValue`.
 *
 * The state it reports is `value`: `{rev, annotations, size}`. `rev` is the
 * revision of the value the script gave: when it changes, the shapes the
 * browser holds give way to the script's, and the undo history goes.
 * Otherwise a rerun keeps the viewer's shapes, zoom and history.
 *
 * Everything is drawn in one SVG whose viewBox is the part of the image in
 * view: zoom and pan change the viewBox only. While a shape moves, only its
 * own nodes are updated, once per frame.
 */
/** @typedef {[number, number]} Point */
/** @typedef {"box" | "polygon" | "line" | "point"} Kind */
/** @typedef {"select" | Kind} Tool */
/**
 * A shape, in the image's pixels: a box by two corners, a point by one.
 *
 * @typedef {object} Shape
 * @property {Kind} type
 * @property {Point[]} points
 * @property {string | null | undefined} label
 * @property {string} id
 * @property {unknown} meta
 */
/** @typedef {{x: number, y: number, w: number, h: number}} View */
/** @typedef {{distance: number, middle: Point}} PinchState */
/**
 * What the pointer is doing, from its press to its release.
 *
 * @typedef {{kind: "pinch", start: PinchState}
 *   | {kind: "pan", last: Point}
 *   | {kind: "box", start: Point, screen: Point, moved: boolean}
 *   | {kind: "click", screen: Point, point: Point}
 *   | {kind: "move" | "reshape", id: string, handle: number | null, start: Point,
 *      original: Point[], before: Shape[], screen: Point, moved: boolean}} Gesture
 */
/** @typedef {{kind: Tool, points: Point[], hover?: Point}} Drawing */
/**
 * The component's data (see above).
 *
 * @typedef {object} AnnotatorData
 * @property {string} id
 * @property {string | null} [url]
 * @property {number | null} [width]
 * @property {number | null} [height]
 * @property {Shape[]} [value]
 * @property {number} rev
 * @property {[string, string | null][]} [labels]
 * @property {Kind[]} [shapeTypes]
 * @property {boolean} [disabled]
 * @property {string} [label]
 * @property {string} [labelVisibility]
 * @property {string} [help]
 * @property {string} [validationError]
 * @property {number | string | null} [displayWidth]
 * @property {number | string | null} [displayHeight]
 */

const SVG = "http://www.w3.org/2000/svg";
/** @type {Kind[]} */
const KINDS = ["box", "polygon", "line", "point"];
/** @type {Record<Tool, string>} */
const TOOLS = { select: "v", box: "b", polygon: "p", line: "l", point: "k" };
/** @type {Record<Kind, string>} */
const NAMES = { box: "Box", polygon: "Polygon", line: "Line", point: "Point" };
/** @type {Record<Kind, number>} */
const MINIMUM = { box: 2, polygon: 3, line: 2, point: 1 };
// The most a source pixel is magnified: 32 screen pixels.
const MAX_SCALE = 32;
// How far, in screen pixels, a press may move and still be a click, and how
// close to a vertex a click closes a polygon.
const CLICK_SLOP = 4;
const CLOSE_DISTANCE = 8;
// Handles and points, and the label tags, in screen pixels.
const HANDLE = 8;
const POINT_RADIUS = 5;
const TAG_SIZE = 12;
// How long the arrow keys rest before a keyboard move is reported.
const KEYBOARD_DELAY = 600;
const HISTORY_LIMIT = 100;
const FALLBACK_COLORS = [
  "#0068c9", "#83c9ff", "#ff2b2b", "#ffabab", "#29b09d",
  "#7defa1", "#ff8700", "#ffd16a", "#6d3fc0", "#d5dae5",
];
const NAMED = ["red", "orange", "yellow", "green", "blue", "violet", "gray"];
const SHORTCUTS = [
  ["V", "Select tool"],
  ["B, P, L, K", "Box, polygon, line and point tools"],
  ["1 … 9", "Set the active label, and relabel the selected shape"],
  ["Tab, Shift+Tab", "Select the next or previous shape"],
  ["Arrow keys", "Move the selected shape by 1 pixel, 10 with Shift; with a drawing tool, move the crosshair"],
  ["Enter", "Place a point, a corner or a vertex at the crosshair; twice, finish a polygon or line"],
  ["Delete, Backspace", "Delete the selected shape"],
  ["Escape", "Cancel the shape being drawn, or deselect"],
  ["Ctrl/⌘+Z, Ctrl/⌘+Shift+Z", "Undo and redo"],
  ["+, -, 0", "Zoom in, zoom out, and fit the image"],
  ["Space + drag, middle button", "Pan"],
  ["Ctrl/⌘ + wheel, pinch", "Zoom"],
  ["Alt + click", "Insert a vertex on an edge, or remove a vertex"],
];

let counter = 0;
/** @type {Map<string, Annotator>} */
const controllers = new Map();

/**
 * @template {keyof SVGElementTagNameMap} K
 * @param {K} name
 * @param {Record<string, string | number | null | undefined>} [attributes]
 * @returns {SVGElementTagNameMap[K]}
 */
function svg(name, attributes = {}) {
  const node = document.createElementNS(SVG, name);
  for (const [attribute, value] of Object.entries(attributes)) {
    if (value !== undefined && value !== null) node.setAttribute(attribute, String(value));
  }
  return node;
}

/**
 * @template {keyof HTMLElementTagNameMap} K
 * @param {K} name
 * @param {Record<string, string | number | boolean | null | undefined>} [attributes]
 * @param {string} [text]
 * @returns {HTMLElementTagNameMap[K]}
 */
function html(name, attributes = {}, text) {
  const node = document.createElement(name);
  for (const [attribute, value] of Object.entries(attributes)) {
    if (value === undefined || value === null || value === false) continue;
    if (attribute === "className") node.className = String(value);
    else node.setAttribute(attribute, value === true ? "" : String(value));
  }
  if (text !== undefined) node.textContent = text;
  return node;
}

/** @param {number} value */
function round(value) {
  return Math.round(value * 100) / 100 + 0;
}

/**
 * @param {Shape[]} shapes
 * @returns {Shape[]}
 */
function clone(shapes) {
  return shapes.map((shape) => ({ ...shape, points: shape.points.map((p) => [p[0], p[1]]) }));
}

/**
 * @param {Point[]} points
 * @returns {[number, number, number, number]}
 */
function boundsOf(points) {
  let x = Infinity, y = Infinity, right = -Infinity, bottom = -Infinity;
  for (const [px, py] of points) {
    x = Math.min(x, px);
    y = Math.min(y, py);
    right = Math.max(right, px);
    bottom = Math.max(bottom, py);
  }
  return [x, y, right, bottom];
}

/**
 * @param {Point[]} points
 * @returns {[number, number, number, number]}
 */
function bboxOf(points) {
  const [x, y, right, bottom] = boundsOf(points);
  return [round(x), round(y), round(right - x), round(bottom - y)];
}

// A box's corners, top left and bottom right, from its first two points.
/**
 * @param {Point[]} points
 * @returns {[Point, Point]}
 */
function corners(points) {
  const [[x1, y1], [x2, y2]] = /** @type {[Point, Point]} */ (points);
  return [[Math.min(x1, x2), Math.min(y1, y2)], [Math.max(x1, x2), Math.max(y1, y2)]];
}

/**
 * @param {Point} p
 * @param {Point} a
 * @param {Point} b
 * @returns {[number, Point]}
 */
function distanceToSegment(p, a, b) {
  const dx = b[0] - a[0];
  const dy = b[1] - a[1];
  const length = dx * dx + dy * dy;
  let t = length ? ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / length : 0;
  t = Math.max(0, Math.min(1, t));
  const x = a[0] + t * dx;
  const y = a[1] + t * dy;
  return [Math.hypot(p[0] - x, p[1] - y), [x, y]];
}

/** @param {Shape[]} shapes */
function newId(shapes) {
  const taken = new Set(shapes.map((shape) => shape.id));
  let id;
  do {
    counter += 1;
    id = `n${Date.now().toString(36)}${counter.toString(36)}`;
  } while (taken.has(id));
  return id;
}

class Annotator {
  /** @param {HTMLElement | ShadowRoot} root */
  constructor(root) {
    this.root = root;
    // A component in a shadow root is hosted by its element.
    this.host = /** @type {HTMLElement} */ (root && "host" in root && root.host ? root.host : root);
    /** @type {Partial<AnnotatorData>} */
    this.data = {};
    /** @type {Shape[]} */
    this.shapes = [];
    /** @type {number | null} */
    this.rev = null;
    /** @type {Shape[][]} */
    this.undoStack = [];
    /** @type {Shape[][]} */
    this.redoStack = [];
    /** @type {Tool} */
    this.tool = "select";
    this.activeLabel = 0;
    /** @type {string | null} */
    this.selected = null;
    /** @type {Drawing | null} */
    this.drawing = null;
    /** @type {Point | null} */
    this.crosshair = null;
    /** @type {Gesture | null} */
    this.gesture = null;
    /** @type {Map<number, Point>} */
    this.pointers = new Map();
    /** @type {View | null} */
    this.view = null;
    this.zoom = 1;
    /** @type {Point | null} */
    this.size = null;
    /** @type {Point | null} */
    this.reportedSize = null;
    this.space = false;
    /** @type {Map<string, SVGGElement>} */
    this.nodes = new Map();
    this.frame = 0;
    this.moveTimer = 0;
    /** @type {number | undefined} */
    this.announceTimer = undefined;
    /** @type {(() => void) | null} */
    this.pending = null;
    /** @type {Shape[] | null} */
    this.nudging = null;
    /** @type {string[] | null} */
    this.palette = null;
    this.listOpen = false;
    this.destroyed = false;
    /** @type {((name: string, value: unknown) => void) | null} */
    this.setStateValue = null;
    /** @type {ResizeObserver | null} */
    this.resizer = null;
    /** @type {MutationObserver | null} */
    this.theme = null;
    // The page, which build() makes.
    /** @type {HTMLDivElement} */ this.figure;
    /** @type {HTMLDivElement} */ this.header;
    /** @type {HTMLSpanElement} */ this.title;
    /** @type {HTMLSpanElement} */ this.helpIcon;
    /** @type {HTMLDivElement} */ this.toolbar;
    /** @type {HTMLDivElement} */ this.canvas;
    /** @type {SVGSVGElement} */ this.svg;
    /** @type {SVGClipPathElement} */ this.clip;
    /** @type {SVGRectElement} */ this.clipRect;
    /** @type {SVGImageElement} */ this.image;
    /** @type {SVGRectElement} */ this.backdrop;
    /** @type {SVGGElement} */ this.layer;
    /** @type {SVGGElement} */ this.overlay;
    /** @type {HTMLDivElement} */ this.instructions;
    /** @type {HTMLDivElement} */ this.description;
    /** @type {HTMLUListElement} */ this.list;
    /** @type {HTMLDivElement} */ this.shortcuts;
    /** @type {HTMLDivElement} */ this.live;
    this.build();
  }

  // -- The page -----------------------------------------------------------

  build() {
    const figure = html("div", { className: "bn-annotator" });
    this.header = html("div", { className: "bn-header" });
    this.title = html("span", { className: "bn-title", id: "bn-title" });
    this.helpIcon = html("span", { className: "bn-help", role: "img", tabindex: 0 }, "?");
    this.header.append(this.title, this.helpIcon);

    this.toolbar = html("div", { className: "bn-toolbar", role: "toolbar", "aria-label": "Annotation tools" });
    this.canvas = html("div", {
      className: "bn-canvas",
      role: "application",
      tabindex: 0,
      "aria-roledescription": "image annotator",
    });
    this.svg = svg("svg", { class: "bn-svg", preserveAspectRatio: "none" });
    const defs = svg("defs");
    this.clip = svg("clipPath", { id: `bn-clip-${++counter}` });
    this.clipRect = svg("rect", { x: 0, y: 0, width: 0, height: 0 });
    this.clip.append(this.clipRect);
    defs.append(this.clip);
    this.image = svg("image", { x: 0, y: 0, preserveAspectRatio: "none" });
    this.backdrop = svg("rect", { class: "bn-backdrop", x: 0, y: 0 });
    this.layer = svg("g", { class: "bn-shapes", "clip-path": `url(#${this.clip.id})` });
    this.overlay = svg("g", { class: "bn-overlay" });
    this.svg.append(defs, this.backdrop, this.image, this.layer, this.overlay);
    this.canvas.append(this.svg);

    this.instructions = html("div", { className: "bn-sr", id: "bn-instructions" },
      "Press V to select, B, P, L or K to draw; arrows and Enter place points; question mark for every shortcut.");
    this.description = html("div", { className: "bn-sr", id: "bn-description" });
    this.list = html("ul", {
      className: "bn-list bn-sr-list",
      role: "listbox",
      "aria-label": "Shapes",
      tabindex: 0,
    });
    this.shortcuts = html("div", { className: "bn-shortcuts", hidden: true, role: "dialog", "aria-label": "Keyboard shortcuts" });
    const table = html("table");
    for (const [keys, action] of SHORTCUTS) {
      const row = html("tr");
      row.append(html("th", { scope: "row" }, keys), html("td", {}, action));
      table.append(row);
    }
    this.shortcuts.append(table);
    this.live = html("div", { className: "bn-sr", "aria-live": "polite", role: "status" });

    figure.append(this.header, this.toolbar, this.canvas, this.list, this.shortcuts,
      this.instructions, this.description, this.live);
    this.root.append(figure);
    this.figure = figure;

    this.listen();
    if (typeof ResizeObserver === "function") {
      this.resizer = new ResizeObserver(() => this.layout());
      this.resizer.observe(this.canvas);
    }
    this.watchTheme();
  }

  listen() {
    this.svg.addEventListener("pointerdown", (e) => this.pointerDown(e));
    this.svg.addEventListener("pointermove", (e) => this.pointerMove(e));
    this.svg.addEventListener("pointerup", (e) => this.pointerUp(e));
    this.svg.addEventListener("pointercancel", (e) => this.pointerUp(e, true));
    /**
     * @template {keyof HTMLElementEventMap} T
     * @param {EventTarget} target
     * @param {T} type
     * @param {(event: HTMLElementEventMap[T]) => void} handler
     * @param {AddEventListenerOptions} [options]
     */
    const on = (target, type, handler, options) => {
      target.addEventListener(type, /** @type {EventListener} */ (handler), options);
    };
    on(this.svg, "dblclick", (e) => {
      e.preventDefault();
      if (this.drawing && this.drawing.kind !== "box") this.finishDrawing();
    });
    on(this.svg, "wheel", (e) => this.wheel(e), { passive: false });
    on(this.svg, "contextmenu", (e) => {
      if (this.drawing) e.preventDefault();
    });
    on(this.canvas, "keydown", (e) => this.keyDown(e));
    on(this.canvas, "keyup", (e) => {
      if (e.key === " ") {
        this.space = false;
        this.canvas.classList.remove("bn-panning");
      }
    });
    on(this.canvas, "focus", () => {
      if (this.isDrawingTool() && !this.crosshair) this.centerCrosshair();
      this.renderOverlay();
    });
    on(this.canvas, "blur", () => {
      this.space = false;
      this.canvas.classList.remove("bn-panning");
      this.finishNudge();
      this.renderOverlay();
    });
    on(this.list, "keydown", (e) => this.listKeyDown(e));
    on(this.helpIcon, "focus", () => this.helpIcon.classList.add("bn-help-open"));
    on(this.helpIcon, "blur", () => this.helpIcon.classList.remove("bn-help-open"));
  }

  watchTheme() {
    // The theme's variables are set on an ancestor of the component; a new
    // theme changes them without a rerun, and the label colors follow.
    /** @type {HTMLElement | null} */
    let node = this.host;
    while (node && node.nodeType === 1) {
      if (node.style && node.style.getPropertyValue("--st-primary-color")) break;
      node = node.parentElement;
    }
    if (!node || node.nodeType !== 1 || typeof MutationObserver !== "function") return;
    this.theme = new MutationObserver(() => {
      this.palette = null;
      this.renderAll();
      this.renderToolbar();
    });
    this.theme.observe(node, { attributes: true, attributeFilter: ["style", "class"] });
  }

  destroy() {
    this.destroyed = true;
    this.resizer?.disconnect();
    this.theme?.disconnect();
    this.cancelInteraction();
    window.clearTimeout(this.announceTimer);
    this.figure.remove();
  }

  // -- What the script gives -----------------------------------------------

  /**
   * @param {AnnotatorData} data
   * @param {(name: string, value: unknown) => void} setStateValue
   */
  update(data, setStateValue) {
    const first = this.rev === null;
    this.setStateValue = setStateValue;
    const previousUrl = this.data.url;
    if (first || data.rev !== this.rev || (data.disabled && !this.data.disabled)) {
      this.cancelInteraction();
    }
    this.data = data;
    if (first || data.rev !== this.rev) {
      this.shapes = clone(Array.isArray(data.value) ? data.value : []);
      this.rev = data.rev;
      this.undoStack = [];
      this.redoStack = [];
      this.selected = null;
      this.drawing = null;
    }
    if (this.selected && !this.shapes.some((s) => s.id === this.selected)) this.selected = null;
    if (!this.allowedTool(this.tool)) this.tool = "select";
    this.canvas.classList.toggle("bn-drawing", this.isDrawingTool());
    if (this.labels().length && this.activeLabel >= this.labels().length) this.activeLabel = 0;

    if (data.width && data.height) {
      this.size = [data.width, data.height];
    }
    if (data.url !== previousUrl) {
      this.image.setAttribute("href", data.url || "");
      if (!(data.width && data.height) && data.url) {
        this.size = null;
        const probe = new Image();
        probe.onload = () => {
          if (this.destroyed || this.data.url !== data.url) return;
          this.size = [probe.naturalWidth, probe.naturalHeight];
          this.reportedSize = this.size;
          this.view = null;
          this.layout();
        };
        probe.src = data.url;
      }
      this.view = null;
    }
    this.renderHeader();
    this.renderToolbar();
    this.layout();
  }

  labels() {
    return Array.isArray(this.data.labels) ? this.data.labels : [];
  }

  /** @param {Tool} tool */
  allowedTool(tool) {
    if (tool === "select") return true;
    if (this.data.disabled) return false;
    return (this.data.shapeTypes || KINDS).includes(/** @type {Kind} */ (tool));
  }

  isDrawingTool() {
    return this.tool !== "select" && !this.data.disabled;
  }

  // -- Colors ---------------------------------------------------------------

  colors() {
    if (!this.palette) {
      const value = this.host && window.getComputedStyle
        ? window.getComputedStyle(this.host).getPropertyValue("--st-chart-categorical-colors")
        : "";
      const parsed = value.split(",").map((c) => c.trim()).filter(Boolean);
      this.palette = parsed.length ? parsed : FALLBACK_COLORS;
    }
    return this.palette;
  }

  /**
   * @param {string | null | undefined} label
   * @returns {string}
   */
  colorOf(label) {
    const labels = this.labels();
    if (!labels.length) return "var(--st-primary-color, #ff4b4b)";
    const index = labels.findIndex(([name]) => name === label);
    if (index < 0) return "var(--st-gray-color, #808495)";
    const color = labels[index]?.[1];
    if (color === "primary") return "var(--st-primary-color, #ff4b4b)";
    if (color && NAMED.includes(color)) return `var(--st-${color}-color)`;
    if (color) return color;
    const palette = this.colors();
    // The palette has a color at least.
    return /** @type {string} */ (palette[index % palette.length]);
  }

  // -- Geometry -------------------------------------------------------------

  /** @returns {Point} */
  imageSize() {
    return this.size || [this.data.width || 0, this.data.height || 0];
  }

  /** @returns {Point} */
  canvasSize() {
    const width = this.canvas.clientWidth || 1;
    const [w, h] = this.imageSize();
    const asked = this.data.displayHeight;
    let height;
    if (typeof asked === "number") height = asked;
    else if (w && h) height = (width * h) / w;
    else height = 240;
    return [width, Math.max(1, Math.round(height))];
  }

  fitScale() {
    const [cw, ch] = this.canvasSize();
    const [w, h] = this.imageSize();
    if (!w || !h) return 1;
    return Math.min(cw / w, ch / h);
  }

  // Screen pixels per image pixel.
  scale() {
    return this.fitScale() * this.zoom;
  }

  // Image pixels per screen pixel, for what is drawn at a fixed screen size.
  unit() {
    return 1 / this.scale();
  }

  layout(redraw = true) {
    const [cw, ch] = this.canvasSize();
    const [w, h] = this.imageSize();
    this.svg.style.height = `${ch}px`;
    const asked = this.data.displayWidth;
    if (typeof asked === "number") this.figure.style.maxWidth = `${asked}px`;
    else if (asked === "content" && w) this.figure.style.maxWidth = `${w}px`;
    else this.figure.style.maxWidth = "";
    for (const node of [this.image, this.backdrop, this.clipRect]) {
      node.setAttribute("width", String(w));
      node.setAttribute("height", String(h));
    }
    const maxZoom = Math.max(1, MAX_SCALE / this.fitScale());
    this.zoom = Math.min(Math.max(this.zoom, 1), maxZoom);
    const scale = this.scale();
    const vw = cw / scale;
    const vh = ch / scale;
    /** @type {Point} */
    const wanted = this.view ? [this.view.x + this.view.w / 2, this.view.y + this.view.h / 2] : [w / 2, h / 2];
    /** @type {Point} */
    const center = [
      vw >= w ? w / 2 : Math.min(Math.max(wanted[0], vw / 2), w - vw / 2),
      vh >= h ? h / 2 : Math.min(Math.max(wanted[1], vh / 2), h - vh / 2),
    ];
    this.view = { x: center[0] - vw / 2, y: center[1] - vh / 2, w: vw, h: vh };
    this.svg.setAttribute("viewBox", `${this.view.x} ${this.view.y} ${vw} ${vh}`);
    // Panning changes only the viewBox; shapes, labels and the accessible
    // list have not changed. Zoom and resize still update screen-size marks.
    if (redraw) this.renderAll();
  }

  /**
   * @param {number} factor
   * @param {Point} [around]
   */
  zoomBy(factor, around) {
    const [w, h] = this.imageSize();
    if (!w || !h || !this.view) return;
    const anchor = around || [this.view.x + this.view.w / 2, this.view.y + this.view.h / 2];
    const before = this.view;
    const maxZoom = Math.max(1, MAX_SCALE / this.fitScale());
    const zoom = Math.min(Math.max(this.zoom * factor, 1), maxZoom);
    const ratio = this.zoom / zoom;
    this.zoom = zoom;
    // Keep the anchor where it is on the screen.
    const vw = before.w * ratio;
    const vh = before.h * ratio;
    const fx = (anchor[0] - before.x) / before.w;
    const fy = (anchor[1] - before.y) / before.h;
    this.view = { x: anchor[0] - fx * vw, y: anchor[1] - fy * vh, w: vw, h: vh };
    this.layout();
  }

  fit() {
    this.zoom = 1;
    this.view = null;
    this.layout();
  }

  /**
   * @param {number} dx
   * @param {number} dy
   */
  panBy(dx, dy) {
    if (!this.view) return;
    this.view = { ...this.view, x: this.view.x + dx, y: this.view.y + dy };
    this.layout(false);
  }

  /**
   * @param {{clientX: number, clientY: number}} event
   * @returns {Point}
   */
  toImage(event) {
    const rect = this.svg.getBoundingClientRect();
    const view = this.view || { x: 0, y: 0, w: 1, h: 1 };
    return [
      view.x + ((event.clientX - rect.left) * view.w) / (rect.width || 1),
      view.y + ((event.clientY - rect.top) * view.h) / (rect.height || 1),
    ];
  }

  /**
   * @param {Point} point
   * @returns {Point}
   */
  clamp(point) {
    const [w, h] = this.imageSize();
    if (!w || !h) return [point[0], point[1]];
    return [Math.min(Math.max(point[0], 0), w), Math.min(Math.max(point[1], 0), h)];
  }

  // -- Drawing --------------------------------------------------------------

  renderHeader() {
    const { label, labelVisibility, help, validationError } = this.data;
    this.title.textContent = label || "";
    this.header.classList.toggle("bn-hidden", labelVisibility === "hidden");
    this.header.classList.toggle("bn-collapsed", labelVisibility === "collapsed");
    this.canvas.setAttribute("aria-label", label || "Image annotator");
    this.helpIcon.hidden = !help;
    this.helpIcon.setAttribute("title", help || "");
    this.helpIcon.setAttribute("aria-label", help || "");
    this.description.textContent = [help, validationError].filter(Boolean).join("\n");
    if (validationError) this.canvas.setAttribute("aria-invalid", "true");
    else this.canvas.removeAttribute("aria-invalid");
    const described = [help || validationError ? "bn-description" : "", "bn-instructions"].filter(Boolean).join(" ");
    this.canvas.setAttribute("aria-describedby", described);
    this.canvas.classList.toggle("bn-disabled", Boolean(this.data.disabled));
  }

  renderToolbar() {
    const bar = this.toolbar;
    bar.textContent = "";
    /**
     * @param {string} text
     * @param {string} title
     * @param {() => void} onClick
     * @param {Record<string, string | boolean>} [attributes]
     */
    const button = (text, title, onClick, attributes = {}) => {
      const node = html("button", { type: "button", className: "bn-button", title, "aria-label": title, ...attributes }, text);
      node.addEventListener("click", (e) => {
        e.preventDefault();
        onClick();
        this.canvas.focus({ preventScroll: true });
      });
      return node;
    };
    /** @param {string} name */
    const group = (name) => html("div", { className: "bn-group", role: "group", "aria-label": name });
    if (!this.data.disabled) {
      const tools = group("Tools");
      /** @type {Record<Tool, string>} */
      const glyphs = { select: "↖", box: "▭", polygon: "⬠", line: "╱", point: "•" };
      for (const tool of /** @type {Tool[]} */ (["select", ...KINDS])) {
        if (!this.allowedTool(tool)) continue;
        const name = tool === "select" ? "Select" : NAMES[tool];
        tools.append(button(glyphs[tool], `${name} (${TOOLS[tool].toUpperCase()})`, () => this.setTool(tool), {
          "aria-pressed": String(this.tool === tool),
          "data-tool": tool,
        }));
      }
      bar.append(tools);
      const labels = this.labels();
      if (labels.length) {
        const picker = group("Labels");
        labels.forEach(([name], index) => {
          const node = button("", `${name}${index < 9 ? ` (${index + 1})` : ""}`, () => this.setLabel(index), {
            "aria-pressed": String(index === this.activeLabel),
            "data-label": name,
            className: "bn-button bn-label-button",
          });
          const swatch = html("span", { className: "bn-swatch", "aria-hidden": "true" });
          swatch.style.background = this.colorOf(name);
          node.append(swatch, document.createTextNode(name));
          picker.append(node);
        });
        bar.append(picker);
      }
      const history = group("History");
      history.append(
        button("↶", "Undo (Ctrl+Z)", () => this.undo(), { disabled: !this.undoStack.length }),
        button("↷", "Redo (Ctrl+Shift+Z)", () => this.redo(), { disabled: !this.redoStack.length }),
        button("🗑", "Delete (Delete)", () => this.deleteSelected(), { disabled: !this.selected }),
      );
      bar.append(history);
    }
    const view = group("View");
    view.append(
      button("−", "Zoom out (-)", () => this.zoomBy(1 / 1.5)),
      button("+", "Zoom in (+)", () => this.zoomBy(1.5)),
      button("⤢", "Fit the image (0)", () => this.fit()),
    );
    bar.append(view);
    const more = group("Panels");
    more.append(
      button("☰", "Shapes", () => this.toggleList(), { "aria-expanded": String(this.listOpen === true) }),
      button("?", "Keyboard shortcuts (?)", () => this.toggleShortcuts(), {
        "aria-expanded": String(!this.shortcuts.hidden),
      }),
    );
    bar.append(more);
  }

  toggleList() {
    this.listOpen = !this.listOpen;
    this.list.classList.toggle("bn-sr-list", !this.listOpen);
    this.renderToolbar();
  }

  toggleShortcuts() {
    this.shortcuts.hidden = !this.shortcuts.hidden;
    this.renderToolbar();
  }

  renderAll() {
    if (!this.view) return;
    this.layer.textContent = "";
    this.nodes.clear();
    const unit = this.unit();
    for (const shape of this.shapes) {
      const node = svg("g", { class: "bn-item", "data-id": shape.id });
      this.nodes.set(shape.id, node);
      this.drawShape(shape, node, unit);
      this.layer.append(node);
    }
    this.renderOverlay();
    this.renderList();
  }

  /**
   * @param {Shape} shape
   * @param {SVGGElement} node
   * @param {number} [unit]
   */
  drawShape(shape, node, unit = this.unit()) {
    node.textContent = "";
    const color = this.colorOf(shape.label);
    const selected = shape.id === this.selected;
    const common = {
      class: `bn-shape bn-${shape.type}${selected ? " bn-selected" : ""}`,
      "data-id": shape.id,
      stroke: color,
      style: `--bn-color: ${color}`,
    };
    const points = shape.points;
    /** @type {SVGElement} */
    let body;
    if (shape.type === "box") {
      const [[x1, y1], [x2, y2]] = corners(points);
      body = svg("rect", { ...common, x: x1, y: y1, width: x2 - x1, height: y2 - y1, fill: color });
    } else if (shape.type === "polygon") {
      body = svg("polygon", { ...common, points: points.map((p) => p.join(",")).join(" "), fill: color });
    } else if (shape.type === "line") {
      body = svg("polyline", { ...common, points: points.map((p) => p.join(",")).join(" ") });
      node.append(svg("polyline", {
        class: "bn-hit",
        "data-id": shape.id,
        points: points.map((p) => p.join(",")).join(" "),
      }));
    } else {
      // A point has one.
      const [x, y] = /** @type {Point} */ (points[0]);
      body = svg("circle", { ...common, cx: x, cy: y, r: POINT_RADIUS * unit, fill: color });
    }
    node.append(body);
    if (shape.label !== null && shape.label !== undefined && shape.label !== "") {
      const [bx, by] = bboxOf(points);
      const tag = svg("text", {
        class: "bn-tag",
        x: shape.type === "point" ? bx + POINT_RADIUS * 1.6 * unit : bx,
        y: by - 4 * unit,
        fill: color,
        "font-size": TAG_SIZE * unit,
        "stroke-width": 3 * unit,
      });
      tag.textContent = shape.label;
      node.append(tag);
    }
  }

  /** @param {Shape} shape */
  renderShape(shape) {
    const node = this.nodes.get(shape.id);
    if (node) this.drawShape(shape, node);
  }

  renderOverlay() {
    this.overlay.textContent = "";
    if (!this.view) return;
    const unit = this.unit();
    const shape = this.shapes.find((s) => s.id === this.selected);
    if (shape && shape.type !== "point") {
      /** @type {Point[]} */
      const handles = shape.type === "box"
        ? (() => {
          const [[x1, y1], [x2, y2]] = corners(shape.points);
          return [[x1, y1], [x2, y1], [x2, y2], [x1, y2]];
        })()
        : shape.points;
      handles.forEach(([x, y], index) => {
        this.overlay.append(svg("rect", {
          class: "bn-handle",
          "data-id": shape.id,
          "data-handle": index,
          x: x - (HANDLE / 2) * unit,
          y: y - (HANDLE / 2) * unit,
          width: HANDLE * unit,
          height: HANDLE * unit,
        }));
      });
    } else if (shape) {
      const [x, y] = /** @type {Point} */ (shape.points[0]);
      this.overlay.append(svg("circle", {
        class: "bn-ring", cx: x, cy: y, r: (POINT_RADIUS + 3) * unit,
      }));
    }
    const drawing = this.drawing;
    if (drawing) {
      const color = this.colorOf(this.currentLabel());
      const points = [...drawing.points];
      if (drawing.hover) points.push(drawing.hover);
      if (drawing.kind === "box" && points.length === 2) {
        const [[x1, y1], [x2, y2]] = corners(points);
        this.overlay.append(svg("rect", {
          class: "bn-preview", x: x1, y: y1, width: x2 - x1, height: y2 - y1, stroke: color,
        }));
      } else if (points.length > 1) {
        this.overlay.append(svg(drawing.kind === "polygon" ? "polygon" : "polyline", {
          class: "bn-preview", points: points.map((p) => p.join(",")).join(" "), stroke: color,
        }));
      }
      drawing.points.forEach(([x, y], index) => {
        this.overlay.append(svg("circle", {
          class: index === 0 && drawing.kind === "polygon" ? "bn-vertex bn-first" : "bn-vertex",
          cx: x, cy: y, r: 3.5 * unit, stroke: color,
        }));
      });
    }
    if (this.crosshair && this.isDrawingTool() && "activeElement" in this.root && this.root.activeElement === this.canvas) {
      const [x, y] = this.crosshair;
      const size = 10 * unit;
      this.overlay.append(
        svg("line", { class: "bn-cross", x1: x - size, y1: y, x2: x + size, y2: y }),
        svg("line", { class: "bn-cross", x1: x, y1: y - size, x2: x, y2: y + size }),
      );
    }
  }

  /** @param {Shape} shape */
  describe(shape) {
    const label = shape.label || "unlabeled";
    const [x, y, w, h] = bboxOf(shape.points);
    const where = shape.type === "point"
      ? `x ${x}, y ${y}`
      : `x ${x}, y ${y}, width ${w}, height ${h}`;
    const count = shape.type === "polygon" || shape.type === "line" ? `${shape.points.length} points, ` : "";
    return `${label}, ${shape.type}, ${count}${where}`;
  }

  /** @param {Shape} shape */
  name(shape) {
    const index = this.shapes.indexOf(shape) + 1;
    return shape.label ? `${NAMES[shape.type]} '${shape.label}'` : `${NAMES[shape.type]} ${index}`;
  }

  renderList() {
    this.list.textContent = "";
    this.shapes.forEach((shape, index) => {
      const item = html("li", {
        id: `bn-option-${index}`,
        role: "option",
        "aria-selected": String(shape.id === this.selected),
        "data-id": shape.id,
        className: shape.id === this.selected ? "bn-option bn-option-selected" : "bn-option",
      }, this.describe(shape));
      item.addEventListener("click", () => this.select(shape.id));
      this.list.append(item);
    });
    const index = this.shapes.findIndex((s) => s.id === this.selected);
    if (index >= 0) this.list.setAttribute("aria-activedescendant", `bn-option-${index}`);
    else this.list.removeAttribute("aria-activedescendant");
  }

  /** @param {string} text */
  announce(text) {
    this.live.textContent = "";
    window.clearTimeout(this.announceTimer);
    this.announceTimer = window.setTimeout(() => {
      this.live.textContent = text;
    }, 30);
  }

  // -- The value --------------------------------------------------------------

  output() {
    return this.shapes.map((shape) => {
      const points = (shape.type === "box" ? corners(shape.points) : shape.points).map(
        ([x, y]) => /** @type {Point} */ ([round(x), round(y)]),
      );
      return {
        type: shape.type,
        points,
        bbox: bboxOf(points),
        label: shape.label ?? null,
        id: shape.id,
        meta: shape.meta ?? null,
      };
    });
  }

  send() {
    if (typeof this.setStateValue !== "function") return;
    this.setStateValue("value", {
      rev: this.rev,
      annotations: this.output(),
      size: this.data.width ? null : this.reportedSize || null,
    });
  }

  // A change the viewer completed: it can be undone, and it is reported.
  /**
   * @param {() => void} mutate
   * @param {string} message
   */
  change(mutate, message) {
    this.finishNudge();
    const before = clone(this.shapes);
    mutate();
    this.commit(before, message);
  }

  /**
   * @param {Shape[]} before
   * @param {string} message
   */
  commit(before, message) {
    if (JSON.stringify(before) === JSON.stringify(this.shapes)) return;
    this.undoStack.push(before);
    if (this.undoStack.length > HISTORY_LIMIT) this.undoStack.shift();
    this.redoStack = [];
    this.renderAll();
    this.renderToolbar();
    this.send();
    if (message) this.announce(message);
  }

  undo() {
    this.finishNudge();
    if (!this.undoStack.length || this.data.disabled) return;
    this.redoStack.push(clone(this.shapes));
    this.shapes = /** @type {Shape[]} */ (this.undoStack.pop());
    if (!this.shapes.some((s) => s.id === this.selected)) this.selected = null;
    this.renderAll();
    this.renderToolbar();
    this.send();
    this.announce("Undone");
  }

  redo() {
    this.finishNudge();
    if (!this.redoStack.length || this.data.disabled) return;
    this.undoStack.push(clone(this.shapes));
    this.shapes = /** @type {Shape[]} */ (this.redoStack.pop());
    if (!this.shapes.some((s) => s.id === this.selected)) this.selected = null;
    this.renderAll();
    this.renderToolbar();
    this.send();
    this.announce("Redone");
  }

  currentLabel() {
    const labels = this.labels();
    // The active label is one of them (update, setLabel).
    return labels.length ? /** @type {[string, string | null]} */ (labels[this.activeLabel])[0] : null;
  }

  // -- Operations ---------------------------------------------------------------

  /** @param {Tool} tool */
  setTool(tool) {
    if (!this.allowedTool(tool)) return;
    this.finishNudge();
    this.tool = tool;
    this.drawing = null;
    if (this.isDrawingTool()) {
      if (!this.crosshair) this.centerCrosshair();
    }
    this.canvas.classList.toggle("bn-drawing", this.isDrawingTool());
    this.renderToolbar();
    this.renderOverlay();
    this.announce(tool === "select" ? "Select tool" : `${NAMES[tool]} tool`);
  }

  /** @param {number} index */
  setLabel(index) {
    const labels = this.labels();
    if (index < 0 || index >= labels.length) return;
    this.activeLabel = index;
    const name = /** @type {[string, string | null]} */ (labels[index])[0];
    const shape = this.shapes.find((s) => s.id === this.selected);
    if (shape && !this.data.disabled && shape.label !== name) {
      this.change(() => {
        shape.label = name;
      }, `${NAMES[shape.type]} relabeled '${name}'`);
    } else {
      this.renderToolbar();
      this.announce(`Label '${name}'`);
    }
  }

  /**
   * @param {string | null} id
   * @param {boolean} [quiet]
   */
  select(id, quiet) {
    this.finishNudge();
    this.selected = id;
    this.renderAll();
    this.renderToolbar();
    const shape = this.shapes.find((s) => s.id === id);
    if (shape && !quiet) this.announce(`${this.describe(shape)}, selected`);
  }

  deleteSelected() {
    const shape = this.shapes.find((s) => s.id === this.selected);
    if (!shape || this.data.disabled) return;
    const name = this.name(shape);
    this.selected = null;
    this.change(() => {
      this.shapes = this.shapes.filter((s) => s !== shape);
    }, `${name} deleted`);
  }

  /**
   * @param {Kind} kind
   * @param {Point[]} points
   */
  create(kind, points) {
    /** @type {Shape} */
    const shape = {
      type: kind,
      points: points.map((p) => this.clamp(p)),
      label: this.currentLabel(),
      id: newId(this.shapes),
      meta: null,
    };
    if (kind === "box") shape.points = corners(shape.points);
    this.selected = shape.id;
    this.change(() => {
      this.shapes.push(shape);
    }, `${this.name(shape)} created`);
  }

  finishDrawing() {
    const drawing = this.drawing;
    if (!drawing) return;
    // A double click also clicks twice: the repeated vertices go.
    const points = drawing.points.filter((p, i, all) => {
      const previous = all[i - 1];
      return !previous || Math.hypot(p[0] - previous[0], p[1] - previous[1]) > 1e-6;
    });
    this.drawing = null;
    // A drawing is of a drawing tool's kind (place).
    const kind = /** @type {Kind} */ (drawing.kind);
    if (points.length >= MINIMUM[kind]) this.create(kind, points);
    else {
      this.renderOverlay();
      this.announce(`${NAMES[kind]} needs ${MINIMUM[kind]} points`);
    }
  }

  cancelDrawing() {
    this.drawing = null;
    this.renderOverlay();
    this.announce("Drawing cancelled");
  }

  // Places a point of the shape being drawn, from a click or from Enter.
  /** @param {Point} point */
  place(point) {
    const kind = this.tool;
    if (kind === "point") {
      this.create("point", [point]);
      return;
    }
    if (!this.drawing) {
      this.drawing = { kind, points: [point] };
      this.renderOverlay();
      this.announce(kind === "box" ? "First corner placed" : "Vertex placed");
      return;
    }
    const drawing = this.drawing;
    // A drawing has its first point.
    const first = /** @type {Point} */ (drawing.points[0]);
    if (kind === "box") {
      this.drawing = null;
      this.create("box", [first, point]);
      return;
    }
    const last = /** @type {Point} */ (drawing.points[drawing.points.length - 1]);
    const close = CLOSE_DISTANCE * this.unit();
    if (kind === "polygon" && drawing.points.length >= 3 && Math.hypot(point[0] - first[0], point[1] - first[1]) <= close) {
      this.finishDrawing();
      return;
    }
    if (Math.hypot(point[0] - last[0], point[1] - last[1]) <= 1e-6) {
      // The same place twice: Enter twice finishes.
      this.finishDrawing();
      return;
    }
    drawing.points.push(point);
    this.renderOverlay();
    this.announce(`Vertex ${drawing.points.length} placed`);
  }

  centerCrosshair() {
    this.centeredCrosshair();
  }

  // The crosshair, put at the center of the view.
  /** @returns {Point} */
  centeredCrosshair() {
    const [w, h] = this.imageSize();
    const view = this.view;
    this.crosshair = view
      ? this.clamp([view.x + view.w / 2, view.y + view.h / 2])
      : [w / 2, h / 2];
    return this.crosshair;
  }

  // -- The pointer --------------------------------------------------------------

  /** @param {PointerEvent} event */
  pointerDown(event) {
    this.finishNudge();
    this.canvas.focus({ preventScroll: true });
    this.pointers.set(event.pointerId, [event.clientX, event.clientY]);
    if (this.pointers.size === 2) {
      // Two fingers pan and pinch.
      this.cancelGesture();
      this.svg.setPointerCapture?.(event.pointerId);
      this.gesture = { kind: "pinch", start: this.pinchState() };
      this.drawing = this.drawing && this.drawing.kind === "box" ? null : this.drawing;
      return;
    }
    if (event.button === 1 || (this.space && event.button === 0)) {
      event.preventDefault();
      this.gesture = { kind: "pan", last: [event.clientX, event.clientY] };
      this.svg.setPointerCapture?.(event.pointerId);
      return;
    }
    if (event.button !== 0) return;
    // The widget keeps the focus itself: the node pressed may be drawn again
    // before the browser would focus its ancestor.
    event.preventDefault();
    const point = this.toImage(event);
    const target = /** @type {Element | null} */ (event.target);
    const id = target && target.getAttribute ? target.getAttribute("data-id") : null;
    const handle = target && target.getAttribute ? target.getAttribute("data-handle") : null;
    this.svg.setPointerCapture?.(event.pointerId);

    if (this.isDrawingTool()) {
      event.preventDefault();
      this.crosshair = this.clamp(point);
      if (this.tool === "box" && !this.drawing) {
        this.gesture = { kind: "box", start: this.clamp(point), screen: [event.clientX, event.clientY], moved: false };
      } else {
        this.gesture = { kind: "click", screen: [event.clientX, event.clientY], point: this.clamp(point) };
      }
      return;
    }
    // The select tool.
    if (!id) {
      if (this.selected) this.select(null, true);
      this.gesture = null;
      return;
    }
    const shape = this.shapes.find((s) => s.id === id);
    if (!shape) return;
    if (event.altKey && !this.data.disabled) {
      this.editVertices(shape, point, handle);
      return;
    }
    if (this.selected !== id) this.select(id);
    if (this.data.disabled) return;
    event.preventDefault();
    this.gesture = {
      kind: handle !== null ? "reshape" : "move",
      id,
      handle: handle === null ? null : Number(handle),
      start: point,
      original: shape.points.map((p) => [p[0], p[1]]),
      before: clone(this.shapes),
      screen: [event.clientX, event.clientY],
      moved: false,
    };
  }

  /** @param {PointerEvent} event */
  pointerMove(event) {
    if (this.pointers.has(event.pointerId)) this.pointers.set(event.pointerId, [event.clientX, event.clientY]);
    const gesture = this.gesture;
    if (!gesture) {
      if (this.drawing && this.isDrawingTool()) {
        this.drawing.hover = this.clamp(this.toImage(event));
        this.schedule(() => this.renderOverlay());
      }
      return;
    }
    if (gesture.kind === "pinch") {
      this.schedule(() => this.pinch());
      return;
    }
    if (gesture.kind === "pan") {
      // Measure from the last painted position, so coalesced events do
      // not lose the distance travelled between animation frames.
      this.schedule(() => {
        const [lx, ly] = gesture.last;
        gesture.last = [event.clientX, event.clientY];
        const unit = this.unit();
        this.panBy(-(event.clientX - lx) * unit, -(event.clientY - ly) * unit);
      });
      return;
    }
    const far = Math.hypot(event.clientX - gesture.screen[0], event.clientY - gesture.screen[1]) > CLICK_SLOP;
    if (gesture.kind === "box") {
      if (far) gesture.moved = true;
      if (gesture.moved) {
        this.drawing = { kind: "box", points: [gesture.start], hover: this.clamp(this.toImage(event)) };
        this.schedule(() => this.renderOverlay());
      }
      return;
    }
    if (gesture.kind === "click") {
      if (this.drawing) {
        this.drawing.hover = this.clamp(this.toImage(event));
        this.schedule(() => this.renderOverlay());
      }
      return;
    }
    if (!far && !gesture.moved) return;
    gesture.moved = true;
    const shape = this.shapes.find((s) => s.id === gesture.id);
    if (!shape) return;
    const point = this.toImage(event);
    const dx = point[0] - gesture.start[0];
    const dy = point[1] - gesture.start[1];
    if (gesture.kind === "move") {
      shape.points = this.moved(gesture.original, dx, dy);
    } else if (shape.type === "box") {
      const [[x1, y1], [x2, y2]] = corners(gesture.original);
      /** @type {Point[]} */
      const all = [[x1, y1], [x2, y1], [x2, y2], [x1, y2]];
      // A box's handles are its four corners.
      const opposite = /** @type {Point} */ (all[((gesture.handle ?? 0) + 2) % 4]);
      shape.points = corners([opposite, this.clamp(point)]);
    } else {
      shape.points = gesture.original.map((p, i) => (i === gesture.handle ? this.clamp(point) : p));
    }
    this.schedule(() => {
      this.renderShape(shape);
      this.renderOverlay();
    });
  }

  // Points moved by (dx, dy), kept inside the image as a whole.
  /**
   * @param {Point[]} points
   * @param {number} byX
   * @param {number} byY
   * @returns {Point[]}
   */
  moved(points, byX, byY) {
    const [w, h] = this.imageSize();
    let dx = byX;
    let dy = byY;
    if (w && h) {
      const [x, y, right, bottom] = boundsOf(points);
      dx = Math.min(Math.max(dx, -x), w - right);
      dy = Math.min(Math.max(dy, -y), h - bottom);
      // A shape given outside the image is brought in once it is moved.
      if (x < 0 || right > w || y < 0 || bottom > h) {
        return points.map((p) => this.clamp([p[0] + dx, p[1] + dy]));
      }
    }
    return points.map((p) => [p[0] + dx, p[1] + dy]);
  }

  /**
   * @param {PointerEvent} event
   * @param {boolean} [cancelled]
   */
  pointerUp(event, cancelled) {
    const gesture = this.gesture;
    if (cancelled) this.cancelGesture();
    else if (gesture) {
      if (["move", "reshape", "box", "pan"].includes(gesture.kind)) this.pointerMove(event);
      this.flushFrame();
    }
    this.pointers.delete(event.pointerId);
    if (cancelled) return;
    if (!gesture) return;
    if (gesture.kind === "pinch") {
      if (this.pointers.size < 2) this.gesture = null;
      return;
    }
    this.gesture = null;
    if (gesture.kind === "pan") return;
    if (gesture.kind === "box") {
      if (gesture.moved) {
        this.drawing = null;
        this.create("box", [gesture.start, this.clamp(this.toImage(event))]);
      } else {
        this.place(gesture.start);
      }
      return;
    }
    if (gesture.kind === "click") {
      this.place(gesture.point);
      return;
    }
    if ((gesture.kind === "move" || gesture.kind === "reshape") && gesture.moved) {
      const shape = this.shapes.find((s) => s.id === gesture.id);
      this.commit(gesture.before, shape ? `${this.name(shape)} ${gesture.kind === "move" ? "moved" : "reshaped"}` : "");
    }
  }

  // Alt-click: a vertex goes, down to the type's minimum, or an edge gets a
  // vertex where it was clicked.
  /**
   * @param {Shape} shape
   * @param {Point} point
   * @param {string | null} handle
   */
  editVertices(shape, point, handle) {
    if (shape.type !== "polygon" && shape.type !== "line") return;
    if (handle !== null) {
      const index = Number(handle);
      if (shape.points.length <= MINIMUM[shape.type]) {
        this.announce(`${NAMES[shape.type]} needs ${MINIMUM[shape.type]} points`);
        return;
      }
      this.change(() => {
        shape.points = shape.points.filter((_, i) => i !== index);
      }, `Vertex removed from ${this.name(shape)}`);
      return;
    }
    const count = shape.points.length;
    const segments = shape.type === "polygon" ? count : count - 1;
    /** @type {[number, Point, number] | null} */
    let best = null;
    for (let i = 0; i < segments; i += 1) {
      // `i` and `(i + 1) % count` are below `count`.
      const [distance, at] = distanceToSegment(
        point,
        /** @type {Point} */ (shape.points[i]),
        /** @type {Point} */ (shape.points[(i + 1) % count]),
      );
      if (!best || distance < best[0]) best = [distance, at, i];
    }
    if (!best) return;
    const [, at, after] = best;
    this.selected = shape.id;
    this.change(() => {
      shape.points.splice(after + 1, 0, this.clamp(at));
    }, `Vertex added to ${this.name(shape)}`);
  }

  // Two pointers are down.
  /** @returns {PinchState} */
  pinchState() {
    const [a, b] = /** @type {[Point, Point]} */ ([...this.pointers.values()]);
    return { distance: Math.hypot(a[0] - b[0], a[1] - b[1]) || 1, middle: [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2] };
  }

  pinch() {
    const gesture = this.gesture;
    if (!gesture || gesture.kind !== "pinch" || this.pointers.size < 2) return;
    const now = this.pinchState();
    const unit = this.unit();
    this.panBy(-(now.middle[0] - gesture.start.middle[0]) * unit, -(now.middle[1] - gesture.start.middle[1]) * unit);
    const anchor = this.toImage({ clientX: now.middle[0], clientY: now.middle[1] });
    this.zoomBy(now.distance / gesture.start.distance, anchor);
    gesture.start = now;
  }

  /** @param {WheelEvent} event */
  wheel(event) {
    // The plain wheel scrolls the page; with Ctrl or ⌘, or a pinch, it zooms.
    if (!event.ctrlKey && !event.metaKey) return;
    event.preventDefault();
    const factor = Math.exp(-event.deltaY * 0.002);
    this.zoomBy(factor, this.toImage(event));
  }

  /** @param {() => void} work */
  schedule(work) {
    this.pending = work;
    if (this.frame) return;
    this.frame = window.requestAnimationFrame(() => {
      this.frame = 0;
      const pending = this.pending;
      this.pending = null;
      pending?.();
    });
  }

  flushFrame() {
    window.cancelAnimationFrame(this.frame);
    this.frame = 0;
    const work = this.pending;
    this.pending = null;
    work?.();
  }

  cancelGesture(redraw = true) {
    window.cancelAnimationFrame(this.frame);
    this.frame = 0;
    this.pending = null;
    if (this.gesture && "before" in this.gesture && this.gesture.before) this.shapes = this.gesture.before;
    if (this.gesture?.kind === "box") this.drawing = null;
    this.gesture = null;
    if (redraw && !this.destroyed) this.renderAll();
  }

  cancelInteraction() {
    this.cancelGesture(false);
    window.clearTimeout(this.moveTimer);
    this.moveTimer = 0;
    if (this.nudging) this.shapes = this.nudging;
    this.nudging = null;
    this.pointers.clear();
    this.drawing = null;
    this.space = false;
    this.canvas.classList.remove("bn-panning");
  }

  // -- The keyboard ---------------------------------------------------------

  /** @param {KeyboardEvent} event */
  keyDown(event) {
    const key = event.key;
    const mod = event.ctrlKey || event.metaKey;
    if (mod && (key === "z" || key === "Z")) {
      event.preventDefault();
      if (event.shiftKey) this.redo();
      else this.undo();
      return;
    }
    if (mod && (key === "y" || key === "Y")) {
      event.preventDefault();
      this.redo();
      return;
    }
    if (mod || event.altKey) return;
    if (key === " ") {
      event.preventDefault();
      this.space = true;
      this.canvas.classList.add("bn-panning");
      return;
    }
    const lower = key.length === 1 ? key.toLowerCase() : key;
    const tool = /** @type {Tool[]} */ (Object.keys(TOOLS)).find((name) => TOOLS[name] === lower);
    if (tool) {
      event.preventDefault();
      this.setTool(tool);
      return;
    }
    if (/^[1-9]$/.test(key)) {
      event.preventDefault();
      this.setLabel(Number(key) - 1);
      return;
    }
    if (key === "+" || key === "=") {
      event.preventDefault();
      this.zoomBy(1.5);
      return;
    }
    if (key === "-" || key === "_") {
      event.preventDefault();
      this.zoomBy(1 / 1.5);
      return;
    }
    if (key === "0") {
      event.preventDefault();
      this.fit();
      return;
    }
    if (key === "?") {
      event.preventDefault();
      this.toggleShortcuts();
      return;
    }
    if (key === "Escape") {
      if (this.drawing) {
        event.preventDefault();
        this.cancelDrawing();
      } else if (this.selected) {
        event.preventDefault();
        this.select(null, true);
        this.announce("Nothing selected");
      }
      return;
    }
    if (key === "Tab") {
      this.tabTo(event);
      return;
    }
    if (key === "Delete" || key === "Backspace") {
      if (this.selected && !this.data.disabled) {
        event.preventDefault();
        this.deleteSelected();
      }
      return;
    }
    /** @type {Record<string, Point>} */
    const arrows = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
    const arrow = arrows[key];
    if (arrow) {
      event.preventDefault();
      const [dx, dy] = arrow;
      if (this.isDrawingTool()) {
        // The crosshair moves by 4 screen pixels, 20 with Shift.
        const step = (event.shiftKey ? 20 : 4) * this.unit();
        const crosshair = this.crosshair ?? this.centeredCrosshair();
        this.crosshair = this.clamp([crosshair[0] + dx * step, crosshair[1] + dy * step]);
        if (this.drawing) this.drawing.hover = this.crosshair;
        this.keepInView(this.crosshair);
        this.renderOverlay();
        return;
      }
      this.nudge(dx * (event.shiftKey ? 10 : 1), dy * (event.shiftKey ? 10 : 1));
      return;
    }
    if (key === "Enter") {
      if (this.isDrawingTool()) {
        event.preventDefault();
        const crosshair = this.crosshair ?? this.centeredCrosshair();
        this.place([crosshair[0], crosshair[1]]);
      } else if (this.drawing) {
        event.preventDefault();
        this.finishDrawing();
      }
    }
  }

  // Tab goes from shape to shape, and out of the widget after the last one.
  /** @param {KeyboardEvent} event */
  tabTo(event) {
    if (!this.shapes.length) return;
    const index = this.shapes.findIndex((s) => s.id === this.selected);
    const next = event.shiftKey ? (index < 0 ? this.shapes.length - 1 : index - 1) : index + 1;
    if (next < 0 || next >= this.shapes.length) {
      if (this.selected) this.select(null, true);
      return;
    }
    event.preventDefault();
    const shape = /** @type {Shape} */ (this.shapes[next]);
    this.select(shape.id);
    const [x, y] = bboxOf(shape.points);
    this.keepInView([x, y]);
  }

  /** @param {Point} point */
  keepInView(point) {
    const view = this.view;
    if (!view) return;
    if (point[0] < view.x || point[0] > view.x + view.w || point[1] < view.y || point[1] > view.y + view.h) {
      this.view = { ...view, x: point[0] - view.w / 2, y: point[1] - view.h / 2 };
      this.layout();
    }
  }

  // Arrow keys move the selected shape; the move is reported once the keys
  // rest, as one operation.
  /**
   * @param {number} dx
   * @param {number} dy
   */
  nudge(dx, dy) {
    const shape = this.shapes.find((s) => s.id === this.selected);
    if (!shape || this.data.disabled) return;
    if (!this.nudging) this.nudging = clone(this.shapes);
    shape.points = this.moved(shape.points, dx, dy);
    this.renderShape(shape);
    this.renderOverlay();
    window.clearTimeout(this.moveTimer);
    this.moveTimer = window.setTimeout(() => this.finishNudge(), KEYBOARD_DELAY);
  }

  finishNudge() {
    if (!this.nudging) return;
    window.clearTimeout(this.moveTimer);
    this.moveTimer = 0;
    const before = this.nudging;
    this.nudging = null;
    this.commit(before, "Shape moved");
  }

  /** @param {KeyboardEvent} event */
  listKeyDown(event) {
    const index = this.shapes.findIndex((s) => s.id === this.selected);
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      const step = event.key === "ArrowDown" ? 1 : -1;
      const next = this.shapes[Math.min(Math.max(index + step, 0), this.shapes.length - 1)];
      if (next) this.select(next.id);
    } else if ((event.key === "Delete" || event.key === "Backspace") && this.selected) {
      event.preventDefault();
      this.deleteSelected();
    }
  }
}

/** @param {BlitnoiComponentArgs<AnnotatorData>} component */
export default function (component) {
  const given = component.data || /** @type {Partial<AnnotatorData>} */ ({});
  const root = component.parentElement;
  if (!root || !given.id) return undefined;
  const data = /** @type {AnnotatorData} */ (given);
  let controller = controllers.get(data.id);
  if (!controller || controller.root !== root || !controller.figure.isConnected) {
    controller?.destroy();
    controller = new Annotator(root);
    controllers.set(data.id, controller);
  }
  controller.update(data, component.setStateValue);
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
