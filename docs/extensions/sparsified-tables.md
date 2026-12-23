# Sparsified tables

A table with a multi-level index or header, as `pivot_table` and `groupby`
make, repeats every label on every row. With `sparsify`, a label that
repeats the one above it, or to its left, shows once, at the start of its
group, as pandas prints it:

```python
st.table(pd.pivot_table(df, values="D", index=["A", "B"], columns="C"), sparsify=True)
```

- `True` does the rows and the headers, `"index"` the rows, `"columns"`
  the headers.
- It works with a Styler, whose formats and styles stay.
- The labels are only hidden: screen readers still read, and copies still
  hold, every one of them.
- `st.dataframe` takes it too, for the rows, through Blitnoï's frontend: in
  the order the grid shows, so that sorting by a column regroups the
  labels as pandas would print the sorted frame. A search match shows its
  label, and a run has no horizontal grid line in its index column.
  `"columns"` adds nothing there, since the grid already groups the upper
  header levels. It cannot be used with
  `lazy=True`; with `lazy=None`, the rows load at once.
- `AppTest`'s tables and dataframes tell the value as `sparsify`.
