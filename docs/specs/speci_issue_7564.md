# Functional specification: tooltips on the cells of a dataframe

| | |
|---|---|
| Source request | [streamlit/streamlit#7564](https://github.com/streamlit/streamlit/issues/7564), "Tooltip on cell hover for st.dataframe" |
| Related requests | [#10553](https://github.com/streamlit/streamlit/issues/10553) (`Styler.set_tooltips()`, closed for `st.table`), [#6894](https://github.com/streamlit/streamlit/issues/6894) (HTML in cells), the forum's "Hover / Events on cells" (2026-03) |
| Status | Delivered on 2026-10-01: `tooltip_field` on every column of `st.column_config` ([Extensions](../extensions/cell-tooltips.md)); part of the round of the forum review ([evaluation](new_features.md#12-seventh-round-the-forum-review-of-2026-10-01)) |
| Date | 2026-10-01 |
| Baseline | Streamlit 1.69.0 |
| Written against | The Streamlit release of that date, and Blitnoï at `6752027` |
| Policy | [Blitnoï extensions policy](extensions_policy.md) |
| Builds on | The grid's own tooltips: the bundle shows a cell's `tooltip`, as Markdown, when the pointer rests on it |

---

## 1. Summary

A dataframe shows a value per cell; the reader often wants the story behind
it: a full description behind a short name, an exact date behind "3 days
ago", the source of a figure. #7564 asks for a tooltip on each cell, and a
Streamlit engineer proposed its API there: `tooltip_field`, in a column's
config, naming the column of the data whose value each cell shows on hover.
Blitnoï implements that proposal, under its name (policy, A-4):

```python
st.dataframe(
    cars,
    column_config={
        "Car": st.column_config.TextColumn(tooltip_field="Description"),
        "Description": None,  # hidden, but read for the tooltips
    },
)
```

The grid of the pinned bundle already shows a cell's `tooltip`, as Markdown,
for its own messages. A patch of the grid's chunk gives a cell the value of
the tooltip column in its row (Tier 3); the column's position travels in the
column config, as JSON the stock bundle ignores.

## 2. Understanding the need

- **#7564**, opened 2023-10-17, 58 👍, open. The comments: tooltips for long
  texts, for the exact datetime behind a relative one, for a summary of the
  row; the engineer's API proposal with `tooltip_field`.
- **#10553**: `Styler.set_tooltips()` broke `st.dataframe` and
  `st.table`; Streamlit made `st.table` show them, and said `st.dataframe`
  would not, "for technical reasons", but might through `column_config`.
- **The forum, 2026-03**: "I could not find a way to have a tooltip for
  each cell". The answer: no way.
- **The bundle**: the grid's tooltip hook shows, for a hovered cell, its
  error, the "required" message, or its `tooltip` when not empty, rendered
  as Markdown without HTML, in `stDataFrameTooltipContent`. No column type
  sets it from the data.

## 3. Goals and non-goals

- **G1.** Every column type takes `tooltip_field`, in `st.dataframe` and
  `st.data_editor`.
- **G2.** The tooltip column may be hidden, and may be any column of the
  data, the index excepted.
- **G3.** Without it, the configs and the messages are Streamlit's.
- **Non-goals.** `Styler.set_tooltips()` in `st.dataframe`; a format
  function building a tooltip from the row (the script builds the column);
  HTML in tooltips; tooltips of lazy dataframes, whose rows arrive in pages
  from another path of the grid; tooltips of cells being edited or added.

## 4. Functional requirements

- **FR-1. The parameter.** Every function of `st.column_config` takes
  `tooltip_field` (str or None, default None), keyword-only, last. The
  config it returns holds `tooltip_field` only when it is given: without
  it, the config is Streamlit's, key for key.
- **FR-2. The position.** `st.dataframe` and `st.data_editor` replace each
  `tooltip_field` by `blitnoi_tooltip`, the position the browser reads the
  column at: the number of index columns of the data, as the grid counts
  them from pandas' metadata (a range index counts), plus the column's
  place among the data's columns. A name that is not a column of the data
  raises `StreamlitAPIException`, `error_id="tooltip-field-unknown"`.
- **FR-3. The patch `7564-cell-tooltips`.** The grid's column loader copies
  `blitnoi_tooltip` onto the column; a cell of the data of such a column,
  not an error cell, gets the value at that position in its row, as text,
  for its `tooltip`, unless the value is missing or empty.
- **FR-4. What shows.** The grid's own tooltip, as Markdown: `**bold**`
  is bold, HTML is not rendered. Errors and the "required" message keep
  priority.
- **FR-5. Lazy dataframes.** `lazy=True` with a `tooltip_field` raises
  `lazy-tooltip-unsupported`; `lazy=None` sends every row, as with
  `sparsify`.

## 5. Compatibility requirements

- **C-1.** Without `tooltip_field`, the column config JSON, and so the
  messages, are Streamlit's; the patched grid renders as the stock one.
- **C-2.** The stock bundle ignores `blitnoi_tooltip`: the page shows no
  tooltip, and nothing else changes.
- **C-3.** On Streamlit, `tooltip_field` is a `TypeError`; a portable script
  tests `hasattr(st, "ext")` (A-7).

## 6. Documentation requirements

- **D-1.** `docs/extensions.md`: a section "Cell tooltips"; a row in the
  table.
- **D-2.** The README gains a row.
- **D-3.** Two examples: a catalog whose short names show their full
  description, and a timeline whose relative dates show the exact one.

## 7. Delivery (non-normative)

- `column_config.py`: a decorator that adds the parameter to every column
  function, with its signature and its "Blitnoï extensions" entry.
- `_data.py`, `_data_editor.py`: the position, from the frame or the Arrow
  schema.
- `frontend/patches/7564-cell-tooltips.toml`: two replacements in the
  `DataFrame` chunk.
  *2026-11-24:* Blitnoï removed the minified bundle with its `.toml`
  patches and `scripts/fetch-streamlit-frontend.py`; the source patches of
  `frontend/patches/series` carry this change.
- Tests: `test_cell_tooltips.py` (signatures, configs, positions, errors),
  `test_cell_tooltips_browser.py` (the tooltips read in Chromium).

## 8. Acceptance criteria

1. With `tooltip_field="Notes"` and `Notes` hidden, the pointer on a cell of
   the column shows the row's note, its Markdown rendered.
2. An empty note shows no tooltip; a column without `tooltip_field` shows
   none.
3. The same holds for an Arrow table, and for `st.data_editor` with an index.
4. `TextColumn("Car")` equals Streamlit's config, key for key.
5. An unknown name raises `tooltip-field-unknown`; `lazy=True` raises
   `lazy-tooltip-unsupported`.
