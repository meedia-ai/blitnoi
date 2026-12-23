# Functional specification: the data of an app page as an Excel workbook

| | |
|---|---|
| Source request | [streamlit/streamlit#12325](https://github.com/streamlit/streamlit/issues/12325), "Support additional export formats for `st.dataframe`" |
| Related requests | [#400](https://github.com/streamlit/streamlit/issues/400) (ability to download data from Streamlit, closed), [#1875](https://github.com/streamlit/streamlit/issues/1875) (export to CSV, closed), [#611](https://github.com/streamlit/streamlit/issues/611) and [#11832](https://github.com/streamlit/streamlit/issues/11832), delivered in Blitnoï as [611](speci_issue_611.md) and [11832](speci_issue_11832.md) |
| Status | Specified and delivered on 2026-09-24 ([Extensions](../extensions/static-snapshots.md#the-data-as-a-workbook)) |
| Date | 2026-09-24 |
| Baseline | Streamlit 1.69.0 |
| Written against | The Streamlit release of that date, and Blitnoï at `26aa13b` |
| Policy | [Blitnoï extensions policy](extensions_policy.md) |
| Builds on | [611](speci_issue_611.md): the snapshot of a page and its three entry points; [11832](speci_issue_11832.md): the columns a dataframe showed |

---

## 1. Summary

A snapshot (611) and a PDF (11832) hand over a page to look at. People who
receive a report built with an app often want to rework its numbers: sort
them, pivot them, check a total, paste them into their own model. Today they
download each table from the dataframe toolbar as CSV, one at a time, with
no formats, and CSV opened in a spreadsheet mangles dates, decimals and
leading zeros depending on the locale.

Blitnoï adds a fourth kind of export, `xlsx`: one Excel workbook with the
data of the page. Each dataframe, data editor and static table becomes a
sheet, named after the heading above it, with the columns it showed, typed
values (numbers stay numbers, dates stay dates), the number formats of its
`column_config`, a frozen header and a filter. A first sheet, "Contents",
lists the sheets with links to them, and the page's metrics.

It comes from the three entry points of 611, with no new API:
`blitnoi export report.py -o report.xlsx`, `at.export("report.xlsx")`, and
`bn.ext.export.snapshot(format="xlsx")` behind a download button. It needs
no browser: the workbook is written from the page's messages by XlsxWriter,
a pure-Python library, in an optional extra.

---

## 2. Understanding the need

### 2.1 Demand signals

- **#12325** (lukasmasuch, a maintainer, 2025-08-26, open,
  `feature:st.dataframe`): "`st.dataframe` allows downloading the data as
  CSV via the toolbar. Maybe we should also support other formats like
  excel, parquet, json, or pdf?"
- **#400** (anhhd, 2019-10-14, 74 reactions, closed): "present csv/excel
  file of the final (with results added) data for download". khalido
  (2019-10-17, 26 reactions) repeats it. It was answered by
  `st.download_button` and the toolbar's CSV.
- **#1875** (2020-08-14, closed) asked for CSV export of dataframes, which
  the toolbar now does.
- The opening post of #611 contrasts the standalone file it wants with "the
  PDF or Excel exports of BI tools": a BI tool gives both, and 611 and
  11832 gave the first.

The demand is modest in reactions; the value is in completing the export
family for the report author, and in the scheduled report, where a workbook
is what finance and operations teams take in.

### 2.2 Needs

- **N1. All the tables at once**, not one CSV per table.
- **N2. Typed values**: numbers, dates and booleans that a spreadsheet
  computes with, whatever its locale.
- **N3. The table as shown**: the columns, their order and labels, and the
  number formats the author chose; not the columns the author hid.
- **N4. Findable**: a sheet named after what the page called the table.
- **N5. Same inputs as the other exports**: query string, `AppTest`
  scenario, the viewer's page.
- **N6. Safe to open**: a value that looks like a formula stays text.

---

## 3. Goals and non-goals

### Goals

- **G1.** Write the tables of one page as an Excel workbook, from the
  command line, from `AppTest` and from a running app.
- **G2.** Keep values typed and tables as shown (N2, N3).
- **G3.** Need no browser, and keep the served app unchanged.

### Non-goals

- An "Excel" item in the dataframe toolbar (#12325's literal ask). It is
  Streamlit's frontend, and would need a patch (Tier 3) for what a download
  button already offers.
- The data of charts. Built-in charts send data reshaped for Vega-Lite
  (melted, with generated column names), and Plotly figures carry theirs in
  JSON: neither is the table the author wrote.
- The viewer's edits in a data editor, or the rows they filtered or sorted
  in the browser: the workbook holds the data the script sent.
- Charts, images or styles drawn in the workbook; formulas.
- Other formats (Parquet, JSON, ODS).

---

## 4. Functional requirements

**FR-1. Format.** `xlsx` joins the formats of 611 and 11832. `--format xlsx`
and `format="xlsx"` name it; a path ending in `.xlsx` gives it. The file is
an Office Open XML workbook that Excel, LibreOffice, Numbers and Google
Sheets open.

**FR-2. What becomes a sheet.** Every `st.dataframe`, `st.data_editor` and
`st.table` of the page, in the order of the page (by their place, tabs,
columns and expanders included, the sidebar's after the main area's), each
with the rows it holds; a lazy dataframe with all its rows. `--no-sidebar`
and `sidebar=False` leave the sidebar's out, as in 611.

**FR-3. Columns.** As the element showed them: for a dataframe or a data
editor, the order of `column_order`, without the columns `column_config`
hides, under the labels it gives, and the index unless it is hidden; for a
static table, its columns, and its index unless `hide_index`. The index's
levels come first, each a column, under their names (blank when unnamed).
Column labels of several levels are joined with " / ".

**FR-4. Values.**

| In the table | In the workbook |
|---|---|
| Integers, floats | Numbers |
| Booleans | Booleans |
| Dates, datetimes, times | Excel dates and times, formatted `yyyy-mm-dd`, `yyyy-mm-dd hh:mm:ss`, `hh:mm:ss`; a column of datetimes that are all midnights as dates; a datetime with a time zone as the wall time of its zone |
| Missing values (`None`, `NaN`, `NaT`) | Empty cells |
| Infinities | The text `inf` or `-inf` |
| Strings | Text, always: a string starting with `=` is not a formula, and one that looks like a number or a URL stays text |
| Anything else (lists, dicts, durations, bytes) | Its text |

A text longer than Excel's 32,767 characters is cut there, and counted in
the warning of FR-8.

**FR-5. Number formats.** A column's `column_config` sets its Excel number
format, which Excel then shows in the reader's locale:

| `NumberColumn` format, or `step` | Excel format |
|---|---|
| `step` with *n* decimals | `0` or `0.00…` (*n* zeros) |
| `"localized"` | `#,##0` with the step's decimals; without a step, `#,##0` for a column of integers and `#,##0.00` for others |
| `"percent"` | `0%`, `0.0%`… (*n* − 2 decimals with a step, `0.00%` without) |
| `"dollar"`, `"euro"`, `"yen"` | `"$"#,##0.00`, `"€"#,##0.00`, `"¥"#,##0` (a step sets the decimals) |
| `"accounting"` | `#,##0.00;(#,##0.00)` |
| `"scientific"`, `"engineering"` | `0.00E+00`, `##0.00E+0` |
| printf-style with one `%d`, `%i`, `%u` or `%.nf` | The same digits, with the text around it quoted: `"$%.2f"` gives `"$"0.00` |
| Anything else, or none | Excel's `General` |

The same formats apply to a `ProgressColumn`'s values.

**FR-6. Sheets.**

- **Names**: the text of the nearest heading above the table on the page
  (`st.title`, `st.header`, `st.subheader`, a Markdown heading is not
  read), without Markdown, cut to Excel's 31 characters, without the
  characters Excel forbids (`[]:*?/\`); "Table *n*" without a heading. A
  name used twice gets " (2)", " (3)"…
- **Layout**: the header row in bold and frozen, a filter on the header,
  column widths from the longest of the header and the first 100 values,
  between 8 and 60 characters.
- **Limits**: Excel holds 1,048,575 rows below the header and 16,384
  columns. A table beyond them is cut, and the Contents sheet and the
  warning of FR-8 say so.

**FR-7. The Contents sheet**, first in the workbook:

- the page's title (its first `st.title`, or its page title);
- a table of the sheets: the sheet's name, linked to it, the element it
  comes from (`dataframe`, `data editor`, `table`), its rows and columns,
  and a note when it was cut;
- when the page has metrics, a table of them: label, value, delta, as the
  page wrote them;
- "This page has no table." when it has none.

**FR-8. The command.** On success:
`Exported page "sales" of kpi.py to kpi.xlsx (3 sheets, 0.4 MB).` Warnings:
`Warning: Table "Orders" was cut to 1,048,575 of 2,000,000 rows (Excel's
limit).`, `Warning: 2 texts were cut to Excel's 32,767 characters.`, and
`Warning: The page has no table: the workbook holds its Contents sheet
only.`

**FR-9. Dependency.** XlsxWriter (BSD-2-Clause), in the extra
`blitnoi[xlsx]`, which `blitnoi[all]` includes since it is pure Python and
needs no download. Without it, the command exits with 4, as for a missing
renderer (11832), and the functions raise `export-no-xlsxwriter`:
`The xlsx format needs XlsxWriter: pip install "blitnoi[xlsx]"`.

**FR-10. Reproducibility.** Two exports of the same page give the same
bytes: the workbook's creation date is fixed (1980-01-01, as the zip's
entries), and nothing else varies (611 FR-14).

**FR-11. Options.** None of 11832's options applies (`--paper applies to
the pdf format only.`, status 2). `--no-sidebar`, `--page`,
`--query-string` and the store outputs of 611 apply as to the other
formats; an xlsx in a store is one object.

**FR-12. Privacy.** The workbook holds the values of the tables the page
received and showed: the columns `column_config` hides are left out. It
holds nothing else of the page: no session state, secrets or source.

---

## 5. Compatibility requirements

- **C-1.** A valid Streamlit script cannot ask for an xlsx export; `blitnoi
  run` serves the same page and messages (P-1, P-2).
- **C-2.** Names: a format of Blitnoï's own `blitnoi export` (A-8),
  `AppTest.export()` (A-3) and `bn.ext.export.snapshot()`. No option.
- **C-3.** Frontend: none. The workbook is written on the server from the
  messages.

---

## 6. Delivery (non-normative)

- A module `python/blitnoi/_workbook.py` reads the snapshot's messages,
  keeps the last element at each delta path, orders them by path, and
  writes the sheets with XlsxWriter in `constant_memory` mode, row by row,
  so that a million-row table does not sit in memory as cells.
- The columns a dataframe showed are those of 11832's report layout
  (`_report`), shared.
- A lazy dataframe is embedded up to Excel's limit, and its count of rows
  kept for the note of FR-6.

---

## 7. Acceptance criteria

- **AC-1.** `blitnoi export report.py -o report.xlsx`, for a page with a
  title, two metrics, a dataframe under "Orders" with a hidden column, a
  label, `column_order`, a euro and a percent column, and a static table
  in a tab, exits with 0 and writes a workbook that openpyxl reads with the
  sheets "Contents", "Orders" and the table's; the "Orders" sheet has the
  columns shown, in order, under their labels, numbers as numbers with the
  formats of FR-5, dates as dates.
- **AC-2.** A string `=1+1` is a string in the workbook.
- **AC-3.** Two exports give the same bytes.
- **AC-4.** A lazy dataframe of 50,000 rows gives a sheet of 50,000 rows.
- **AC-5.** Sheet names: a heading of 40 characters with `/` gives a name
  of 31 characters without it; two tables under one heading give "X" and
  "X (2)"; a table without a heading gives "Table 1".
- **AC-6.** A page without tables gives a workbook with its Contents sheet
  and the warning.
- **AC-7.** Without XlsxWriter, the command exits with 4 and prints the
  install command; `bn.ext.export.snapshot(format="xlsx")` raises
  `export-no-xlsxwriter`.
- **AC-8.** In a running app, a download button with
  `functools.partial(bn.ext.export.snapshot, format="xlsx")` gives the
  workbook of the viewer's page.
- **AC-9.** `--paper a4` with an xlsx output exits with 2.

---

## Appendix A. Evidence

- **Issue #12325.** "Support additional export formats for `st.dataframe`"
  (lukasmasuch, 2025-08-26), open, 5 reactions.
- **Issue #400.** "Ability to download data from Streamlit" (anhhd,
  2019-10-14), 74 reactions, closed; khalido (2019-10-17, 26 reactions).
- **XlsxWriter 3.2.9**: two writes of the same workbook, in
  `constant_memory` mode and not, gave the same bytes with a fixed
  creation date (checked on 2026-09-24).
