# Functional specification: sparsified multi-level labels in tables

| | |
|---|---|
| Source request | [streamlit/streamlit#5370](https://github.com/streamlit/streamlit/issues/5370), "Display multiindex dataframe as “sparsified” table" |
| Related requests | [#6319](https://github.com/streamlit/streamlit/issues/6319) (hierarchical column headers in `st.dataframe`, closed by [PR #9483](https://github.com/streamlit/streamlit/pull/9483) in 1.39), [#8157](https://github.com/streamlit/streamlit/issues/8157) (group by in `st.dataframe`), [#8530](https://github.com/streamlit/streamlit/issues/8530); upstream [glideapps/glide-data-grid#487](https://github.com/glideapps/glide-data-grid/issues/487) (row spanning) and [#837](https://github.com/glideapps/glide-data-grid/issues/837) (multiple levels of column groups) |
| Status | Delivered on 2026-09-14 ([Extensions](../extensions/sparsified-tables.md)) |
| Date | 2026-09-12 |
| Baseline | Streamlit 1.68.0 (Python API, protobufs and frontend bundle as pinned in `frontend/SOURCE`) |
| Written against | Streamlit 1.63.0, where the behavior this document reports and the evidence in it were checked |
| Policy | [Blitnoï extensions policy](extensions_policy.md) |

---

## 1. Summary

A pandas DataFrame with a `MultiIndex` on its rows or its columns (the output
of `pivot_table`, `crosstab` or a `groupby` on several keys) prints
"sparsified" in pandas: a label that repeats the one above it (or to its left)
is shown once, at the start of its group. pandas' HTML output merges those
cells with `rowspan` and `colspan`. Streamlit 1.63 repeats every label on
every row and every column. In `st.table` it repeats them in the header rows
too. Wide hierarchical tables are hard to read as a result.

Blitnoï adds one keyword-only parameter, `sparsify`, to `st.table`. With it, a
repeated label is shown once, at the top (rows) or left (columns) of its
group. The borders inside the group are removed, so the group reads as one
block, as in pandas. The underlying data does not change: every cell keeps its
full label for screen readers and for copying. `st.table` needs no frontend
change (Tier 0 of the extensions policy). A later step brings the same
parameter to `st.dataframe`, where the grid needs a client-side change: a
Tier 3 patch on the pinned bundle (§7). Without the parameter, Blitnoï renders
exactly as Streamlit.

---

## 2. Understanding the need

### 2.1 Demand signals

- 138 👍 on the opening post and 32 comments as of 2026-09-12. The
  request was opened on 2022-09-19 and is still open. The labels are
  `type:enhancement`, `feature:st.dataframe`, `feature:st.table` and
  `upstream`.
- The opening post (sfc-gh-kbregula) asks for **`st.table`** to render like
  pandas' console output. It shows pandas' own HTML as the current
  workaround ("that's not perfect") and says the feature is "especially
  valuable for pivot tables".
- A Streamlit maintainer (jrieke, 2022-09-21) put it on the roadmap: "we need
  to decide if we want to support that for `st.table` or `st.dataframe` or
  both, but we should at least support it somewhere".
- **Both axes.** The most endorsed comment (iiLaurens, 2023-02-28, 29
  reactions) asks for column headers as well as rows. About ten later
  comments repeat "both rows and columns": evasun777, mhd0528, markbegma,
  RichardHruby, jllcen2011, steffen-coe, julienbosse, MarkusBerroth and
  dperdomomeza.
- **Pivot tables and crosstabs.** rishabhbhatt009 (2023-08-28) asked about
  multi-level row and column indexes "specially for pivot tables".
  mk-shinohara (2024-05-27) wants it for crosstabs. PaleNeutron (2023-03-28)
  points out that `DataFrame.to_excel` already merges the cells.
- **Retention.** "really needed in order to stick with streamlit" (luk-v,
  2023-09-11).
- **What maintainers said.**
  - lukasmasuch (2023-12-30): doing it properly in `st.dataframe` needs changes
    to glide-data-grid, the canvas grid library: row spanning (#487) and
    multi-level column groups (#837).
  - glide's author answered #487 in 2022: "not something I intend to
    implement for quite a while". Both glide issues are still open.
- **Partial delivery for columns.** PR #9483 (Streamlit 1.39, 2024-09) gave
  `st.dataframe` hierarchical column headers: the upper levels become a
  group row spanning adjacent columns. glide supports only two header rows,
  so any levels above the last are joined into the group row. **Rows were not
  addressed.** The requests since then are all about rows: adraughon
  (2025-02-05, 9 reactions, "+1 for multi row index"), jnegri-ornatx
  (2025-07-17, 3 reactions) and Ralfons-06 (2026-07-01).
- **Adjacent idea.** ghilesmeddour (2025-06-19) suggested glide's collapsible
  "row grouping". A maintainer would "love to, but will take a bit of
  effort", and linked #8157 and #8530. That is a different presentation (see
  N8).

### 2.2 Who needs it

| Persona | Need |
|---|---|
| **Analyst publishing a report** (pivot tables, crosstabs, grouped aggregates) | Show a hierarchical table the way pandas, Excel and BI tools show it, without HTML hacks. |
| **App developer moving from notebooks** | Get the rendering people already know from Jupyter (`df` / `df.style`) with `st.table`, and keep Streamlit's theme, borders and Markdown cells. |
| **End user reading the table** | See the groups at a glance. Rows that share a label must read as one group, and the parent label must not be repeated on every line. |
| **End user relying on a screen reader or copying data** | Still get the full label of each row: announced as its row header, and present in copied text. |

### 2.3 Needs derived from the discussion

- **N1. Row sparsification.** Among the index columns, a label is shown once
  per run of identical consecutive labels. The rule is hierarchical, as in
  pandas: a label at level *L* is suppressed only when all its parent levels
  are also the same as in the previous row. The innermost level is always
  shown. This is the core of the issue, and the part that is still unmet in
  1.63.
- **N2. Column-header sparsification.** The same rule applies to the header
  rows of a column `MultiIndex`. The label of a run is shown once, and it
  spans the run visually. `st.dataframe` already meets this for up to two
  levels. `st.table` does not.
- **N3. The pandas look.** Labels sit at the top of their group (rows, like
  pandas' `valign="top"`) or at the left of it (columns, like
  `halign="left"`). No border runs through a group.
- **N4. Data stays intact.** Sparsification is presentation only. Values,
  copied text, CSV download, search, sorting, selections and `AppTest` still
  see the full labels.
- **N5. Accessibility is not degraded.** Each row keeps its full row header
  for assistive technologies, as a `rowspan` header does in pandas' HTML.
- **N6. Both `st.table` and `st.dataframe`.** The issue names `st.table`.
  Commenters and maintainers include `st.dataframe`.
- **N7. Not the default in Blitnoï.** The issue implicitly asks for this to be
  the default rendering. **Rejected for Blitnoï as a default**: a valid
  Streamlit 1.63 script must render the same (project rule 2, extensions
  policy P-1 and P-2). It is an opt-in parameter.
- **Interpretations considered and rejected:**
  - **Honor pandas' `display.multi_sparse` or `styler.sparse.index`
    options.** Both default to `True`, so honoring them would change every
    existing app with a `MultiIndex`. Streamlit ignores them today (it calls
    `Styler._translate(False, False)`).
  - **Blank the repeated labels in the data** (replace them with `""`
    before sending). This corrupts copy, search, sorting, selections and
    `AppTest` values, and screen readers would hear empty headers. It breaks
    N4 and N5.
  - **"Use `st.html(df.to_html())`".** This is today's workaround. It loses
    the theme, borders, Markdown cells, `hide_index`, `hide_header`,
    `border`, sticky headers and Styler handling. It is not a feature.
  - **N8. Collapsible row grouping** (glide's row grouping, "group by"
    menus, #8157). This is a different, interactive need. It is left to a
    separate specification.

### 2.4 What Streamlit 1.63 does today

This was verified in the installed Streamlit 1.63.0 sources, in the frontend
bundle Blitnoï serves (`frontend/build`) and by running snippets with
`uv run python`.

| Aspect | Behavior in 1.63 | Where |
|---|---|---|
| Serialization of a row `MultiIndex` | Each level becomes its own Arrow column. The columns are listed in the pandas metadata `index_columns` (for example `["first", "second"]`). | `dataframe_util.convert_pandas_df_to_arrow_bytes` (pyarrow `from_pandas`) |
| Serialization of a column `MultiIndex` | The field names are stringified tuples (`"('A', 'x')"`), and `column_indexes` lists one entry per level. | same |
| Header parsing in the frontend | The tuple strings are parsed back into one list per level. An index column's name is padded so that it appears on the **last** header row. | `pandasStylerUtils.*.js` (functions `rt`, `it`, `Rt`) |
| `st.table`, row `MultiIndex` | One `<th scope="row">` per level per row, with the label **repeated on every row**. The index columns are sticky only when there is exactly one of them. | `Table.*.js` |
| `st.table`, column `MultiIndex` | One `<tr>` per level, with one `<th>` per column per level. The upper labels are **repeated** in every column (`A`, `A`, …). | `Table.*.js`, `Rt` |
| `rowSpan` / `colSpan` in `st.table` | **None**, except `colSpan` on the "empty" placeholder cell. | `Table.*.js` |
| `pandas.Styler` in `st.table` | Streamlit calls `styler._translate(False, False)`, which turns **off** both `sparse_index` and `sparse_columns`. The Styler's CSS is injected in a `<style>` element. The table gets `id="T_<uuid>"`. Each index cell gets `id="T_<uuid>_level<n>_row<r>"` and classes `row_heading level<n> row<r>`. Header cells get `col_heading level<l> col<c>`. Display values are applied to **data cells only**: index cells always show their raw label. | `elements/lib/pandas_styler_utils.py`, `Table.*.js`, `pandasStylerUtils.*.js` (`zt`, `dt`) |
| `Styler.hide(axis="index", level=…)` and hidden rows | They are still sent in the Arrow data and still displayed. | snippet on `convert_anything_to_pandas_df` |
| `st.dataframe`, row `MultiIndex` | Each level becomes a pinned index column (`_index-<n>`), with its value **repeated on every row**. | `DataFrame.*.js` (`tg`) |
| `st.dataframe`, column `MultiIndex` | The title is the last level. The other levels, without empty strings, are joined with `" / "` into the glide `group`. Adjacent columns with the same group share one group header cell. At most two header rows. | `DataFrame.*.js` (`$h`); PR #9483 |
| Cell spans in glide | Cells can span **columns** (used for the "empty" row). They **cannot span rows**. The row-grouping code of glide is in the bundle, but Streamlit does not use it. | `DataFrame.*.js` |
| Sorting in `st.dataframe` | Client-side, by clicking a header, unless rows are loaded lazily, in which case the server sorts. No protobuf field disables sorting for eagerly loaded data. | `Dataframe.proto` (only `LazyDataframe.sortable`) |
| Styler in `st.dataframe` | Per cell, only `color`, `background-color` and `font-weight` are read from the CSS. | `DataFrame.*.js` (`Xh`, `Zh`) |
| `st.data_editor` | A row `MultiIndex` raises "The type of the dataframe index - MultiIndex - is not yet supported by the data editor." (`data-editor-unsupported-index-type`). A column `MultiIndex` is flattened with `"_"`. | `elements/widgets/data_editor.py` |
| Lazy dataframes | `lazy=True` with a column `MultiIndex` raises `lazy-multiindex-columns`. | `dataframe/lazy_df_source.py` |
| Protobufs | `Table` has `arrow_data`, `border_mode`, `hide_index` and `hide_header`. `ArrowData.styler` has `uuid`, `caption`, `styles` and `display_values`. No field describes spans or grouping. | `Table.proto`, `ArrowData.proto`, `Dataframe.proto` |

**Blitnoï today** mirrors all of this. `python/blitnoi/_dataframe_util.py`
calls `_translate(False, False)`. `_data_editor.py` and `_lazy_dataframe.py`
reproduce the `MultiIndex` checks. `tests/test_streamlit_parity.py` and
Streamlit's e2e pages (`st_table.py`, `st_dataframe_index_types.py`,
`st_dataframe_config.py`) cover `MultiIndex` rendering. Blitnoï has no
sparsification.

---

## 3. Goals and non-goals

### Goals

- **G1.** Let developers show a row `MultiIndex` sparsified in `st.table`,
  with pandas' hierarchical rule.
- **G2.** Let them do the same for the header rows of a column `MultiIndex`
  in `st.table`.
- **G3.** Keep the data intact: full labels for assistive technologies,
  copied text and `AppTest`.
- **G4.** Bring row sparsification to `st.dataframe`, where it stays correct
  after sorting (second step, §7).
- **G5.** Keep every valid Streamlit 1.63 script rendering and behaving
  exactly as on Streamlit.

### Non-goals

- Making sparsification the default (N7).
- Collapsible row groups, group-by menus and subtotal rows (#8157, N8).
- More than two header rows in `st.dataframe`, that is, one row per column
  level. This depends on glide #837 (§9, Q7).
- Editing a `MultiIndex` in `st.data_editor`, or sparsifying there.
- Honoring `Styler.hide()` for index levels and rows, which Streamlit 1.63
  ignores.
- `st.write` and magic: they render `st.dataframe`, take no keyword
  arguments, and are covered only through an explicit call.

---

## 4. Functional requirements

### 4.1 API surface

**FR-1.** `st.table` accepts a new **keyword-only** parameter, `sparsify`,
after all existing parameters:

```python
st.table(
    data=None, *, border=True, width="stretch", height="content",
    hide_index=None, hide_header=None,
    sparsify: bool | Literal["index", "columns"] = False,
)
```

It is available on `st.*`, on containers (`st.sidebar.table(...)`,
`col.table(...)`) and on the objects returned by `st.empty()`, like any other
parameter.

This follows extensions policy A-1: a new capability of an existing command
is a keyword-only parameter, placed after all of Streamlit's parameters, whose
default reproduces Streamlit. No name is added to the `st` namespace or under
`bn.ext`. The name was checked under A-4: Streamlit 1.63 uses `sparsify` on no
command.

```python
import blitnoi as bn
import pandas as pd

pivot = pd.pivot_table(df, values="D", index=["A", "B"], columns=["C"])
bn.table(pivot, sparsify=True)  # rows and columns
bn.table(pivot, sparsify="index")  # rows only
bn.table(report.style.format("{:.1%}"), sparsify="columns")
```

**FR-2.** In the second step of §7, `st.dataframe` accepts the same parameter,
with the same values, keyword-only and after `lazy`. `st.data_editor` does
not accept it.

### 4.2 Meaning of the values

**FR-3.** The values:

| Value | Row index | Column headers |
|---|---|---|
| `False` (default), or `None` | as Streamlit 1.63 | as Streamlit 1.63 |
| `True` | sparsified | sparsified |
| `"index"` | sparsified | as Streamlit 1.63 |
| `"columns"` | as Streamlit 1.63 | sparsified |

With `False` or `None`, the element is **byte-identical** to Streamlit's: the
same protobuf and no extra styler payload. `None` is accepted so that
wrappers can forward an unset argument.

**FR-4. Sparsification rule** (identical to pandas'
`Styler._translate(sparse_index=True, sparse_cols=True)` and
`DataFrame.to_string(sparsify=True)`).

- Take the index levels as displayed, in display order: rows 0…n−1 and levels
  0…k−1.
- The label at level *L* of row *r* is **suppressed** if and only if:
  - *r* > 0,
  - *L* < k − 1 (the innermost level is never suppressed, even when two
    rows have the same full tuple), and
  - the labels at every level 0…*L* of row *r* equal those of row *r* − 1.
- A **run** is a shown label together with the suppressed labels that follow
  it at the same level.
- The same rule applies to header rows, with columns in place of rows and
  header levels in place of index levels.
- Labels are compared by value, as pandas compares them.
  - Missing values (`NaN`, `None`, `NaT`, `pd.NA`) are equal to each other,
    so consecutive missing labels form a run, as in pandas.
  - Labels are compared on the values Streamlit displays for index cells,
    which are the raw labels (§2.4). `Styler.format_index` does not
    change runs.
- With a single-level index (or a single header row), nothing is suppressed
  on that axis, silently.

**FR-5. What the viewer sees in a sparsified `st.table`.**

- **Rows:**
  - The shown label of a run appears in the first row of the run,
    vertically aligned to the top of that row.
  - A suppressed label cell shows no visible text.
  - Within a run, in that index column, there is no horizontal border between
    cells. The border that closes the run is kept.
  - Borders between data cells, and in deeper index columns, are unchanged.
- **Column headers:**
  - The shown label of a run appears in the first column of the run, aligned
    left.
  - It is not truncated to the width of that first column. It may extend over
    the suppressed cells of its run, and it is clipped at the end of the run.
  - Within a run, on that header row, there is no vertical border between
    cells.
  - The cells that hold index names (top-left corner) are unchanged.
- **Border modes:**
  - `border=True`: as above.
  - `border="horizontal"`: only the horizontal borders inside a row run are
    removed. There are no vertical borders to remove.
  - `border=False`: labels are suppressed, and there are no borders to remove.
- **Everything else is unchanged:**
  - data cells, cell alignment, fonts, colors, Markdown rendering of labels
    and the caption;
  - sticky headers when `height` is set;
  - the table's width and every row's height.

**FR-6. Full labels are preserved** (N4, N5).

- Every index `<th scope="row">` still contains its full label in the
  document. Assistive technologies expose it as the row header of that row.
- Every header cell still contains its full label.
- Selecting the table and copying it yields the full labels.
- `AppTest` returns the DataFrame with full labels (FR-12).

### 4.3 Validation and errors

**FR-7.** Invalid values raise errors of the same classes that Streamlit
raises for similar parameters (such as `border` on `st.table`), shown in the
app like Streamlit's own API errors. Both are `StreamlitAPIException`s
(`StreamlitValueError` is a subclass), and each carries a stable kebab-case
`error_id` (extensions policy A-9). No message suggests that `sparsify`
exists on Streamlit.

| Condition | Exception and message | `error_id` / telemetry |
|---|---|---|
| A value other than `True`, `False`, `None`, `"index"` or `"columns"` (for example `1`, `"both"` or `"rows"`) | `StreamlitValueError`: ``Invalid `sparsify` value. Supported values: True, False, None, 'index', 'columns'.`` | `sparsify-invalid-value`; telemetry `StreamlitValueError:sparsify` |
| `st.dataframe(..., lazy=True, sparsify=<not False/None>)` (second step) | `StreamlitAPIException`: ``` `lazy=True` is not supported with `sparsify`. Set `lazy=False` or `sparsify=False`.``` | `lazy-sparsify-unsupported` |

- On `st.dataframe` with `lazy=None` (automatic), a sparsifying call loads its
  rows eagerly, so that the whole display order is known.
- Unevaluated inputs then use the capped preview, as they do with
  `lazy=False`.

### 4.4 Interaction with existing behavior

**FR-8. `hide_index` and `hide_header`.**

- With `hide_index=True`, row sparsification has no effect, because no index
  is shown.
- With `hide_header=True` (all header rows hidden), column sparsification has
  no effect.
- No error is raised in either case.

**FR-9. `pandas.Styler` input.**

- The Styler's formats, cell styles, table styles (including hover rules),
  caption and uuid apply as today.
- Blitnoï's sparsification rules are **added** after the Styler's rules. They
  take precedence only for the visibility of suppressed labels and for the
  borders inside runs.
  - A Styler rule that colors a row heading still colors it.
  - A Styler rule that sets a border still applies on the outer edges of a
    run.
- Hidden index levels and rows (`Styler.hide`) are displayed as in Streamlit
  1.63, and they take part in runs like any other level or row.
- pandas options (`display.multi_sparse`, `styler.sparse.index`,
  `styler.sparse.columns`) are **not** consulted.

**FR-10. Other inputs.** Sparsification applies to whatever `st.table`
displays as several index columns or several header rows:

- a pandas `DataFrame` or `Series` with a `MultiIndex`;
- a `pyarrow.Table` whose pandas metadata records one;
- any input that Streamlit converts to one.

Inputs without a hierarchy are unaffected.

**FR-11. `st.dataframe` (second step).** When `sparsify` requests the row
index:

- **Sorting.**
  - Runs are computed on the **current display order**: first the data order,
    then, after the viewer sorts by any column, the sorted order.
  - Sorting by a data column can break runs, exactly as pandas would print
    the sorted frame.
  - A suppressed label never appears next to a row it does not belong to.
- **Drawing.**
  - A suppressed index cell is drawn without text.
  - There is no horizontal grid line between the cells of a run, in that
    index column. glide draws the grid lines after the cells, each across
    its whole row, with one color per row, so no cell can remove its part:
    a patch of glide's own grid drawing leaves out those segments (§7.3).
  - The index columns stay pinned.
- **Selections.** Row, column and cell selections behave as today, by
  position. Selecting a row whose label is suppressed returns that row.
- **Copy, CSV download and search** use the full labels.
  - A search match on a suppressed label highlights its cell and shows the
    label while the cell is highlighted.
  - The overlay that opens on a read-only cell shows the full label.
- **Column headers.**
  - `st.dataframe` already groups the upper header levels (§2.4), so
    `"columns"` adds nothing on up to two levels. It is accepted, so the same
    call works on both commands.
  - Showing more levels as separate rows is a non-goal.
- **Other parameters.** `column_config`, `column_order`, `hide_index`,
  `row_height`, `placeholder`, `height`, `width` and the Styler behave as
  today.
- **Widget identity.** `sparsify` does not take part in the widget ID. Changing
  it between reruns keeps the selection.

**FR-12. Testing.**

- In `blitnoi.testing.v1.AppTest`, `at.table[i].value` still returns the
  DataFrame with full labels.
- `at.table[i].sparsify` returns the normalized value: `False`, `True`,
  `"index"` or `"columns"`. `None` normalizes to `False`. This new property
  on Blitnoï's own testing objects falls under extensions policy A-3.
- The same applies to `at.dataframe[i]` in the second step.

**FR-13. Reruns.** Changing `sparsify` or the data between reruns updates the
table in place through the normal diffing, like any other parameter.

---

## 5. Compatibility requirements

- **C-1. Streamlit scripts are unaffected.**
  - A valid Streamlit 1.63 script cannot pass `sparsify`. Without it, Blitnoï
    sends the same protobufs as today (extensions policy P-2): in particular,
    no `ArrowData.styler` for a plain DataFrame, and, in the second step, no
    Blitnoï extension field on `Dataframe`.
  - The `index.html` Blitnoï serves is unchanged, and no new log line, warning
    or file appears.
  - In the second step, the patched `DataFrame` chunk renders exactly as the
    stock chunk when the extension field is absent (Tier 3, "harmless when
    unused").
  - Every scenario of `tests/test_streamlit_parity.py` and every page of
    `compat/run_e2e.py` gives the same result as before. From the second
    step on, `compat/run_e2e.py` runs against the patched bundle.
- **C-2. Signatures.**
  - The only difference from Streamlit's public signatures is the
    keyword-only `sparsify`, added last. It is on `st.table` and, in the
    second step, on `st.dataframe`.
  - The signature parity check lists it as an allowed Blitnoï extension on
    exactly those commands (extensions policy A-6). Any other difference
    fails the check.
- **C-3. Stylers.**
  - With `sparsify` false, a Styler produces the same uuid, CSS and display
    values as on Streamlit.
  - With `sparsify` true, the Styler's own rules are kept verbatim and come
    first.
- **C-4. Portability back to Streamlit** (extensions policy A-7).
  - A script that uses `sparsify` raises `TypeError` on Streamlit.
  - The documentation shows how to pass it only on Blitnoï, with the policy's
    single pattern, a test of `hasattr(st, "ext")`:
    `kwargs = {"sparsify": True} if hasattr(st, "ext") else {}`.
  - On Streamlit, the table is then shown unsparsified, which is legible,
    only less compact.
- **C-5. Convergence with Streamlit** (extensions policy A-5).
  - If Streamlit ships an equivalent, Blitnoï adopts its name and semantics.
    It keeps `sparsify` as an alias for at least one minor release, with a
    deprecation warning.
  - If Streamlit ships a `sparsify` parameter with different semantics on
    either command, Streamlit's meaning wins at the upgrade. The release notes
    describe the change and Blitnoï's replacement.
  - If Streamlit makes sparsification its default for some command, Blitnoï
    follows it on that command as part of the upgrade, as for any other
    rendering change.

---

## 6. Documentation requirements

- **D-1. Docstring.** The `st.table` docstring (and later `st.dataframe`'s)
  documents `sparsify`:
  - its values;
  - the hierarchical rule, with pandas' printed pivot table as the example;
  - that the change is visual only: data, copy and screen readers keep full
    labels;
  - its effect with `hide_index` and `hide_header`;
  - a "Blitnoï extension" marker on the parameter (extensions policy A-6).
- **D-2. README.** The README's "Extensions" section (extensions policy D-1)
  lists `sparsify` with its tier (Tier 0 on `st.table`, Tier 3 on
  `st.dataframe`) and its status, and explains C-4 and why it is not the
  default (N7).
- **D-3. Example.** A short example page shows a `pivot_table` and a
  `crosstab`, each with and without `sparsify`, in all three border modes.

---

## 7. How it can be delivered (non-normative)

This section records the constraints that shape implementation. It does not
prescribe a design, which belongs in a technical design document.

Blitnoï serves Streamlit's frontend of the pinned release and speaks its
protobuf protocol. Under extensions policy F-1, each part uses the lowest
frontend tier that meets its need. Given §2.4:

| Part | Tier | Why |
|---|---|---|
| `st.table` | **Tier 0** | The stock Table chunk already applies the Styler CSS that Blitnoï sends (§7.1). |
| `st.dataframe` | **Tier 3** | No Tier 0 hook survives a client-side sort (§7.2). Tiers 1 and 2 do not apply: CSS cannot reach glide's canvas, and a new component would replace an existing element. |

### 7.1 `st.table`: reachable with the unchanged frontend (Tier 0)

The Table chunk has no spans. But it already honors one channel that Blitnoï
controls entirely: `ArrowData.styler`.

- `styles` is injected verbatim in a `<style>` element.
- The table carries `id="T_<uuid>"`.
- Every index cell carries a unique id (`T_<uuid>_level<n>_row<r>`).
- Every header cell carries the classes `col_heading level<l> col<c>`.

For a sparsified table, Blitnoï can therefore:

1. send a styler payload even for a plain DataFrame, with:
   - the default uuid that Streamlit already derives from the element's
     position (`_default_uuid`);
   - an empty caption;
   - display values that are a copy of the table's shape with **null data
     cells**, so that the frontend falls back to its normal formatting
     (`displayContent || format(...)`);
2. append CSS rules scoped to `#T_<uuid>`:
   - for suppressed index cells: transparent text on the cell and its
     descendants, which keeps the text in the accessibility tree and in
     copied text (FR-6);
   - for every cell of a row run but the last: `border-bottom: none`;
   - for the first cell of a row run: `vertical-align: top`;
   - for header runs: transparent text on suppressed cells, `border-right:
     none` inside the run, and `overflow: visible` on the shown label, so
     that it extends over its run;
3. for a Styler, append these rules after the Styler's own.

This is Tier 0: the change travels in an existing proto field
(`ArrowData.styler`), in a content format the stock frontend already
interprets. It is sent only when `sparsify` asks for it (P-2). The rules
target only the Styler's own ids and classes, never the generated
`st-emotion-cache-*` classes, and nothing is added to `index.html`.

Trade-offs and limits:

- **Visual, not structural.** The table keeps one cell per row and level.
  - The label cannot be vertically centered in its group: it sits at the top,
    as pandas' HTML does.
  - When a tall table scrolls (`height` set), the label can scroll out of view
    while the rest of its group is visible. pandas' HTML behaves the same.
  - Screen readers hear every row's full header, which is arguably better
    than a `rowspan`.
- **Contract.** The approach relies on the id and class scheme of the Table
  chunk. That scheme mirrors pandas' Styler classes and has been stable,
  but a frontend upgrade must re-verify it. A dedicated parity check
  (AC-10) catches regressions.
- **Specificity.** ID selectors outrank the emotion class styles.
  Transparent text on descendants needs `!important`, because the Markdown
  wrapper inside each cell may set its own color.

### 7.2 `st.dataframe`: not reachable with the unchanged frontend (Tier 3)

- glide cannot span rows. Its maintainer does not plan it (#487).
- The only per-cell hook that Blitnoï controls is the Styler's `color`,
  `background-color` and `font-weight`. Transparent text is possible, but it
  is tied to the **original** row positions.
  - After a client-side sort, the blanks follow their rows and end up
    under the wrong group. That violates FR-11, and no protobuf field
    disables sorting for eagerly loaded data.
- Options:
  - **A. Proto extension and a pinned bundle patch (Tier 3).**
    - A Blitnoï-only field carries the requested axes. It follows Tier 3's
      rules on how the data travels:
      - it is declared in a separate Blitnoï `.proto` file under
        `crates/blitnoi-proto/proto/blitnoi/`, in a message that mirrors
        Streamlit's `Dataframe`. The vendored `Dataframe.proto` stays
        unmodified;
      - Blitnoï appends that message's encoding to the `Dataframe` encoding,
        which merges them on the wire;
      - its field number is in the range 1000–1999 and is recorded in the
        registry file;
      - no member is added to a Streamlit `oneof`;
      - the field is sent only when `sparsify` requests an axis (P-2). The
        stock frontend skips unknown fields.
    - A small patch to the DataFrame chunk wraps glide's `drawCell` hook,
      which is present in the bundle. For index columns, it compares each
      displayed row with the one above in the **current** display order, and
      skips the text when the rule of FR-4 applies. The horizontal grid line
      cannot be skipped there: glide draws the lines after the cells, across
      whole rows (FR-11).
      - It changes a small piece of drawing logic, and only when the field is
        present. It changes no layout (column widths, row heights) and no
        styles of existing elements.
      - It is documented as Tier 3 requires: this specification, the chunk
        it touches, and what it changes.
    - This is correct after sorting by construction. Copy, search and
      selections are untouched, because the data is untouched.
    - `scripts/fetch-streamlit-frontend.py` applies the patch after it
      verifies the bundle's checksum. The checksum of the patched chunk is
      recorded next to the bundle's. A patch that no longer applies fails the
      fetch loudly, and it is re-ported with each Streamlit upgrade.
      *2026-11-24:* 0.25.0 replaced the minified bundle and
      `scripts/fetch-streamlit-frontend.py` with the build from source
      (`scripts/build-session-frontend.py`), where the patch is a
      source diff of `frontend/patches/series` and one that no longer
      applies fails the build.
  - **B. Blank the labels server-side with lazy loading.**
    - Force `lazy` mode with server-side sorting, and send blanked labels
      that are recomputed after every sort.
    - This needs no frontend change.
    - **Not recommended.** Lazy mode drops selections, search, CSV download
      and Styler support, and copying yields blanks (N4, N5).
  - **C. glide's row grouping.** The code is in the bundle, but Streamlit does
    not wire it. It gives collapsible group rows, not the pandas look. It
    still needs a patch, and it answers #8157 better than this request.
  - **D. Upstream.** Contribute row drawing to glide (#487) or the Streamlit
    frontend, and adopt it when it ships. This can be pursued alongside A.

### 7.3 Suggested delivery order

1. `st.table` with `sparsify` on both axes, through the styler channel
   (§7.1, Tier 0), with validation, `AppTest` and documentation. There is no
   frontend change, and this is exactly what the issue asks for.
2. `st.dataframe` row sparsification through option A (Tier 3).
   - The parameter is added to `st.dataframe` only when this step ships, so
     no call is ever accepted without rendering.
   - Delivered, without removing the grid lines: `Dataframe` field 1001
     (`crates/blitnoi-proto/proto/blitnoi/Dataframe.proto`), and the patches
     `frontend/patches/5370-sparsify-decode.toml` and
     `5370-sparsify-grid.toml`, which wraps the `drawCell` Streamlit hands
     to glide. glide's own code is untouched.
   - Delivered next: the grid lines inside a run, through
     `frontend/patches/5370-sparsify-lines.toml`. Streamlit hands glide the
     same rule, as `blitnoiJoin` in its `experimental` props, and glide's grid
     drawing leaves out, in each row's line, the segment of each index
     column whose cell continues a run.
     *2026-11-24:* 0.25.0 removed the minified bundle with its `.toml`
     patches and `scripts/fetch-streamlit-frontend.py`; the source
     patches of `frontend/patches/series` carry this change.
3. More header levels in `st.dataframe`, if glide #837 ships upstream (§9,
   Q7).

---

## 8. Acceptance criteria

- **AC-1. Parity.**
  - `tests/test_streamlit_parity.py` and `compat/run_e2e.py` give the same
    results as before the change.
  - A new parity scenario checks that `st.table` with a row and column
    `MultiIndex`, without `sparsify`, produces exactly Streamlit's protobufs,
    with no styler payload.
- **AC-2. Rows.** `st.table(pd.pivot_table(df, values="D", index=["A", "B"],
  columns=["C"]), sparsify="index")` renders:
  - the level-0 labels `one`, `three` and `two` visible once each, in the
    first row of their group;
  - no visible text in the other level-0 cells;
  - no horizontal border inside a group in the level-0 column;
  - every level-1 label visible;
  - data cells pixel-identical to the unsparsified table.
- **AC-3. Hierarchy.**
  - For the index `[("a","x",1), ("a","x",2), ("b","x",1), (nan,"y",1),
    (nan,"y",2)]`, the pattern of visible labels equals the `is_visible`
    pattern of pandas' `Styler._translate(True, True)`.
  - In particular, `x` is visible in the third row, and the two `nan` rows
    form one run.
  - For `[("a","x"), ("a","x"), ("a","y")]`, the innermost labels are all
    visible.
- **AC-4. Columns.** For `columns=pd.MultiIndex.from_product([["Decision Tree",
  "Regression"], ["Tumour", "Non-Tumour"]])` with `sparsify="columns"`:
  - "Decision Tree" and "Regression" each appear once, left-aligned over their
    two columns, with no vertical border inside each run;
  - the second header row is unchanged.
- **AC-5. Axes.**
  - `"index"` leaves the header rows identical to Streamlit's.
  - `"columns"` leaves the index cells identical.
  - `True` does both.
- **AC-6. Hidden parts.**
  - `hide_index=True` with `sparsify=True` renders the same table as
    `hide_index=True` with `sparsify="columns"`.
  - `hide_header=True` with `sparsify=True` renders the same as with
    `sparsify="index"`.
- **AC-7. Styler.**
  - The advanced Styler example of Streamlit's `st_table.py` e2e page, with
    `sparsify=True`, keeps its formats, colors, hover rule and caption.
  - Its screenshot differs from the unsparsified one only in suppressed
    labels and inner borders.
- **AC-8. Full labels.**
  - In a sparsified table, every index `<th scope="row">` has its full label
    as text content.
  - The accessibility tree names each row header with its full label.
  - Selecting the table and copying it yields every label.
- **AC-9. Validation.**
  - `st.table(df, sparsify="both")` raises the `StreamlitValueError` of FR-7,
    with `error_id` `sparsify-invalid-value`.
  - `sparsify=None` behaves as `False`.
  - Second step: `st.dataframe(df, lazy=True, sparsify=True)` raises
    `lazy-sparsify-unsupported`.
- **AC-10. Frontend contract.** A test loads a sparsified table in the pinned
  bundle and checks that:
  - the table's id and the index cells' ids and classes match the scheme
    that the CSS rules target;
  - suppressed cells have a computed color of `transparent`.
  It fails if a frontend upgrade changes the scheme.
- **AC-11. Border modes.** Screenshots with `border=True`,
  `border="horizontal"` and `border=False` match FR-5.
- **AC-12. `AppTest`.**
  - `at.table[0].value` equals the input DataFrame.
  - `at.table[0].sparsify` returns the normalized value.
- **AC-13. `st.dataframe` (second step).**
  - With `sparsify="index"`, after the viewer sorts by a data column, runs
    reflect the sorted order: no suppressed label sits under another group.
  - Copying a range and downloading CSV give full labels.
  - A row selection returns the right positions.
  - Changing `sparsify` between reruns keeps the selection.
- **AC-14. Tier 3 patch (second step).**
  - `scripts/fetch-streamlit-frontend.py` applies the patch to the pinned
    bundle, and the patched chunk matches its recorded checksum.
  - The extension field is declared under
    `crates/blitnoi-proto/proto/blitnoi/`, with a number in 1000–1999 recorded
    in the registry. The vendored `.proto` files are unchanged.
  - `st.dataframe` without `sparsify` sends no extension field, and
    `compat/run_e2e.py`, run against the patched bundle, gives the same
    results as against the stock bundle.
    *2026-11-24:* 0.25.0 removed the minified bundle and
    `scripts/fetch-streamlit-frontend.py`: the frontend is built from
    source, and the browser tests compare it with Streamlit and with a
    reference recorded from the patched bundle.
  - The stock (unpatched) bundle renders a sparsified `st.dataframe` as an
    unsparsified one, without errors.
- **AC-15. Signatures and docstrings.**
  - The signature parity check passes with `sparsify` in its allowlist for
    `st.table` (and `st.dataframe` from the second step), and fails on any
    other difference.
  - The docstrings mark `sparsify` as a "Blitnoï extension".

---

## 9. Open questions

- **Q1. Parameter name.** The recommendation is `sparsify`, with
  `bool | "index" | "columns"`.
  - It is pandas' own word, from `to_string`, `to_html` and `to_latex(sparsify=…)`.
  - Alternatives:
    - two booleans, `sparse_index` and `sparse_columns`, as in
      `Styler.to_html`: precise but verbose;
    - `merge_cells`, as in `to_excel`: it promises real merged cells, which
      Blitnoï cannot draw (§7).
  - Extensions policy A-4: `sparsify` is unused in Streamlit 1.63. Before
    implementation, Streamlit's main branch and its open specifications and
    pull requests must also be checked. If the maintainers have proposed a
    name for this feature, Blitnoï uses it instead.
- **Q2. A configuration option for the default.** Should an opt-in option
  such as `blitnoi.table.sparsifyMultiIndex = true` let operators sparsify
  every table without changing code?
  - Recommendation: **not now**. Keep the per-call parameter until users ask
    for more.
  - If it is added, it must default to false (C-1), and it must not affect
    `st.dataframe` until the second step ships.
  - Its name is settled by the extensions policy (§4, K-1 to K-5):
    - `blitnoi.table.sparsifyMultiIndex`, written as `sparsifyMultiIndex`
      in a `[blitnoi.table]` table of `config.toml`, never in a Streamlit
      section (K-2);
    - set also by `STREAMLIT_BLITNOI_TABLE_SPARSIFYMULTIINDEX` and by
      `--blitnoi.table.sparsifyMultiIndex` (K-3);
    - readable with `st.get_option`, and `st.set_option` follows
      Streamlit's rules (K-4);
    - Streamlit reports the table as not a valid option and ignores it,
      and the documentation says so (K-5).
- **Q3. Delivery option for `st.dataframe`.**
  - Recommendation: **option A**, the proto field and `drawCell` patch,
    together with upstream work (D).
  - Do not expose the parameter on `st.dataframe` before it renders.
  - Resolved by the extensions policy (§5, Tier 3): option A, a Tier 3 patch
    on the pinned bundle, with the extension field declared in a separate
    Blitnoï `.proto` file in the 1000–1999 range (§7.2). Upstream work (D) may
    continue alongside it.
- **Q4. Namespacing.** The README says extensions will be "optional and
  namespaced". A keyword parameter on an existing command is optional but not
  namespaced.
  - Recommendation: allow extension parameters that satisfy C-1, and update the README
    wording.
  - Resolved by the extensions policy (§3, A-1, and §6, D-2): `sparsify` is a
    keyword-only parameter on `st.table` and `st.dataframe`, not a name
    under `bn.ext`. The README's "optional and namespaced" wording becomes a
    pointer to A-1 and A-2.
- **Q5. Honoring `Styler.hide()`.** Streamlit 1.63 displays hidden index levels
  and rows.
  - Recommendation: keep parity, and let runs include them.
  - Revisit only if Streamlit starts honoring `hide()`.
- **Q6. Group labels while scrolling.** Should a scrolled `st.table` (with
  `height` set) repeat a run's label at the top of the viewport?
  - Recommendation: **no**. pandas does not do it, and the unchanged
    frontend cannot do it cleanly.
- **Q7. More than two header levels in `st.dataframe`.**
  - Recommendation: track glide #837 upstream. Do not patch the grid's header
    drawing in Blitnoï: the patch would be large and costly to re-port.
  - Resolved by the extensions policy (§5, Tier 3, patch size): no Blitnoï
    patch. A Tier 3 patch never changes the layout of existing elements, and
    more header rows would. Blitnoï tracks glide #837 upstream.
- **Q8. Collapsible grouping** (#8157, #8530, glide row grouping).
  - Recommendation: a separate specification. It is an interactive feature
    with its own state and API.

---

## Appendix A. Evidence

- Issue #5370 (raw JSON saved in the session scratchpad):
  - opening post: sfc-gh-kbregula, 2022-09-19, 138 👍;
  - maintainers: jrieke (2022-09-21), lukasmasuch (2023-12-30, 2024-09-24
    and 2025-06-19);
  - most endorsed comment: iiLaurens (2023-02-28, 29 reactions);
  - other comments: PaleNeutron (2023-03-28), rishabhbhatt009 (2023-08-28),
    luk-v (2023-09-11), mk-shinohara (2024-05-27), adraughon (2025-02-05,
    9 reactions), ghilesmeddour (2025-06-19), jnegri-ornatx (2025-07-17)
    and Ralfons-06 (2026-07-01).
- PR #9483 ("Support hierarchical (multi-index) column headers in
  `st.dataframe`", merged 2024-09-25): "glide-data-grid currently only
  supports two levels of headers. If there are more than two header levels,
  we join all other levels together in the group header row."
- glide-data-grid #487 (open since 2022-08-30): jassmith, "not something I
  intend to implement for quite a while". #837 (open since 2023-12-29)
  proposes `group?: string | string[]`.
- Streamlit 1.63.0 Python sources (`.venv/.../streamlit`):
  - `elements/lib/pandas_styler_utils.py`: `_translate(False, False)`;
  - `elements/widgets/data_editor.py`: `_is_supported_index`,
    `_fix_column_headers`, `data-editor-unsupported-index-type`;
  - `dataframe/lazy_df_source.py`: `lazy-multiindex-columns`;
  - `elements/table.py`: `hide_header` covers "all levels of `MultiIndex`
    headers".
- Frontend bundle, `frontend/build/static/js/`:
  - `Table.DFPGIIHb.js`: header rows from `Rt`, one `<th>` per cell, no
    spans except the empty cell;
  - `pandasStylerUtils.WkIzcdUe.js`: `rt`/`it` parse tuple headers, `zt`
    gives index cells `T_<uuid>_level<n>_row<r>` and no display content,
    `dt` gives the table the id `T_<uuid>`;
  - `DataFrame.CUYs_84n.js`: `$h` (title = last level, group = others joined
    with `" / "`), `tg` (pinned `_index-<n>` columns), `Xh`/`Zh` (the three
    CSS properties read), the `span` of the empty row, the unused
    row-grouping code and the `drawCell` hook.
- Snippets run with `uv run python` (pandas 3.0.5, pyarrow 25):
  - the Arrow schema of a row and column `MultiIndex`;
  - the output of `Styler._translate(True, True)` (`rowspan`/`colspan` and
    `is_visible`), including missing labels and duplicate tuples;
  - `Styler.hide` levels and rows still present in the Arrow data.
- Blitnoï: `python/blitnoi/_dataframe_util.py` (`styler_output`,
  `_translate(False, False)`), `python/blitnoi/_data.py` (`table`,
  `_styler_fields`, `_default_uuid`), `python/blitnoi/_data_editor.py` and
  `python/blitnoi/_lazy_dataframe.py`.

## Appendix B. Glossary

- **MultiIndex:** a pandas index with several levels, on rows or on columns.
- **Sparsified:** a rendering in which a label that repeats the one before it
  (with the same parent labels) is not shown.
- **Run:** a shown label and the suppressed labels that follow it at the same
  level.
- **Styler channel:** the `ArrowData.styler` fields (`uuid`, `caption`,
  `styles`, `display_values`) that the frontend applies to `st.table` and,
  partly, to `st.dataframe`.
