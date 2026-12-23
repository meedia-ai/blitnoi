# Benchmarks: Streamlit vs Blitnoï

These benchmarks run **the same app** on Streamlit and on Blitnoï and compare
them on six criteria:

1. **Load time**: how long importing the library takes, and how long the
   server takes to start.
2. **Page display time**: how long a browser takes to display the app.
3. **Interactions under load**: how fast the app answers widget
   interactions as the number of simulated users grows.
4. **Idle sessions**: how many open sessions a server holds, and what each
   one costs while idle.
5. **Static files**: how fast the server delivers the frontend's files.
6. **Ramp-up**: how the app holds up while users keep arriving, and how
   many it serves before it saturates.

## The two benchmarks, in some 70 minutes

```bash
python scripts/fetch-corpus.py --manifest bench/corpus.toml
systemd-run --user --unit blitnoi-bench-suite -p MemoryMax=12G \
    --working-directory=$PWD .venv/bin/python bench/suite.py
```

`suite.py` runs the real apps below as two benchmarks, each for its own
reader, and writes their report: **User experience**, for who writes the
app and who uses it (how long a user waits, near the server and through
a network of 50 ms and 20/5 Mbit/s, at a first visit, and as the data
grows to 100,000 rows), and **Scalability**, for who hosts it (how many
users a server holds, how it holds 300 users arriving and leaving, and
what each costs in CPU, memory and bytes sent). Six parts, each a
benchmark of this directory run as a process, against Streamlit as it
ships, its control and Blitnoï, on two cores fixed at 2 GHz. The ramp-up
adds Blitnoï on free-threaded Python 3.15t when `.venv315t` exists, and
Streamlit on it when `.venv315t-streamlit` does: up to 300 users, ten more
a second, then down at that pace, with the time to connect and the
server's memory against the users there, up and down. `ramp_chart.py`
draws it over time, one page for a web site, `ramp-chart.html`.
Streamlit's free-threaded environment is one of its own, so that
`.venv315t` keeps Blitnoï's:

```bash
uv venv -p .python315t/<build>/python/bin/python3.15t .venv315t-streamlit
uv pip install -p .venv315t-streamlit/bin/python streamlit==1.69.0 pandas psutil
```

It took 50 minutes on 2026-11-24, and takes at most `--minutes`, an hour
and a half.
Each part has a budget: its share of that time, plus what the parts before it left over.
Past it, a part starts no new app, crowd or climb, names what it left
out, and saves what it measured; five minutes later it is interrupted, its
servers stopped and the cores and network given their speed back. Every
round, crowd and climb records how long it took, to size the parts again.
Run it as a service, as above, and stay logged in: with `Linger=no` a
logout stops it. Near the server, each app gets two rounds.

Everything goes into `bench/results/suite-<stamp>/`: each part's log and
JSON results, a page per part (`brief.py`), `suite.json` with each part's
minutes against its estimate, and the report, `user-experience.html` and
`scalability.html`, and the two in one PDF, `benchmark.pdf`
(`suite_report.py`, which also runs on its own on a run's directory).
Each page gives its figures by category, one paired chart per category
in absolute values on an axis from zero, its limits, and the
command again.

The run of 2026-12-23, Blitnoï 0.30.0 against Streamlit 1.69.0, in 51.1
minutes, all six parts whole, on a calm machine (`suite-20261223T095326Z`,
at 6669029):

- **User experience**: a click is answered ×3.7 sooner near the server
  (×1.1 to ×14 over eight apps) and ×2.2 through the network (×1.2 to
  ×4.1). The first page is ready ×1.6 sooner. With 100,000 rows through
  the network, Streamlit answers in 14.6 s and Blitnoï in 1.3 s.
- **Scalability**: on `gdp-dashboard-template`, one server holds 17 users
  with Streamlit and 314 with Blitnoï. Server CPU per interaction is ×3.9
  lower, bytes sent through the network ×8.4 fewer. Memory per open
  session shows no difference the measure can tell: 70 KiB with Blitnoï
  against 110 on `gdp-dashboard-template`, 162 against 129 on
  `support-tickets-template`.
- **Ramp-up and down** (`ramp-chart.html`): with 300 users arriving ten a
  second on `gdp-dashboard-template`, Streamlit served 17 users before its
  p95 passed 1 s on Python 3.13, and 18 on free-threaded 3.15t, then
  failed nearly every open and click (349 and 383 failures); Blitnoï
  served 224 on 3.13 and 259 on 3.15t, without a failure. Once the users
  had left, a newcomer connected in 170 ms to Streamlit on 3.13, not at
  all to Streamlit on 3.15t before the end, and in 19 and 26 ms to
  Blitnoï. Streamlit on 3.15t rose to 1.8 GB of memory and kept 1.4 GB of
  it, Streamlit on 3.13 rose to 463 MB; Blitnoï stayed under 230 MB on
  3.13 and 340 MB on 3.15t.
- **On 4 and 8 cores**, the same day (`suite-20261223T124153Z` and
  `suite-20261223T133243Z`), the click near the server (×3.7), the click
  through the network (×2.1) and the capacity (316 and 315 users) stay
  where they were; Blitnoï on 3.15t serves all 300 users. The first page
  is ready ×1.3 and ×1.2 sooner: Streamlit's first visit is slower on 2
  cores.

### On 2, 4 and 8 cores

On 2026-11-26, Blitnoï 0.27.0 against the Streamlit of that day, at c332f56, the
whole suite ran three times on a calm machine, each time all six parts
whole in some 50 minutes, on E-cores fixed at 2 GHz: `--server-cpus
16,17` (`suite-20261126T170846Z`), `16-19`, one cluster
(`suite-20261126T175932Z`), and `16-23`, two (`suite-20261126T184946Z`):

```bash
python bench/suite.py --server-cpus 16-19 --cpu-mhz 2000
```

| | 2 cores | 4 cores | 8 cores |
|---|---|---|---|
| Click near the server, sooner by | ×3.6 | ×3.5 | ×3.5 |
| Click through the network, sooner by | ×2.0 | ×2.0 | ×2.0 |
| 100,000 rows through the network, Streamlit → Blitnoï | 14.6 → 1.27 s | 14.6 → 1.27 s | 14.6 → 1.26 s |
| First page ready sooner by | ×1.7 | ×1.2 | ×1.2 |
| Users one server holds, Streamlit / Blitnoï | 17 / 318 | 17 / 318 | 16 / 310 |
| Ramp-up on 3.13, users served, Streamlit / Blitnoï | 18 / 219 | 18 / 211 | 18 / 199 |
| Ramp-up on 3.15t, users served, Streamlit / Blitnoï | 18 / 249 | 17 / 300 | 15 / 300 |
| Server CPU per interaction, less by | ×3.8 | ×3.8 | ×3.7 |
| Bytes sent per interaction, fewer by | ×8.3 | ×8.3 | ×8.3 |

- **On Python 3.13 the cores change nothing**: under the interpreter
  lock each server runs on one core, and the clicks, the capacity and
  the ramp-up stay where they were; Blitnoï's ramp-up, 219 to 199, moves
  by less than that figure varies from run to run.
- **Blitnoï on 3.15t takes them**: on 2 cores it fills both (some 190 %)
  and saturates at 249 users with a p95 of 1.3 s; from 4 cores on it
  serves all 300 without saturating, p95 77 ms on 4 and 58 ms on 8, at
  some 300 % at peak, so 8 cores add little to 4.
- **Streamlit on 3.15t does not**: it rises to 490 % on 8 cores and still
  fails nearly every open and click (286 to 374 failures, p95 some 29 s),
  and serves 18, 17, then 15 users.
- **The first page's ×1.7 on 2 cores is Streamlit's**: its first visit
  takes 2.4 s on 2 cores and some 1.3 s from 4 on, Blitnoï's 1.0 to 1.1 s
  throughout; ×1.2 is the fairer figure.
- **Memory per session does not follow the cores**: Blitnoï's on
  `gdp-dashboard-template` read 70, 100 and 65 KiB over the three runs,
  which is the measure's noise.

### From 2 to 12 cores, on 3.15t

On 2026-11-27, Blitnoï 0.27.0 at 8f4cce8, on `.venv315t`, ramped up
on `gdp-dashboard-template` once for each of 2, 3, 4, 5, 6, 8, 10 and 12
E-cores fixed at 2 GHz, from core 16 on: users arriving ten a second up to
2,000, then leaving at that pace, in an hour on a calm machine, without a
failure (`cores-20261127T024211Z`). `bench_cores.py` runs it, and
`cores_chart.py` draws each figure against the cores:

```bash
python bench/bench_cores.py                      # 2 to 12 cores
python bench/bench_cores.py --redo bench/results/cores-<stamp>
```

| Cores | 2 | 3 | 4 | 5 | 6 | 8 | 10 | 12 |
|---|---|---|---|---|---|---|---|---|
| Users served, p95 under 1 s | 259 | 409 | 533 | 679 | 739 | 889 | 1,149 | 1,249 |
| Interactions a second, saturated | 84 | 133 | 160 | 217 | 266 | 326 | 406 | 447 |
| p95 at 1,000 users | 8.0 s | 4.9 s | 3.9 s | 2.3 s | 1.8 s | 1.08 s | 554 ms | 356 ms |
| Cores busy at the plateau | 1.9 | 2.8 | 3.7 | 4.4 | 5.4 | 7.2 | 8.4 | 9.9 |
| Server memory at the peak | 636 MB | 955 MB | 981 MB | 1.2 GB | 1.5 GB | 1.4 GB | 1.5 GB | 1.6 GB |

- **The cores nearly add up**: some 40 to 44 interactions a second a core
  up to 10 cores, 37 on 12; from 2 cores to 12 the rate grows ×5.3 for
  ×6 the cores, 88 % of a perfect scaling, and the users served ×4.8,
  on the straight line up to 6 cores and a little under it past.
- **The server keeps its cores busy**, 9.9 of 12: what bends the curve is
  a dearer interaction, not idle cores.
- **The interactions a second are those of the way up** once saturated,
  their median over ten seconds. The peak over ten seconds, in the
  chart's table, also catches bursts as the users leave: 198 on 3 cores
  against 178 on 4.
- **2 cores vary by some 20 %**: run again alone
  (`cores-20261127T034307Z`), they served 269 users at 101 interactions
  a second. On that base, 2 to 12 cores make 74 % of a perfect scaling.
- **The clients are not the limit**: they peak at 144 to 221 % on the
  P-cores.

## Real apps, and a control

The review of 2026-11-19 found that the
figures below overstate what a customer would measure, for three reasons:
one defect of Streamlit's server makes most of the gaps measured over HTTP,
the load test measures a queue, and the apps are ours. Two additions
answer it; the results further down predate them and are to be read with
that review.

**Apps that the Streamlit team wrote**, used at a person's pace:

```bash
python scripts/fetch-corpus.py --manifest bench/corpus.toml
uv run --group bench python bench/bench_apps.py --server-cpus 16,17 --cpu-mhz 2000
uv run --group bench python bench/brief.py bench/results/apps-<stamp>.json
```

`bench/corpus.toml` names the apps: the four reference apps of
[streamlit/demos](https://github.com/streamlit/demos) and four of
Streamlit's templates, each fetched at a commit into `bench/corpus/`, which
git ignores. They run unchanged, from the same files for every framework.
One simulated user per framework changes a widget picked at random, or
goes to another page, about every second; the same seed gives every
framework the same user, the servers take the steps in turn, and each step
compares the action taken and the elements shown. Steps where the
frameworks parted, or where a page showed an exception, are counted and
left out.

Three servers take part: Streamlit, its control (below), and Blitnoï. Each
user does what its framework's frontend does in a browser: with Streamlit
it keeps the messages the server marks cacheable and names them in each
request; with Blitnoï it keeps the page as the server updates it,
acknowledges every update and fetches the data the page refers to. Every
step counts the bytes received and sent, WebSocket frames and HTTP
exchanges included. Neither server
compresses for a browser on its own machine; over a network Blitnoï does
by default and Streamlit does not, which these figures leave out.

Then each server, alone, takes a crowd of sessions that each open the app,
take a few steps and stay open (`--memory-sessions`, 80, then twice and
four times as many; 0 for none). Its anonymous memory is read with the app
loaded and at each size; what a session costs is the slope from the first
size to the last, given with the slope of each stretch, and two servers
whose stretches overlap are not told apart. The crowd has to be that
large: under some eighty sessions the slope measures the allocators.

The tables give, per app and server, the latency of an interaction, the
server's CPU time and the bytes received per interaction, the first visit,
the memory per open session and with the app loaded; and Blitnoï's ratios
to Streamlit, the latency's with its 95 % interval. `brief.py` makes one
page of them, for a reader who will not read the tables.

On 2026-11-19, with Blitnoï 0.22.0 and the Streamlit of that day, on two cores
fixed at 2 GHz, over 1,171 interactions that all gave the same page on the
four servers of then.
Blitnoï served two protocols until 2026-11-24: in results from before,
"Blitnoï" is the one it inherited from Streamlit, since removed, and "the
session protocol" what Blitnoï serves now.

- Blitnoï answers 1.2 to 11 times sooner depending on the app, ×2.8 as a
  geometric mean, and takes 1.2 to 12 times less server CPU, ×3.3. The
  least is an app whose time is its own computation, the most a plain
  dashboard.
- An open session takes as much memory as with Streamlit as a geometric
  mean: the same within the measure on four apps, less on one, more on
  three. The server with the app loaded holds 11 MB less on average.
- The session protocol answers in the same time as the inherited one and
  takes the same CPU. It sends ×1.0 to ×17 fewer bytes per interaction
  depending on the app, and takes more memory per open session on five
  apps of eight.

The review has the tables.

Two options change what the same command measures:

- `--network 50:20:5` reaches the servers through a network that
  `bench/shape.sh` slows down to 50 ms of round trip, 20 Mbit/s down and 5
  up. Each framework then serves as it does for a browser on another
  machine: the user offers the compression a browser offers, which Blitnoï
  takes by default and Streamlit does not. The bytes are those the network
  carried. It is what tells what Blitnoï's fewer bytes are worth to a
  user.
- `--rows 1000 10000 100000` also runs the apps that make their own
  dataset as copies that make that many rows, by the replacements that
  `bench/corpus.toml` gives for them (`grow`): `support-tickets-template`,
  whose 100 tickets fill a table that can be edited and two charts. It is
  the measure of large data, as a ratio at each size.

**How many users a server holds**, on the same apps:

```bash
uv run --group bench python bench/bench_capacity.py --server-cpus 16,17 --cpu-mhz 2000
```

Each server, alone, takes a crowd of the same simulated users that grows by
levels, half as many again each time; a user waits about 2 s between two
interactions. A server keeps up at a level while nobody fails, everybody
has a page, and the median interaction takes at most 1 s more than at the
quietest level. The users served is where the median crosses that limit.
The table gives it over three runs, with what one core predicts from the
CPU time of an interaction, the share of a core the server used, and the
client's own, flagged where it could limit the measure. It has no results
yet: it waits for the performance work under way.

**A control**, `streamlit-nodelay`: Streamlit with `TCP_NODELAY` on.
Streamlit binds its listening socket with protocol 0, for which
asyncio leaves Nagle's algorithm on; an answer written in two parts then
waits 40 ms for the acknowledgement that a Linux client delays
(`controls/nodelay/sitecustomize.py`). `--control` adds it to the page
display, load, idle sessions, static files, network and ramp-up
benchmarks, and `bench_apps.py` has it unless told `--no-control`. The
figure against the control is what a fix of one line upstream would leave:

| Measure, loopback, 2026-11-19 | Streamlit | Streamlit, `TCP_NODELAY` on | Blitnoï |
|---|---|---|---|
| `index.html`, 1 connection | 24 /s | 1,429 /s | 2,409 /s |
| `index.html`, 10 connections | 241 /s | 1,705 /s | 16,880 /s |
| Largest script, 10 connections | 235 /s | 742 /s | 13,702 /s |
| `hello`, first visit, app displayed | 531 ms | 130 ms | 102 ms |
| `dashboard`, first visit, app displayed | 572 ms | 207 ms | 136 ms |

## Same code, one line changed

Each app in [`apps/`](apps/) is plain Streamlit code, starting with
`import streamlit as st`. For Blitnoï, the benchmarks run a copy where that
line becomes `import blitnoi as st` and nothing else changes. This is the
promise of Blitnoï, measured directly.

| App | What it stresses | Interaction |
|---|---|---|
| `hello` | The framework itself: a title and a paragraph. | Rerun |
| `report` | Rendering: about 200 elements (headers, markdown, code, `st.write`). | Rerun |
| `compute` | Python: a prime sieve. Most of each run is Python code, which Blitnoï does not make faster. | Rerun |
| `widgets` | Widgets: 17 widgets of the common kinds in columns, `st.session_state` and `st.json`. | Slider |
| `dataframe` | Data: 10,000 cached orders, filtered by a slider, shown as metrics, an `st.dataframe` with column configuration, and an `st.table`. | Slider |
| `charts` | Charts: line, area, bar and scatter charts, an Altair chart and a Plotly histogram, over up to 2,000 points. | Slider |
| `dashboard` | A realistic app: sidebar filters, `st.cache_data`, metrics with a sparkline, tabs, charts, a dataframe and a download button. | Slider |
| `elements` | Every element the other apps leave out, once each: text, status messages, image, audio and video, Vega-Lite, Matplotlib, Graphviz, Mermaid, ECharts and Altair charts, two maps, containers, a fragment and a dialog. `st.pdf` is left out, as Blitnoï does not show PDFs. | Slider |
| `bigdata` | A large table: up to 200,000 cached rows of pandas data, sent whole to `st.dataframe` and to an `st.line_chart` of every point, 8 to 17 MB per run. | Slider |
| `showcase` | An orders desk on a single page, with at least one widget of every kind: sidebar filters, metrics, a chart and a paginated table of cached data, a data editor, a form, actions, attachments and a chat. | Any widget, at random |

Every app ends with `st.caption("bench:done")`. The browser benchmark uses
that text to know when the page is fully displayed.

## Setup

### Click latency in the browser

`bench/ui_latency.py --repeats 2 --samples 30 --cases button texts200
sliders40 dataframe --build-label release --output /tmp/protocol-ui.json`
runs the apps on Blitnoï in Chromium and times each click to the result's
DOM, its paint and a frame proxy. Build the native extension in release mode
and the frontend first; `--frontend DIR` serves another build of it without
replacing the installed one. Run without concurrent builds or browser
tests. The output keeps every pointerdown-to-DOM/frame-proxy sample, the
frontend's build manifest, the native binary hash and observed
text/widget states. `bench/check_envelope.py BASELINE.json RUN.json` fails a
run whose p50 or p95 leaves the regression envelope of a baseline.

These comparisons start with a fresh browser context for each run and exclude
three warmup interactions. They cover steady-state interactions on a local
network; they do not establish cold-load, HTTP/2, throttled CPU, load or recovery
budgets. Small runs flag tail estimates as exploratory. Observed states are a
semantic comparison of the selected pages, not pixel equivalence or the full
extension compatibility corpus. `texts1000` and `texts10000` extend the page-size
range; use repeated measurements and predeclared latency budgets before tuning.

The `paint` column is the time at which the frame carrying the result was
painted, from the Element Timing API on a marker inserted in the same task
as the result's DOM change: the DOM time cannot tell a change painted in
the frame it was made in from one painted a frame later, which is what
`--server-flag=--blitnoi.protocol.crossOriginIsolation=true` changes
(docs/session-protocol.md, "Painting a reply in the frame after the click").

Recorded evidence: initial comparison
and bounded update batching,
followed by Keep/index work,
and unchanged leaf rendering,
then the frame after the click, the journal and the nodes,
with raw samples and remaining performance limitations. These compared the
session protocol with the one Blitnoï inherited from Streamlit, since
removed.

### Durable sessions

`python bench/bench_durable_sessions.py` measures what parked sessions cost
the server (docs/specs/speci_issue_6602.md, AC-3): 1,000 browsers each leave
a session holding 64 KiB of bytes and 256 small dicts, then disconnect. The
server's resident size is read before they connect, while they are
connected, and once they left: parked in memory, or written to a directory
store (`evictAfter = 0`) and dropped. Blitnoï only, as Streamlit has no store.

On 2026-09-18, CPython 3.13, glibc, resident size in MiB:

| Sessions kept | Before | Connected | Once they left |
|---|---:|---:|---:|
| In memory, `disconnectedTtl = 3600` | 66 | 219 | 225 |
| In the store | 67 | 220 | 163 |
| None: `disconnectedTtl = 0`, the sessions end | 66 | 219 | 151 |
| In the store, `PYTHONMALLOC=malloc` | 67 | 225 | 118 |

Every session's objects are freed once it is in the store: the Python
blocks in use are those of before. What stays is the allocators' own:
pymalloc keeps an arena while any object in it lives, and glibc keeps what
Python frees, which Blitnoï hands back to the system (`malloc_trim`) once a
burst of evictions is over; before it did, the evictions themselves left the
process at 390 MiB. The store leaves the process about where ending the
sessions does, and `PYTHONMALLOC=malloc` gives more of it back.
`MALLOC_ARENA_MAX=2` changes nothing.

### Browser storage

`python bench/bench_client_storage.py --baseline 3579837` compares local-storage
writes with the initial implementation, using the same Python and native
extension. It measures encoding, quota accounting and queueing with a fixed
session and an initial snapshot; session lookup, network and browser work
are outside the measurement.

On 2026-09-18, CPython 3.13, median of five samples:

| Distinct keys written | Before | After |
|---|---:|---:|
| 1,000 | 27.67 ms | 2.70 ms |
| 5,000 | 620.27 ms | 14.04 ms |

Incremental byte accounting removes the full-store scan from every write.
These figures measure this Python path, not end-to-end browser latency.

### Native asyncio

`python bench/bench_asyncio.py --samples 50` measures warm AppTest runs,
excluding imports and initial compilation. Set `PYTHONPATH` to another
checkout's `python` directory to compare implementations.

On 2026-09-17, CPython 3.13 on the same Linux machine, the Python code at
`b838371` and the completed asyncio implementation measured:

| Scenario | Before, elapsed / CPU (median) | After, elapsed / CPU (median) |
|---|---:|---:|
| Sync script, 200 text elements | 12.09 / 16.09 ms | 12.07 / 16.01 ms |
| Three async fragments, each waiting 30 ms | 93.72 / 3.90 ms | 32.70 / 2.89 ms |

Both used the same debug native extension to isolate the Python execution
change, with 50 warm samples per scenario. CPU time includes all process
threads. This demonstrates overlapping fragment waits and no observed
regression in this sync scenario. Absolute sync timings varied between
invocations; these figures do not measure production throughput or browser
rendering.

### Python commands

```bash
uv run python bench/bench_commands.py
```

An AppTest runs a script that calls each command in a loop and times the
calls with `perf_counter`, so that the runner, the test harness and the
transport are outside the measurement; the script's own data is built
before the loop. Each figure is the least of the samples over several
runs: the cost of the command when nothing else runs. `PYTHONPATH` set to
another checkout's `python` directory compares implementations on the same
extension build. The Rust side does its part inside some figures: the
delta queue takes each element, and hashes the data of a dataframe or
chart.

On 2026-09-17, CPython 3.13 on the same Linux machine, pandas 3.0.5,
pyarrow 25.0.1 and Altair 6.2.2, the Python code at `ef172c9` and the
same code with the built-in charts and the data elements taking their
frames' columns as pandas stores them measured, in microseconds per call:

| Command | Before | After | |
|---|---:|---:|---:|
| line_chart, 1,000 rows × 3 columns | 2,103 | 611 | 3.4× |
| line_chart, 52 weeks × 2 columns | 2,011 | 533 | 3.8× |
| area_chart, 1,000 rows × 2 columns | 1,936 | 752 | 2.6× |
| bar_chart, 20 rows × 3 columns | 1,625 | 370 | 4.4× |
| bar_chart, horizontal, 4 rows × 2 columns | 1,715 | 459 | 3.7× |
| scatter_chart, x, y and color, 1,000 rows | 860 | 312 | 2.8× |
| dataframe, 10,000 rows × 5 columns | 631 | 558 | 1.1× |
| dataframe, 100 rows × 5 columns | 221 | 139 | 1.6× |
| data_editor, 2 rows × 2 columns | 303 | 184 | 1.7× |
| table, 3 rows × 2 columns | 146 | 88 | 1.7× |
| write, a 100-row dataframe | 226 | 147 | 1.5× |
| image, 10 × 10 pixels | 80 | 43 | 1.9× |
| altair_chart, 1,000 points | 776 | 672 | 1.2× |
| plotly_chart, a histogram | 398 | 397 | 1.0× |
| cache_data, a hit on a 10,000-row frame | 96 | 99 | 1.0× |
| widgets: checkbox, button, text_input, slider, selectbox, multiselect, date_input | 10 to 28 | 9 to 28 | 1.0× |
| elements: text, markdown, json, metric, columns, tabs | 3 to 11 | 3 to 11 | 1.0× |

A built-in chart no longer copies its frame, resets its index, selects its
columns and melts them through pandas, which cost more than the rest of the
chart: it takes the columns as the frame stores them and melts them with
NumPy, to the same frame, when they are NumPy numbers of one type or of
types pandas would promote as NumPy does; other frames take pandas' way.
The text of the frame, which names the views of a line chart, is remembered
by the name of its Arrow dataset, which hashes the same bytes. A frame goes
to Arrow without the Series pyarrow makes of each column, to the same
table with the same metadata, through pyarrow's own metadata builder. The
data editor and the fixes of Arrow-incompatible columns read the dtypes
before they box a column, and an image just encoded is not decoded again
to learn its size. A differential run over 631 chart cases and 84 frames
of every dtype found the same frames, specs and Arrow bytes as before,
and the parity tests against Streamlit pass.

What remains in these figures is the work itself: for a dataframe of
10,000 rows, 400 of the 558 µs are the Rust delta queue hashing and
copying its 400 KiB of Arrow; for `altair_chart` and `plotly_chart`, the
libraries' own `to_dict` and `to_json`; for a widget, the twenty small
steps of its ID, registration and delta.

### Rust script thread pool

`cargo bench -p blitnoi-server --bench script_threads` measures the pool
directly, without Python: it starts 64 workers, counts their voluntary
context switches during three idle seconds on Linux, then reports the
median dispatch-and-completion time over five batches of 1,000 empty jobs.
Other platforms report latency only. This isolates idle polling and warm
dispatch; it does not measure application throughput.

On 2026-09-16, on the same Linux machine and with release builds, removing
the one-second idle polling reduced the idle context switches from **192
to 0**. Warm dispatch measured **20.6 µs before and 21.2 µs after** in these
runs; this does not establish a dispatch speedup. The pool now wakes on
submission, shutdown or the five-minute idle expiry.

### Rust WebSocket output

*2026-11-24:* this benchmark, `websocket_output`, is removed with
Streamlit's protocol, which it measured: 0.25.0 no longer serves
`/_stcore/stream`. The session protocol's costs are measured by
`session_capacity` and `rerun_cost`.
What follows is the record of its day.

It ran a Rust script emitting 1, 200 or 2,000 short markdown elements
over a real loopback WebSocket. Each case warmed up for 20 reruns, then
reported the median of five batches of 100 complete reruns, including
protobuf decoding and checking every delta's position. The benchmark used
two Tokio workers; TCP_NODELAY matched the production listener. Python and
browser rendering were excluded.

On 2026-09-17, Linux x86_64, Intel Core i7-14700F, rustc 1.98.1, release
builds, three alternating before/after comparisons against `11fc24a` with
the same benchmark gave these medians (microseconds per complete rerun):

| Elements | Before, three invocations | After, three invocations |
|---|---|---|
| 1 | 75.222 / 20.286 / 47.052 | 37.618 / 39.532 / 36.486 |
| 200 | 491.412 / 412.011 / 436.161 | 179.317 / 186.817 / 193.752 |
| 2,000 | 5015.385 / 4868.135 / 5060.614 | 1642.095 / 1586.751 / 1695.997 |

The median across invocations improves **2.3× for 200 elements** and
**3.1× for 2,000 elements**. The one-element timings vary too much to
establish a speedup. These results measure one local connection, not
application throughput under concurrent browser load.

The writer now feeds up to 32 already queued messages before flushing,
also ending a batch once its payload reaches 64 KiB (the last message may
cross that threshold). Frames remain separate and ordered. Past a run's
first four batches, a batch whose queue runs empty waits up to 5 ms from
its first message for more of the run's output, and flushes at once on the
run's `ScriptFinished`: a script's messages arrive a few at a time, and
flushed one by one, each went in TCP segments of its own, so that over a
connection left idle, where Linux sends ten segments before the first
acknowledgement, a run of some thirty messages waited one more round trip
than its bytes need. With `bench/bench_network.py --apps widgets,dashboard
--profiles 0,100`, the interactions' p95 at 100 ms of round trip went from
202 to 106 ms (`widgets`) and from 202 to 139 ms (`dashboard`); on
loopback, a `widgets` run ends 0.2 ms later at the client (0.78 against
0.60 ms), which now reads the run's end in one piece. The final drain
before a close waits for nothing; ping frames flush on their own, and
blocked writes remain interruptible for disconnection or takeover.

### Rust message encoding

*2026-11-24:* the test `benchmark_message_encoding` is removed with
Streamlit's protocol and its message cache (0.25.0): the session protocol
does not hash messages for the browser. What follows is the record of its
day.

This measured `RunSender::encode_delta` with exception elements containing
32 bytes, 16 KiB, 400 KiB or 1 MiB of text. Each case warms up for 20
calls, then reports the median of five batches (10,000, 1,000, 200 and 100
encodings per batch, respectively), first with the same element every
time, then with an element never encoded before each time. Timings include
cloning the input element, hashing, encoding and dropping the output. A
separate encoding reports the output length and buffer capacity. No
Python, channel dispatch or network is involved.

On 2026-09-17, with the same machine and release configuration as the
WebSocket benchmark above, three alternating before/after invocations
gave these medians across invocations. Both versions already included the
WebSocket batching change:

| Text payload | Before | After | Output bytes | Buffer capacity before → after |
|---|---|---|---|---|
| 32 B | 0.487 µs | 0.266 µs | 90 | 90 → 90 |
| 16 KiB | 11.641 µs | 11.385 µs | 16,452 | 32,800 → 16,452 |
| 1 MiB | 741.099 µs | 740.325 µs | 1,048,644 | 2,097,184 → 1,048,644 |

Small-message encoding improves **1.8×**. Large messages primarily benefit
from the smaller allocation; these measurements establish no material
speedup for the 1 MiB case. Buffer capacity is reserved storage, not a
measurement of process RSS.

The encoder reserves the payload and metadata together before serializing,
avoiding growth when appending the metadata. Hexadecimal hashes use a digit
lookup into a preallocated string instead of formatting each byte. The
wire bytes and hash inputs stay identical, including translated texts,
fragment/page identity and references to cached messages.

Hashing is Streamlit's: BLAKE2b over the encoded message without its
metadata, by which the browser caches large elements. It runs at 1.5 GB/s
on this machine, 270 µs for a 400 KiB dataframe, more than the rest of the
message. A rerun mostly sends the same dataframe again, so since
2026-09-17 the hashes of the large bodies hashed lately are remembered by
their content: an xxh3 fingerprint finds the body seen before, compared
byte for byte, and the body is kept for that, up to 64 MiB in all. The name
of a chart's dataset, another hash of the same bytes, is remembered the
same way. Measured with the benchmark above, release build, medians:

| Payload | Same body again, before | Same body again, after | Body never seen, after |
|---|---:|---:|---:|
| 16 KiB | 11.4 µs | 1.2 µs | 13.6 µs |
| 400 KiB | 274 µs | 29 µs | 322 µs |
| 1 MiB | 740 µs | 99 µs | 834 µs |

A body seen before costs **9 to 10 times less**; one never seen costs a
fingerprint and a copy more, 3 to 13 %. The `before` column for 400 KiB is
interpolated from the 16 KiB and 1 MiB figures of the previous run; the
wire bytes and the hashes are unchanged.

Repeating the real WebSocket benchmark with batching enabled in both
versions confirms an additional gain of about **1.4×** for pages with many
elements. Medians across three alternating invocations:

| Elements | Before encoding changes | After encoding changes |
|---|---|---|
| 200 | 183.059 µs | 132.935 µs |
| 2,000 | 1.582130 ms | 1.119554 ms |

One-element runs ranged from 37–56 µs before and 20–36 µs after; their
absolute timing remains sensitive to scheduling. These are Rust-only
loopback results, not browser rendering or Python application throughput.

### Rust Arrow cache and media reference memory

The Rust infrastructure review
records the 2026-10-01 comparison with revision `5af7d0e`, including the
method, limitations and validation. Cold Arrow encoding improves by
11–12% for 0.8 and 8 MB inputs; a new Arrow identity no longer duplicates
its data in the generic body cache. Changed metadata retains the generic
cache fallback. Warm browser-reference timings are unchanged.

```sh
cargo bench -p blitnoi-server --bench media_memory --bench media_references --bench media_cleanup
```

*2026-11-24:* `benchmark_cold_arrow_encoding` and
`benchmark_arrow_reference_encoding`, which measured the Arrow messages of
Streamlit's protocol and their browser references, are removed with that
protocol (0.25.0).

`media_memory` tracks requested live heap bytes and allocations, separately
from the timing benchmarks. With 32 shared images across 10,000 sessions,
shared media identifiers reduce live heap from 53,193,924 to 30,151,588
bytes (43.3%), and allocations per warm rerun from 70 to 38. Prebuilt
inputs, allocator metadata and process RSS are outside this measurement.
Concurrent registration timings show no material change.

### Rust storage listings and object cache cleanup

The Rust infrastructure review
also records the follow-up against `7813e06`. At 10,000 filesystem objects,
progressive listing reduces peak additional heap by about 47%, cache sweep
by 36%, and generation removal from about 1.14 MB to 8 KB. These are
requested live heap bytes during each operation, excluding prebuilt input,
allocator metadata and process RSS. Backends can retain their own buffers;
returned paths and sweep candidates still grow with the listing.

```sh
cargo bench -p blitnoi-cache --bench object_listing
cargo bench -p blitnoi-cache --bench object_listing -- --memory
cargo test -p blitnoi-cache --release --lib benchmark_oldest_entries -- --ignored --nocapture
```

The standalone benchmark checks public API results on memory and local
filesystem stores. It measures listing, deleting 100 excess entries and
clearing a generation, with setup outside the measurements. Timing mode
disables allocation accounting and reports the median of five samples
after two warmups; allocation mode reports the third run.

The isolated selection benchmark compares full sorting with partial
selection on mixed dates, checks identical outputs and excludes input
cloning. Selecting 100 evictions from 10,000 and 100,000 candidates takes
52% and 60% less time in the recorded run. Complete storage timings were
too variable to establish a general speedup; the already ordered memory
backend's sweep took 10% longer in the final paired comparison while using
22% less peak heap. The review details this tradeoff.

### Rust static compression and WebSocket frame processing

The transport follow-up
compares with `3d2a8e8`. Preparing the main frontend bundle's Brotli and gzip
representations takes 44% less time and 85% less peak additional heap.
Brotli quality 6 produces 1.4–3.0% more bytes than quality 9 on the three
measured JavaScript bundles; Rust decoding takes about 1–3.3% longer.
Compressed asset caches now release unused buffer capacity.

```sh
cargo bench -p blitnoi-server --bench transport_compression
cargo bench -p blitnoi-server --bench transport_compression -- --memory
cargo bench -p blitnoi-server --bench transport_compression -- --asset=frontend/build-session/static/js/index.<hash>.js --qualities
```

Use the current frontend asset filename for `--asset`. The benchmark checks
decoded asset contents and received frame payloads. `--qualities` probes
Brotli qualities 5, 6 and 9, their encoded sizes and Rust decoding time.
Normal runs measure static preparation, extension header parsing,
connection creation, data sends, plain binary/text frame reads, compressed
message reads and cached asset representation selection. Inputs
and setup are excluded. Timing reports five-sample medians after two
warmups, with allocation accounting disabled. The separate `--memory`
mode reports peak and retained additional heap and allocation counts.

Four-byte mask processing, reads into spare capacity and shared UTF-8
validation reduce the large incoming-frame benchmark by about 90%.
A repetitive message's additional retained buffers shrink from 431 KB to
39 KB. Random data takes comparable send time with 26% less peak heap;
buffers grow on demand and release large compression scratch allocations.
Negotiating extension parameters no longer allocates. These are subsystem
measurements, excluding network, Python and browser work; frame-read
figures do not measure the DEFLATE inflation algorithm.

The inflation follow-up
compares with `d242cc7` using the same benchmark extended with compressed
input. An 848 KB pseudorandom message uses 32% less peak and 39% less retained
additional heap during reception, with comparable time and four extra
allocation/reallocation calls. Repetitive and short-message inflation also
take comparable time; completed decoded buffers release unused capacity.
Cached representation selection takes 49–59% less time by borrowing bodies
until an HTTP response needs one. This measures selection alone, not HTTP
request latency. The review records exact figures and methodology.

The language and output-buffer follow-up
compares with `e222385`. Warm localized-page lookup takes 37% less time for
a browser header, with nine allocation/reallocation calls reduced to one;
an ascending-weight header takes 8% less time, with 14 calls reduced to five.
Large WebSocket sends now release backing output allocations after a flush,
even when advancing the buffer has hidden their capacity. The 3.4 MB random
payload retains zero additional buffer bytes instead of 3.4 MB; peak heap
is unchanged. Four repeated sends take about 2% longer and allocate the
output buffer three more times. The compressor remains retained. New cases
are `locale-browser-10000`, `locale-ascending-10000`, `ws-send-large-noise`
and `ws-send-large-noise-4`; they run with the existing commands above.

### Rust session expiration

```bash
cargo test -p blitnoi-server --release benchmark_session_expiry_tasks -- --ignored --nocapture
```

This repeatedly parks and reconnects one session, yielding to the executor
after each cycle, and counts the remaining expiration tasks. Each sample
uses its own runtime so cleanup from an earlier sample cannot affect it.
It exercises session bookkeeping without Python or a WebSocket connection.

On 2026-09-17, the original implementation retained **100 obsolete timers
after 100 reconnects**, until the default 120-second retention period ended.
Cancelling the timer when its session leaves the disconnected store leaves
**zero obsolete timers after 100, 1,000 and 10,000 reconnects**. The updated
release build measured 1.03, 0.81 and 0.76 µs per cycle respectively in one
run; these timings are not an application-throughput measurement.

### Rust storage runtime bridge

`cargo bench -p blitnoi-storage --bench runtime_bridge` reads one small
in-memory object 1,000 times in each of five batches, reporting the median
time per read. It compares a synchronous caller, the two Tokio runtime
flavors and a Tokio blocking worker, without network or disk latency.

On 2026-09-16, on the same Linux machine with release builds:

| Calling context | Before | After |
|---|---|---|
| Synchronous | 2.05 µs | 1.79 µs |
| Tokio current-thread | 29.25 µs | 0.91 µs |
| Tokio multi-thread | 28.07 µs | 0.91 µs |
| Tokio blocking worker | 38.31 µs | 1.08 µs |

Requests that complete on their first poll no longer create a temporary
thread when called from Tokio. Pending requests retain the existing
helper-thread path. These numbers measure ready in-memory reads, not S3 or
Redis throughput; synchronous calls still block their caller while waiting.

### Rust metrics collection

```bash
cargo test -p blitnoi-server --release benchmark_filtered_metrics -- --ignored --nocapture
```

This calls the metrics handler directly with `families=active_sessions`,
using an empty app and a counting storage provider. It reports the median
time per scrape over five batches of 1,000 calls and counts storage provider
calls. It includes text response construction, but no HTTP transport or
Python execution.

On 2026-09-17, on the same Linux machine with release builds, compared with
`e985f3c` using the same benchmark, the median fell from **7.045 µs to
1.102 µs**. Unrequested storage provider calls fell from **5,000 to zero**.
Filtered scrapes now skip providers they do not need, and scalar session
metrics do not copy past viewers' labels. This measures handler overhead,
not application throughput or network latency.

### Rust session events by viewer

```bash
cargo test -p blitnoi-server --release benchmark_user_event_accounting -- --ignored --nocapture
```

This measures the accounting performed on connection and disconnection when
`server.unsafeMetricsUserAttributes` includes `email`. It seeds 1, 1,000 or
10,000 distinct past viewers, then repeatedly records a reconnection and
disconnection for the last viewer. Seeding is outside the measurement; each
case warms up for 100 pairs and reports the median of five batches of 1,000
pairs. JSON parsing, label construction, counters and the session lock are
included; actual connections, scripts and metric response serialization
are not.

On 2026-09-17, the same i7-14700F / Linux / Rust 1.98.1 release configuration,
three alternating invocations before and after indexing gave these medians
(microseconds per pair):

| Past viewers | Before, three invocations | After, three invocations |
|---|---|---|
| 1 | 0.684 / 0.273 / 0.274 | 0.338 / 0.332 / 0.329 |
| 1,000 | 7.392 / 7.402 / 7.445 | 0.338 / 0.336 / 0.331 |
| 10,000 | 72.948 / 73.238 / 74.015 | 0.186 / 0.191 / 0.180 |

Previously, both events scanned the ordered list of past viewers under
the session lock. Connections now find the counter with a hash index;
disconnections reuse the position remembered on connection. Metric output
retains its original viewer and event order. The index and metric snapshots
share immutable labels, and connected sessions keep an index instead of
copying the labels.

This removes the linear scan as the viewer history grows. The sub-microsecond
one-viewer results are sensitive to scheduling and show no reliable gain.
Servers without per-viewer metrics do not use this path; these numbers
describe accounting overhead, not overall connection throughput.

### Rust widget request coalescing

```bash
cargo test -p blitnoi-server --release benchmark_widget_coalescing -- --ignored --nocapture
```

This merges two pending rerun requests containing 17, 200 or 2,000 widgets,
with zero, one or all widgets carrying an old pending button event. The
newer request resets those buttons; coalescing must preserve their clicks.
The single-event case places its widget last. Each case warms up for 20
merges, then reports the median of five batches of 10,000, 1,000 or 100
merges respectively. Timings include cloning the input widget lists and
dropping the merged request, without Python, network or script execution.

When both input lists contain fewer than 32 widgets, the merger keeps the
original loop. On larger pages, after eight event searches, a list with at
least 32 widgets gets a temporary hash index, avoiding a scan of the whole
list for every remaining event. Requests with few pending events still scan
without allocating an index.
The index preserves the first occurrence of duplicate IDs and is updated
when an event's widget is appended. A differential test compares the result
with the original scan on 288 generated cases, including duplicate IDs,
empty values, changed widget types, chat and other trigger payloads.

On the Intel Core i7-14700F, Linux x86_64, rustc 1.98.1, three alternating
runs of the original and indexed release binaries gave these medians of
the three reported batch medians (microseconds per merge):

| Widgets | Pending events | Original scan | Adaptive index |
| ---: | ---: | ---: | ---: |
| 17 | 0 | 1.226 | 1.228 |
| 17 | 1 | 1.242 | 1.245 |
| 17 | 17 | 1.570 | 1.557 |
| 200 | 0 | 16.849 | 16.795 |
| 200 | 1 | 17.365 | 17.337 |
| 200 | 200 | 52.305 | 32.097 |
| 2,000 | 0 | 291.199 | 290.403 |
| 2,000 | 1 | 173.454 | 175.633 |
| 2,000 | 2,000 | 3,720.582 | 436.224 |

The dense-event cases improve by about 1.6× at 200 widgets and 8.5× at
2,000 widgets. These are stress cases for accumulated pending events,
not estimates of whole-application throughput. Small lists and the usual
zero/one-event requests stay close to their original times; the
2,000-widget single-event case is about 1.3% slower in these runs.

### Rust fragment snapshot recording

```bash
cargo test -p blitnoi-server --release benchmark_fragment_snapshots -- --ignored --nocapture
```

This measures recording fragment runs while `blitnoi.export.inAppSnapshots`
is enabled. A page starts with 17, 200 or 20,000 messages backed by owned
buffers, so cloning them exercises the reference counts of real encoded
messages. Each fragment adds four 128-byte messages, or none, and either
completes or is discarded. After 20 warmups, the benchmark reports the
median of five batches of 1,000 fragments. Each batch starts from a fresh
full-page recording outside the timer. Successful four-message fragments
grow the history by 4,000 messages over the batch; these are repeated-update
measurements, not isolated fragments on a page of constant size. Content
and length checks run after each batch, also outside the timer.

Previously, starting a fragment cloned every `Bytes` handle in the page's
history and finishing dropped the old list. Recording now keeps only the
new messages and appends them under the page lock when the fragment
succeeds. Interrupted fragments discard only their own messages; full
runs replace the history. Reading an exported snapshot still clones the
complete message list, and the accumulated history still occupies memory.

On the Intel Core i7-14700F, Linux x86_64, rustc 1.98.1, three alternating
runs of the original and updated release binaries gave these medians of
the three reported batch medians (microseconds per fragment):

| Initial messages | New messages per fragment | Outcome | Before | After |
| ---: | ---: | --- | ---: | ---: |
| 17 | 4 | Completed | 26.073 | 0.215 |
| 200 | 4 | Completed | 28.598 | 0.216 |
| 20,000 | 4 | Completed | 286.604 | 0.136 |
| 20,000 | 4 | Discarded | 272.319 | 0.151 |
| 20,000 | 0 | Completed | 253.922 | 0.036 |

This removes the repeated walk over the entire history from fragment
recording. Appending may still grow the completed message vector when its
capacity is exhausted. The benchmark includes page locking and recording,
but excludes encoding, Python execution, network traffic and snapshot
export; these large ratios describe only snapshot bookkeeping with the
feature enabled, not application latency or throughput.

### Rust metrics text rendering

```bash
cargo test -p blitnoi-server --release benchmark_metrics_text -- --ignored --nocapture
```

This measures rendering the text response of `/_stcore/metrics` from
already collected metric families. Every response includes an active-session
gauge; larger cases add 100 or 10,000 counters with three labels each.
One case includes quotes, backslashes, newlines and Unicode in the labels.
Fixture construction is outside the timer. After 20 warmups, each case
reports the median of five batches of 10,000, 100 or 10 renders respectively,
including allocation and disposal of the output string.

The renderer now appends headers, samples and escaped labels directly to
one response buffer. It no longer constructs a name, escaped strings,
formatted labels, a joined label list and a separate line for every
sample. Tests check exact response bytes, family and label order, empty
families, units, `u64::MAX`, Unicode, all ASCII characters and the existing
unescaped cache-label behavior.

On the Intel Core i7-14700F, Linux x86_64, rustc 1.98.1, three alternating
runs of the original and updated release binaries gave these medians of
the three reported batch medians (microseconds per response):

| Counters | Labels requiring escaping | Before | After |
| ---: | --- | ---: | ---: |
| 0 (one gauge only) | No | 0.203 | 0.110 |
| 100 | No | 36.020 | 7.690 |
| 10,000 | No | 4,146.340 | 399.127 |
| 10,000 | Yes | 5,809.336 | 526.182 |

The 10,000-counter cases improve by about 10.4× and 11.0× respectively.
Smaller cases vary more: the updated 100-counter case measured
4.184–7.696 µs across the three runs. These timings exclude metric
collection, construction of `Stat` values, HTTP handling and network
transfer. They describe text rendering, not total scrape latency; protobuf
serialization follows its existing path.

### Python applications

From the repository root:

```bash
uv sync --group bench                     # dependencies, and blitnoi in release mode
python3 scripts/build-session-frontend.py --source-dir /tmp/session-frontend
```

Blitnoï serves its frontend, built from source, and its session protocol
([docs/session-protocol.md](../docs/session-protocol.md)); Streamlit serves
its own. The simulated users of `protocol.py` and `locust_ramp.py` speak
each framework's protocol as its frontend does. To Blitnoï: Hello and
Welcome, a command per interaction, every update acknowledged at once, the
run's end read from its `RunFinished` operation; they still read the
widgets from the elements the updates insert, so they move the same slider
and change the same widgets;
a page too large for the credit window reaches them as a staged snapshot,
acknowledged chunk by chunk. They do not fetch the bodies the protocol sends
by reference (a large table's Arrow bytes, over HTTP), which a browser
would: the `bigdata` app's interactions measure the server's run and its
update, not the table's download, where `ui_latency.py` measures both.
What the protocol adds to what Streamlit's measures: fewer and smaller
messages per interaction, the browser's acknowledgements, a replica of the
page per session on the server (its memory per session), and the
frontend's own assets. The results of runs before 2026-11-24 also have
`blitnoi-session`, Blitnoï's session protocol when it served Streamlit's
as `blitnoi`; the reports still read them.

The ramp-up test also serves Blitnoï with a free-threaded interpreter, when
there is one: CPython 3.15t, which this script installs in `.venv315t`, as
the main README tells:

```bash
scripts/make-venv315t.sh
```

CPython 3.14t is set aside. Under the ramp-up, its threads queued on one
lock of the interpreter, the one it takes when an attribute lookup misses
its type cache: on 2026-09-14, with 8 client processes, it served 300 to
400 users and saturated after 31 to 41 seconds, where 3.15t served all
1,000 without saturating, 497 interactions per second at the peak, with a
p95 of 100 ms at the top.

The ramp-up test also serves Blitnoï with the JIT compiler CPython builds in
from 3.14 and leaves off, when an interpreter that has one is installed in
`.venv314`:

```bash
UV_PROJECT_ENVIRONMENT=.venv314 uv sync --python 3.14
```

`PYTHON_JIT=1` is what turns that compiler on; the benchmarks ask the
interpreter itself whether it is on rather than assume it, and every result
says so (`server_jit`). The free-threaded builds have none: they are built
without it.

To compare versions rather than the JIT, `bench_load.py` and
`bench_ramp.py` serve Blitnoï with any interpreter (`--server-python`), the
clients keeping this one. Two interpreters of the same version are not the
same build, so those arms come from one origin, python-build-standalone,
which `uv` installs:

```bash
UV_PROJECT_ENVIRONMENT=.venv311 uv sync --python 3.11
UV_PROJECT_ENVIRONMENT=.venv313 uv sync \
  --python "$(uv python find --managed-python 3.13)"
```

The second names the interpreter rather than the version: `uv sync --python
3.13` takes the first 3.13 it finds, which on a machine with Anaconda is
Anaconda's, and the comparison would then span two builds. `python -VV`
says which build a venv holds. [On the interpreter](#on-the-interpreter-311-313-314-and-its-jit)
gives what these four measure.

The page display benchmark also needs Chrome or Chromium. The benchmarks
refuse to run on a debug build of Blitnoï, which would not be representative:
`maturin develop` builds one, `uv sync --group bench --reinstall-package
Blitnoï` rebuilds in release mode. Without `--group bench`, `uv sync` removes
the packages of that group.

## Running

The whole suite takes about 25 minutes:

```bash
uv run --group bench python bench/run_all.py
uv run --group bench python bench/run_all.py --quick   # a trial run, in minutes
```

It writes a report of the run, described in [Reports](#reports).

Each benchmark can also run on its own:

```bash
uv run --group bench python bench/bench_import.py
uv run --group bench python bench/bench_page_load.py --app dashboard
uv run --group bench python bench/bench_load.py --app widgets --users 1,10,50,100
uv run --group bench python bench/bench_sessions.py --sessions 100,1000,5000
uv run --group bench python bench/bench_assets.py --connections 1,10,100
uv run --group bench python bench/bench_ramp.py --users 1000 --spawn-rate 10
```

`profile_reruns.py` is not part of the suite: it tells where a rerun's time
goes, described in [Where a rerun's time goes](#where-a-reruns-time-goes-profile_rerunspy).
Nor is `bench_soak.py`, which keeps a crowd on Blitnoï for hours, described
in [Endurance](#endurance-bench_soakpy). Nor is `bench_cores.py`, which
ramps Blitnoï on 3.15t up on 2 to 12 cores, described in
[From 2 to 12 cores, on 3.15t](#from-2-to-12-cores-on-315t). Nor are two that look at Blitnoï
alone, and that the
performance review of November 2026 used
before and after its changes:

```bash
uv run --group bench python bench/bench_wire.py          # bytes per phase
uv run --group bench python bench/bench_app_memory.py    # memory per session
```

`bench_wire.py` counts, on TCP, the bytes a first run, an unchanged rerun
and a move of the app's slider put on the wire, down and up, with or
without permessage-deflate. `bench_app_memory.py` opens sessions that each
run the app, and reads the server's anonymous memory with `--sessions`
open, then with three times as many: the slope between the two is a
session's cost. Set `PYTHONPATH` to another checkout's `python` directory,
with its own extension build, to compare two revisions.

Each script prints Markdown tables and saves the full results, with a
description of the machine and its load, as JSON in `bench/results/`. That
directory is not tracked by git. Use `--help` to see the options of each
script. Run the benchmarks on an idle machine: other work skews them, and
not the same way for both frameworks.

## Beyond loopback

The suite runs on a fast machine, over loopback: it measures what each
framework costs, without the network that every real use adds. Three
runs together tell more:

1. **Loopback**, as above: what the framework costs.
2. **A slower network and a smaller machine**, simulated on this machine:
   how that cost weighs against round trips and rates, as curves.
3. **A real deployment**, on Scalingo: what a user of a deployed app gets.

The campaign of 2026-10-16, against the Streamlit of that day with Blitnoï at
`9364eab`, made all three; its report opens with three figures.
Blitnoï served two protocols until 2026-11-24: in results from before,
"Blitnoï" is the one it inherited from Streamlit, since removed, and "the
session protocol" what Blitnoï serves now.
Over the 133 waits that all three systems measured, Blitnoï is 3.1 times
faster than Streamlit, 3.5 times with its session protocol (geometric
means, 95 % intervals 2.6 to 3.6 and 3.1 to 4.1); on the same 1 GB Scalingo
container, during a ramp-up, it served 150 users, 137 with the session
protocol, against 20; and of the deployment's 48 scenarios, it passed 47
and 48 without an error, against 35 for Streamlit, most of whose failures
are first visits that the platform's router cut short.

### A slower network and a smaller machine

`bench/shape.sh` slows down the traffic of 127.0.0.2, and of it only, to a
round trip and rates, with `tc netem`, and fixes cores at a frequency.
It needs root: the benchmarks run it with `sudo -n`, once installed as its
header tells (a root-owned copy, and a sudoers rule for it alone).

`bench_network.py` serves the apps on 127.0.0.2, with the servers of every
framework at once, and through each network profile in turn measures the
page display, empty cache and cached, and one user's interactions, the
frameworks alternating, with the bytes each way that every page load and
interaction moved:

```bash
uv run --group bench python bench/bench_network.py              # round trips 0 to 200 ms
uv run --group bench python bench/bench_network.py \
    --profiles 0,2:1000:1000,20:100:20,50:20:5,120:5:1 \
    --server-cpus 16,17 --cpu-mhz 2000                         # two E-cores at 2 GHz
```

A profile is `RTT_MS[:DOWN_MBIT[:UP_MBIT]]`; `0` is loopback, through the
same queues without delay so that its bytes count too. With
`--server-cpus`, the servers run on those cores only, and the browser and
clients on the others; `--cpu-mhz` fixes those cores' frequency, which also
keeps them from slowing down between two interactions (an idle core of this
machine drops to 0.8 GHz within 2 seconds). Besides its tables and JSON, it
saves two charts next to them: interactions, and page display, by network.

The whole suite runs the same way with `--network`, `--server-cpus` and
`--cpu-mhz`, which its report states:

```bash
uv run --group bench python bench/run_all.py --server-cpus 16,17 --cpu-mhz 2000
uv run --group bench python bench/run_all.py --network 30:100:20
```

### A real deployment

`bench/scalingo/deploy.py` deploys every app to Scalingo, one Scalingo app
per framework (and one for `--control`), with the same container size for
all: the apps of `bench/apps` as the local benchmarks write them, the
libraries at the versions installed here, and a wheel of Blitnoï built from
this checkout. Each deployment serves one app at a time, under a path of its
name; `bench/remote.py` switches apps by setting `BENCH_APP` and restarting
the containers. It writes `target/bench-scalingo/targets.json`, which
`run_all.py --remote` reads:

```bash
env -u CONDA_PREFIX .venv/bin/python scripts/build-wheel.py --out target/bench-scalingo/wheels
uv run --group bench python bench/scalingo/deploy.py \
    --wheel target/bench-scalingo/wheels/blitnoi-*-cp313-*.whl
uv run --group bench python bench/run_all.py --remote target/bench-scalingo/targets.json
uv run --group bench python bench/scalingo/deploy.py --stop    # no container until the next run
```

Against a deployment, the suite measures what crosses the network: page
display, interactions under load and the ramp-up, app by app. The import
and startup times, idle sessions and static files measure the server's
process, or this machine's own connection, and are left out, as are the
server's memory and CPU, out of reach. The report gives each deployment's
URL, Scalingo app, container and round trip, measured at the start.

## Media cleanup microbenchmark

```bash
cargo bench -p blitnoi-server --bench media_cleanup
```

This Rust-only benchmark measures a session clearing and restoring its media
reference, then cleaning up unused files, while 0, 1,000 or 10,000 other
sessions each retain an image. It reports the median of five batches of 1,000
iterations, excluding setup. It measures media bookkeeping, not whole script
runs or HTTP latency.

On 2026-09-16, on an Intel Core i7-14700F running Linux x86_64 with Rust
1.98.1, in release mode, the changes to media cleanup compared with
`0bb26c5` on the same machine gave:

| Idle sessions | Before | After |
|---|---:|---:|
| 0 | 384 ns | 235 ns |
| 1,000 | 13.407 µs | 380 ns |
| 10,000 | 207.679 µs | 326 ns |

Cleanup now visits only unreferenced files. The benchmark's restored reference
leaves none to visit, so the cost no longer grows with the other sessions'
media. These short timings are sensitive to machine load; rerun the command
for comparisons on another machine.

## Shared media registration microbenchmark

```bash
cargo bench -p blitnoi-server --bench media_references
```

One, four or eight worker threads each simulate a session rerunning a page
with 32 shared images: clear its references, register the images, then clean
up unused files. An idle session keeps the images cached. Each worker warms
up for 20 reruns before each of five measured batches of 500 reruns. Thread
creation is outside the timed interval. The reported value is elapsed batch
time divided by the total reruns across all workers, then the median of the
five batches; it is an amortized cost, not a session's response latency.
Image hashing, Python, HTTP and rendering are excluded.

On 2026-09-17, on the i7-14700F / Linux / Rust 1.98.1 machine above, in
release mode, three alternating before/after invocations measured these
medians in microseconds per rerun. Both versions already include the
WebSocket and encoding optimizations documented above:

| Workers | Before, three invocations | After, three invocations | Gain from medians |
|---|---|---|---|
| 1 | 25.841 / 26.117 / 20.167 | 9.871 / 9.875 / 7.934 | 2.6× |
| 4 | 21.627 / 22.967 / 16.767 | 13.358 / 15.606 / 13.925 | 1.6× |
| 8 | 18.958 / 21.632 / 19.024 | 14.540 / 16.716 / 14.459 | 1.3× |

A cached image is now found and referenced with one acquisition of the
shared lock, without cloning its `Arc` and reinserting it. Existing session
and reference-count keys are borrowed, and registering the same file at
the same place again makes no change. Cache misses still copy image bytes
outside the lock. Tests exercise concurrent cleanup, repeated registrations
and the download deletion grace period.

The existing one-image `media_cleanup` benchmark was also rerun. Across the
three invocations its medians ranged from 192–637 ns before and 155–428 ns
after, depending on idle-session count and scheduling; these very short
measurements are too variable to claim a stable speedup for that case.

## Scheduler cancellation microbenchmark

```bash
cargo test --release -p blitnoi-server benchmark_cancelled_waiters -- --ignored --nocapture
```

With the only run slot held, this benchmark repeatedly queues and cancels
requests, then measures releasing the slot and admitting the next live request.
It prints the median of five samples for both the cancellation batch and the
next admission, plus the number of cancelled requests still retained before
that admission. The test is ignored in normal test runs because its timings
are diagnostic, not pass/fail thresholds.

On 2026-09-16, on the Intel Core i7-14700F machine described above, compared
with `5513d91` using the same benchmark:

| Cancelled requests | Retained before → after | Cancellation batch before → after | Next admission before → after |
|---|---:|---:|---:|
| 1,000 | 1,000 → 0 | 418.886 µs → 154.571 µs | 310.637 µs → 155 ns |
| 10,000 | 10,000 → 0 | 2.711808 ms → 1.729551 ms | 1.984527 ms → 158 ns |

Cancelled requests are now removed when their future drops, even behind a
live waiter. The next admission no longer drains a backlog of closed channels
or allocates slots for those abandoned requests. This measures scheduler
bookkeeping in isolation, not Python script time or browser latency; results
vary with machine load. It does not measure queues of many live requests,
whose ordered-map insertion and cancellation cost grows logarithmically.

## Reports

Each run of the suite gets a directory named after its date and commit, such
as `bench/reports/2026-09-13T0611Z_e9adccf/`, with:

- `report.pdf`: the conditions of the run, charts that compare the
  frameworks at a glance, and the tables of every benchmark;
- `report.md`: the same, which the repository's web pages show with its
  charts;
- `charts/`: the charts, as SVG and PNG;
- `data/`: the JSON results of every benchmark;
- `run.json`: what the reports are made from.

`bench/reports/` is tracked by git: commit a run's directory to keep its
results in the history, next to the code they measure. A trial run, with
`--quick`, goes to `bench/results/` instead, which git ignores.

The conditions of a run are part of its report:

- **The commit.** Its hash, branch, date and subject. A working tree with
  uncommitted changes to tracked files adds `-dirty` to the directory's name
  and a warning to the report, since the results no longer describe the
  commit alone.
- **The versions.** Blitnoï, Streamlit, Python, the libraries the apps use,
  and Chrome.
- **The machine.** Its CPU, memory, system, CPU frequency governor and load
  average.
- **Other processes.** While each benchmark runs, the suite reads every
  2 seconds the CPU time of the processes other than its own, and reports
  the cores they used, on average and at peak, and the busiest of them. A
  benchmark during which they used more than 1 core on average, or more
  than 4 cores at peak, is marked as disturbed, and the report warns that
  its results are skewed. An idle desktop, with its browser, uses about
  0.6 core. The suite also watches the machine for
  5 seconds before the first benchmark.

`bench/report.py` makes the charts and the reports of a run again from its
directory, for instance after a change to the charts:

```bash
uv run --group bench python bench/report.py bench/reports/2026-09-13T0611Z_e9adccf
```

`bench/campaign.py` makes one report, Markdown and PDF, of a campaign of
several runs: a `summary.md` written by hand, in which a line
`<!-- include ../<run>/report.md -->` stands for each run's report. It needs
pandoc and XeLaTeX:

```bash
uv run --group bench python bench/campaign.py bench/reports/2026-10-16_campaign
```

`bench/campaign_score.py` computes the three figures that open such a
report, for each Blitnoï against Streamlit: speed, the geometric mean of
Streamlit's time over Blitnoï's on every wait that every system measured, with
a 95 % bootstrap interval; capacity, the users served on the same
deployment during a ramp-up; reliability, the deployment's scenarios passed
without an error. The report's `summary.md` includes the `score.md` it
writes, and gives the command.

## What is measured

### Load time: `bench_import.py`

- **Import time**: `import streamlit` versus `import blitnoi`, each timed in a
  fresh interpreter (`--runs`, 20 by default). The interpreter's own startup
  is not included.
- **Process memory after import**: the peak resident memory of that
  interpreter, read from `/proc` on Linux. The script also prints what the
  interpreter alone uses.
- **Server ready**: the time from launching `streamlit run` or `blitnoi run`
  until `/_stcore/health` answers (`--server-runs`, 5 by default).
- **Server memory when ready**: the resident memory of the server at that
  moment, before any browser connects.

### Page display time: `bench_page_load.py`

Headless Chrome is driven through the DevTools protocol. Each page load opens
a new tab. All timings are in milliseconds from the start of navigation:

- **First contentful paint**: the first text or image the browser paints.
- **DOMContentLoaded**: the HTML page and its scripts are loaded.
- **App displayed**: the app's last element is in the page. That element is
  added by a script injected before the page's own scripts. Charts may still
  be drawing at that moment.

A **cold** load clears the browser cache first, like a first visit. A **warm**
load reuses the cache, like a return visit. Both servers run at the same time,
and the two frameworks alternate from one load to the next (`--runs`, 10 per
mode by default).

### Interactions under load: `bench_load.py`

Simulated users are not browsers: they speak the protocol of each
framework's frontend, which is where the server does its work. For each number of users
(`--users`):

1. Every user **opens the app** at the same moment: it opens the WebSocket
   session and waits for the script run to finish. With `--visit`, it also
   downloads the page and the scripts and styles it references first, like a
   browser with an empty cache.
2. With all sessions open and idle, the server's memory is measured.
3. Every user then **interacts** with the app `--reruns` times (5 by
   default), all at the same time. In an app with a slider, the user moves
   its first numeric slider: the rerun request carries the slider's new
   value, as the browser sends it. Each move goes one notch further, from
   a place on the range of the user's own, so that a user never sends a
   value twice while there are notches left, and users seldom send the
   same ones: each starts along from the last by the golden ratio of the
   range, and the default is skipped. Before 2026-09-18 every user
   alternated between a third and two thirds of the range, and from the
   third move Blitnoï answered from its cache of runs it had already seen;
   the slider results of earlier reports do not compare with later ones.
   The script then reruns with that value, and its widget callbacks, state
   and cache behave as for a person. An app without a
   slider is rerun, as the Rerun menu does.

`--server-python PYTHON` runs the servers of both frameworks on another
interpreter, the clients keeping this one, and `--server-jit` turns that
interpreter's JIT compiler on. That is how [On the free-threaded
interpreter](#on-the-free-threaded-interpreter) measured CPython 3.14t, and
how a run on CPython 3.14 compares with one on 3.13: the results carry the
version of the servers' interpreter and whether its JIT was on.

Each interaction is timed until the server reports the run finished. The
table reports, per framework:

- sessions opened and errors;
- the p95 time to open the app;
- the interaction latency (median and p95) and the throughput in
  interactions per second;
- the server CPU use, where 100 % is one core;
- the peak memory, and the memory added by each open session.

### Where a rerun's time goes: `profile_reruns.py`

Each framework's server reruns an app without changing its widgets, as the
Rerun menu does, `--reruns` times (100 by default): the table gives the
median latency and the CPU time the whole server spent per rerun. Blitnoï
then reruns it `--profile-reruns` times (300 by default) under
[py-spy](https://github.com/benfred/py-spy), which samples its script's
runs, native frames included, and slows them. Each sample counts for the
innermost frame that is the app's, Blitnoï's Python, Blitnoï's Rust or a
library's; the standard library and other native code count for their
caller. The tables give the share of each, and Blitnoï's busiest frames.
Each sample also counts for who asked for it: the app, with the libraries
its own code calls, or the Blitnoï command the app called, with all that the
command calls. The tables give Blitnoï's busiest commands and, within them,
the busiest steps, the innermost of Blitnoï's functions: what Blitnoï could
make cheaper.

```bash
uv run --group bench python bench/profile_reruns.py --app dashboard
uv run --group bench python bench/profile_reruns.py \
    --script compat/work/apps/demo-seattle-weather/streamlit_app.py
```

What it said on 2026-09-16, over eight apps of the compatibility corpus and
four of `apps/`, on Python 3.13:

- A rerun costs Blitnoï **2 to 35 times less CPU than Streamlit**, and
  answers 3 to 15 times sooner.
- In apps that show data or charts, **78 to 96 % of the script's time is in
  libraries** (pandas, altair and its JSON-schema validation, pyarrow,
  pydeck), 3.5 to 10 % in Blitnoï's Python, and 1 to 15 % in its Rust. Half
  to five sixths of that library time is the app's own code calling them,
  not Blitnoï's commands.
- In apps of many simple elements, where a rerun already costs 1 to 2 ms of
  CPU against Streamlit's 30, Blitnoï's Python is 53 to 80 % of the time:
  element IDs, widget registration and the delta queue.

So rewriting the Python layer in Rust would buy little: where Blitnoï's
Python dominates, the absolute cost is already small; where the cost is
large, it belongs to libraries the app itself calls. What paid off instead
was avoiding repeated work: the names of chart datasets and the text of
frames are remembered, which took 8 to 15 % off a rerun of the chart apps;
then, on 2026-09-17, taking the columns of a frame as pandas stores them
rather than through its generic operations, which made a built-in chart 2.6
to 4.4 times cheaper (`bench_commands.py`, above).

`--script` takes any Streamlit script, such as the apps of the
compatibility corpus (`compat/README.md`), which runs unchanged from `--cwd`,
its directory by default. py-spy traces the server it starts, which Linux
allows with `kernel.yama.ptrace_scope` at 0 or 1, the default. Rust's
symbols are shown as paths when `c++filt` is there. Apps that run in a few
milliseconds need more reruns for fine shares: the script says so under
300 samples.

### Idle sessions: `bench_sessions.py`

Users open the app, `--concurrency` at a time (50 by default), until the
next level of `--sessions` is reached, and then stay idle. At each level:

- **Opens/s**: how many users opened the app per second, first run included;
- **Server memory** and **memory per session**, over the server before the
  first session;
- **Idle CPU**: the server's CPU use over `--idle` seconds (5 by default)
  while every session is idle;
- **One more user**: the median time for one more user to interact with the
  app while all the others stay open, which shows whether idle sessions slow
  active ones down.

### Static files: `bench_assets.py`

Client processes download the same file again and again for `--duration`
seconds (10 by default), over `--connections` connections in all. They ask
for compressed responses as Chrome does, and count the bytes that cross the
wire without decompressing them. Two files are measured: `index.html`, where
the cost of each request dominates, and the largest script of the frontend
bundle, where the cost of the bytes does. The table reports requests per
second, bytes per second on the wire, the encoding the server chose, the
latency, and the CPU use of the server and of the clients.

### Ramp-up: `bench_ramp.py`

[Locust](https://locust.io) starts simulated users at a steady pace,
`--spawn-rate` per second (10 by default), up to `--users` (1,000 by
default), then keeps them all for `--hold` seconds (10 by default), on the
`showcase` app by default (`--app`). At that pace, each server saturates at
a moment of its own: 230 users for Blitnoï in three runs out of three on
2026-09-14. At 100 users per second, the pace of the earlier campaigns,
the showcase app saturated every server within 2 seconds, and the users
served then varied from one run to the next by a factor of up to 4. Each
user speaks the protocol of its framework's frontend, as in the load test:
it opens a WebSocket session and waits for the first run, like a page load. Then, again and again, it waits
1 to 3 seconds (`--think`), like a person reading the page, and changes a
widget the page shows, picked at random, with a valid new value: an option,
a number within the widget's bounds, a date in the format of its default,
text, a click. Each request carries the values of the widgets the user
changed before, as the browser's does, and a widget of a form counts once
the form is submitted, which the request does with it. Uploads, downloads
and the data editor are shown but not used. An app without widgets is
rerun. An exception the app shows counts as a failure. An open or an interaction that takes more than `--timeout`
seconds (30 by default) fails, and the user opens a new session at its next
interaction, as a person reloading the page would. Locust runs in
`--processes` processes (8 by default), so that the clients keep up with
thousands of users.

With `--free-threaded PYTHON`, the test also measures Blitnoï served by that
free-threaded interpreter, without the interpreter lock, where the scripts
of several users run at once; its results go by the name of its version,
such as `blitnoi-3.15t`. The whole suite passes `.venv315t/bin/python` when
it exists, or another interpreter given with `--free-threaded`, and none
with `--no-free-threaded`. The report compares each framework with
Streamlit, and Blitnoï on the free-threaded interpreter with Blitnoï on the
usual one.

`--jit PYTHON` adds one more arm the same way: Blitnoï served by that
interpreter with its JIT compiler on, under the name of its version and of
the compiler, `blitnoi-3.14+JIT`. The whole suite passes
`.venv314/bin/python` when it exists, or another interpreter given with
`--jit`, and none with `--no-jit`. That arm compares the JIT with the
interpreter of `.venv`, which is another version; to tell the version from
the compiler, run the test again with `--server-python
.venv314/bin/python`, which serves both frameworks with that interpreter,
its JIT off.

Locust reports its own statistics every few seconds, with latencies rounded
to the millisecond. The users record what they do instead: when they arrive
and leave, and the end, latency and outcome of each open and interaction.
From these, the test computes, second by second:

- the users, and those still waiting for a session;
- the sessions opened and the interactions, and the most interactions
  answered over 10 seconds in a row;
- the median and p95 latency of the interactions;
- the failures;
- the memory and CPU of the server, and the CPU of Locust's processes,
  which shows whether the clients kept up.

With `--down SECONDS`, the users then leave at the pace they came, and the
test goes on `SECONDS` once they are all gone; a newcomer opens the app
afresh every half second all along, so that connecting is timed on the way
down too, when no user arrives. The results then give, for each band of
`--band` users (25 by default), on the way up and on the way down, the
time to connect, an open that failed counted for the time it took, the
interactions' latency and the server's memory, and compare the bottom with
the start: the time to connect, the failures on the way down, and the
memory the server kept. `--app` also takes an app of `bench/corpus.toml`,
served from its own directory, and `--server-cpus` and `--cpu-mhz` put the
servers on fixed cores, Locust on the others:

```bash
python bench/bench_ramp.py --app gdp-dashboard-template --users 300 \
    --hold 10 --down 10 --free-threaded .venv315t/bin/python \
    --server-cpus 16,17 --cpu-mhz 2000
```

The report gives, per framework, the users reached and those with a
session once they were all there, the interactions and failures, the peak
of interactions per second, the latency once all the users were there, and
**the users served**: the users there before the first second in which
the app answered opens or interactions in more than 1 second at p95,
failed, or kept more users waiting for a session than arrive in two
seconds, and that second, when the app saturated. It compares the memory
per session the server held at the end, and then gives the same every
10 seconds.

### Endurance: `bench_soak.py`

A ramp lasts two minutes. It tells how many users a server takes, and
nothing of what drifts with time: memory a session leaves behind, a cache
without bounds, files or threads never closed, a latency that creeps up.
The endurance test keeps a steady crowd on Blitnoï for hours and measures
where the server stands at regular intervals:

```bash
uv run --group bench python bench/bench_soak.py --users 150 --duration 2h30m
```

Locust starts `--spawn-rate` users per second (10 by default) up to
`--users` (100 by default), the users of the ramp, on the `showcase` app by
default (`--app`), and keeps them for `--duration` (2 hours by default).
A share of them, `--staying` (half by default), stays the whole test. Each
of the others leaves after a while picked in `--lifetime` (2 to 10 minutes
by default), and another person, with a page of their own, opens the app
at once: the users stay as many while sessions keep opening and closing,
which is where a session's leftovers show.

Pick a load well below saturation: at saturation, the test measures the
queue, which hides a slow drift. Run a short `bench_ramp.py --only blitnoi`
on the same machine first, and take half or less of the users it served.

Every `--interval` (60 s by default), the test appends a row to a CSV file
(`bench/results/soak-<time>.csv`, or `--out`) and prints it in a line:

- the users, those with a session, the opens, the interactions, with their
  p50, p95, p99 and worst latency, the failures and the users turned away,
  over the interval;
- the server's resident memory and its unique memory (USS), its CPU, and
  Locust's CPU, which shows whether the clients kept up;
- from the server's `/_stcore/metrics`, which the test turns on: its open
  files, its threads, its active sessions, the sessions that connected and
  disconnected, its cache entries, and the mean wait of a run for its turn;
- the machine's mean CPU frequency, its hottest temperature and its
  available memory: a laptop that throttles slows the server down as much
  as a leak would.

The file is written as the test goes, so it can be followed while the test
runs. Once the users leave, the server stays up for `--cooldown` (5 minutes
by default), longer than a disconnected session lives
(`blitnoi.sessions.disconnectedTtl`, 120 s), and the rows go on: the
memory should come back near where it started.

The report fits a line, by least squares, through the rows after
`--warm-up` (15 minutes by default), and gives each measure's mean, first
and last value, and what it grew by per hour, in its unit and as a share of
its mean. A working server levels off; a leak is a slope that does not.
Resident memory can creep up from the allocator's fragmentation without a
leak, which the cooldown tells apart: memory a leak holds does not come
back. The totals follow, with the server's memory before the users came,
at the end of the load, at the end of the cooldown and at its peak.

On a machine of its own for hours:

- keep it on mains power, with sleep off;
- give the server and Locust CPUs of their own, with `--server-cpus 0-3`
  and `--client-cpus 4-7` (the CPUs the server does not take, by default);
- run the test detached from the terminal, in `tmux` or
  `systemd-run --user`, so that closing the terminal, or systemd-oomd
  killing its scope, does not end it.

### Order of runs

`bench_load.py`, `bench_sessions.py`, `bench_assets.py` and `bench_ramp.py`
run the frameworks one after the other, so that they do not compete for the
machine. The open file limit is raised so that many users can connect.

## Fairness

- Both frameworks run on the same interpreter, listening on `127.0.0.1`.
- Every server runs with the same options (`SERVER_OPTIONS` in
  `common.py`), and every other option keeps its default, which is the
  same for both: Blitnoï's options are those of a Streamlit, with its
  defaults. The options are:
  - `server.headless = true`: no browser opened at startup. Blitnoï takes
    Streamlit's default, which opens one on a machine with a display: a
    page that connects to the server and runs the app while it is
    measured. Until 2026-09-23 only Streamlit had this option, so a run
    from a desktop session opened a page on each Blitnoï server.
  - `browser.gatherUsageStats = false`: no usage statistics, which Blitnoï
    never sends.
  - `server.fileWatcherType = "none"`: no file watching, which serves
    development: it polls the sources, and looks at the modules the script
    imported after each run.
- The report of a run gives these settings under **Server settings**: the
  command of each server, and the version of Streamlit whose defaults each
  framework has. It warns when a `config.toml` or a `STREAMLIT_*` or
  `BLITNOI_*` variable of the environment could set other options, or when
  Blitnoï's defaults come from another Streamlit than the one measured.
- Each framework serves its own frontend: Streamlit its bundle, Blitnoï one
  built from Streamlit's sources (`scripts/build-session-frontend.py`),
  which speaks its session protocol. Page display and static files measure
  each one's.
- The interactions send the same widget values to both. Each framework's
  widget ID is read from the element it sent, so both scripts see the same
  interaction.
- Measurements alternate between the two frameworks, so that neither always
  benefits from a warm system.
- When Plotly is installed, Streamlit imports it when it is imported, to
  register its Plotly theme, which adds about 50 ms to its import time.
  Blitnoï registers the same theme once the app imports Plotly, and does not
  import it before: its import time leaves Plotly out.

## Results

Measured on 2026-10-16 with Blitnoï 0.18.10 (release build, commit `9364eab`,
clean working tree) and the Streamlit of that day, on an Intel Core i7-14700F (28
threads) with 31 GiB of memory, running Linux and Python 3.13.5; in the
ramp-up, Blitnoï also runs on free-threaded CPython 3.15.0 and on CPython
3.14.2 with its JIT compiler on. The machine was idle: during each
benchmark, other processes used at most 0.28 core on average, and the
report marks none as disturbed. Plotly is installed (see
[Fairness](#fairness)). Command: `uv run --group bench python bench/run_all.py`.
The run also measures Blitnoï with its session protocol on
(`blitnoi-session`); the tables below give the default protocol, the
report gives both. That default was the protocol Blitnoï inherited from
Streamlit, removed on 2026-11-24.

The report of this run gives every table, its charts and
the conditions of the run; it also exists as a PDF.



### Load time

Median of 20 imports and 5 server starts. The Python interpreter alone uses
9.3 MB.

|  | streamlit | Blitnoï | Blitnoï vs streamlit |
|---|---|---|---|
| Import time | 160.1 ms | 62.3 ms | ×2.6 faster |
| Process memory after import | 58.9 MB | 37.8 MB | ×1.6 smaller |
| Server ready (`hello` app) | 428.5 ms | 319.4 ms | ×1.3 faster |
| Server memory when ready | 71.1 MB | 78.3 MB | ×1.1 larger |

Blitnoï's server keeps the 23 MB frontend bundle in memory, which it serves
from there, with a compressed copy of each text file once a browser asked
for it; once ready, it uses 7.2 MB more than Streamlit's.

### Page display time

Median of 10 page loads, until the app's last element is in the page.

| App | Cold: streamlit | Cold: Blitnoï | Cold: Blitnoï vs streamlit | Warm: streamlit | Warm: Blitnoï | Warm: Blitnoï vs streamlit |
|---|---|---|---|---|---|---|
| `hello` | 552.5 ms | 104.8 ms | ×5.3 faster | 149.2 ms | 104.9 ms | ×1.4 faster |
| `report` | 643.8 ms | 194.9 ms | ×3.3 faster | 245.9 ms | 191.1 ms | ×1.3 faster |
| `compute` | 544.6 ms | 109.8 ms | ×5.0 faster | 153.5 ms | 116.7 ms | ×1.3 faster |
| `widgets` | 565.1 ms | 112.0 ms | ×5.0 faster | 161.4 ms | 126.1 ms | ×1.3 faster |
| `dataframe` | 540.7 ms | 117.4 ms | ×4.6 faster | 149.0 ms | 123.9 ms | ×1.2 faster |
| `charts` | 630.2 ms | 118.3 ms | ×5.3 faster | 239.1 ms | 120.3 ms | ×2.0 faster |
| `dashboard` | 573.7 ms | 140.5 ms | ×4.1 faster | 198.3 ms | 142.3 ms | ×1.4 faster |
| `elements` | 647.4 ms | 321.1 ms | ×2.0 faster | 388.3 ms | 321.9 ms | ×1.2 faster |
| `bigdata` | 651.7 ms | 205.6 ms | ×3.2 faster | 310.7 ms | 199.2 ms | ×1.6 faster |
| `showcase` | 621.2 ms | 174.0 ms | ×3.6 faster | 224.1 ms | 174.4 ms | ×1.3 faster |

On a cold load, the first contentful paint comes after 488 to 510 ms with
Streamlit and 104 to 110 ms with Blitnoï (×4.5 to ×4.9 faster), 170 ms for
`report` (×3.0), and DOMContentLoaded after 441 to 466 ms against 60 to
67 ms (×6.8 to ×7.7 faster). On a warm load, Blitnoï paints from 6 ms sooner
to 12 ms later than Streamlit, 66 ms later for `report`, and displays the
app 1.2 to 2.0 times sooner.

The measure stops once the last element is in the page, before the browser
has drawn it: the `bigdata` app's page load benchmark took 402 s, against
16 to 30 s in all for the other apps, as Chrome drew its 100,000 rows and
their chart after each measure. That drawing is not measured, for either
framework.

These loads go over the loopback, where Blitnoï's compression of the
frontend shows no gain: it sends the largest script as 82 KiB, against
816 KiB with Streamlit (see [Static files](#static-files)), which only a
network slower than the loopback turns into time.

### Interactions under load

Throughput and p95 latency of the interactions, and peak server memory. The
`hello`, `report` and `compute` apps are rerun; the others have a slider
moved, each move to a value the user has not sent yet (see
[Interactions under load](#interactions-under-load-bench_loadpy)).

| App | Users | Streamlit /s | Blitnoï /s | Streamlit p95 | Blitnoï p95 | Streamlit peak | Blitnoï peak |
|---|---|---|---|---|---|---|---|
| `hello` | 1 | 20.9 | 281.2 | 57.1 ms | 0.8 ms | 72.1 MB | 117.1 MB |
| | 10 | 60.0 | 1,891.5 | 254.3 ms | 2.4 ms | 72.6 MB | 101.6 MB |
| | 50 | 60.6 | 9,028.0 | 1,391.1 ms | 3.4 ms | 75.9 MB | 103.4 MB |
| | 100 | 56.1 | 10,125.5 | 2,911.5 ms | 8.2 ms | 80.2 MB | 106.4 MB |
| | 250 | 45.9 | 12,944.3 | 8,930.5 ms | 18.4 ms | 94.7 MB | 110.7 MB |
| `report` | 1 | 19.3 | 201.1 | 69.8 ms | 1.6 ms | 73.1 MB | 114.0 MB |
| | 10 | 33.8 | 716.2 | 441.7 ms | 13.0 ms | 79.3 MB | 101.4 MB |
| | 50 | 34.3 | 1,194.3 | 2,633.7 ms | 41.3 ms | 105.9 MB | 103.5 MB |
| `widgets` | 1 | 19.5 | 275.2 | 75.7 ms | 1.5 ms | 72.1 MB | 110.9 MB |
| | 10 | 51.1 | 1,320.2 | 223.6 ms | 5.5 ms | 73.1 MB | 102.1 MB |
| | 50 | 53.2 | 1,705.3 | 1,548.0 ms | 28.0 ms | 79.0 MB | 105.0 MB |
| | 100 | 46.5 | 1,735.5 | 3,637.8 ms | 57.9 ms | 88.1 MB | 109.6 MB |
| `compute` | 1 | 18.7 | 102.3 | 62.1 ms | 6.2 ms | 76.4 MB | 112.6 MB |
| | 10 | 41.7 | 175.8 | 363.9 ms | 53.7 ms | 91.6 MB | 103.4 MB |
| | 50 | 46.8 | 189.4 | 1,856.6 ms | 264.9 ms | 99.4 MB | 104.9 MB |
| `dataframe` | 1 | 21.6 | 111.2 | 47.7 ms | 3.8 ms | 168.9 MB | 211.1 MB |
| | 10 | 32.3 | 346.4 | 509.9 ms | 25.5 ms | 241.2 MB | 202.4 MB |
| | 50 | 33.9 | 436.6 | 2,644.1 ms | 110.7 ms | 358.6 MB | 241.4 MB |
| `charts` | 1 | 8.6 | 26.3 | 112.7 ms | 54.0 ms | 197.7 MB | 234.6 MB |
| | 10 | 6.5 | 51.0 | 1,892.3 ms | 205.8 ms | 256.9 MB | 243.7 MB |
| | 50 | 6.5 | 56.4 | 10,121.8 ms | 883.5 ms | 373.1 MB | 254.0 MB |
| `dashboard` | 1 | 11.7 | 46.4 | 85.8 ms | 20.5 ms | 190.7 MB | 218.8 MB |
| | 10 | 6.3 | 69.4 | 2,212.9 ms | 143.6 ms | 239.2 MB | 226.5 MB |
| | 50 | 6.0 | 70.4 | 14,181.7 ms | 712.5 ms | 305.7 MB | 232.8 MB |
| `elements` | 1 | 6.5 | 9.4 | 156.6 ms | 106.8 ms | 230.1 MB | 261.5 MB |
| | 10 | 10.2 | 15.4 | 1,195.5 ms | 669.3 ms | 302.6 MB | 362.1 MB |
| | 50 | 6.5 | 15.6 | 7,910.1 ms | 3,244.2 ms | 641.6 MB | 574.9 MB |
| `bigdata` | 1 | 5.4 | 12.2 | 190.7 ms | 115.8 ms | 362.9 MB | 416.1 MB |
| | 10 | 8.4 | 20.9 | 1,490.6 ms | 490.9 ms | 1,186.2 MB | 705.1 MB |
| | 50 | 8.1 | 25.8 | 7,939.3 ms | 1,985.9 ms | 4,598.4 MB | 1,438.3 MB |

No framework had an error at any level. The users of the `hello` app rerun it
5 times, those of `widgets` move its slider 5 times, and the others 3 times.

#### On the free-threaded interpreter

Measured on 2026-09-12, before the changes of 2026-09-13, on CPython
3.14t, which the benchmarks have set aside since (see [Setup](#setup)):
the 3.13 column is Blitnoï's in that campaign. The
same load test, with Blitnoï's server on CPython 3.14.2t, the
free-threaded build (`--server-python .venv314t/bin/python`); the clients
stay on CPython 3.13. Streamlit is not measured there.

| App | Users | Blitnoï 3.13 /s | Blitnoï 3.14t /s | 3.14t vs 3.13 | Blitnoï 3.14t p95 | Server CPU | Blitnoï 3.14t peak |
|---|---|---|---|---|---|---|---|
| `hello` | 1 | 340.6 | 274.8 | ×0.81 | 1.4 ms | 0 % | 110.9 MB |
| | 50 | 3,068.3 | 6,406.2 | ×2.09 | 7.5 ms | 282 % | 154.3 MB |
| | 250 | 6,360.0 | 8,732.5 | ×1.37 | 38.4 ms | 741 % | 285.8 MB |
| `report` | 1 | 177.0 | 154.7 | ×0.87 | 2.7 ms | 52 % | 113.9 MB |
| | 50 | 626.2 | 1,155.8 | ×1.85 | 50.0 ms | 647 % | 148.8 MB |
| `widgets` | 1 | 342.9 | 198.2 | ×0.58 | 2.5 ms | 40 % | 111.5 MB |
| | 100 | 1,618.0 | 3,460.7 | ×2.14 | 75.9 ms | 1,031 % | 204.3 MB |
| `compute` | 1 | 100.7 | 32.0 | ×0.32 | 28.2 ms | 85 % | 128.9 MB |
| | 50 | 156.0 | 544.8 | ×3.49 | 97.0 ms | 1,961 % | 1,089.7 MB |
| `dataframe` | 1 | 110.0 | 45.0 | ×0.41 | 20.1 ms | 75 % | 232.0 MB |
| | 10 | 241.9 | 845.7 | ×3.50 | 10.8 ms | 536 % | 292.4 MB |
| | 50 | 249.2 | 1,560.9 | ×6.26 | 48.6 ms | 1,415 % | 575.9 MB |
| `charts` | 50 | 18.1 | 27.1 | ×1.50 | 2,365.4 ms | 784 % | 603.7 MB |
| `dashboard` | 10 | 24.0 | 54.3 | ×2.26 | 211.2 ms | 634 % | 323.1 MB |
| | 50 | 24.4 | 43.4 | ×1.78 | 2,037.4 ms | 1,200 % | 564.6 MB |

Without the interpreter lock, the runs of several users use several cores:
the server goes past one core as soon as users are many, up to 20 cores for
`compute`. A single user is slower: the free-threaded interpreter runs
`bytearray` code, which `compute` is made of, up to seven times slower, and
the other single-user runs 1.1 to 2.4 times slower. Memory grows with the
runs that go on at once, each with its own working data.

#### On the interpreter: 3.11, 3.13, 3.14 and its JIT

Measured on 2026-09-20 with Blitnoï 0.7.0 (release build, commit `12b649f`,
the working tree differing only in `bench/`), on the machine of
[Results](#results). Four interpreters, all from python-build-standalone,
built by the same Clang 21.1.4, each with pandas 3.0.5 and pyarrow 25.0.1:
CPython 3.11.14 (`.venv311`), 3.13.11 (`.venv313`), 3.14.2 (`.venv314`),
and that same 3.14.2 with its JIT compiler on (`--server-jit`). Blitnoï
alone, served by each in turn (`--server-python`); the clients stay on the
interpreter of `.venv`, the same for every arm. Each number is the median
of three runs of `bench_load.py --only blitnoi --users 1,10,50 --reruns 20`,
and 3.13 is the reference; the last column is the widest spread of the
three runs of a level, as their range over their median.

| App | Users | 3.11 /s | 3.13 /s | 3.14 /s | 3.14+JIT /s | 3.11 vs 3.13 | 3.14 vs 3.13 | JIT vs 3.13 | Spread |
|---|---|---|---|---|---|---|---|---|---|
| `compute` | 1 | 114.4 | 139.4 | 149.1 | 147.8 | ×0.82 | ×1.07 | ×1.06 | 13 % |
| | 10 | 129.2 | 156.4 | 193.2 | 185.4 | ×0.83 | ×1.24 | ×1.19 | 4 % |
| | 50 | 129.8 | 155.2 | 191.1 | 189.6 | ×0.84 | ×1.23 | ×1.22 | 3 % |
| `dataframe` | 1 | 371.9 | 325.1 | 354.7 | 276.2 | ×1.14 | ×1.09 | ×0.85 | 29 % |
| | 10 | 478.4 | 468.3 | 446.1 | 439.5 | ×1.02 | ×0.95 | ×0.94 | 2 % |
| | 50 | 497.0 | 486.1 | 490.9 | 483.8 | ×1.02 | ×1.01 | ×1.00 | 5 % |

The `hello` app is left out: its reruns take under a millisecond, its three
runs spread by 23 to 67 %, and what it measures then is the clients.

The ramp-up, 1,000 users at 10 per second on the `showcase` app, two runs
per interpreter, both given:

| Python | JIT | Users served | Saturated at | Peak interactions/s | p95 at the top | Memory/session | Peak memory |
|---|---|---|---|---|---|---|---|
| 3.11.14 | no | 330 / 320 | 34 / 33 s | 107.2 / 106.7 | 7,524 / 7,440 ms | 80 / 93 KiB | 289 / 287 MB |
| 3.13.11 | no | 330 | 34 s | 105.9 / 107.0 | 7,581 / 7,488 ms | 82 / 94 KiB | 292 / 287 MB |
| 3.14.2 | no | 300 / 320 | 31 / 33 s | 103.8 / 104.9 | 7,628 / 7,650 ms | 179 / 176 KiB | 382 / 380 MB |
| 3.14.2 | yes | 290 / 300 | 30 / 31 s | 101.5 / 102.6 | 7,827 / 7,685 ms | 183 / 182 KiB | 384 / 383 MB |

No run failed an open or an interaction.

Three things come out of it:

- **The JIT changes nothing.** With it on, 3.14 stays within 3 % of itself
  with it off, at every level of every app, and below it on `compute`,
  which is the app made of Python work. Blitnoï's hot path is Rust, and the
  Python a rerun runs is too small a part for the compiler to pay for
  itself. In the ramp-up it costs 10 to 20 users served.
- **The version shows on Python work, and only there.** On `compute`, 3.14
  answers 1.2 times as many reruns as 3.13, and 3.11 0.83 times as many;
  `dataframe`, where pyarrow and Rust do the work, and the ramp-up, move by
  less than 5 %. Between 3.11 and 3.13 there is nothing else to choose.
- **3.14 costs memory.** A session holds 176 to 183 KiB against 80 to 94 KiB
  on 3.11 and 3.13, with the JIT on or off, and the server peaks at 380 MB
  against 288 MB with 1,000 users; it saturates 10 to 40 users earlier. The
  build is not the cause: the 3.13 of `.venv`, from Anaconda, holds the
  same 94 KiB as this one from python-build-standalone.

### Idle sessions

The `hello` app, 50 users opening it at a time.

| Sessions | Framework | Opens/s | Server memory | Memory/session | Idle CPU | One more user, p50 |
|---|---|---|---|---|---|---|
| 100 | streamlit | 56 | 77.7 MB | 56.7 KiB | 0.6 % | 44.0 ms |
| 100 | Blitnoï | 1,624 | 104.2 MB | 32.0 KiB | 0.0 % | 0.3 ms |
| 1,000 | streamlit | 33 | 120.1 MB | 49.0 KiB | 0.8 % | 87.6 ms |
| 1,000 | Blitnoï | 2,421 | 127.4 MB | 27.0 KiB | 0.0 % | 1.2 ms |
| 2,500 | streamlit | 12 | 191.8 MB | 49.0 KiB | 1.2 % | 168.0 ms |
| 2,500 | Blitnoï | 4,295 | 187.7 MB | 35.5 KiB | 0.0 % | 0.3 ms |
| 5,000 | streamlit | 5 | 311.9 MB | 49.1 KiB | 1.2 % | 304.1 ms |
| 5,000 | Blitnoï | 4,057 | 288.3 MB | 38.3 KiB | 0.0 % | 0.7 ms |

No framework had an error.

### Static files

Ten seconds per measurement, 8 client processes sharing the connections.
The clients ask for compressed responses, as Chrome does: Blitnoï answers
with Brotli, and Streamlit does not compress.

| File | Connections | Streamlit requests/s | Blitnoï requests/s | Streamlit p95 | Blitnoï p95 | Streamlit server CPU | Blitnoï server CPU | Client CPU with Blitnoï |
|---|---|---|---|---|---|---|---|---|
| `index.html` (6.3 KiB) | 1 | 22 | 2,435 | 46.2 ms | 0.4 ms | 8 % | 6 % | 100 % |
| | 10 | 226 | 17,214 | 47.2 ms | 0.8 ms | 50 % | 22 % | 797 % |
| | 100 | 1,508 | 10,641 | 97.0 ms | 33.8 ms | 115 % | 18 % | 800 % |
| Largest script (816.1 KiB) | 1 | 24 | 2,196 | 54.8 ms | 0.5 ms | 17 % | 3 % | 100 % |
| | 10 | 134 | 13,592 | 96.7 ms | 0.9 ms | 70 % | 33 % | 794 % |
| | 100 | 804 | 11,619 | 159.8 ms | 6.0 ms | 115 % | 33 % | 800 % |

Blitnoï sends `index.html` as 2.0 KiB and the largest script as 82.2 KiB,
against 6.3 and 816.1 KiB with Streamlit. Each file is compressed once, the
first time a browser asks for it. With 10 connections, Blitnoï serves the
largest script 101 times more often than Streamlit, with 10 times fewer of
its bytes on the wire each time. No framework had an error.

### Ramp-up

The `showcase` app: 10 more users per second, up to 1,000 at 100 s, then
10 s with all of them. Each user changes a widget of the page every 1 to 3
seconds. Blitnoï runs on CPython 3.13, again with its session protocol on
(`blitnoi-session`), again on free-threaded CPython 3.15.0
(`blitnoi-3.15t`), with the development builds of pandas and pyarrow that
exist for it (see [Setup](#setup)), and again on CPython 3.14.2 with its
JIT compiler on (`blitnoi-3.14+JIT`).

| Framework | With a session at the top | Interactions | Failures | Peak interactions/s | Users served | Saturated at | p95 at the top | Peak server memory |
|---|---|---|---|---|---|---|---|---|
| streamlit | 0 | 0 | 839 | 0 | 19 | 2 s | – | 395.6 MB |
| Blitnoï | 1,000 | 9,859 | 0 | 101 | 310 | 32 s | 7,955.2 ms | 324.7 MB |
| blitnoi-session | 1,000 | 10,006 | 0 | 101 | 310 | 32 s | 7,605.2 ms | 362.0 MB |
| blitnoi-3.15t | 1,000 | 30,353 | 0 | 492 | 1,000 | never | 118.8 ms | 694.7 MB |
| blitnoi-3.14+JIT | 1,000 | 9,889 | 0 | 102 | 310 | 32 s | 7,799.4 ms | 417.2 MB |

Every 10 seconds, over the 10 seconds before:

| Seconds | Users | Blitnoï /s | Blitnoï p95 | Blitnoï users waiting | blitnoi-3.15t /s | blitnoi-3.15t p95 | blitnoi-3.15t server CPU | Streamlit users waiting |
|---|---|---|---|---|---|---|---|---|
| 10 | 100 | 31 | 138.0 ms | 2 | 33 | 42.0 ms | 112 % | 102 |
| 20 | 200 | 78 | 245.5 ms | 2 | 81 | 35.9 ms | 182 % | 198 |
| 30 | 300 | 100 | 797.9 ms | 0 | 131 | 43.0 ms | 284 % | 294 |
| 40 | 400 | 100 | 1,770.0 ms | 10 | 180 | 52.2 ms | 322 % | 399 |
| 50 | 500 | 100 | 2,607.0 ms | 20 | 230 | 51.3 ms | 452 % | 499 |
| 60 | 600 | 98 | 3,479.8 ms | 30 | 280 | 58.1 ms | 529 % | 599 |
| 70 | 700 | 99 | 4,335.1 ms | 40 | 328 | 78.3 ms | 624 % | 700 |
| 80 | 800 | 96 | 5,275.8 ms | 50 | 378 | 75.9 ms | 728 % | 800 |
| 90 | 900 | 94 | 6,253.4 ms | 60 | 428 | 95.7 ms | 858 % | 900 |
| 100 | 1,000 | 94 | 7,112.8 ms | 70 | 474 | 115.4 ms | 938 % | 1,000 |
| 110 | 1,000 | 96 | 7,955.2 ms | 0 | 491 | 118.8 ms | 901 % | 1,000 |

Streamlit kept no session open: the first run of each page waited behind
the connections that kept arriving, and the users whose first run had
waited 30 seconds failed. Blitnoï opened a session for every user without a
failure. On CPython 3.13, it runs one script at a time: from 30 seconds on,
it answered 94 to 100 interactions per second, the most its interpreter
runs for this page, and the others waited their turn, past 1 second at p95
after 32 seconds; from 40 seconds on, up to 70 arriving users waited for
their session too, all of them served by the end. On CPython 3.15t, it runs
the scripts of several users at once: its interactions followed the users,
491 per second with 1,000 of them, about as many as they asked, with a p95
under 120 ms, on up to 9.4 cores. Its sessions took 3.8 times more memory
there. With the JIT of 3.14, Blitnoï did as on 3.13: 94 to 100
interactions per second from 30 seconds on, 310 users served, and sessions
1.8 times larger (see [On the interpreter](#on-the-interpreter-311-313-314-and-its-jit)).
The session protocol changes nothing here either: 310 users served,
sessions 1.4 times larger. Locust's processes used at most 150 % of the
800 % they had.

### What these numbers show

- **Load time**: Blitnoï imports 2.6 times faster than Streamlit, 62 ms
  against 160 ms, and takes 1.6 times less memory once imported; its server
  is ready 1.3 times sooner. Blitnoï imports Plotly only once the app does,
  where Streamlit imports it at startup.
- **First visit**: Blitnoï displays every app 2.0 to 5.3 times sooner.
  Streamlit's server takes about 45 ms to answer each HTTP request, even for
  the 6 KiB `index.html`: the browser pays it on the page and on each file of
  the bundle it waits for. Blitnoï answers from memory in under a
  millisecond, and compressed, which the loopback does not show. The
  `elements` app gains least, ×2.0: its page has the most elements for
  the browser to build.
- **Return visit**: once the browser has cached the frontend, both paint at
  about the same moment, and Blitnoï still displays the app 1.2 to 2.0 times
  sooner.
- **Interactions, where the framework's work dominates** (`hello`,
  `report`, `widgets`): Streamlit saturates one core at 34 to 61 runs per
  second, and its latency grows with the number of users, up to 8.9 s at p95
  with 250 users. Blitnoï serves 10 to 282 times more interactions, with a
  p95 latency 34 to 485 times lower, and no errors.
- **Interactions, where the script's work dominates** (`compute`,
  `dataframe`, `charts`, `dashboard`): on CPython 3.13, Blitnoï runs one
  script at a time, in the order users asked (`BLITNOI_MAX_CONCURRENT_RUNS`,
  0 for any number), and lets the next go when a script waits on something
  else. For one user, it serves 3.1 to 5.5 times more interactions than
  Streamlit, with a p95 2.1 to 13 times lower; with 10 to 50 users, 4.0 to
  12.9 times more, with a p95 6.8 to 24 times lower (0.7 s against 14.2 s
  for 50 users of the dashboard).
- **Every element, and a large table** (`elements`, `bigdata`): where the
  libraries do most of a run's work -- Matplotlib drawing a figure, Graphviz,
  pydeck and Altair building their specs, pandas and pyarrow turning 100,000
  rows into 8 to 17 MB of Arrow -- the gap narrows. Blitnoï serves 1.4 to 3.2
  times more interactions, with a p95 1.5 to 4.0 times lower; with 50 users
  of the large table, its server peaks at 1.4 GB against 4.6 GB for
  Streamlit's. With the session protocol, which keeps the table in the
  browser's store, it peaks at 0.84 GB, and serves one user 5.2 times as
  many interactions as Streamlit.
- **Idle sessions**: both frameworks hold 5,000 open sessions without errors,
  and use almost no CPU while they are idle. A Blitnoï session takes 27 to 38
  KiB, against 49 to 57 KiB with Streamlit (1.3 to 1.8 times less). Blitnoï
  opens 1,600 to 4,300 sessions per second however many are open already;
  Streamlit opens 56 per second with 100 sessions open and 5 per second
  with 5,000. With 5,000 idle sessions, one more user's interaction takes
  0.7 ms with Blitnoï and 304 ms with Streamlit.
- **Static files**: Blitnoï answers 7.1 to 109 times more requests per
  second, with 45 to 541 times less server CPU per request, compressed with
  Brotli. Blitnoï's numbers are lower bounds: the client processes saturate
  their cores before its server does.
- **Ramp-up**: with 10 more users each second on the page of every widget,
  up to 1,000, Streamlit serves 19 users and keeps no session open. Blitnoï
  keeps all 1,000 sessions without a failure: on CPython 3.13, it serves 310
  users before its latency passes 1 second, 16 times Streamlit's; on
  free-threaded CPython 3.15t, it serves all 1,000 with a p95 under 120 ms,
  3.2 times as many as on 3.13, and 3.1 times its interactions. The JIT of
  3.14 gains nothing: 310 users served.
- **Memory under load**: in the light apps, Blitnoï's peak memory is 101 to
  117 MB, against 72 to 106 MB for Streamlit; it includes the 23 MB frontend
  bundle Blitnoï keeps in memory. With 50 users of the apps that build data,
  it is 1.1 to 3.2 times lower than Streamlit's (241 MB against 359 MB for
  `dataframe`, 1.4 GB against 4.6 GB for `bigdata`); with 50 users of
  `compute`, 105 MB against 99 MB.
- **Since the measurements of 2026-09-23**: Blitnoï went from 0.7.1 to
  0.18.10, and Streamlit moved up two releases. With 10 users or more, most of
  Blitnoï's interaction rates moved by less than 10 %; `hello` went from
  3,281 to 1,892 reruns per second with 10 users but from 7,438 to 10,126
  with 100 and from 11,427 to 12,944 with 250, `report` from 837 to 716
  with 10, and `bigdata` from 23.1 to 25.8 with 50. A single user, who makes 3 to 5 interactions, moved both ways:
  `compute` from 57 to 102 per second, `report` from 151 to 201, `hello`
  from 423 to 281, `widgets` from 370 to 275, `dataframe` from 138 to 111.
  Blitnoï's server, once ready, went from 70.2 to 78.3 MB, and its peak in
  the light apps from 75–87 to 101–117 MB; with 5,000 idle sessions, from
  233 to 288 MB, 32.4 KiB per session against 38.3. Both servers took
  longer to be ready: Streamlit's 429 ms against 280, Blitnoï's 319 ms
  against 173. Streamlit served 19 users in the ramp-up against 15, and
  Blitnoï on CPython 3.13 310 against 320.

## Limits

- The benchmark clients run on the same machine as the servers and share its
  CPU. Under heavy load, the Python clients may themselves become the
  bottleneck: check the client CPU columns of `bench_assets.py` and
  `bench_ramp.py`, and read Blitnoï's highest throughputs as lower bounds.
- The results describe one machine. Compare runs made on the same machine,
  and always report its description, which is stored with the results.
- The interactions move one slider. Clicks, text entry, file uploads, chat
  messages, fragments and multipage navigation are not measured yet.
- Streamlit keeps disconnected sessions for a while, so that browsers can
  reconnect. Its memory can therefore grow from one load level to the next.

## Dataframe pagination and widget options

Run `.venv/bin/python bench/bench_dataframe_memory.py` to measure a numeric
200,000-row, 32-column frame, with 1,000-row pages. Input construction and
imports are excluded; timings are medians of seven samples. Cache memory
uses Arrow's allocator, while the options conversion peak uses a separate
tracemalloc run. These are incremental allocations, not process RSS.

Measured locally on 2026-09-23, CPython 3.13, pandas 3.0.5, PyArrow 25.0.1:

| Operation | Before | After |
|---|---:|---:|
| First sorted page | 21.679 ms | 13.020 ms |
| Subsequent sorted page | 0.009 ms | 0.176 ms |
| Retained sort cache | 48.828 MiB | 1.526 MiB |
| Dataframe to widget options | 7.610 ms | 1.305 ms |
| Options conversion peak | 56.462 MiB | 6.106 MiB |

Pagination retained the sort permutation for a while and gathered only the
requested rows, the figures above. It retains a sorted copy of every column
again, as Streamlit does, back to 22.0 ms, 0.009 ms and 48.8 MiB: Arrow's IPC
writer pads a slice's string data with the bytes that follow it, so a
gathered page did not send Streamlit's bytes
(`test_lazy_dataframes_match_streamlit`).

Widget options read the first column without copying the whole frame or
duplicating the resulting list. These microbenchmarks do not measure
application-wide latency or browser rendering.

The same benchmark also measures materializing a pandas range index for an
Arrow table before lazy pagination. On the same environment, eliminating the
round trip of all data columns through pandas reduced this step from 6.266 ms
to 0.409 ms (medians of seven samples). Additional retained Arrow allocations
fell from 48.828 MiB to zero: the original column buffers are shared. This is
not allocation-free: the new index uses a NumPy buffer, and tracemalloc reports
1.564 MiB of Python/NumPy peak allocations after the change. Neither memory
figure is process RSS.

A single range index is reconstructed through an empty column selection, so
Arrow still handles stale range metadata on sliced tables. Column types,
custom metadata and original buffers are retained; unusual metadata with
multiple index descriptors keeps the general conversion path.

## Native Styler buffers

Run `.venv/bin/python bench/bench_styler_buffers.py` after rebuilding the
extension in release mode. It isolates construction and cache copies of
native table deltas containing the same 2 MiB formatted-values payload,
retaining 32 deltas per sample. It excludes pandas styling and wire encoding;
the bytes need not be parsed as Arrow by these operations.

On 2026-09-23, CPython 3.13, medians of seven samples:

| Operation | Before | After |
|---|---:|---:|
| Construct a styled delta | 481.051 µs | 0.252 µs |
| Copy a styled delta | 484.930 µs | 0.121 µs |
| RSS growth for 32 constructed deltas | 64.125 MiB | 0.000 MiB |
| RSS growth for 32 copied deltas | 63.938 MiB | 0.000 MiB |

Styler display values now use the same shared, immutable Python buffer as
ordinary Arrow data. Cloning the protobuf shares that buffer instead of
copying its contents. This does not eliminate the small allocations for delta
metadata, nor the serialization needed to send or pickle the delta. RSS uses
Linux `/proc/self/statm` and includes allocator effects; zero measured growth
is not a claim of zero allocations. Application-wide speedups depend on the
cost of formatting and sending the table, which this benchmark excludes.

## Native custom-component buffers

Run `.venv/bin/python bench/bench_component_buffers.py` on Linux after a
release rebuild. As with the Styler benchmark above, it retains 32 native
deltas per sample and reports the median of seven construction/copy samples.
The binary case has one 2 MiB buffer; the Arrow case puts that same buffer in
four fields (data, index, columns and Styler display values). This isolates
native buffer handling, excluding Arrow serialization, Python component
argument preparation and network encoding.

Measured on 2026-09-23 with CPython 3.13:

| Operation | Before | After |
|---|---:|---:|
| Construct binary component delta | 484.507 µs | 0.336 µs |
| Copy binary component delta | 486.748 µs | 0.174 µs |
| Construct Arrow component delta, four buffers | 2033.588 µs | 0.527 µs |
| Copy Arrow component delta, four buffers | 2060.687 µs | 0.180 µs |
| RSS growth, 32 binary deltas constructed | 64.125 MiB | 0.000 MiB |
| RSS growth, 32 binary deltas copied | 63.938 MiB | 0.062 MiB |
| RSS growth, 32 Arrow deltas constructed or copied | 255.879 MiB | 0.000 MiB |

Component arguments now retain immutable Python buffers and share them
across native delta copies. Protobuf field numbers and wire types are
unchanged. Small metadata allocations remain; RSS includes allocator effects,
so a zero reading does not imply zero allocations. Distinct input buffers
still occupy their own memory; the optimization removes subsequent copies.

The benchmark also covers `components.v2` binary payloads, which now share
the Python buffer just like its Arrow and mixed-data variants. With the same
2 MiB payload, 32 retained deltas and seven samples on CPython 3.13:

| v2 binary operation | Before | After |
|---|---:|---:|
| Construct delta | 481.636 µs | 0.728 µs |
| Copy delta | 497.109 µs | 0.128 µs |
| RSS growth, 32 constructed deltas | 64.125 MiB | 0.000 MiB |
| RSS growth, 32 copied deltas | 63.938 MiB | 0.062 MiB |

The same measurement limits apply: these figures isolate native buffer
handling, not the complete component call or browser rendering. Tests cover
buffer ownership and release, cached copies, pickle round trips, the binary,
Arrow, mixed and JSON variants, and absent versus explicitly empty payloads.

## Multiselect duplicate labels

Run `.venv/bin/python bench/bench_multiselect_labels.py`. The benchmark calls
the deserializer registered by a real multiselect widget, selecting the last
half of its options. The duplicate case appends a second copy of the first
label: previously, even one duplicate made every selected label scan the
whole options list. Construction, protobuf encoding and transport are excluded.

On 2026-09-23 with CPython 3.13, medians of seven samples:

| Options / selected | Duplicate label | Before | After |
|---|---|---:|---:|
| 100 / 50 | Yes | 0.023 ms | 0.001 ms |
| 1,000 / 500 | Yes | 1.859 ms | 0.013 ms |
| 10,000 / 5,000 | Yes | 184.444 ms | 0.158 ms |
| 10,000 / 5,000 | No | 0.191 ms | 0.161 ms |

Multiselect now adjusts the existing label dictionary in place to keep the
first occurrence of each label, then uses it for all selections. Duplicate
labels add one linear pass at widget construction, instead of a full scan
per selected item during decoding; no additional dictionary is retained.
Explicit defaults, selection order and new-option handling are preserved.
Other selection widgets retain their existing last-occurrence behavior.

## Cache-key byte arguments

Run `.venv/bin/python bench/bench_cache_bytes.py`. Each hash uses a fresh
cache hasher but reuses its input buffer, so Python may have cached the
buffer's own hash already. Input construction is excluded; time is the median
of seven batches, and peak Python allocations are measured separately with
tracemalloc. These measurements isolate key hashing, not cache storage or
result deserialization.

Measured on 2026-09-23 with CPython 3.13:

| Byte argument | Time before | Time after | Peak before | Peak after |
|---|---:|---:|---:|---:|
| 32 bytes | 1.461 µs | 0.559 µs | 0.0016 MiB | 0.0009 MiB |
| 1 MiB | 810.379 µs | 789.663 µs | 1.0013 MiB | 0.0009 MiB |
| 16 MiB | 13.549 ms | 12.667 ms | 16.0015 MiB | 0.0009 MiB |

For exact immutable `bytes`, the type prefix and original buffer now feed the
hasher separately. This produces the same byte sequence as concatenating
`b"bytes:"` with the payload, without copying or memoizing a second payload.
Byte subclasses and mutable buffers retain their general conversion path.
Tests compare digests against the previous concatenating implementation,
including nested collections, cycles, NumPy/pandas and custom hash functions.

## Image-annotator identity hashing

Run `.venv/bin/python bench/bench_image_hash.py`. It hashes 3840 × 2160 RGB
images before rendering, excluding input construction, image encoding and
transport. Time is the median of seven samples; Python allocation peaks use
separate tracemalloc runs. The BMP case reads a warm filesystem cache.

Measured on 2026-09-23 with CPython 3.13:

| Input | Time before | Time after | Peak before | Peak after |
|---|---:|---:|---:|---:|
| Contiguous NumPy | 22.629 ms | 9.713 ms | 47.461 MiB | 0.001 MiB |
| NumPy, reversed columns | 43.364 ms | 30.838 ms | 47.461 MiB | 23.731 MiB |
| PIL | 31.797 ms | 14.429 ms | 47.512 MiB | 47.512 MiB |
| BMP file | 12.575 ms | 11.441 ms | 23.736 MiB | 1.006 MiB |

Exact contiguous NumPy arrays feed their buffer directly into SHA-256.
Other arrays retain C-order `tobytes()` conversion, and PIL retains its pixel
conversion; their shape/size and dtype/mode prefix is now hashed separately.
PIL's own conversion still determines the allocation peak. Files are read
through a reusable 1 MiB buffer. Existing image identities are preserved,
including subclasses with custom conversions, so this change does not reset
annotations. These figures measure identity hashing alone, not the complete
annotation widget or browser rendering.

## Cache-key array arguments

Run `.venv/bin/python bench/bench_cache_arrays.py` to measure array hashing
with fresh hashers and prebuilt inputs. Times are medians of seven batches of
five hashes, and peaks come from separate tracemalloc runs. The existing
sampling thresholds remain in effect.

Measured on 2026-09-23 with CPython 3.13:

| Input | Time before | Time after | Peak before | Peak after |
|---|---:|---:|---:|---:|
| Contiguous float64 NumPy, 400k values | 2.514 ms | 2.438 ms | 3.0547 MiB | 0.0036 MiB |
| Transposed NumPy, 400k values | 2.682 ms | 2.716 ms | 3.0548 MiB | 3.0548 MiB |
| Sampled NumPy, 1M values | 1.101 ms | 1.062 ms | 1.5347 MiB | 1.5347 MiB |
| pandas Series, 40k values | 0.478 ms | 0.478 ms | 1.2250 MiB | 1.2250 MiB |

The main measured benefit is avoiding the full `tobytes()` allocation for
contiguous NumPy inputs. The cache hasher feeds their buffer with the same
`bytes:` prefix as before; it also uses this path for pandas' intermediate
uint64 hashes, although their creation still dominates the peak. Transposed
arrays retain their C-order copy, and sampling itself still allocates. The
small timing differences outside the contiguous case should not be read as
significant improvements or regressions. Tests compare keys with the previous
conversion across dtypes, layouts, sampling and custom hash functions.

## Snapshot protobuf assembly

Run `.venv/bin/python bench/bench_snapshot_buffers.py` on Linux. Each case
uses a fresh process, with messages constructed before measurement. Time is
the median of seven warm snapshots; memory is the increase in peak process
RSS during the first snapshot after constructing its input. This measures
snapshot protobuf preparation and resource scanning, excluding HTML packaging,
compression and browser rendering. Peak RSS includes allocator effects and
is not an exact allocation count.

Measured on 2026-09-23 with CPython 3.13:

| Payload | Time before | Time after | Peak RSS growth before | After |
|---|---:|---:|---:|---:|
| One 16 MiB message | 28.982 ms | 18.190 ms | 47.914 MiB | 31.992 MiB |
| Sixteen 1 MiB messages | 25.570 ms | 23.858 ms | 50.711 MiB | 46.852 MiB |

Snapshot messages are now copied directly into their final protobuf list and
modified there. Previously each temporary message was deep-copied a second
time by `append`, duplicating large Arrow payloads. Source messages remain
unchanged; filtering, order, component replacements and browser-storage
warnings retain their existing behavior.

## JavaScript loading for single-file HTML exports

Run `.venv/bin/python bench/bench_html_modules.py`. A short Markdown page is
exported with the real frontend bundle. Inputs/imports are excluded, timing
is the median of five warm exports, and tracemalloc and JavaScript read
counting use separate runs. Unlike the protobuf benchmark above, this includes
HTML packaging and compression.

Measured on 2026-09-23 with CPython 3.13:

| Measurement | Before | After |
|---|---:|---:|
| Export time | 335.510 ms | 320.149 ms |
| Peak Python allocations | 115.536 MiB | 82.068 MiB |
| JavaScript files read | 309 | 213 |
| JavaScript bytes read | 18.791 MiB | 7.462 MiB |

Modules are now read while traversing dependencies, and only if the page
needs them. Each selected module is read once per export and reused when
rewriting imports. The cache is local to that export, so changes to the
frontend are visible on the next one. The example HTML was byte-for-byte
identical before and after (SHA-256
`d737dd2f0dfa4147c17dd0d89eb1c3b7f1784267e1dabdcf353e3950bb8f4ff5`).
Gains depend on the modules the page needs; pages using all chart families
will exclude fewer files. Peak Python allocations are not process RSS.

## Object download streaming

Run `cargo bench -p blitnoi-server --bench object_stream`. The benchmark
compares the previous sequential 4 MiB range reads with a continuous range
stream against a local S3-compatible HTTP fixture. It transfers 32 MiB,
adds 20 ms before each response, verifies every byte and the GET count,
and reports the median of five transfers per implementation.

Measured on 2026-09-23 with the release profile:

| Read strategy | Median transfer | GET requests |
|---|---:|---:|
| Sequential 4 MiB ranges | 237.126 ms | 8 |
| Continuous stream | 37.876 ms | 1 |

The media endpoint now forwards storage chunks as the HTTP consumer requests
them, without collecting each 4 MiB block before sending it. Partial ranges,
empty bodies and errors on truncated objects remain covered by tests.
The benchmark isolates storage reads: it excludes the media endpoint's
metadata request, browser rendering and public-network variability. This
6.3× improvement is specific to the simulated latency and object size;
production gains depend on storage latency, bandwidth and consumer speed.

## Disk-backed HTTP downloads

Run `cargo bench -p blitnoi-server --bench file_download`. A real loopback
HTTP server serves a 32 MiB disk file to one or eight concurrent clients.
The OS file cache is warm. The benchmark retains the previous buffered
reader at a comparison endpoint and alternates old/new order within the
same process. Four warmup batches precede five measured batches of ten
transfer groups per method; results are median elapsed time per group.
Every response's status, length and content are checked.

Measured on 2026-09-23 with the release profile:

| Concurrent downloads | Buffered reader | Direct response buffer | Time reduction |
|---|---:|---:|---:|
| 1 | 21.773 ms | 19.707 ms | 9.5% |
| 8 | 62.946 ms | 55.482 ms | 11.9% |

Disk reads now fill the response buffer on a blocking worker, avoiding the
copy from Tokio's internal file buffer. Opening and seeking share the first
read's worker task. Reads remain capped at 1 MiB and follow HTTP demand;
a slow client does not occupy a worker between chunks. Tests cover ranges
across chunk boundaries, empty files, missing files and truncation during
transfer. These figures include client allocation and content verification;
results on cold disks and bandwidth-limited networks may differ. Separate
process measurements were more variable for one client, so the table uses
the alternating in-process comparison.

## Python buffers in storage writes

Run `.venv/bin/python bench/bench_storage_buffers.py` on Linux after a
release rebuild. Each case runs in a fresh process and writes the same
prebuilt 4 MiB immutable Python buffer to 16 objects in `memory://`.
Timing is the median of seven batches, excluding input construction,
verification and deletion. RSS growth is measured with the first 16
objects retained, after initializing the runtime and backend.

Measured on 2026-09-23 with CPython 3.13:

| Operation | Before | After | RSS growth before | After |
|---|---:|---:|---:|---:|
| Whole-object write | 1015.721 µs | 1.006 µs | 64.062 MiB | 0.000 MiB |
| Writer write + close | 1004.918 µs | 3.722 µs | 64.188 MiB | 0.125 MiB |

Both native write methods now retain immutable Python bytes through shared
ownership instead of copying their contents into a Rust vector. Mutable
buffers and other sequences keep their existing snapshot conversion. The
store can retain the buffer beyond the call, including until a multipart
writer commits or aborts. Tests cover ownership and release, temporary
inputs, replacement, deletion, errors, mutable inputs and disk writes.

The large gains here come from removing copies in an in-memory backend:
there is no network or disk transfer in this benchmark. Distinct input
buffers still occupy their own memory, and backend processing may require
additional copies. RSS includes allocator effects; zero measured growth
does not mean zero allocations.

## Object-cache buffers

Run `.venv/bin/python bench/bench_object_cache_buffers.py` on Linux after a
release rebuild. The native object-cache operations use a `memory://`
backend to isolate buffer handling from network transfers, signatures and
pickling. Each case runs in a fresh process, with inputs constructed before
measurement. Times are medians of seven batches: 16 writes or eight reads.

Measured on 2026-09-23 with CPython 3.13:

| Operation | Before | After |
|---|---:|---:|
| Write a 4 MiB entry | 999.362 µs | 3.227 µs |
| Read a 16 MiB entry | 9.293 ms | 0.708 ms |
| RSS growth, 16 writes of the same buffer | 64.191 MiB | 0.125 MiB |
| Peak RSS growth during the first 16 MiB read | 32.250 MiB | 16.215 MiB |

The Python binding now passes an owned immutable buffer to the object
cache. Rust callers can still pass borrowed slices, which remain snapshots.
Fetched entries retain shared bytes instead of making a vector copy before
copying into Python bytes. Contiguous storage buffers and Rust fetch clones
share their contents; fragmented buffers still require assembly. Python
reads continue to return independent `bytes` values.

The write memory case deliberately reuses one input across 16 entries;
distinct input buffers still consume their own memory. Read memory is the
increase in process peak RSS during the first fetch, after storing its
input. Both RSS measures include allocator effects. These results do not
predict end-to-end S3 latency; the S3 integration tests verify expiration,
entry limits, invalidation and concurrent clears separately.

## Sparsified multi-level table labels

Run `.venv/bin/python bench/bench_sparsify_labels.py`. It measures CSS
preparation for `st.table(..., sparsify=True)` with three-level indexes.
Each sample starts from a fresh MultiIndex, excluding input construction,
pandas styling, Arrow serialization and browser rendering. Times are medians
of seven samples; peak Python/NumPy allocations are measured separately
with tracemalloc, and are not process RSS.

Measured on 2026-09-23 with CPython 3.13 and pandas 3.0.5:

| Labels | Time before | Time after | Peak before | Peak after |
|---|---:|---:|---:|---:|
| 50,000 rows with repeated groups | 71.494 ms | 45.367 ms | 36.270 MiB | 29.125 MiB |
| 50,000 rows without repeated outer labels | 35.972 ms | 0.073 ms | 12.920 MiB | 0.097 MiB |
| 2,000 columns with repeated groups | 2.306 ms | 1.349 ms | 1.743 MiB | 1.548 MiB |

Group detection now compares adjacent MultiIndex codes in compact NumPy
boolean arrays, without constructing Python tuples for the whole index or
one boolean list per position. An axis with no repeats returns immediately;
other axes generate selectors only where a label repeats or starts a group.
Unusual indexes with duplicate or missing level entries retain comparisons
of their actual labels. The innermost level remains visible.

The benchmark's CSS is byte-for-byte identical before and after, as are
400 additional comparisons over randomly generated row/column indexes and
visibility settings. Tests cover missing labels, categories, dates, periods,
tuple labels, empty indexes and unsorted groups. Large grouped tables still
allocate their CSS strings; the figures measure this preparation step, not
the complete table command or browser display.

## Bulk data-editor edits

Run `.venv/bin/python bench/bench_data_editor_edits.py`. It compares the
former scalar assignment loop with the current edit application on a
100,000-row dataframe containing int64, float64 and boolean columns. Each
sample edits a fresh copy; input construction and copying are excluded.
Times are medians of seven samples, with values and dtypes checked against
the scalar result after every sample.

Measured on 2026-09-26 with CPython 3.13, pandas 3.0.5 and NumPy 2.5.3:

| Edited rows × 3 columns | Before | After | Speedup |
|---|---:|---:|---:|
| 1 | 0.039 ms | 0.039 ms | 1.0× |
| 32 | 0.439 ms | 0.232 ms | 1.9× |
| 1,000 | 13.328 ms | 0.705 ms | 18.9× |
| 10,000 | 129.061 ms | 5.126 ms | 25.2× |

Numeric pastes of at least 32 rows group assignments by column, reducing
pandas writes from one per edited cell to one per edited column. Validation
still visits each edited cell and temporary lists use memory proportional
to the edits. Native NumPy integer, float64 and boolean columns use this
path when the values fit without changing their types. Conversions, nullable
columns, index edits and invalid inputs retain scalar assignment and its
error behavior; deletions and additions still follow the edits.

Differential tests cover sparse pastes, integer limits, duplicate row
positions, missing values, errors and copy-on-write. A server integration
test compares a bulk paste, deletion and addition with Streamlit, including
the returned data and protobuf messages. These gains concern edit
application only, excluding Arrow encoding, transport and browser rendering.

## Upload filename collisions

Run `cargo bench -p blitnoi-server --bench upload_names`. The benchmark places
preloaded one-byte uploads, including name selection and the write, in an
OpenDAL memory store or the temporary filesystem. File construction, content
verification and cleanup are outside the timer. Each result is the median
of five fresh batches. Run the same benchmark source against both versions;
the baseline below uses the upload implementation at `eefedf0`.

Measured on 2026-09-27, with release builds on Linux; `/tmp` is tmpfs:

| Destination | Files | Names | Before | After |
|---|---:|---|---:|---:|
| Memory store | 100 | Identical | 1.165 ms | 0.954 ms |
| Memory store | 1,000 | Identical | 330.393 ms | 78.314 ms |
| Memory store | 1,000 | Distinct | 11.116 ms | 11.102 ms |
| Temporary filesystem | 100 | Identical | 7.358 ms | 2.144 ms |
| Temporary filesystem | 1,000 | Identical | 6,851.121 ms | 163.247 ms |
| Temporary filesystem | 1,000 | Distinct | 27.607 ms | 26.609 ms |

After the first collision, an index of borrowed paths replaces the full
file scan for every numbered candidate. For a batch of identical names,
this reduces expected name-selection work from cubic to quadratic in the
batch size. The temporary index needs linear space and is dropped before
the write. Distinct names keep their existing path without building an
index; their small timing differences should not be read as an improvement.

The first available suffix is still chosen, including gaps left by removed
files. Root and folder isolation, in-flight reservations and checks for
untracked filesystem entries are preserved. Rust tests cover these cases,
unusual filenames, replacements and concurrent placements.

The measured gains of 4.2× and 42× for 1,000 colliding names isolate server
placement of tiny files. The benchmark measures neither browser upload
time, physical disk throughput nor remote object-store latency.

## Bulk data-editor row additions

Run `.venv/bin/python bench/bench_data_editor_additions.py`. It compares the
preserved scalar fallback with batching, adding complete rows to int64,
float64 and boolean columns. Each sample starts from a fresh dataframe copy;
input construction and copying are excluded. Times are medians of seven
samples, with the complete result checked against scalar addition each time.

Measured on 2026-09-27 with CPython 3.13, pandas 3.0.5 and NumPy 2.5.3:

| Existing rows | Added rows × 3 columns | Before | After | Speedup |
|---:|---:|---:|---:|---:|
| 1,000 | 1 | 0.424 ms | 0.425 ms | 1.0× |
| 1,000 | 32 | 12.556 ms | 0.876 ms | 14.3× |
| 1,000 | 1,000 | 325.245 ms | 1.440 ms | 225.8× |
| 100,000 | 1 | 0.561 ms | 0.551 ms | 1.0× |
| 100,000 | 32 | 18.088 ms | 1.121 ms | 16.1× |
| 100,000 | 1,000 | 585.582 ms | 1.840 ms | 318.2× |

For at least 32 complete numeric rows on a nonempty RangeIndex dataframe,
the editor validates and builds the new rows separately, appends one row
through pandas' scalar path, then concatenates the remainder once. This
preserves pandas' index inference while replacing repeated copies of a
growing dataframe with work linear in the initial and added data. It reuses
the bulk-edit validation; values requiring conversions, nullable columns,
partial rows and other indexes retain the scalar path and its error behavior.

Differential tests check values, dtypes, index classes, names, attributes,
descending indexes, integer limits, errors and copy-on-write on pandas
2.3.3 and 3.0.5. Server tests compare the resulting data and protobufs with
Streamlit after bulk edits and additions. These figures measure row addition
only, excluding serialization, transport and browser rendering; they do not
predict the same speedup for the complete application.

## Wide-chart column lookup

Run `.venv/bin/python bench/bench_chart_columns.py --baseline 9298b57`.
The script loads the baseline `_melt_fast` function from that revision and
compares it with the current function using the same dependencies and other
chart code. Dataframes are prebuilt; both implementations are warmed, then
seven samples alternate their execution order. Every result is compared
for identical values, column order and dtypes.

Measured on 2026-09-27 with CPython 3.13, pandas 3.0.5 and NumPy 2.5.3,
with 20 rows per input dataframe:

| Columns | Melt before | Melt after | Preparation before | Preparation after |
|---:|---:|---:|---:|---:|
| 3 | 0.104 ms | 0.104 ms | 0.133 ms | 0.134 ms |
| 100 | 0.165 ms | 0.142 ms | 0.298 ms | 0.280 ms |
| 1,000 | 3.177 ms | 0.433 ms | 4.153 ms | 1.476 ms |
| 5,000 | 62.577 ms | 2.944 ms | 65.937 ms | 7.497 ms |

Melting a wide dataframe previously searched the entire column-name list
for each series. One dictionary now indexes the existing arrays, reducing
column lookup from quadratic to linear work. It uses temporary memory
proportional to the column count and keeps references to the arrays; it
does not copy their contents. The first occurrence of a duplicate name
continues to win, and unsupported value dtypes retain the pandas fallback.

At 5,000 columns, melting improves 21.3× and complete dataframe preparation
8.8×. The latter includes selection, aliases and index preparation, but
excludes Altair spec construction, Arrow serialization, transport and
browser rendering. Narrow-chart timings are unchanged within measurement
noise. Tests cover wide and reordered selections, duplicate requests,
field aliases, mixed numeric types, empty frames and extension-type
identifiers on pandas 2.3.3 and 3.0.5, plus server parity with Streamlit.

## Sparse groups in table-label CSS

Run `.venv/bin/python bench/bench_sparsify_labels.py` to measure CSS generation
for densely grouped, unique and sparsely repeated MultiIndex labels. The
benchmark reports medians of seven samples, a separate tracemalloc peak and
a CSS digest. Each sample starts with a fresh index; input construction is
excluded. To compare with revision `244bf44`, use the expanded benchmark on
both versions: the old benchmark did not include sparsely repeated groups.

The following comparison loads `rules` from `244bf44` alongside the current
function. It uses the benchmark's inputs, one warm-up and ten samples with
alternating execution order, and checks byte-identical CSS for every pair.
Measured on 2026-09-27 with CPython 3.13, pandas 3.0.5 and NumPy 2.5.3:

| Labels | Repetition | Before | After | Speedup |
|---|---|---:|---:|---:|
| 50,000 rows | Dense groups | 65.059 ms | 65.116 ms | 1.0× |
| 50,000 rows | None | 0.131 ms | 0.153 ms | 0.9× |
| 50,000 rows | One repeated pair | 17.302 ms | 0.192 ms | 90.3× |
| 50,000 rows | 1% repeated labels | 18.001 ms | 1.397 ms | 12.9× |
| 50,000 rows | 25% repeated labels | 36.918 ms | 32.659 ms | 1.1× |
| 2,000 columns | Dense groups | 2.024 ms | 2.059 ms | 1.0× |
| 2,000 columns | One repeated pair | 0.721 ms | 0.049 ms | 14.8× |

A vectorized mask selects repeated outer labels and their predecessors,
which may start a group. Only these positions need Python-level CSS work:
any hidden inner label necessarily has a hidden outer label. Selecting
positions in ascending order preserves the exact selector order. If more
than half the positions need processing, the existing range traversal is
retained; unique labels still return without building a candidate mask.

Mask construction remains linear in the axis length. Sparse groups add a
temporary boolean mask and candidate indices, trading small allocations
for fewer Python iterations. For a single pair among 50,000 rows, peak
Python/NumPy allocation rises from 0.097 to 0.145 MiB; dense groups remain
at 29.125 MiB and unique rows at 0.097 MiB. Dense and unique timings show
no speedup; the small absolute overhead is included above.

Tests compare complete CSS across group densities, boundaries, missing and
noncanonical labels, visibility settings and index depths on pandas 2.3.3
and 3.0.5. Browser tests verify labels, borders and unchanged cell contents.
These measurements exclude pandas styling, Arrow serialization, transport
and browser rendering, so the speedups apply to CSS generation only.

## Interaction latency

`ui_latency.py` measures a button, dataframe selection and a page of 200
static texts in Chromium. Use the release extension and installed Playwright:

```sh
.venv/bin/python bench/ui_latency.py --output /tmp/ui-latency.json
```

The JSON retains raw samples and p50/p95/p99 from pointerdown to click,
WebSocket send/receive, result DOM mutation and a two-animation-frame proxy.
The proxy is not a physical display timestamp. Three warm-up interactions
are excluded; `--samples`, `--cases` and `--cpu-rate` allow longer runs,
other page sizes and CPU throttling. Compare sequential runs on an idle
machine. See the latency review for measured
results, limitations and the twelve implementation commits.

## Waking an app

`bench_wake.py` measures what a supervisor that puts idle apps to sleep
makes the next viewer wait for: from `blitnoi run` to the app's last element
in headless Chrome, the gateway's wait for the health check included
([gateway contract](../docs/specs/gateway_contract.md), §6). The app is
`charts`, which imports Altair, NumPy, pandas and Plotly. Three variants
alternate on one port:

- `today`: `blitnoi run` as it is;
- `before`: the libraries imported before the server listens;
- `overlap`: a thread that imports them while the server starts and the
  browser loads the page.

```bash
.venv/bin/python bench/bench_wake.py --runs 15 --output bench/results/wake.json
```

Measured on 2026-10-06, i7-14700F, 15 samples per variant and mode, the
libraries' files in the page cache:

| Variant | Health check, median | App displayed, cold, median (min) | App displayed, warm, median (min) |
|---|---|---|---|
| `today` | 0.30 s | 0.86 s (0.80) | 0.88 s (0.81) |
| `before` | 0.59 s | 0.83 s (0.79) | 0.86 s (0.79) |
| `overlap` | 0.31 s | 0.81 s (0.76) | 0.80 s (0.73) |

The imports take about 0.3 s, as `before`'s later health check shows, and
the page on the loopback interface loads in about 0.2 s: the overlap hides
50 to 80 ms of a wait under 0.9 s, 6 to 9 %. The specification asked for
half a second or a fifth before shipping `blitnoi.server.preload`; it was
not shipped (D-2).
