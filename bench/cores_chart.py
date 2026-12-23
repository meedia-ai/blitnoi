# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A page of charts against the server's cores, for bench_cores.py: Blitnoï
on free-threaded Python, one ramp per number of cores.

Five panels share the axis of cores, graduated from 0 to the most measured:
the users served before the p95 passes 1 s, and the interactions a second
the server sustains once saturated, each against the line a perfect scaling
from the fewest cores would follow; the p95 of the interactions on the way up at four loads, on a
logarithmic axis, against the 1 s that ends the users served; the cores the
server kept busy at its plateau, against every core it had; and its memory
at the peak, from zero. Hovering reads every panel at that number of cores;
a table under the charts gives the same numbers.

    python bench/cores_chart.py bench/results/cores-<stamp>/cores.json

The page has no dependency: its script and style are inline, and it fits a
web page as it is, light or dark.
"""

from __future__ import annotations

import argparse
import html
import json
from pathlib import Path

from ramp_chart import COLOURS

# The loads of the p95 panel, one blue each, light to dark: an ordinal ramp,
# validated against each surface (scripts/validate_palette.js --ordinal).
LOAD_LIGHT = ("#84b9f3", "#338ced", "#1b64be", "#0e3d7e")
LOAD_DARK = ("#1757ac", "#257de0", "#6aabf1", "#b6d5f8")

PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Blitnoï against the server's cores</title>
<style>
:root {
  color-scheme: light;
  --surface: #fcfcfb; --text: #0b0b0b; --text-2: #52514e; --muted: #8a8984;
  --grid: #e6e5e0; --axis: #c9c8c2; --ref: #a3a29c; --threshold: #b23a3a;
  --blitnoi: __B_LIGHT__; __L_LIGHT__
}
@media (prefers-color-scheme: dark) {
  :root:where(:not([data-theme="light"])) {
    color-scheme: dark;
    --surface: #1a1a19; --text: #f0efec; --text-2: #c3c2b7; --muted: #8f8e86;
    --grid: #2c2c2a; --axis: #4a4a46; --ref: #6b6a64; --threshold: #e0706a;
    --blitnoi: __B_DARK__; __L_DARK__
  }
}
:root[data-theme="dark"] {
  color-scheme: dark;
  --surface: #1a1a19; --text: #f0efec; --text-2: #c3c2b7; --muted: #8f8e86;
  --grid: #2c2c2a; --axis: #4a4a46; --ref: #6b6a64; --threshold: #e0706a;
  --blitnoi: __B_DARK__; __L_DARK__
}
* { box-sizing: border-box; }
body {
  margin: 0; background: var(--surface); color: var(--text);
  font: 15px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif;
}
main { max-width: 980px; margin: 0 auto; padding: 28px 16px 40px; }
h1 { font-size: 1.5rem; line-height: 1.25; margin: 0 0 6px; font-weight: 650; }
.lede { color: var(--text-2); margin: 0 0 18px; max-width: 70ch; }
.stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: 12px; margin: 0 0 22px; }
.stat { border-top: 2px solid var(--grid); padding-top: 8px; }
.stat b { display: block; font-size: 1.35rem; font-weight: 650;
  font-variant-numeric: tabular-nums; }
.stat span { color: var(--text-2); font-size: .85rem; }
.legend { display: flex; flex-wrap: wrap; gap: 6px 20px; margin: 4px 0 0;
  font-size: .82rem; color: var(--text-2); }
.legend span { display: inline-flex; align-items: center; gap: 8px; }
.panel h2 { font-size: .9rem; font-weight: 600; margin: 18px 0 2px; color: var(--text); }
.panel h2 small { font-weight: 400; color: var(--text-2); }
.chart { position: relative; width: 100%; }
.chart svg { display: block; width: 100%; overflow: visible; }
.tip { position: absolute; pointer-events: none; background: var(--surface);
  border: 1px solid var(--axis); border-radius: 6px; padding: 6px 10px;
  font-size: .8rem; line-height: 1.45; white-space: nowrap; display: none;
  box-shadow: 0 2px 10px rgb(0 0 0 / .12); z-index: 2; }
.tip .row { display: flex; align-items: center; gap: 8px; }
.tip strong { font-variant-numeric: tabular-nums; min-width: 4.5em; text-align: right; }
.tip .head { color: var(--text-2); margin-bottom: 2px; }
.tip .name { color: var(--text-2); }
text { fill: var(--muted); font-size: 11px; font-variant-numeric: tabular-nums; }
text.label { font-size: 12px; fill: var(--text); font-weight: 550; }
text.ref { font-size: 11px; fill: var(--text-2); }
.foot { color: var(--text-2); font-size: .82rem; margin-top: 18px; max-width: 75ch; }
details { margin-top: 14px; font-size: .82rem; }
summary { cursor: pointer; color: var(--text-2); }
table { border-collapse: collapse; margin-top: 8px; font-variant-numeric: tabular-nums; }
th, td { padding: 2px 10px; text-align: right; border-bottom: 1px solid var(--grid); }
th { color: var(--text-2); font-weight: 500; }
.table-wrap { overflow-x: auto; }
</style>
</head>
<body>
<main>
<h1>__TITLE__</h1>
<p class="lede">__LEDE__</p>
<div class="stats" id="stats"></div>
<section class="panel"><h2>Users served <small>before the p95 of an interaction passes 1 s</small></h2>
  <div class="chart" id="c-served"></div></section>
<section class="panel"><h2>Interactions a second <small>sustained once saturated, on the way up: the median over 10 s</small></h2>
  <div class="chart" id="c-rate"></div></section>
<section class="panel"><h2>p95 of an interaction <small>on the way up, at four loads; logarithmic axis</small></h2>
  <div class="legend" id="legend"></div>
  <div class="chart" id="c-p95"></div></section>
<section class="panel"><h2>Cores the server kept busy <small>its CPU at its plateau, over 10 s</small></h2>
  <div class="chart" id="c-cpu"></div></section>
<section class="panel"><h2>Server memory <small>at the peak, MB</small></h2>
  <div class="chart" id="c-mem"></div></section>
<p class="foot">__FOOT__</p>
<details><summary>The numbers, per number of cores</summary>
  <div class="table-wrap"><table id="table"></table></div></details>
</main>
<script>
const RUN = __DATA__;
const POINTS = RUN.points;
const LOADS = RUN.loads;
const NS = "http://www.w3.org/2000/svg";
const PAD = { l: 56, r: 128, t: 10, b: 24 };
const cMax = Math.max(...POINTS.map(p => p.cores));
const base = POINTS[0];

function el(name, attrs, parent) {
  const node = document.createElementNS(NS, name);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  if (parent) parent.appendChild(node);
  return node;
}
function fmtMs(v) {
  if (v == null) return "–";
  if (v >= 10000) return Math.round(v / 1000) + " s";
  return v >= 1000 ? (+(v / 1000).toFixed(1)) + " s" : Math.round(v) + " ms";
}
const fmtInt = v => v == null ? "–" : Math.round(v).toLocaleString("en");
const fmtCores = v => v == null ? "–" : String(+v.toFixed(1));
const fmtMb = v => v == null ? "–" : Math.round(v) + " MB";
const served = p => p.users_served >= RUN.users ? `≥ ${fmtInt(p.users_served)}` : fmtInt(p.users_served);

// Headline figures: the fewest cores against the most.
const most = POINTS[POINTS.length - 1];
const stats = document.getElementById("stats");
const ratio = most.cores / base.cores;
for (const [value, text] of [
  [`${served(base)} → ${served(most)}`, `users served on ${base.cores} and ${most.cores} cores`],
  [`×${(most.saturated_interactions_per_second / base.saturated_interactions_per_second).toFixed(1)}`,
   `interactions a second sustained, for ×${+ratio.toFixed(1)} the cores`],
  [`${Math.round(100 * most.saturated_interactions_per_second / base.saturated_interactions_per_second / ratio)} %`,
   `of a perfect scaling from ${base.cores} to ${most.cores} cores, in interactions a second`],
]) {
  const box = document.createElement("div"); box.className = "stat";
  const b = document.createElement("b"); b.textContent = value;
  const span = document.createElement("span"); span.textContent = text;
  box.append(b, span); stats.appendChild(box);
}

// The p95 panel's legend: one blue per load.
const legend = document.getElementById("legend");
LOADS.forEach((load, i) => {
  const item = document.createElement("span");
  const key = el("svg", { width: 26, height: 10 });
  el("line", { x1: 1, x2: 25, y1: 5, y2: 5, stroke: `var(--load-${i})`, "stroke-width": 2.5,
    "stroke-linecap": "round" }, key);
  el("circle", { cx: 13, cy: 5, r: 3.5, fill: `var(--load-${i})` }, key);
  item.append(key, document.createTextNode(`${load.toLocaleString("en")} users`));
  legend.appendChild(item);
});

const panels = [];
function panel(id, height, opts) {
  const host = document.getElementById(id);
  const tip = document.createElement("div"); tip.className = "tip"; host.appendChild(tip);
  panels.push({ host, tip, height, ...opts });
}
const linear = key => c => base[key] * c / base.cores;
panel("c-served", 210, {
  series: [{ name: "Blitnoï 3.15t", color: "var(--blitnoi)", value: p => p.users_served }],
  refs: [{ name: `linear from ${base.cores} cores`, f: linear("users_served") }],
  ceiling: { name: "users at the top", value: RUN.users }, fmt: fmtInt,
});
panel("c-rate", 210, {
  series: [{ name: "Blitnoï 3.15t", color: "var(--blitnoi)", value: p => p.saturated_interactions_per_second }],
  refs: [{ name: `linear from ${base.cores} cores`, f: linear("saturated_interactions_per_second") }],
  fmt: fmtInt,
});
panel("c-p95", 260, {
  log: true,
  series: LOADS.map((load, i) => ({ name: `${load.toLocaleString("en")} users`,
    color: `var(--load-${i})`, value: p => p.p95_ms[String(load)] })),
  threshold: { name: "1 s", value: 1000 }, fmt: fmtMs,
});
panel("c-cpu", 210, {
  series: [{ name: "Blitnoï 3.15t", color: "var(--blitnoi)", value: p => p.plateau_cpu_percent / 100 }],
  refs: [{ name: "every core busy", f: c => c }], fmt: fmtCores,
});
panel("c-mem", 190, {
  series: [{ name: "Blitnoï 3.15t", color: "var(--blitnoi)", value: p => p.peak_server_memory_bytes / 1e6 }],
  fmt: fmtMb,
});

// Round ticks from zero past the highest value, six at most.
function niceTicks(v) {
  let step = 10 ** Math.floor(Math.log10(v));
  for (const f of [0.1, 0.2, 0.25, 0.5, 1, 2, 2.5, 5]) {
    if (v / (step * f) <= 5) { step *= f; break; }
  }
  const out = [];
  for (let i = 0; i <= Math.ceil(v / step); i++) out.push(i * step);
  return out;
}
// Decades and their thirds, around the values.
function logTicks(lo, hi) {
  const out = [];
  for (let e = Math.floor(Math.log10(lo)); e <= Math.ceil(Math.log10(hi)); e++) {
    for (const m of [1, 3]) {
      const v = m * 10 ** e;
      if (v >= lo / 3 && v <= hi * 3) out.push(v);
    }
  }
  return out;
}

function draw(p) {
  p.host.querySelector("svg")?.remove();
  const W = p.host.clientWidth, H = p.height;
  const narrow = W < 560;
  const pad = { ...PAD, r: narrow ? 12 : PAD.r };
  const iw = W - pad.l - pad.r, ih = H - pad.t - pad.b;
  const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, height: H, role: "img" });
  p.host.insertBefore(svg, p.tip);
  const x = c => pad.l + (c / cMax) * iw;
  const values = p.series.flatMap(s => POINTS.map(s.value)).filter(v => v != null && v > 0);
  let high = Math.max(...values);
  for (const r of p.refs || []) high = Math.max(high, r.f(cMax));
  if (p.ceiling) high = Math.max(high, p.ceiling.value);
  let y, ticks;
  if (p.log) {
    const low = Math.min(...values, p.threshold.value);
    high = Math.max(high, p.threshold.value);
    ticks = logTicks(low, high);
    const a = Math.log10(ticks[0]), b = Math.log10(ticks[ticks.length - 1]);
    y = v => pad.t + ih - ((Math.log10(v) - a) / (b - a)) * ih;
  } else {
    ticks = niceTicks(high);
    const t = ticks[ticks.length - 1];
    y = v => pad.t + ih - (v / t) * ih;
  }
  // Recessive grid and axes; the cores graduated one by one.
  for (const v of ticks) {
    el("line", { x1: pad.l, x2: pad.l + iw, y1: y(v), y2: y(v), stroke: "var(--grid)" }, svg);
    const label = el("text", { x: pad.l - 8, y: y(v) + 4, "text-anchor": "end" }, svg);
    label.textContent = v === 0 ? "0" : p.fmt(v);
  }
  el("line", { x1: pad.l, x2: pad.l + iw, y1: pad.t + ih, y2: pad.t + ih, stroke: "var(--axis)" }, svg);
  for (let c = 0; c <= cMax; c++) {
    el("line", { x1: x(c), x2: x(c), y1: pad.t + ih, y2: pad.t + ih + 4, stroke: "var(--axis)" }, svg);
    if (c % 2 === 0 || POINTS.some(q => q.cores === c)) {
      const label = el("text", { x: x(c), y: H - 4, "text-anchor": "middle" }, svg);
      label.textContent = c === cMax ? `${c} cores` : c;
    }
  }
  const sideLabels = [];
  // References: a thin dashed line, named at its end.
  for (const r of p.refs || []) {
    const d = `M${x(base.cores)},${y(r.f(base.cores))} L${x(cMax)},${y(r.f(cMax))}`;
    el("path", { d, fill: "none", stroke: "var(--ref)", "stroke-width": 1.5, "stroke-dasharray": "5 4" }, svg);
    if (!narrow) sideLabels.push({ y: y(r.f(cMax)), text: r.name, cls: "ref" });
  }
  for (const r of [p.ceiling, p.threshold].filter(Boolean)) {
    el("line", { x1: pad.l, x2: pad.l + iw, y1: y(r.value), y2: y(r.value),
      stroke: r === p.threshold ? "var(--threshold)" : "var(--ref)", "stroke-width": 1,
      "stroke-dasharray": "2 3" }, svg);
    if (!narrow) sideLabels.push({ y: y(r.value), text: r.name, cls: "ref" });
  }
  for (const s of p.series) {
    let d = "", pen = false, last = null;
    for (const q of POINTS) {
      const v = s.value(q);
      if (v == null || v <= 0) { pen = false; continue; }
      d += `${pen ? "L" : "M"}${x(q.cores).toFixed(1)},${y(v).toFixed(1)} `;
      pen = true; last = q;
    }
    el("path", { d, fill: "none", stroke: s.color, "stroke-width": 2,
      "stroke-linejoin": "round", "stroke-linecap": "round" }, svg);
    for (const q of POINTS) {
      const v = s.value(q);
      if (v == null || v <= 0) continue;
      el("circle", { cx: x(q.cores), cy: y(v), r: 4, fill: s.color,
        stroke: "var(--surface)", "stroke-width": 2 }, svg);
    }
    if (last && !narrow && p.series.length > 1) {
      sideLabels.push({ y: y(s.value(last)), text: s.name, cls: "label" });
    }
  }
  // Labels at the right, nudged apart so they never overlap.
  sideLabels.sort((a, b) => a.y - b.y);
  for (let i = 1; i < sideLabels.length; i++) {
    sideLabels[i].y = Math.max(sideLabels[i].y, sideLabels[i - 1].y + 14);
  }
  for (const e of sideLabels) {
    const label = el("text", { x: pad.l + iw + 8, y: e.y + 4, class: e.cls }, svg);
    label.textContent = e.text;
  }
  // Crosshair on the nearest measured number of cores, shared by every panel.
  const hair = el("line", { y1: pad.t, y2: pad.t + ih, stroke: "var(--text-2)",
    "stroke-width": 1, visibility: "hidden" }, svg);
  const hit = el("rect", { x: pad.l - 10, y: 0, width: iw + 20, height: H, fill: "transparent",
    tabindex: 0 }, svg);
  p.show = q => {
    hair.setAttribute("x1", x(q.cores)); hair.setAttribute("x2", x(q.cores));
    hair.setAttribute("visibility", "visible");
  };
  p.hide = () => { hair.setAttribute("visibility", "hidden"); p.tip.style.display = "none"; };
  p.at = q => x(q.cores);
  const pick = ev => {
    const box = svg.getBoundingClientRect();
    const c = (((ev.clientX - box.left) * (W / box.width)) - pad.l) / iw * cMax;
    return POINTS.reduce((a, b) => Math.abs(b.cores - c) < Math.abs(a.cores - c) ? b : a);
  };
  hit.addEventListener("pointermove", ev => focusOn(pick(ev), p));
  hit.addEventListener("pointerleave", () => panels.forEach(q => q.hide()));
  hit.addEventListener("keydown", ev => {
    const i = POINTS.indexOf(p.current || POINTS[0]);
    if (ev.key === "ArrowRight") focusOn(POINTS[Math.min(POINTS.length - 1, i + 1)], p);
    if (ev.key === "ArrowLeft") focusOn(POINTS[Math.max(0, i - 1)], p);
  });
  hit.addEventListener("focus", () => focusOn(p.current || POINTS[0], p));
  hit.addEventListener("blur", () => panels.forEach(q => q.hide()));
}

function focusOn(q, origin) {
  for (const p of panels) { p.current = q; p.show(q); p.tip.style.display = "none"; }
  const tip = origin.tip;
  tip.replaceChildren();
  const head = document.createElement("div"); head.className = "head";
  head.textContent = `${q.cores} cores (${q.cpus})`;
  tip.appendChild(head);
  for (const s of origin.series) {
    const row = document.createElement("div"); row.className = "row";
    const key = el("svg", { width: 10, height: 10 });
    el("circle", { cx: 5, cy: 5, r: 4, fill: s.color }, key);
    const v = document.createElement("strong");
    v.textContent = origin.series.length === 1 && origin.ceiling ? served(q) : origin.fmt(s.value(q));
    const n = document.createElement("span"); n.className = "name"; n.textContent = s.name;
    row.append(key, v, n); tip.appendChild(row);
  }
  for (const r of origin.refs || []) {
    const row = document.createElement("div"); row.className = "row";
    const v = document.createElement("strong"); v.textContent = origin.fmt(r.f(q.cores));
    const n = document.createElement("span"); n.className = "name"; n.textContent = r.name;
    row.append(document.createElement("span"), v, n); tip.appendChild(row);
  }
  tip.style.display = "block";
  const W = origin.host.clientWidth, px = origin.at(q);
  const left = px + 14 + tip.offsetWidth > W ? px - 14 - tip.offsetWidth : px + 14;
  tip.style.left = Math.max(0, left) + "px"; tip.style.top = "4px";
}

function drawAll() { panels.forEach(draw); }
drawAll();
new ResizeObserver(drawAll).observe(document.querySelector("main"));

// The table view: every number of the charts without hovering.
const table = document.getElementById("table");
const header = table.insertRow();
for (const h of ["Cores", "CPUs", "Users served", "Interactions/s sustained", "Peak over 10 s",
  ...LOADS.map(l => `p95 at ${l}`),
  "p95 at the top", "Cores busy", "Memory", "Failures"]) {
  const th = document.createElement("th"); th.textContent = h; header.appendChild(th);
}
for (const q of POINTS) {
  const row = table.insertRow();
  for (const c of [q.cores, q.cpus, served(q), fmtInt(q.saturated_interactions_per_second),
    fmtInt(q.peak_interactions_per_second),
    ...LOADS.map(l => fmtMs(q.p95_ms[String(l)])), fmtMs(q.top_p95_ms),
    fmtCores(q.plateau_cpu_percent / 100), fmtMb(q.peak_server_memory_bytes / 1e6),
    fmtInt(q.failures)]) row.insertCell().textContent = c;
}
</script>
</body>
</html>
"""


def page(record: dict) -> str:
    env = record["environment"]
    points = record["points"]
    title = f"Blitnoï on {points[0]['cores']} to {points[-1]['cores']} cores"
    lede = (
        f"<code>{html.escape(record['app'])}</code>, an app the Streamlit team "
        f"wrote, served by Blitnoï {html.escape(env['blitnoi'])} on free-threaded "
        f"Python, without its interpreter lock. On each number of cores, "
        f"{record['spawn_rate']} new users a second up to "
        f"{record['users']:,}, each changing a widget every one to three "
        f"seconds, then leaving at the pace they came."
    )
    failed = record.get("failed") or []
    foot = (
        f"Measured on {html.escape(env['date'][:10])} on an "
        f"{html.escape(env['cpu'])}, at commit {html.escape(record['commit'])}: "
        f"the server on its first E-cores, from 16, fixed at "
        f"{record['cpu_mhz'] / 1000:g} GHz, twelve cores of one kind; the "
        "simulated users on the P-cores, which share no cache with them. One "
        "ramp per number of cores; a ramp of this kind varies by some 10 % "
        "from one run to the next. A ≥: the server kept up to the last user. "
        "The peak over 10 s, in the table, also catches the bursts of the "
        "way down."
        + (
            f" Failed, left out: {', '.join(str(count) for count in failed)} cores."
            if failed
            else ""
        )
        + " Source: bench/bench_cores.py, bench/cores_chart.py."
    )
    loads = {
        mode: " ".join(f"--load-{i}: {c};" for i, c in enumerate(colours))
        for mode, colours in (("light", LOAD_LIGHT), ("dark", LOAD_DARK))
    }
    out = PAGE
    for key, value in {
        "__B_LIGHT__": COLOURS["blitnoi"][0],
        "__B_DARK__": COLOURS["blitnoi"][1],
        "__L_LIGHT__": loads["light"],
        "__L_DARK__": loads["dark"],
        "__TITLE__": html.escape(title),
        "__LEDE__": lede,
        "__FOOT__": foot,
        "__DATA__": json.dumps(record, separators=(",", ":")).replace("</", "<\\/"),
    }.items():
        out = out.replace(key, value)
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("cores", type=Path, help="a cores.json of bench_cores.py")
    parser.add_argument("-o", "--output", type=Path, help="the page to write")
    args = parser.parse_args()
    record = json.loads(args.cores.read_text(encoding="utf-8"))
    output = args.output or args.cores.with_name("cores-chart.html")
    output.write_text(page(record), encoding="utf-8")
    print(f"Chart written to {output}")


if __name__ == "__main__":
    main()
