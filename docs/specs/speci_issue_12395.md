# Functional specification: cross-filtering between charts and dataframes

| | |
|---|---|
| Source request | [streamlit/streamlit#12395](https://github.com/streamlit/streamlit/issues/12395), "Easier cross-filtering between charts/dataframes" |
| Related requests | [#12396](https://github.com/streamlit/streamlit/issues/12396) (`st.filter_bar`), [#6272](https://github.com/streamlit/streamlit/issues/6272) (filter columns in `st.data_editor` via the UI), [#1879](https://github.com/streamlit/streamlit/issues/1879) (filter functionality in dataframes), [#455](https://github.com/streamlit/streamlit/issues/455) (input from charts and tables, 283 👍, delivered as selections), [#8784](https://github.com/streamlit/streamlit/issues/8784) (selections for built-in charts), the [Solara cross-filter API](https://solara.dev/api/cross_filter_dataframe) |
| Status | **Delivered on 2026-09-17** ([Extensions](../extensions/cross-filtering.md)): `bn.ext.cross_filter`, the views of FR-1 to FR-3, the selections of FR-4 and FR-5, `cf.widget`, the report, lazy push-down, `scope` and the query parameters. Two points the specification leaves open are settled in §4.2 and §4.3 below: what a row selection is mapped against, and what clearing a chart can do |
| Date | 2026-09-17 |
| Baseline | Streamlit 1.69.0 |
| Written against | The Streamlit release of that date, and Blitnoï at `3ad3b3c` |
| Policy | [Blitnoï extensions policy](extensions_policy.md) |
| Builds on | Nothing. Selections, lazy dataframes and `st.session_state` are all it needs |

---

## 1. Summary

Streamlit delivered #455 — charts and tables that return what the user
selected — and stopped there. Turning selections into a BI dashboard, where
clicking a bar filters every other view, is left to the app, and jrieke
opened #12395 to say that it is harder than it should be, for two reasons he
names: the app has to parse each selection and filter each other view by
hand, and "it's not easy to update a visualization that is *above* the one
where data was selected, due to Streamlit's rerun model".

The second reason is the interesting one, because it is not true, and the
belief that it is true is what makes people write the awkward version. A
selection made in the previous run is in `st.session_state` **before the
current run begins**. A view drawn at the top of the script can therefore be
filtered by a selection made at the bottom — as long as something knows,
before the first element is drawn, which views exist and what each of them
filters.

Solara has that something: a cross-filter context that every view registers
with, so that each view shows the data filtered by all the *other* views,
and `CrossFilterReport` states how much is left.

Blitnoï adds **`bn.ext.cross_filter`**, the same idea in Streamlit's grammar:

```python
import blitnoi as bn

cf = bn.ext.cross_filter(sales, key="sales")
cf.view("by_region", column="region")
cf.view("orders", column="order_id")

bn.plotly_chart(bar(cf.data("by_region")), on_select="rerun", key="by_region")
bn.dataframe(cf.data("orders"), on_select="rerun", key="orders")
bn.caption(cf.report())
```

Each view shows everything except its own filtering, all views agree, a
click in any of them updates every other one, further clicks drill down, and
`cf.filtered` is the frame every metric and download should use. On a lazy
dataframe (polars, DuckDB, Ibis), the filters are pushed into the source
rather than materialized.

It is pure Python over what Blitnoï already sends: Tier 0, no frontend work.

---

## 2. Understanding the need

### 2.1 Demand signals

Counted on 2026-09-17.

- **#12395**, opened 2025-09-01 by jrieke, 8 👍, labelled for
  `st.dataframe`, `charts`, `st.altair_chart`, `st.vega_lite_chart`,
  `st.plotly_chart` and `st.pydeck_chart`: "In BI dashboards, you often want
  to cross-filter between charts and/or dataframes. Building this in
  Streamlit via chart/dataframe selections isn't very straightforward."
  Its two examples are one chart and one dataframe filtering each other, and
  "a dashboard with multiple charts … Ideally, this should also support then
  selecting data in a 2nd or 3rd chart to further drill down". Its two
  obstacles are quoted in §1. No maintainer has replied beyond the voting
  bot.
- **#455**, tvst, 2019, **283 👍**, 116 comments, closed 2024-05-14 by the
  selections that `on_select` gives. It is the proof that the demand behind
  #12395 is not small: cross-filtering is what people wanted selections
  *for*.
- **#12396**, `st.filter_bar`, lukasmasuch, 2025-09-01, 27 👍, opened the
  same day as #12395: a widget that reads a dataframe's schema and offers a
  filter per column. It asks explicitly that "if an unevaluated dataframe is
  passed on, only apply the filter to the unevaluated object without loading
  the data to memory". It is the *widget* half of the same subject; #12395
  is the *coordination* half.
- **#6272** (66 👍, 19 comments) and **#1879** (33 👍, from 2020) ask for
  filtering inside the grid. They are neighbours, not duplicates: they
  filter one table, not a dashboard.
- **Solara** ships `use_cross_filter`, `CrossFilterDataFrame`,
  `CrossFilterSelect`, `CrossFilterSlider` and `CrossFilterReport`, and its
  "Linked views" example is one of the six visualizations on its front
  documentation. Its rule is the one this specification takes: a view is
  filtered by every filter but its own.

### 2.2 Who needs it

| Persona | Need |
|---|---|
| **Dashboard author** | A click in any view filters the others, in ten lines, not a hundred. |
| **Its user** | Every view agrees, drill-down composes, and one place says what is filtered and how to clear it. |
| **Analyst on a large table** | The filters reach the database, not the browser: 50 million rows stay where they are. |
| **App developer coming from a BI tool** | The behavior Tableau, Power BI and Superset made standard, by default. |

### 2.3 Needs derived from the discussion

- **N1. A view is filtered by the others, not by itself.** Without this a
  click empties the very chart that was clicked.
- **N2. Views above a selection update too**, which is #12395's second
  obstacle.
- **N3. Drill-down composes**: selections in two or three views combine.
- **N4. Every source of selection**: dataframes, Plotly, Vega-Lite and
  Altair, deck.gl, and ordinary widgets.
- **N5. A statement of what is filtered**, and a way to clear it (Solara's
  `CrossFilterReport`).
- **N6. Lazy sources stay lazy** (#12396's own request).
- **N7. Nothing changes** for apps that do not use it.

### 2.4 What Streamlit and Blitnoï do today

**Streamlit**, and Blitnoï, which matches it:

- `st.dataframe(on_select=..., selection_mode=...)` returns selected rows
  and columns; `st.plotly_chart`, `st.altair_chart`, `st.vega_lite_chart`
  and `st.pydeck_chart` return points, intervals, boxes, lassos and objects
  (`python/blitnoi/_data.py`, `_plotly_chart.py`, `_vega_charts.py`,
  `_deck_gl_charts.py`).
- With `on_select="rerun"`, the selection is written to
  `st.session_state[key]` and the script reruns. **The value is in
  `st.session_state` at the top of the next run**, before any element is
  drawn: this is what makes N2 possible without any new mechanism.
- Each element's selection has its own shape: `{"selection": {"rows": [...],
  "columns": [...]}}` for a dataframe, `{"selection": {"points": [...],
  "box": [...], "lasso": [...]}}` for Plotly, named parameters for
  Vega-Lite, `{"objects": {...}}` for deck.gl. Reading them is where the
  hand-written glue goes wrong.
- Lazy dataframes are supported (`python/blitnoi/_lazy_dataframe.py`): the
  browser scrolls and sorts a large table without a rerun, through source
  adapters.
- Nothing coordinates two elements. `st.session_state` and a hand-written
  mask are the whole of the state of the art.

---

## 3. Goals and non-goals

### Goals

- **G1.** `bn.ext.cross_filter`: a set of views over one frame, where each
  view sees the data filtered by the others (N1, N3).
- **G2.** Filtering that reaches views drawn before the selection was made
  (N2).
- **G3.** Every selection source Blitnoï supports, plus ordinary widgets
  (N4).
- **G4.** A report of the current filters, and a way to clear them (N5).
- **G5.** Predicates pushed into lazy sources (N6).
- **G6.** Every valid Streamlit script behaves exactly as on Streamlit
  (P-1, P-2).

### Non-goals

- **A filter widget.** `st.filter_bar` is #12396, and belongs to Streamlit;
  `cf.widget` (FR-6) connects the widgets that exist, and will connect
  `st.filter_bar` when it ships.
- **Filtering inside the grid** (#6272, #1879).
- **A join engine.** One cross-filter covers one frame. Two frames that
  share a key are two cross-filters and an explicit `cf.filter_by` (§9, Q4).
- **Persisting filters** across sessions, or in the URL. `st.query_params`
  and `bind` do that, and FR-8 says how.
- **New chart types**, or any change to how a chart is drawn.

---

## 4. Functional requirements

### 4.1 The cross-filter

**FR-1. `bn.ext.cross_filter(data, *, key=None)`** returns a `CrossFilter`
over `data`, which may be anything `st.dataframe` accepts, including a lazy
dataframe.

- `key` names it in `st.session_state`, as a widget key does. `None` derives
  it from the call site.
- The object is rebuilt at every run and reads its selections from
  `st.session_state`: it holds no state of its own beyond that.
- Called twice with the same key in one run, it returns the same object.

**FR-2. `cf.view(name, *, column=None, columns=None, transform=None,
mode="in", scope="auto")`** declares a view and what its selection filters.

- `name` is the widget key of the element that will be drawn. Declaring a
  view whose key is never drawn is not an error: it simply filters nothing.
- `column` is the column the selection's values apply to; `columns` gives
  one per selection field, for a two-dimensional brush (`{"x": "date", "y":
  "amount"}`).
- `transform` is called with the raw selection value and returns a
  predicate, for a selection shape Blitnoï does not map by itself (FR-4).
- `mode` is `"in"` for a set of values, `"range"` for an interval, and
  `"rows"` for positional row selection.
- `scope` says what a selection in this view reruns: `"fragment"` reruns the
  fragment the view is drawn in, `"app"` the whole page, and `"auto"`
  (default) means `"fragment"` when every view of the cross-filter is in the
  same fragment and `"app"` otherwise. It exists because views spread across
  fragments cannot agree on a fragment-scoped rerun (FR-11).
- All views must be declared before the first `cf.data(...)` call of the
  run. A view declared after one raises `cross-filter-late-view`, because
  the data already handed out would be wrong (N2).

**FR-3. `cf.data(name)`** returns the frame filtered by every view's current
selection **except** `name`'s own (N1).

- `cf.data()` with no name, and `cf.filtered`, return the frame filtered by
  all of them: what a metric, a total or a download should use.
- `cf.data("x")` for an undeclared `"x"` raises `cross-filter-unknown-view`.
- The result has the type of the source: a pandas frame stays pandas, a
  polars lazy frame stays lazy (FR-7).

### 4.2 Reading selections

**FR-4. The selection shapes Blitnoï maps by itself**, from
`st.session_state[name]`:

> **As delivered.** A row selection is positional, so it is mapped against
> the frame the view was given: the cross-filter remembers, per view, the
> filters that made that frame, and reproduces it to read the values at
> those positions. This is exact whatever the other views have done since,
> and it is why a row selection cannot be mapped on a lazy source
> (`cross-filter-not-pushable`). A Vega parameter that gives a list per
> field is read as an interval where the pair is numeric or where the view
> asks for a range, and as the values held otherwise, which is what one
> brush over a bar chart gives at once.

| Element | Selection read | Becomes |
|---|---|---|
| `st.dataframe`, `st.data_editor` | `selection.rows`, `selection.columns` | The positions, or the values of `column` at those positions |
| `st.plotly_chart` | `selection.points` (through `customdata`, then the trace's `x`/`y`), `selection.box`, `selection.lasso` | Values, or an interval per axis |
| `st.altair_chart`, `st.vega_lite_chart` | each named parameter's value | Values for a point parameter, an interval for an interval parameter |
| `st.pydeck_chart` | `selection.objects`, by layer | The values of `column` in the selected objects |
| `bn.ext` widgets bound with `cf.widget` | the widget's value | Values, or an interval for a range widget (FR-6) |

An empty selection filters nothing. A shape Blitnoï cannot map raises
`cross-filter-unmappable`, naming the element and pointing at `transform`.

**FR-5. `cf.selections`** returns what each view currently selects, as a
mapping of view name to the values or interval in play, after mapping. It is
what `cf.report()` renders and what a test asserts on.

**FR-6. `cf.widget(name, value, *, column, mode="in")`** brings an ordinary
widget into the cross-filter, for Solara's `CrossFilterSelect` and
`CrossFilterSlider`:

```python
years = bn.slider("Year", 2019, 2026, (2019, 2026), key="years")
cf.widget("years", years, column="year", mode="range")
```

Unlike a view, a widget is not filtered by anything, so its value is read
after it is drawn; its effect on the other views is visible at the next run,
which is how every Streamlit widget already behaves.

### 4.3 The report

**FR-7. `cf.report(*, container=None, clear=True)`** renders a line stating
what is filtered:

```
1,284 of 10,000 rows · region: 2 selected · orders: 5 rows        [ Clear ]
```

- `clear=True` draws a button that clears every selection and reruns; it
  writes the cleared value into each view's `st.session_state` entry, which
  is what Streamlit's widgets read.

  > **As delivered.** Only a dataframe takes a selection set from the
  > server; `st.altair_chart`, `st.plotly_chart` and `st.pydeck_chart` raise
  > `StreamlitValueAssignmentNotAllowedError`. A cleared chart is therefore
  > one the cross-filter stops reading until its selection changes, and its
  > marks stay highlighted in the browser until the viewer clicks them
  > again. The grid of a dataframe does clear itself.
- `cf.report(clear=False)` returns the text alone, for an app that lays it
  out itself.
- `cf.reset(*names)` clears the named views, or all of them.
- Counts are exact for an eager frame. For a lazy source they are computed
  only when the source can count cheaply, and the text omits them otherwise
  rather than triggering a scan (FR-8).

### 4.4 Lazy sources

**FR-8.** When the source is a lazy dataframe:

- Predicates are composed into the source's own expression language —
  polars `filter`, Ibis `filter`, a `WHERE` for DuckDB — and nothing is
  materialized by `cf.data`.
- The element that receives the filtered source keeps every lazy-dataframe
  behavior: scrolling and sorting in the browser, with no rerun.
- A predicate that the adapter cannot express raises
  `cross-filter-not-pushable`, naming the view, rather than silently
  collecting the frame.
- `cf.filtered` on a lazy source stays lazy; `cf.filtered.collect()` and its
  equivalents are the app's call.

### 4.5 Configuration

**FR-9.** No configuration option. The feature is used from a script or it
does not exist (P-2). Its cost is bounded by the data the app already draws.

### 4.6 Validation and errors

**FR-10.** Invalid use raises `StreamlitAPIException` with a stable
`error_id` (A-9).

| Condition | Message | `error_id` |
|---|---|---|
| A view declared after data was handed out | ``All cross-filter views must be declared before the first cf.data() call of a run.`` | `cross-filter-late-view` |
| `cf.data` for an undeclared view | ``"<name>" is not a cross-filter view. Declare it with cf.view("<name>", column=...).`` | `cross-filter-unknown-view` |
| A selection Blitnoï cannot map | ``The selection of "<name>" cannot be mapped to a filter on "<column>". Pass transform= to map it yourself.`` | `cross-filter-unmappable` |
| A column absent from the data | ``Column "<column>" is not in the cross-filter's data.`` | `cross-filter-unknown-column` |
| A predicate a lazy source refuses | ``The filter of "<name>" cannot be pushed into this lazy dataframe.`` | `cross-filter-not-pushable` |
| Two views with the same name | ``The cross-filter already has a view named "<name>".`` | `cross-filter-duplicate-view` |
| `mode="range"` on a non-ordered column | ``mode="range" needs an ordered column; "<column>" is <dtype>.`` | `cross-filter-mode-invalid` |

### 4.7 Interaction with existing behavior

**FR-11.**

- **Selections.** Unchanged. `on_select="rerun"` and its state are read, not
  altered; an app may read `st.session_state[key]` itself alongside.
- **`on_select` as a callback.** Supported: the callback runs before the
  run, so the cross-filter sees the new selection in that run.
- **Fragments.** A cross-filter whose views are all inside one fragment
  filters within that fragment's reruns. Views spread across fragments need
  a page rerun to agree, which `scope="auto"` chooses by itself (FR-2);
  `scope="app"` or `scope="fragment"` overrides that choice, and the
  documentation says when to (D-3).
- **Query parameters.** `cf.to_query_params()` and
  `cf.from_query_params()` serialize the selections, so a filtered dashboard
  can be shared as a link (§9, Q3).
- **`st.cache_data`.** A cross-filter is not cached; the frame under it may
  be.
- **`AppTest`.** `AppTest`'s element wrappers gain nothing; a test sets a
  selection as it does today and asserts on `cf.selections` and on the
  frames the elements received.
- **Text alternatives.** A chart drawn from `cf.data(...)` should
  describe what is filtered; the documentation shows `alt` built from
  `cf.report(clear=False)`.

---

## 5. Compatibility requirements

- **C-1. Inert until used** (P-2). The module is imported only through
  `bn.ext`; no element changes, no protobuf field is added, and no new
  entry appears in `st.session_state` unless a cross-filter is built.
- **C-2. Not ambient** (P-3). It reads state that Streamlit already writes
  and returns frames. There is nothing to turn off.
- **C-3. Portability** (A-7). On Streamlit, `bn.ext` raises
  `AttributeError`. The feature is pure Python over public state, so the
  documentation notes that it could ship as a package for Streamlit too
  (D-4), which is the honest thing to say about it.
- **C-4. Frontend: Tier 0.** Nothing is added to the page, no style, no
  component, no patch.
- **C-5. Convergence** (A-5). If Streamlit ships cross-filtering under
  #12395, Blitnoï adopts its names at the baseline upgrade. If it ships
  `st.filter_bar` (#12396) first, `cf.widget` takes it as a source with no
  change to this specification.

---

## 6. Documentation requirements

- **D-1.** A "Cross-filtering" section of `docs/extensions.md`: declare the
  views, draw them from `cf.data(name)`, read `cf.filtered`, and the rule
  that a view is not filtered by itself.
- **D-2.** The three dashboards worth showing: one chart and one table
  (#12395's simple example), four charts that drill down (its complex
  example), and a filter row of widgets over a lazy 50-million-row table.
- **D-3.** Fragments: what agrees within a fragment and what needs a page
  rerun.
- **D-4.** Why this is not in Streamlit, and what it would take to use the
  same pattern there by hand — the selection shapes of FR-4 are the part
  nobody wants to write twice.
- **D-5.** Lazy sources: what is pushed down, what is not, and how to tell.

---

## 7. Delivery (non-normative)

### 7.1 Python only

- `python/blitnoi/ext/cross_filter.py`: the `CrossFilter` object, the
  selection readers of FR-4 (one per element kind), a predicate type, and
  two backends for applying predicates — eager (pandas, polars, PyArrow,
  through `_dataframe_util`) and lazy (through `_lazy_dataframe`'s adapters).
- The readers are the only part that must follow Streamlit's element
  behavior closely; they are covered by tests against each element's
  selection payload, so a baseline upgrade that changes a shape fails
  loudly.

### 7.2 Suggested delivery order

1. **Dataframes and Vega-Lite** (FR-1 to FR-5, FR-7 eager only): the two
   elements of #12395's simple example.
2. **Plotly and deck.gl** (FR-4), and `cf.widget` (FR-6).
3. **Lazy sources** (FR-8), with `_lazy_dataframe`'s adapters.
4. **Query parameters** (FR-11), the report's polish, and the documentation.

---

## 8. Acceptance criteria

- **AC-1. Inert.** Without a cross-filter, the parity tests and
  `compat/run_e2e.py` give today's results.
- **AC-2. Not itself.** A chart and a table over the same frame: selecting
  two regions in the chart filters the table, and the chart still shows
  every region.
- **AC-3. Above.** The chart is drawn **before** the table in the script.
  Selecting five rows in the table filters the chart in the next run, with
  no `st.empty`, no placeholder and no second rerun.
- **AC-4. Drill-down.** Selections in three views compose; clearing the
  second leaves the other two in force.
- **AC-5. Sources.** A selection from `st.dataframe`, `st.plotly_chart`,
  `st.altair_chart` and `st.pydeck_chart` each filter the others.
- **AC-6. Widgets.** A slider bound with `cf.widget(mode="range")` filters
  every view, and is itself never filtered.
- **AC-7. Report.** `cf.report()` states the exact remaining row count and
  one clause per active view; its button clears every selection, and the
  next run shows the full frame.
- **AC-8. Lazy.** On a polars lazy frame of 50 million rows, a cross-filter
  of three views materializes nothing: the plan gained three predicates, and
  the process's resident size does not grow by the frame.
- **AC-9. Fragments.** Views inside one fragment agree within that
  fragment's reruns; `scope="app"` makes views in two fragments agree.
- **AC-10. Errors.** Each row of FR-10 gives its message and `error_id`.
- **AC-11. Overhead.** On a pandas frame of 1 million rows and three views,
  `cf.data` costs less than one boolean mask per view per run, measured
  against the hand-written equivalent.

---

## 9. Open questions

- **Q1. Declaring views before drawing.** FR-2 requires it, which is a
  second line per view. The alternative is to infer a view from the element
  that is drawn, which cannot work for N2: the element above is drawn first.
  - **Recommendation:** keep the declaration, and make the error message
    (FR-10) explain why. A `cf.views({...})` form declares several at once.
- **Q2. Which values a Plotly point selection carries.** `customdata` when
  the app set it, the trace's `x` or `y` otherwise, and `pointIndex` as a
  last resort — the last is fragile when the trace was itself filtered.
  - **Recommendation:** prefer `customdata`, document that a cross-filtered
    Plotly chart should set it to the filtering column, and raise
    `cross-filter-unmappable` rather than guess from an index.
- **Q3. Filters in the URL** (FR-11). A shareable filtered dashboard is an
  obvious want, and `bind` already syncs widgets to query parameters.
  - **Recommendation:** ship `to_query_params`/`from_query_params` as
    explicit calls first; a `bind="query-params"` equivalent waits until
    Streamlit's own binding settles (#302, #13609).
- **Q4. Several frames.** Two tables joined on a key, each with its views.
  - **Recommendation:** out of scope now. Watch whether apps ask for it; the
    shape would be `cf_b.filter_by(cf_a, on="customer_id")`.
- **Q5. Should `cf.data(name)` be lazy for eager frames too**, returning a
  view rather than a copy?
  - **Recommendation:** return what the app can use directly. Measure
    AC-11 first; a mask per view per run is cheap next to drawing a chart.
- **Q6. Naming.** Solara's `CrossFilterReport` and `use_cross_filter` are
  React-shaped. `cf.view`, `cf.data`, `cf.report` read as Streamlit.
  Streamlit has proposed no name (A-4).
  - **Recommendation:** keep these, and report them in #12395.

---

## Appendix A. Evidence

- streamlit/streamlit, counted on 2026-09-17:
  - #12395, jrieke, 2025-09-01, open, 8 👍, 1 comment (the voting bot), no
    maintainer reply; the two obstacles quoted in §1 and §2.1;
  - #12396, lukasmasuch, 2025-09-01, open, 27 👍, 1 comment; its request
    that an unevaluated dataframe not be loaded into memory;
  - #455, tvst, 2019-10-18, closed completed 2024-05-14, 283 👍, 116
    comments; #8784, open, 3 👍; #6272, sfc-gh-tridinger, 2023-03-08, open,
    66 👍, 19 comments; #1879, nthmost, 2020-08-14, open, 33 👍, 8 comments.
- Solara: `use_cross_filter`, `CrossFilterDataFrame`, `CrossFilterSelect`,
  `CrossFilterSlider`, `CrossFilterReport`, and the "Linked views" example
  of its visualization gallery.
- Blitnoï at `3ad3b3c`: `python/blitnoi/_data.py` (`on_select`,
  `selection_mode`, `_normalize_selection_mode`),
  `python/blitnoi/_plotly_chart.py`, `_vega_charts.py`, `_deck_gl_charts.py`,
  `python/blitnoi/_lazy_dataframe.py` (source adapters registered per session
  and per element).

## Appendix B. Glossary

- **Cross-filter:** a set of views over one frame, where a selection in any
  view filters the others (FR-1).
- **View:** one element's selection, declared with the column it filters
  (FR-2).
- **Self-exclusion:** the rule that `cf.data(name)` applies every filter but
  `name`'s own (FR-3).
- **Push-down:** composing a filter into a lazy source's own expression
  instead of materializing the frame (FR-8).
