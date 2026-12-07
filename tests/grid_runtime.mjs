import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
const source = readFileSync(new URL("../python/blitnoi/ext/_grid/grid.js", import.meta.url), "utf8");
const { settle, Controller, controllers, default: render } = await import(
  `data:text/javascript;base64,${Buffer.from(source + "\nexport { Controller, controllers };").toString("base64")}`
);
const tile = (i, x, y, w = 1, h = 1, pinned = false) => ({ i, x, y, w, h, static: pinned });
const overlaps = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;

// A long collision chain has quadratic, not cubic, work. Count reads rather
// than use a timing assertion that depends on the machine running the suite.
let reads = 0;
const count = 800;
const chain = Array.from({ length: count }, (_, i) => new Proxy(tile(`${i}`, 0, i), {
  get(target, key) { reads++; return target[key]; },
}));
const last = chain[count - 1];
last.y = 0;
assert.equal(settle(chain, last), chain);
assert.ok(reads < 20 * count ** 2, `too many property reads: ${reads}`);
assert.equal(last.y, 0);
assert.deepEqual(chain.slice(0, -1).map(t => t.y), Array.from({ length: count - 1 }, (_, i) => i + 1));

// Pinned obstacles are skipped; a direct collision with one is refused.
const fixed = tile("fixed", 0, 2, 1, 2, true);
const moving = tile("moving", 0, 0, 1, 2);
const pushed = tile("pushed", 0, 1, 1, 2);
assert.ok(settle([moving, pushed, fixed], moving));
assert.equal(fixed.y, 2);
assert.equal(pushed.y, 4);
moving.y = 2;
assert.equal(settle([moving, pushed, fixed], moving), null);

// Reproducible moves/resizes across a two-dimensional layout preserve all
// fixed tiles, never move the requested tile, and leave no overlaps.
let seed = 11101;
const random = (n) => { seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0; return seed % n; };
for (let trial = 0; trial < 200; trial++) {
  const layout = Array.from({ length: 60 }, (_, i) => tile(`${i}`, i % 6 * 2, Math.floor(i / 6) * 2, 2, 2, i % 7 === 0));
  const changed = layout[1 + random(5)];
  changed.x = random(10);
  changed.y = random(20);
  changed.w = 1 + random(3);
  changed.h = 1 + random(4);
  const before = structuredClone(layout);
  const blocked = layout.some(t => t.static && overlaps(t, changed));
  const result = settle(layout, changed);
  assert.equal(result === null, blocked);
  if (!result) continue;
  for (let i = 0; i < layout.length; i++) {
    if (layout[i].static || layout[i] === changed) assert.deepEqual(layout[i], before[i]);
    for (let j = i + 1; j < layout.length; j++) assert.ok(!overlaps(layout[i], layout[j]));
  }
}

// Controllable frames and timers for cancellation and delayed reports.
const frames = new Map();
const timers = new Map();
let sequence = 0;
globalThis.window = {
  requestAnimationFrame(fn) { frames.set(++sequence, fn); return sequence; },
  cancelAnimationFrame(id) { frames.delete(id); },
  setTimeout(fn, delay) { timers.set(++sequence, { fn, delay }); return sequence; },
  clearTimeout(id) { timers.delete(id); },
};
globalThis.document = { getElementById: () => ({ textContent: "" }) };
const runFrames = () => { const pending = [...frames.values()]; frames.clear(); pending.forEach(fn => fn()); };
class Handle extends EventTarget {
  dataset = { tile: "a", mode: "move" };
  style = {};
  captured = false;
  setPointerCapture() { this.captured = true; }
  hasPointerCapture() { return this.captured; }
  releasePointerCapture() { this.captured = false; }
  remove() {}
}
const setup = () => {
  frames.clear(); timers.clear();
  const c = new Controller("test");
  c.data = { columns: 12, breakpoint: 0, rev: 0 };
  const handle = new Handle();
  const block = { style: {}, classList: { add() {}, remove() {} } };
  const tiles = [{ ...tile("a", 0, 0), block, wrapper: { querySelectorAll: () => [handle] } }];
  c.tiles = () => tiles;
  c.metrics = () => ({ columnPitch: 10, rowPitch: 10 });
  const sent = [];
  c.send = (...args) => sent.push(args);
  const event = (type, x = 0, y = 0) => {
    const e = new Event(type, { cancelable: true });
    Object.assign(e, { pointerId: 1, button: 0, clientX: x, clientY: y });
    return e;
  };
  const start = () => c.start(event("pointerdown"), handle);
  const dispatch = (type, x, y) => handle.dispatchEvent(event(type, x, y));
  return { c, handle, sent, start, dispatch };
};

// Coalesce pointer events, and compute each cell at most once.
{
  const { c, start, dispatch, sent } = setup();
  let changes = 0;
  const changed = c.changed.bind(c);
  c.changed = (...args) => { changes++; return changed(...args); };
  start();
  for (let x = 10; x < 14; x++) dispatch("pointermove", x);
  assert.equal(frames.size, 1);
  runFrames();
  assert.equal(changes, 1);
  dispatch("pointermove", 14);
  runFrames();
  assert.equal(changes, 1);
  dispatch("pointerup", 30); // final event must be applied even before a frame
  assert.equal(sent.length, 1);
  assert.equal(sent[0][1].layout[0].x, 3);
  assert.equal(frames.size, 0);
}
for (const reason of ["destroy", "pointercancel", "lostpointercapture", "revision"]) {
  const { c, handle, start, dispatch, sent } = setup();
  start();
  dispatch("pointermove", 20);
  if (reason === "destroy") c.destroy();
  else if (reason === "revision") {
    globalThis.document.querySelector = () => null;
    c.update({ ...c.data, rev: 1 }, c.send, null);
  } else dispatch(reason);
  runFrames();
  dispatch("pointermove", 30);
  dispatch("pointerup", 30);
  assert.equal(c.gesture, null);
  assert.equal(c.preview, null);
  assert.equal(handle.captured, false);
  assert.equal(sent.length, 0, reason);
}

// Destroy cancels delayed keyboard commits and report expiry.
{
  const { c } = setup();
  c.preview = [tile("a", 1, 0)];
  c.commit();
  c.timer = globalThis.window.setTimeout(() => c.commit(), 700);
  c.schedule();
  c.destroy();
  assert.equal(timers.size, 0);
  assert.equal(frames.size, 0);
}
// A newer report owns its own expiry, even when server styles stay unchanged.
{
  const { c } = setup();
  c.preview = [tile("a", 1, 0)];
  c.commit();
  const previous = c.reportTimer;
  c.preview = [tile("a", 2, 0)];
  c.commit();
  assert.ok(!timers.has(previous));
  assert.equal(timers.size, 1);
}

// Cleanup of an old component host must not destroy its replacement.
{
  frames.clear(); timers.clear();
  globalThis.MutationObserver = class { observe() {} disconnect() {} };
  globalThis.getComputedStyle = () => ({ getPropertyValue: () => "" });
  const grid = { querySelectorAll: () => [] };
  const oldHost = { isConnected: false, closest: () => grid };
  const newHost = { isConnected: true, closest: () => grid };
  const component = { data: { grid: "host-test", rev: 0 }, parentElement: oldHost, setStateValue() {} };
  const cleanup = render(component);
  cleanup();
  render({ ...component, parentElement: newHost });
  for (const { fn } of [...timers.values()]) fn();
  assert.equal(controllers.get("host-test").host, newHost);
  controllers.get("host-test").destroy();
}
console.log("grid runtime ok");
