// Copyright (c) 2026 meeDIA
// SPDX-License-Identifier: Apache-2.0
/*
 * The handles of an arrangeable grid, `bn.ext.grid(draggable=True)` or
 * `resizable=True`, a Blitnoï extension (docs/specs/speci_issue_11101.md).
 *
 * The grid is Streamlit's own container, laid out by the styles the script
 * sends: the grid's, and one per tile, whose `data-blitnoi-grid-tile`
 * attribute says where the tile is. The block Streamlit wraps around each
 * tile is `display: contents`, so the tile is the grid's item. This module,
 * a component of `blitnoi.components.v2` hidden in the grid, adds a move and
 * a resize handle to each tile that is not static, as items of the grid
 * over the tile's cells, shows a gesture's result as it goes, and, once it
 * ends, reports the layout with `setStateValue`, which reruns the app. The
 * script then sends the tiles' new styles, and the preview gives way to
 * them.
 *
 * The handles work with a pointer, and with the keyboard: Tab reaches
 * them, the arrow keys move or resize the tile by a cell, and the change is
 * announced, and reported once the keys rest. Escape takes it back. Below
 * the grid's breakpoint the tiles stack, and the handles are hidden.
 *
 * `data` holds the grid's key (`grid`), `columns`, `rowHeight`,
 * `breakpoint`, `draggable`, `resizable` and `rev`, the revision of the
 * layout the script gave, whose change takes a preview back.
 */
/**
 * A tile as the script places it, in cells.
 *
 * @typedef {{i: string, x: number, y: number, w: number, h: number, static?: boolean}} Tile
 */
/**
 * A tile on the page: the block that holds it, and the wrapper the handles
 * join.
 *
 * @typedef {Tile & {wrapper: Element, block: HTMLElement}} PlacedTile
 */
/**
 * @typedef {object} GridData
 * @property {string} grid
 * @property {number} columns
 * @property {number | string | null} [rowHeight]
 * @property {number} [breakpoint]
 * @property {boolean} [draggable]
 * @property {boolean} [resizable]
 * @property {number} [rev]
 */
/** @typedef {(name: string, value: unknown) => void} Send */

const TILE = "data-blitnoi-grid-tile";
const WRAPPER = '[data-testid="stLayoutWrapper"]';
const KEYBOARD_DELAY = 700;
// How long a reported layout shows without the styles of a rerun: after
// that, the script kept the tiles where they were, and so does the page.
const REPORT_TIMEOUT = 10000;
const MOVE_ICON =
  '<svg viewBox="0 0 16 8" aria-hidden="true"><g fill="currentColor">' +
  '<circle cx="3.5" cy="2" r="1.1"/><circle cx="8" cy="2" r="1.1"/><circle cx="12.5" cy="2" r="1.1"/>' +
  '<circle cx="3.5" cy="6" r="1.1"/><circle cx="8" cy="6" r="1.1"/><circle cx="12.5" cy="6" r="1.1"/></g></svg>';
const RESIZE_ICON =
  '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M14 6v8H6M14 10v4h-4" ' +
  'fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg>';
const THEME = {
  "--bn-grid-accent": "--st-primary-color",
  "--bn-grid-background": "--st-background-color",
  "--bn-grid-text": "--st-text-color",
  "--bn-grid-border": "--st-border-color",
};

/** @type {Map<string, Controller>} */
const controllers = new Map();

/**
 * @param {Tile} a
 * @param {Tile} b
 */
function overlaps(a, b) {
  return a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
}

/** @param {Tile} t */
function area(t) {
  return `${t.y + 1} / ${t.x + 1} / span ${t.h} / span ${t.w}`;
}

/**
 * @param {Tile[]} a
 * @param {Tile[]} b
 */
function sameLayout(a, b) {
  if (a.length !== b.length) return false;
  const byName = new Map(b.map((t) => [t.i, t]));
  return a.every((t) => {
    const o = byName.get(t.i);
    return o && o.x === t.x && o.y === t.y && o.w === t.w && o.h === t.h;
  });
}

// Pushes down the tiles `changed` now covers, and those they cover in
// turn, so that no two overlap; `changed` and the static tiles stay. Null
// when `changed` would cover a static tile.
/**
 * @template {Tile} T
 * @param {T[]} layout
 * @param {T} changed
 * @returns {T[] | null}
 */
export function settle(layout, changed) {
  if (layout.some((t) => t !== changed && t.static && overlaps(t, changed))) {
    return null;
  }
  // Place fixed tiles first, then movable tiles from top to bottom. A
  // single pass over sorted blockers suffices: each push only moves down.
  // Never restart an all-pairs scan for every link in a collision chain.
  const placed = layout.filter((t) => t === changed || t.static).sort((a, b) => a.y - b.y);
  const moving = layout.filter((t) => t !== changed && !t.static).sort((a, b) => a.y - b.y);
  for (const tile of moving) {
    for (const blocker of placed) {
      if (blocker.y >= tile.y + tile.h) break;
      if (overlaps(tile, blocker)) tile.y = blocker.y + blocker.h;
    }
    let low = 0;
    let high = placed.length;
    while (low < high) {
      const mid = (low + high) >>> 1;
      // `mid` is below `high`, which is at most the length.
      if (/** @type {T} */ (placed[mid]).y <= tile.y) low = mid + 1;
      else high = mid;
    }
    placed.splice(low, 0, tile);
  }
  return layout;
}

function liveRegion() {
  let region = document.getElementById("blitnoi-grid-live");
  if (!region) {
    region = document.createElement("div");
    region.id = "blitnoi-grid-live";
    region.setAttribute("aria-live", "polite");
    region.setAttribute("role", "status");
    Object.assign(region.style, {
      position: "absolute",
      width: "1px",
      height: "1px",
      overflow: "hidden",
      clip: "rect(0 0 0 0)",
      whiteSpace: "nowrap",
    });
    document.body.appendChild(region);
  }
  return region;
}

/** @param {string} text */
function announce(text) {
  const region = liveRegion();
  region.textContent = "";
  // A new node, so that the same text is announced again.
  window.setTimeout(() => {
    region.textContent = text;
  }, 30);
}

class Controller {
  /** @param {string} key */
  constructor(key) {
    this.gridKey = key;
    /** @type {GridData | null} */
    this.data = null;
    /** @type {Send | null} */
    this.send = null;
    /** @type {HTMLElement | null} */
    this.gridElement = null;
    /** @type {MutationObserver | null} */
    this.observer = null;
    /** @type {Tile[] | null} */
    this.preview = null;
    this.signature = "";
    /** @type {number | undefined} */
    this.timer = undefined;
    /** @type {{name: string, mode: string, cancel: () => void} | null} */
    this.gesture = null;
    /** @type {number | null} */
    this.scheduled = null;
    /** @type {number | undefined} */
    this.reportTimer = undefined;
    /** @type {Element | null} */
    this.host = null;
  }

  /**
   * @param {GridData} data
   * @param {Send} send
   * @param {Element | null} host
   */
  update(data, send, host) {
    const previous = this.data;
    /** @type {(keyof GridData)[]} */
    const keys = ["rev", "columns", "rowHeight", "breakpoint", "draggable", "resizable"];
    const revised = previous !== null && keys.some((key) => previous[key] !== data[key]);
    this.data = data;
    this.host = host;
    this.send = send;
    const found = /** @type {HTMLElement | null} */ (
      (host && host.closest && host.closest(this.selector())) ||
      document.querySelector(this.selector())
    );
    if (found !== this.gridElement) {
      this.destroy();
      this.gridElement = found;
      if (found) {
        this.observer = new MutationObserver((records) => {
          // Charts and text inside tiles change often without moving them.
          // Only metadata additions, removals or edits require a rescan.
          /** @param {Node} node */
          const isTile = (node) =>
            node.nodeType === 1 && /** @type {Element} */ (node).matches(`style[${TILE}]`);
          /** @param {Node} node */
          const carriesTile = (node) => node.nodeType === 1 && (
            isTile(node) || /** @type {Element} */ (node).querySelector(`style[${TILE}]`)
          );
          if (records.some((record) =>
            isTile(record.target) ||
            record.target.parentElement?.matches(`style[${TILE}]`) ||
            [...record.addedNodes, ...record.removedNodes].some(carriesTile)
          )) this.schedule();
        });
        this.observer.observe(found, {
          childList: true,
          subtree: true,
          characterData: true,
          attributes: true,
          attributeFilter: [TILE],
        });
      }
    }
    if (revised) this.cancel();
    if (this.gridElement && host) this.theme(this.gridElement, host);
    this.sync();
  }

  selector() {
    return `.stVerticalBlock.st-key-${this.gridKey}`;
  }

  /**
   * @param {HTMLElement} grid
   * @param {Element} host
   */
  theme(grid, host) {
    const style = getComputedStyle(host);
    for (const [name, source] of Object.entries(THEME)) {
      const value = style.getPropertyValue(source).trim();
      if (value) grid.style.setProperty(name, value);
    }
  }

  disconnect() {
    if (this.observer) this.observer.disconnect();
    this.observer = null;
  }

  destroy() {
    this.disconnect();
    this.cancel();
    if (this.scheduled !== null) window.cancelAnimationFrame(this.scheduled);
    this.scheduled = null;
    if (this.gridElement) {
      for (const handle of this.gridElement.querySelectorAll(
        `:scope > ${WRAPPER} > .bn-grid-handle`
      )) {
        handle.remove();
      }
    }
    this.gridElement = null;
  }

  cancel() {
    if (this.gesture) this.gesture.cancel();
    window.clearTimeout(this.timer);
    window.clearTimeout(this.reportTimer);
    this.timer = undefined;
    this.reportTimer = undefined;
    this.clearPreview();
  }

  schedule() {
    if (this.scheduled !== null) return;
    this.scheduled = window.requestAnimationFrame(() => {
      this.scheduled = null;
      this.sync();
    });
  }

  // The tiles, as their styles place them, with their wrappers.
  /** @returns {PlacedTile[]} */
  tiles() {
    /** @type {PlacedTile[]} */
    const tiles = [];
    if (!this.gridElement) return tiles;
    for (const wrapper of this.gridElement.querySelectorAll(`:scope > ${WRAPPER}`)) {
      const style = wrapper.querySelector(
        `:scope > .stVerticalBlock > .stElementContainer style[${TILE}]`
      );
      if (!style) continue;
      try {
        const tile = /** @type {Tile} */ (JSON.parse(/** @type {string} */ (style.getAttribute(TILE))));
        // The selector found the style inside the tile's block.
        const block = /** @type {HTMLElement} */ (style.closest(".stVerticalBlock"));
        tiles.push({ ...tile, wrapper, block });
      } catch {
        // A style the script did not write; not a tile.
      }
    }
    return tiles;
  }

  // What the page shows: the preview of a gesture, or the styles.
  /**
   * @param {PlacedTile[]} [tiles]
   * @returns {PlacedTile[]}
   */
  current(tiles = this.tiles()) {
    if (!this.preview) return tiles;
    const shown = new Map(this.preview.map((t) => [t.i, t]));
    return tiles.map((t) => ({
      ...t,
      ...(shown.get(t.i) || {}),
      wrapper: t.wrapper,
      block: t.block,
    }));
  }

  // Once the script sends styles that differ from those a preview started
  // from, the preview gives way to them.
  sync() {
    const tiles = this.tiles();
    const signature = JSON.stringify(tiles.map(({ wrapper, block, ...t }) => t));
    if (signature !== this.signature) {
      this.signature = signature;
      this.cancel();
    }
    for (const tile of this.current(tiles)) this.attach(tile);
  }

  active() {
    const breakpoint = this.data?.breakpoint || 0;
    return !breakpoint || window.matchMedia(`(min-width: ${breakpoint}px)`).matches;
  }

  /** @param {PlacedTile} tile */
  attach(tile) {
    const wrapper = tile.wrapper;
    const wanted = tile.static
      ? []
      : [
          ...(this.data?.draggable ? ["move"] : []),
          ...(this.data?.resizable ? ["resize"] : []),
        ];
    for (const element of wrapper.querySelectorAll(":scope > .bn-grid-handle")) {
      const handle = /** @type {HTMLElement} */ (element);
      if (!wanted.includes(handle.dataset.mode ?? "") || handle.dataset.tile !== tile.i) {
        handle.remove();
      }
    }
    for (const mode of wanted) {
      if (wrapper.querySelector(`:scope > .bn-grid-${mode}`)) continue;
      const handle = document.createElement("button");
      handle.type = "button";
      handle.className = `bn-grid-handle bn-grid-${mode}`;
      handle.dataset.mode = mode;
      handle.dataset.tile = tile.i;
      const label = `${mode === "move" ? "Move" : "Resize"} ${tile.i}`;
      handle.setAttribute("aria-label", label);
      handle.title = label;
      handle.innerHTML = mode === "move" ? MOVE_ICON : RESIZE_ICON;
      handle.addEventListener("pointerdown", (event) => this.start(event, handle));
      handle.addEventListener("keydown", (event) => this.keydown(event, handle));
      handle.addEventListener("blur", () => this.flush());
      wrapper.appendChild(handle);
    }
    for (const handle of wrapper.querySelectorAll(":scope > .bn-grid-handle")) {
      /** @type {HTMLElement} */ (handle).style.gridArea = area(tile);
    }
  }

  // The size of a cell and its gap, while a gesture runs on the grid.
  metrics() {
    const grid = /** @type {HTMLElement} */ (this.gridElement);
    const data = /** @type {GridData} */ (this.data);
    const rect = grid.getBoundingClientRect();
    const style = getComputedStyle(grid);
    const columns = data.columns;
    const columnGap = parseFloat(style.columnGap) || 0;
    const rowGap = parseFloat(style.rowGap) || 0;
    const columnPitch = (rect.width - columnGap * (columns - 1)) / columns + columnGap;
    let rowPitch;
    if (typeof data.rowHeight === "number") {
      rowPitch = data.rowHeight + rowGap;
    } else {
      const rows = style.gridTemplateRows.split(" ").map(parseFloat).filter((n) => n > 0);
      const total = rows.reduce((sum, n) => sum + n, 0);
      rowPitch = rows.length ? total / rows.length + rowGap : 80 + rowGap;
    }
    return { columnPitch, rowPitch };
  }

  // The layout with one tile changed, settled; null when it cannot be.
  /**
   * @param {PlacedTile[]} from
   * @param {string} name
   * @param {string} mode
   * @param {number} dx
   * @param {number} dy
   * @returns {Tile[] | null}
   */
  changed(from, name, mode, dx, dy) {
    /** @type {Tile[]} */
    const next = from.map(({ wrapper, block, ...t }) => ({ ...t }));
    const tile = next.find((t) => t.i === name);
    const origin = from.find((t) => t.i === name);
    if (!tile || !origin || tile.static) return null;
    const columns = /** @type {GridData} */ (this.data).columns;
    if (mode === "move") {
      tile.x = Math.min(Math.max(0, origin.x + dx), columns - tile.w);
      tile.y = Math.max(0, origin.y + dy);
    } else {
      tile.w = Math.min(Math.max(1, origin.w + dx), columns - tile.x);
      tile.h = Math.max(1, origin.h + dy);
    }
    return settle(next, tile);
  }

  /**
   * @param {Tile[]} layout
   * @param {PlacedTile[]} [tiles]
   */
  show(layout, tiles = this.tiles()) {
    this.preview = layout.map(({ i, x, y, w, h, static: s }) => ({ i, x, y, w, h, static: s }));
    const shown = new Map(this.preview.map((t) => [t.i, t]));
    for (const tile of tiles) {
      const t = shown.get(tile.i);
      if (!t) continue;
      const nextArea = area(t);
      if (tile.block.style.gridArea !== nextArea) tile.block.style.gridArea = nextArea;
      for (const handle of tile.wrapper.querySelectorAll(":scope > .bn-grid-handle")) {
        const { style } = /** @type {HTMLElement} */ (handle);
        if (style.gridArea !== nextArea) style.gridArea = nextArea;
      }
    }
  }

  clearPreview() {
    this.preview = null;
    window.clearTimeout(this.reportTimer);
    this.reportTimer = undefined;
    for (const tile of this.tiles()) {
      tile.block.style.gridArea = "";
      tile.block.classList.remove("bn-grid-active");
      for (const handle of tile.wrapper.querySelectorAll(":scope > .bn-grid-handle")) {
        /** @type {HTMLElement} */ (handle).style.gridArea = area(tile);
      }
    }
  }

  commit() {
    window.clearTimeout(this.timer);
    this.timer = undefined;
    if (!this.preview) return;
    const layout = this.preview.map(({ i, x, y, w, h }) => ({ i, x, y, w, h }));
    const shown = this.tiles().map(({ i, x, y, w, h }) => ({ i, x, y, w, h }));
    if (sameLayout(layout, shown)) {
      this.clearPreview();
      return;
    }
    this.send?.("arrangement", { layout });
    const reported = this.signature;
    window.clearTimeout(this.reportTimer);
    this.reportTimer = window.setTimeout(() => {
      this.reportTimer = undefined;
      if (this.preview && !this.gesture && !this.timer && this.signature === reported) {
        this.clearPreview();
      }
    }, REPORT_TIMEOUT);
  }

  flush() {
    if (this.timer) this.commit();
  }

  /**
   * @param {string} name
   * @param {string} mode
   */
  describe(name, mode) {
    const tile = (this.preview || this.tiles()).find((t) => t.i === name);
    if (!tile) return "";
    return mode === "move"
      ? `${name} moved to column ${tile.x + 1}, row ${tile.y + 1}`
      : `${name} resized to ${tile.w} by ${tile.h}`;
  }

  /**
   * @param {PointerEvent} event
   * @param {HTMLElement} handle
   */
  start(event, handle) {
    if (event.button !== 0 || !this.active() || this.gesture) return;
    event.preventDefault();
    const name = handle.dataset.tile ?? "";
    const mode = handle.dataset.mode ?? "";
    const from = this.current();
    const block = from.find((t) => t.i === name)?.block;
    if (!block) return;
    const { columnPitch, rowPitch } = this.metrics();
    const startX = event.clientX;
    const startY = event.clientY;
    window.clearTimeout(this.timer);
    this.timer = undefined;
    handle.setPointerCapture(event.pointerId);
    block.classList.add("bn-grid-active");
    /** @type {number | null} */
    let frame = null;
    /** @type {PointerEvent | null} */
    let pending = null;
    let last = "";
    const paint = () => {
      frame = null;
      if (!pending) return;
      const dx = Math.round((pending.clientX - startX) / columnPitch);
      const dy = Math.round((pending.clientY - startY) / rowPitch);
      const cell = `${dx},${dy}`;
      if (cell === last) return;
      last = cell;
      const next = this.changed(from, name, mode, dx, dy);
      if (next) this.show(next, from);
    };
    /** @param {PointerEvent} e */
    const move = (e) => {
      if (e.pointerId !== event.pointerId) return;
      pending = e;
      if (frame === null) frame = window.requestAnimationFrame(paint);
    };
    const cleanup = () => {
      if (frame !== null) window.cancelAnimationFrame(frame);
      frame = null;
      handle.removeEventListener("pointermove", move);
      handle.removeEventListener("pointerup", end);
      handle.removeEventListener("pointercancel", cancel);
      handle.removeEventListener("lostpointercapture", cancel);
      block.classList.remove("bn-grid-active");
      this.gesture = null;
      if (handle.hasPointerCapture(event.pointerId)) handle.releasePointerCapture(event.pointerId);
    };
    const cancel = () => {
      cleanup();
      this.clearPreview();
    };
    /** @param {PointerEvent} e */
    const end = (e) => {
      if (e.pointerId !== event.pointerId) return;
      // Pointerup can arrive before the next animation frame.
      pending = e;
      if (frame !== null) window.cancelAnimationFrame(frame);
      paint();
      cleanup();
      if (this.preview) announce(this.describe(name, mode));
      this.commit();
    };
    this.gesture = { name, mode, cancel };
    handle.addEventListener("pointermove", move);
    handle.addEventListener("pointerup", end);
    handle.addEventListener("pointercancel", cancel);
    handle.addEventListener("lostpointercapture", cancel);
  }

  /**
   * @param {KeyboardEvent} event
   * @param {HTMLElement} handle
   */
  keydown(event, handle) {
    if (!this.active() || this.gesture) return;
    const name = handle.dataset.tile ?? "";
    const mode = handle.dataset.mode ?? "";
    if (event.key === "Escape") {
      if (this.timer) {
        window.clearTimeout(this.timer);
        this.timer = undefined;
        this.clearPreview();
        announce(this.describe(name, mode));
        event.preventDefault();
      }
      return;
    }
    /** @type {Record<string, [number, number]>} */
    const arrows = {
      ArrowLeft: [-1, 0],
      ArrowRight: [1, 0],
      ArrowUp: [0, -1],
      ArrowDown: [0, 1],
    };
    const steps = arrows[event.key];
    if (!steps) {
      if (event.key === "Enter") this.flush();
      return;
    }
    event.preventDefault();
    const next = this.changed(this.current(), name, mode, steps[0], steps[1]);
    if (!next) return;
    this.show(next);
    announce(this.describe(name, mode));
    window.clearTimeout(this.timer);
    this.timer = window.setTimeout(() => this.commit(), KEYBOARD_DELAY);
  }
}

/** @param {BlitnoiComponentArgs<GridData>} component */
export default function (component) {
  const data = component.data || /** @type {Partial<GridData>} */ ({});
  if (!data.grid) return undefined;
  const key = data.grid;
  const parent = component.parentElement;
  // A component in a shadow root is hosted by its element.
  const host = /** @type {Element} */ (parent && "host" in parent && parent.host ? parent.host : parent);
  let controller = controllers.get(key);
  if (!controller) {
    controller = new Controller(key);
    controllers.set(key, controller);
  }
  controller.update(/** @type {GridData} */ (data), component.setStateValue, host);
  return () => {
    // Streamlit calls this before the component renders again, and when
    // it goes; only the latter leaves the grid without its controller.
    window.setTimeout(() => {
      if (controller.host === host && (!host || !host.isConnected)) {
        controller.destroy();
        if (controllers.get(key) === controller) controllers.delete(key);
      }
    }, 0);
  };
}
