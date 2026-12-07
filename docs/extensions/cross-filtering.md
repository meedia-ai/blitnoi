# Cross-filtering

**Delivered, Tier 0.** `bn.ext.cross_filter` coordinates the selections of a
dashboard ([specification](../specs/speci_issue_12395.md)): a click in any chart
or table filters every other view, further clicks drill down, and a view
drawn at the top of the script is filtered by a selection made at the bottom.

```python
import blitnoi as bn

cf = bn.ext.cross_filter(sales, key="sales")
cf.view("by_region", column="region")  # the chart's key, and what it filters
cf.view("orders", column="order_id")  # the table's key

bn.altair_chart(bars(cf.data("by_region")), on_select="rerun", key="by_region")
bn.dataframe(cf.data("orders"), on_select="rerun", key="orders")
cf.report()

bn.metric("Revenue", f"{cf.filtered['revenue'].sum():,.0f} €")
```

- **A view is filtered by the others, never by itself.** `cf.data("orders")`
  is the frame with every selection applied but the one made in `"orders"`,
  so the table still shows the rows around the ones selected and a click can
  always be taken back. `cf.data()` and `cf.filtered` apply all of them,
  which is what a metric, a total or a download shows.
- **The views are declared before the first `cf.data()` of the run**, which
  is what makes the element drawn first know what the last one filters: the
  selections of the previous run are in `st.session_state` before this one
  draws anything, so no placeholder and no second rerun is needed. A view
  declared later raises `cross-filter-late-view`. `cf.views({...})` declares
  several at once, each by its column or its parameters.
- **The key of a view is the key of its element.** A view whose element is
  never drawn filters nothing, which is what makes a view behind an
  `if` harmless.
- **`bn.ext.cross_filter(data, key=...)`** takes anything `st.dataframe`
  takes. Called again with the same key in the same run it gives the same
  object; without a key, the call site names it.

## What each selection becomes

| Element | What is read | What it filters on |
|---|---|---|
| `st.dataframe`, `st.data_editor` | `selection.rows` | The values of `column` in the rows selected, or the rows themselves with `mode="rows"`. A column or cell selection filters nothing. |
| `st.altair_chart`, `st.vega_lite_chart` | each parameter's value | A point parameter: the values of `column` in the rows it picked. An interval: an interval over a quantitative or temporal field, and the values held over a nominal one, which is what one brush over a bar chart gives at once. |
| `st.plotly_chart` | `selection.points`, `selection.box`, `selection.lasso` | The first `customdata` of each point, then its `x` or `y`; a box or a lasso is an interval per axis, over the columns `columns={"x": ..., "y": ...}` names. |
| `st.pydeck_chart` | `selection.objects` | The value of `column` in each object picked, in every layer. |
| An ordinary widget | its value | What `cf.widget` is given (below). |

`column` says which column of the data the values belong to; `columns` gives
one per selection field, for a brush over two axes or for a Plotly chart
whose axes filter different columns. A shape Blitnoï cannot map raises
`cross-filter-unmappable`, and `transform=` maps it instead:

```python
cf.view(
    "heatmap",
    transform=lambda selection: {
        "column": "hour",
        "values": [cell["hour"] for cell in selection["cells"]],
    },
)
cf.view("custom", transform=lambda selection: lambda frame: frame[frame.score > 3])
```

A transform returns the values to filter on, `{"column": ..., "range": (lo,
hi)}`, a function that filters the frame itself, or `None` for nothing. A
Plotly chart that is cross-filtered should carry the filtering column in
`custom_data`: a point index is not a value, and the cross-filter refuses to
guess one.

## Widgets, the report and the URL

- **`cf.widget(name, value, *, column, mode="in")`** brings a selectbox, a
  multiselect or a slider in. A widget filters every view and is filtered by
  none, so it is read where it is drawn: called before the first `cf.data()`
  its value filters that same run, called after it filters from the next one,
  as every Streamlit widget already does. `None` is no filter, which is what
  a slider covering every row should pass.
- **`cf.report()`** draws the line that says what is filtered, and a button
  that clears it:

  ```
  1,284 of 10,000 rows · region: 2 selected · orders: 5 rows       [ Clear ]
  ```

  `cf.report(clear=False)` returns the text alone, for a layout of your own
  or for an `alt` that says what a chart shows;
  `cf.report(container=col)` draws it elsewhere. `cf.reset("region")` clears
  the named views, `cf.reset()` all of them and the widget filters.
  Counts are exact for an eager frame, and left out for a lazy one rather
  than scanning it.
- **Clearing a chart.** Streamlit refuses a value set on a chart from the
  server, so a cleared chart is one the cross-filter stops reading until its
  selection changes: its marks stay highlighted in the browser until the
  viewer clicks them again. A dataframe's grid does clear itself.
- **`cf.selections`** gives what each view holds after mapping, which is what
  a test asserts on. **`cf.to_query_params()`** gives them as query
  parameters, for `st.query_params.update(...)`, and
  **`cf.from_query_params()`** applies the filters a link carries: each holds
  until that view's own element reports a selection.

## Fragments

A cross-filter whose views all live in one fragment agrees within that
fragment's reruns, which is the cheapest arrangement. Views spread across
fragments cannot: a fragment rerun redraws that fragment alone, so the views
outside it would show stale data. `scope` says what a selection in a view
reruns — `"auto"` (the default) reruns the fragment when every view of the
cross-filter was drawn in it and the page otherwise, and `"app"` or
`"fragment"` overrides that choice. The escalation costs one extra run of the
page, and nothing else: the selections are in the session state either way.

## Lazy sources

A frame that comes in lazy goes out lazy. The filters are composed into the
source's own expressions — `filter` for a polars `LazyFrame` and for Ibis, a
`WHERE` for a DuckDB relation — so `cf.data(name)` materializes nothing, and
the element it feeds keeps every lazy-dataframe behavior: the browser scrolls
and sorts a 50-million-row table with no rerun.

- Values and intervals push down; a **row selection does not**, because a row
  position is not a value: such a view raises `cross-filter-not-pushable`,
  and `transform=` or a column of values is the answer.
- The report leaves its counts out rather than scanning the source.
- A source whose language Blitnoï does not write (Dask, PySpark, Snowpark, a
  DB-API cursor) passes through untouched until something asks it to filter,
  and then says so with the same error. Every other eager format
  `st.dataframe` draws is filtered as pandas, which is what it was going to
  be converted to anyway; pandas, polars and PyArrow keep their own type.

## Why this is not in Streamlit

Streamlit shipped selections (#455) and stopped there, and #12395 asks for
the rest. Nothing here needs a new element or a new message: the whole
extension is Python over `st.session_state`, which is why the specification
notes it could be a package for Streamlit too. What nobody wants to write
twice is the table above — four elements, each with a selection shape of its
own — and the rule that a view is filtered by every view but itself, which is
what makes a dashboard's views agree.

[`cross_filter_dashboard.py`](../../examples/bn-ext/cross_filter_dashboard.py)
is #12395's own example, one chart and one table;
[`cross_filter_drilldown.py`](../../examples/bn-ext/cross_filter_drilldown.py)
drills down through four views, a slider and a fragment, and puts the filters
in the URL.

| Error | When |
|---|---|
| `cross-filter-late-view` | A view declared after a frame went out |
| `cross-filter-unknown-view` | `cf.data("x")` for a view never declared |
| `cross-filter-unknown-column` | A column absent from the data |
| `cross-filter-duplicate-view` | Two views of the same name |
| `cross-filter-unmappable` | A selection shape to map with `transform=` |
| `cross-filter-not-pushable` | A filter a lazy source cannot take |
| `cross-filter-mode-invalid` | `mode="range"` on a column with no order |
