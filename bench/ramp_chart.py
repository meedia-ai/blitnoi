# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A page of one chart, for a reader who will not read tables: a ramp of
bench_ramp.py over time, Streamlit against Blitnoï on each interpreter the
run had, second by second.

Three panels share the time axis: the users on the page, as Locust brought
them in and let them go; the time a newcomer waited to connect, the median
of the opens begun in that second, a failed one for the time it took;
and the server's memory. Both from zero, on linear axes. A framework keeps its colour, an interpreter its stroke: solid for
CPython with its lock, dashed for free-threaded. Hovering reads every
server at that second; a table under the chart gives the same numbers.

    python bench/ramp_chart.py bench/results/suite-<stamp>/ramp.json \
        -o bench/results/suite-<stamp>/ramp-chart.html

The page has no dependency: its script and style are inline, and it fits a
web page as it is, light or dark.
"""

from __future__ import annotations

import argparse
import html
import json
from pathlib import Path

# Colour by framework, validated as a pair for light and dark surfaces
# (adjacent CVD ΔE 24.7, normal vision 33.6, ≥ 3:1 on the surface).
COLOURS = {
    "streamlit": ("#eb6834", "#d95926"),
    "blitnoi": ("#2a78d6", "#3987e5"),
}


def _python(version: str) -> str:
    """3.13.5 as 3.13, 3.15.0t as 3.15t."""
    short = ".".join(version.removesuffix("t").split(".")[:2])
    return short + ("t" if version.endswith("t") else "")


def servers(record: dict) -> list[dict]:
    """The servers of a ramp, Streamlit first, each with its series: a
    framework, an interpreter, and per second the users, the median time to
    connect and the server's memory. The control and older runs' second
    protocol are left out."""
    out = []
    for name, result in record["frameworks"].items():
        if "nodelay" in name or "session" in name:
            continue
        framework = "streamlit" if name.startswith("streamlit") else "blitnoi"
        python = _python(record.get("pythons", {}).get(name, ""))
        out.append(
            {
                "name": name,
                "framework": framework,
                "label": ("Streamlit" if framework == "streamlit" else "Blitnoï"),
                "python": python,
                "free": python.endswith("t"),
                "points": [
                    {
                        "t": point["seconds"],
                        "users": point["users"],
                        # Older runs have only the opens that ended.
                        "open": point.get("connect_p50_ms", point.get("open_p50_ms")),
                        "failed": point.get("connect_failed", 0),
                        "mb": (
                            round(point["server_rss_bytes"] / 1e6, 1)
                            if point.get("server_rss_bytes")
                            else None
                        ),
                    }
                    for point in result["series"]
                ],
                "summary": result["summary"],
            }
        )
    out.sort(key=lambda s: (s["framework"] != "streamlit", s["free"]))
    return out


PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Ramp-up and down</title>
<style>
:root {
  color-scheme: light;
  --surface: #fcfcfb; --text: #0b0b0b; --text-2: #52514e; --muted: #8a8984;
  --grid: #e6e5e0; --axis: #c9c8c2; --users: #d8d7d1;
  --streamlit: __S_LIGHT__; --blitnoi: __B_LIGHT__;
}
@media (prefers-color-scheme: dark) {
  :root:where(:not([data-theme="light"])) {
    color-scheme: dark;
    --surface: #1a1a19; --text: #f0efec; --text-2: #c3c2b7; --muted: #8f8e86;
    --grid: #2c2c2a; --axis: #4a4a46; --users: #3a3a37;
    --streamlit: __S_DARK__; --blitnoi: __B_DARK__;
  }
}
:root[data-theme="dark"] {
  color-scheme: dark;
  --surface: #1a1a19; --text: #f0efec; --text-2: #c3c2b7; --muted: #8f8e86;
  --grid: #2c2c2a; --axis: #4a4a46; --users: #3a3a37;
  --streamlit: __S_DARK__; --blitnoi: __B_DARK__;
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
.legend { display: flex; flex-wrap: wrap; gap: 6px 20px; margin: 0 0 8px;
  font-size: .85rem; color: var(--text-2); }
.legend span { display: inline-flex; align-items: center; gap: 8px; }
.legend svg { overflow: visible; }
.panel h2 { font-size: .9rem; font-weight: 600; margin: 14px 0 2px; color: var(--text); }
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
.foot { color: var(--text-2); font-size: .82rem; margin-top: 18px; max-width: 75ch; }
details { margin-top: 14px; font-size: .82rem; }
summary { cursor: pointer; color: var(--text-2); }
table { border-collapse: collapse; margin-top: 8px; font-variant-numeric: tabular-nums; }
th, td { padding: 2px 10px; text-align: right; border-bottom: 1px solid var(--grid); }
th { color: var(--text-2); font-weight: 500; }
.table-wrap { overflow-x: auto; max-height: 420px; }
</style>
</head>
<body>
<main>
<h1>__TITLE__</h1>
<p class="lede">__LEDE__</p>
<div class="stats" id="stats"></div>
<div class="legend" id="legend"></div>
<section class="panel"><h2>Users on the page</h2>
  <div class="chart" id="c-users"></div></section>
<section class="panel"><h2>Time to connect <small>median for the users arriving each second</small></h2>
  <div class="chart" id="c-open"></div></section>
<section class="panel"><h2>Server memory <small>MB</small></h2>
  <div class="chart" id="c-mem"></div></section>
<p class="foot">__FOOT__</p>
<details><summary>The numbers, second by second</summary>
  <div class="table-wrap"><table id="table"></table></div></details>
</main>
<script>
const DATA = __DATA__;
const NS = "http://www.w3.org/2000/svg";
const PAD = { l: 52, r: 118, t: 8, b: 22 };
const tMax = Math.max(...DATA.flatMap(s => s.points.map(p => p.t)));

function el(name, attrs, parent) {
  const node = document.createElementNS(NS, name);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  if (parent) parent.appendChild(node);
  return node;
}
function stroke(s) { return `var(--${s.framework})`; }
function dash(s) { return s.free ? "6 4" : ""; }
function nameOf(s) { return `${s.label}, Python ${s.python}`; }
function fmtMs(v) {
  if (v == null) return "–";
  if (v >= 10000) return Math.round(v / 1000) + " s";
  return v >= 1000 ? (v / 1000).toFixed(1) + " s" : Math.round(v) + " ms";
}
function fmtMb(v) { return v == null ? "–" : Math.round(v) + " MB"; }

// Legend: a line key per server, the stroke the chart uses.
const legend = document.getElementById("legend");
for (const s of DATA) {
  const item = document.createElement("span");
  const key = el("svg", { width: 26, height: 10 });
  el("line", { x1: 1, x2: 25, y1: 5, y2: 5, stroke: stroke(s), "stroke-width": 2.5,
    "stroke-dasharray": dash(s), "stroke-linecap": "round" }, key);
  item.appendChild(key);
  item.appendChild(document.createTextNode(nameOf(s)));
  legend.appendChild(item);
}

// Headline figures, from the run's summary.
const stats = document.getElementById("stats");
for (const s of DATA) {
  const box = document.createElement("div"); box.className = "stat";
  const b = document.createElement("b"); b.textContent = `${s.summary.users_served} users`;
  const span = document.createElement("span");
  span.textContent = `served by ${nameOf(s)} before its p95 passed 1 s`;
  box.append(b, span); stats.appendChild(box);
}

const panels = [];
function panel(id, height, key, opts) {
  const host = document.getElementById(id);
  const tip = document.createElement("div"); tip.className = "tip"; host.appendChild(tip);
  const p = { host, tip, height, key, opts };
  panels.push(p);
  return p;
}
panel("c-users", 90, "users", { kind: "area" });
panel("c-open", 230, "open", { fmt: fmtMs });
panel("c-mem", 200, "mb", { fmt: fmtMb });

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

function draw(p) {
  p.host.querySelector("svg")?.remove();
  const W = p.host.clientWidth, H = p.height;
  const narrow = W < 560;
  const pad = { ...PAD, r: narrow ? 12 : PAD.r };
  const iw = W - pad.l - pad.r, ih = H - pad.t - pad.b;
  const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, height: H, role: "img" });
  p.host.insertBefore(svg, p.tip);
  const x = t => pad.l + (t / tMax) * iw;
  let y, ticks;
  if (p.key === "users") {
    const top = Math.max(...DATA[0].points.map(q => q.users));
    y = v => pad.t + ih - (v / top) * ih; ticks = [0, top / 2, top];
  } else {
    const vals = DATA.flatMap(s => s.points.map(q => q[p.key])).filter(v => v > 0);
    ticks = niceTicks(Math.max(...vals));
    const top = ticks[ticks.length - 1];
    y = v => pad.t + ih - (v / top) * ih;
  }
  // Recessive grid and axis.
  for (const v of ticks) {
    el("line", { x1: pad.l, x2: pad.l + iw, y1: y(v), y2: y(v), stroke: "var(--grid)" }, svg);
    const label = el("text", { x: pad.l - 8, y: y(v) + 4, "text-anchor": "end" }, svg);
    label.textContent = p.key === "users" || v === 0 ? v : p.opts.fmt(v);
  }
  el("line", { x1: pad.l, x2: pad.l + iw, y1: pad.t + ih, y2: pad.t + ih, stroke: "var(--axis)" }, svg);
  const step = tMax > 150 ? 30 : 10;
  for (let t = 0; t <= tMax; t += step) {
    const label = el("text", { x: x(t), y: H - 4, "text-anchor": "middle" }, svg);
    label.textContent = t === 0 ? "0 s" : t + " s";
  }
  if (p.key === "users") {
    const pts = DATA[0].points;
    const d = `M${x(pts[0].t)},${y(0)} ` + pts.map(q => `L${x(q.t)},${y(q.users)}`).join(" ")
      + ` L${x(pts[pts.length - 1].t)},${y(0)} Z`;
    el("path", { d, fill: "var(--users)" }, svg);
  } else {
    const ends = [];
    for (const s of DATA) {
      // A second without a value leaves a gap, bridged by a thin dotted
      // line: no user began to connect then, the newcomer was still
      // waiting on its previous attempt.
      let d = "", bridges = "", pen = false, last = null;
      for (const q of s.points) {
        const v = q[p.key];
        if (v == null || v <= 0) { pen = false; continue; }
        const at = `${x(q.t).toFixed(1)},${y(v).toFixed(1)}`;
        if (!pen && last) bridges += `M${x(last.t).toFixed(1)},${y(last[p.key]).toFixed(1)} L${at} `;
        d += `${pen ? "L" : "M"}${at} `;
        pen = true; last = q;
      }
      if (bridges) el("path", { d: bridges, fill: "none", stroke: stroke(s),
        "stroke-width": 1.25, "stroke-dasharray": "1 4", "stroke-linecap": "round" }, svg);
      el("path", { d, fill: "none", stroke: stroke(s), "stroke-width": 2,
        "stroke-dasharray": dash(s), "stroke-linejoin": "round", "stroke-linecap": "round" }, svg);
      if (last && !narrow) ends.push({ s, y: y(last[p.key]) });
    }
    // Direct labels at the right, nudged apart so they never overlap.
    ends.sort((a, b) => a.y - b.y);
    for (let i = 1; i < ends.length; i++) ends[i].y = Math.max(ends[i].y, ends[i - 1].y + 14);
    for (const e of ends) {
      const label = el("text", { x: pad.l + iw + 8, y: e.y + 4, class: "label" }, svg);
      label.textContent = `${e.s.label} ${e.s.python}`;
    }
  }
  // Crosshair, shared by every panel.
  const hair = el("line", { y1: pad.t, y2: pad.t + ih, stroke: "var(--text-2)",
    "stroke-width": 1, visibility: "hidden" }, svg);
  const hit = el("rect", { x: pad.l, y: 0, width: iw, height: H, fill: "transparent", tabindex: 0 }, svg);
  p.show = t => {
    hair.setAttribute("x1", x(t)); hair.setAttribute("x2", x(t));
    hair.setAttribute("visibility", "visible");
  };
  p.hide = () => { hair.setAttribute("visibility", "hidden"); p.tip.style.display = "none"; };
  p.at = t => x(t);
  const pick = ev => {
    const box = svg.getBoundingClientRect();
    const px = (ev.clientX - box.left) * (W / box.width);
    return Math.max(1, Math.min(tMax, Math.round(((px - pad.l) / iw) * tMax)));
  };
  hit.addEventListener("pointermove", ev => focusAt(pick(ev), p));
  hit.addEventListener("pointerleave", () => panels.forEach(q => q.hide()));
  hit.addEventListener("keydown", ev => {
    const now = p.current || 1;
    if (ev.key === "ArrowRight") focusAt(Math.min(tMax, now + 1), p);
    if (ev.key === "ArrowLeft") focusAt(Math.max(1, now - 1), p);
  });
  hit.addEventListener("focus", () => focusAt(p.current || 1, p));
  hit.addEventListener("blur", () => panels.forEach(q => q.hide()));
}

function focusAt(t, origin) {
  for (const p of panels) { p.current = t; p.show(t); p.tip.style.display = "none"; }
  const tip = origin.tip;
  tip.replaceChildren();
  const head = document.createElement("div"); head.className = "head";
  const users = DATA[0].points.find(q => q.t === t)?.users ?? 0;
  head.textContent = `${t} s · ${users} users`;
  tip.appendChild(head);
  if (origin.key !== "users") {
    for (const s of DATA) {
      const q = s.points.find(r => r.t === t);
      const row = document.createElement("div"); row.className = "row";
      const key = el("svg", { width: 18, height: 8 });
      el("line", { x1: 1, x2: 17, y1: 4, y2: 4, stroke: stroke(s), "stroke-width": 2.5,
        "stroke-dasharray": s.free ? "4 3" : "" }, key);
      const v = document.createElement("strong");
      v.textContent = origin.opts.fmt(q ? q[origin.key] : null);
      const n = document.createElement("span"); n.className = "name"; n.textContent = nameOf(s);
      row.append(key, v, n); tip.appendChild(row);
    }
  }
  tip.style.display = "block";
  const W = origin.host.clientWidth, px = origin.at(t);
  const left = px + 14 + tip.offsetWidth > W ? px - 14 - tip.offsetWidth : px + 14;
  tip.style.left = Math.max(0, left) + "px"; tip.style.top = "4px";
}

function drawAll() { panels.forEach(draw); }
drawAll();
new ResizeObserver(drawAll).observe(document.querySelector("main"));

// The table view: every number of the chart without hovering.
const table = document.getElementById("table");
const header = table.insertRow();
for (const h of ["Second", "Users", ...DATA.flatMap(s => [`Connect, ${nameOf(s)}`, `Memory, ${nameOf(s)}`])]) {
  const th = document.createElement("th"); th.textContent = h; header.appendChild(th);
}
for (const q of DATA[0].points) {
  const row = table.insertRow();
  const cells = [q.t, q.users];
  for (const s of DATA) {
    const r = s.points.find(z => z.t === q.t);
    cells.push(fmtMs(r?.open), fmtMb(r?.mb));
  }
  for (const c of cells) row.insertCell().textContent = c;
}
</script>
</body>
</html>
"""


def page(record: dict) -> str:
    data = servers(record)
    env = record["environment"]
    mhz = record.get("cpu_mhz")
    cores = len(record.get("server_cpus") or []) or None
    machine = (
        f"each server on {cores} cores fixed at {mhz / 1000:g} GHz"
        if mhz and cores
        else "each server alone on the machine"
    )
    title = f"{record['users']} users arrive, stay, then leave"
    lede = (
        f"<code>{html.escape(record['app'])}</code>, an app the Streamlit team "
        f"wrote, served unchanged by Streamlit {html.escape(env['streamlit'])} "
        f"and by Blitnoï {html.escape(env['blitnoi'])}. {record['spawn_rate']} "
        f"new users a second up to {record['users']}, each changing a widget "
        f"every {html.escape(str(record['think']).replace(',', ' to '))} "
        f"seconds; {record['hold']} s at the top, then they leave at the pace "
        f"they came. A newcomer opens the app every half second throughout."
    )
    foot = (
        f"Measured on {html.escape(env['date'][:10])}, {machine}; the simulated "
        "users run on other cores. Python 3.15t is CPython without its "
        "interpreter lock. An open that failed counts for the time the user "
        "waited, up to the timeout of "
        f"{record.get('timeout', 30):g} s. A dotted stretch: no user began to "
        "connect in those seconds, the newcomer still waiting on its previous "
        "attempt. Source: bench/bench_ramp.py, bench/ramp_chart.py."
    )
    out = PAGE
    for key, value in {
        "__S_LIGHT__": COLOURS["streamlit"][0],
        "__S_DARK__": COLOURS["streamlit"][1],
        "__B_LIGHT__": COLOURS["blitnoi"][0],
        "__B_DARK__": COLOURS["blitnoi"][1],
        "__TITLE__": html.escape(title),
        "__LEDE__": lede,
        "__FOOT__": foot,
        "__DATA__": json.dumps(data, separators=(",", ":")).replace("</", "<\\/"),
    }.items():
        out = out.replace(key, value)
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("ramp", type=Path, help="a ramp.json of bench_ramp.py")
    parser.add_argument("-o", "--output", type=Path, help="the page to write")
    args = parser.parse_args()
    record = json.loads(args.ramp.read_text(encoding="utf-8"))
    output = args.output or args.ramp.with_name("ramp-chart.html")
    output.write_text(page(record), encoding="utf-8")
    print(f"Chart written to {output}")


if __name__ == "__main__":
    main()
