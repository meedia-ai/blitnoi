# Cell tooltips

A column of `st.dataframe` or `st.data_editor` can show, when the pointer
rests on a cell, the value of another column in the same row
([specification](../specs/speci_issue_7564.md)), as a Streamlit engineer
proposed on #7564:

```python
st.dataframe(
    cars,
    column_config={
        "Car": st.column_config.TextColumn(tooltip_field="Description"),
        "Description": None,  # hidden, still read for the tooltips
    },
)
```

- **Every column type** takes `tooltip_field`, keyword-only: `Column`,
  `TextColumn`, `NumberColumn`, `DatetimeColumn`, `LinkColumn`... The
  tooltip column is any column of the data, hidden or not; the index is not
  one.
- **What shows** is the value as text, rendered as Markdown: `**bold**`,
  links and lists, no HTML. An empty or missing value shows nothing. Build
  the column with pandas for anything richer, such as the exact date behind
  a relative one.
- **Not with lazy dataframes**: `lazy=True` raises
  `lazy-tooltip-unsupported`, and `lazy=None` sends every row. Cells being
  edited or added in a data editor have none.
- **On Streamlit**, `tooltip_field` is an unknown argument; a script meant
  for both passes it only when `hasattr(st, "ext")`.
