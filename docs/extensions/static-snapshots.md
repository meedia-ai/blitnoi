# Static snapshots

A report built with an app can be handed over as a snapshot: the page as the
app showed it, which any static web server serves (nginx, object storage,
`python -m http.server`), with no Python and no app server. Charts keep
their zoom and hover, tables their scrolling and sorting, tabs and
expanders still open; widgets are frozen at their values.

```bash
blitnoi export report.py -o report/          # a folder
blitnoi export report.py -o report.zip       # the folder in a zip file
blitnoi export report.py -o report.html      # one file, which opens from disk
blitnoi export report.py --page sales --query-string "region=EU" -o eu.zip
blitnoi export report.py -o s3://reports/kpi/report.zip   # one object
blitnoi export report.py -o s3://reports/kpi/latest/      # a site, as objects
```

```python
at = AppTest.from_file("report.py").run()
at.selectbox(key="region").select("EU").run()
at.export("reports/eu.zip")
```

- The script runs once, headlessly, as in `AppTest`, with the config,
  flags and secrets `blitnoi run` reads. `--no-sidebar` leaves the sidebar
  out, `--timeout` limits the run, `--allow-errors` writes the page of a
  script that raised, and `--force` replaces the output: a site an export
  wrote, or a file, never a folder of yours (`-o . --force` is refused,
  and removes nothing). The command exits with 1 when the script raised, 2
  for invalid arguments and 3 when the run took too long.
- **In a store.** `-o` and `AppTest.export()` also take a location in
  object storage (see "Files in object storage"), with the environment's
  credentials; `AppTest.export()` takes a `StorageLocation` too, and
  returns the URL. A zip or HTML export is one object; a site's objects
  replace those under its prefix, the stale ones deleted once the new ones
  are written, and a site is never written at a bucket's root. An existing
  object, or a prefix that holds objects, is replaced only with `--force`.
- A snapshot holds the frontend `blitnoi run` serves, byte for byte, the
  page in the session protocol's snapshot format, and its media, so it keeps working when Blitnoï or the app change. It holds
  no session state, secrets or source code, and nothing that tells the
  server's paths or IDs.
- Custom components cannot work without a server: a warning takes their
  place.
- A folder or a zip file needs a web server: browsers do not run the
  frontend's modules from files opened from disk. A single HTML file opens
  from disk, or from an email: it holds the modules, which it loads from
  itself, and leaves out those of Plotly, deck.gl, Graphviz and Mermaid when
  the page shows none of their elements, and the fonts no text uses. It was checked in Chromium and
  Firefox.

Viewers can download the page they look at, with the values they chose,
once the deployment sets `blitnoi.export.inAppSnapshots = true`
(`STREAMLIT_BLITNOI_EXPORT_IN_APP_SNAPSHOTS`), which makes each session keep
the messages of its page:

```python
st.download_button(
    "Download this report",
    data=bn.ext.export.snapshot,
    file_name="report.zip",
    mime="application/zip",
    on_click="ignore",
)
```

`bn.ext.export.snapshot()` gives the zip file's bytes. A callback can call
it too, and gets the page as it was before the interaction; the script
itself cannot, while its page is not complete. Lazy dataframes are
written with all their rows.

## PDFs and images

The same page can be handed over as a document: a PDF to attach, print or
file, or a PNG of the whole page to post in a chat or a slide. A headless
Chromium renders the snapshot, which needs Playwright and a browser where
the export runs:

```bash
pip install "blitnoi[pdf]" && playwright install chromium

blitnoi export report.py -o report.pdf               # A4, the report layout
blitnoi export report.py -o report.pdf --paper letter --landscape
blitnoi export report.py -o report.png               # the whole page, 2560 pixels wide
blitnoi export app.py --all-pages -o app.pdf         # every page, in one PDF
blitnoi export report.py -o s3://reports/kpi/2026-W39.pdf
```

```python
at.export("reports/eu.pdf", paper="letter")

st.download_button(
    "Download as PDF",
    data=functools.partial(bn.ext.export.snapshot, format="pdf"),
    file_name="report.pdf",
    mime="application/pdf",
    on_click="ignore",
)
```

- **The report layout** (the default) prints what paper cannot click to
  see:

  | In the page | In the PDF or PNG |
  |---|---|
  | `st.expander`, `st.status` | Open. |
  | `st.tabs` | Every tab, in order, each in an open expander with its label. |
  | `st.popover` | Its content, in an open expander with its label. |
  | `st.dataframe`, `st.data_editor` | A static table of the columns it showed (order, hidden columns, labels, hidden index), its numbers written as the grid writes them, cut to `--max-rows` rows (10,000; 0 for all). Below a cut table: "Showing the first 10,000 of 1,250,000 rows." |

  `--layout screen` (`layout="screen"`) prints the page as the viewer saw
  it instead: the active tab, the open expanders, a dataframe's visible
  rows.
- **Numbers** in a dataframe's table read as in the grid: four decimals at
  most by default, the `step` of a `NumberColumn`, its printf-style
  `format`, and the "plain", "localized", "percent", "dollar", "euro",
  "yen" and "accounting" presets, in English. "compact", "scientific",
  "engineering" and "bytes" read as the default, and dates as pandas
  writes them.
- **A PDF** has selectable text, tables that split across sheets with
  their header repeated, charts and images that stay whole, headings kept
  with what follows, a footer with the page's title and `page / pages`
  (`--no-footer` leaves it out), bookmarks from the headings, clickable
  links, and tags that screen readers follow, with the images' `alt`.
  Sheets: `--paper` a4 (default), letter, legal, a3, a5 or tabloid, and
  `--landscape`. Two exports of one page have the same text and layout,
  not the same bytes: Chromium writes the time into the file.
- **A PNG** is laid out `--width` CSS pixels wide (1280) with
  `--pixel-ratio` device pixels per CSS pixel (2), with the print styles,
  up to 65,535 pixels tall.
- **Waiting.** The browser prints once every element has drawn, the fonts
  and images have loaded, the layout has settled and the network has been
  quiet for half a second,
  within `--render-timeout` seconds (60). The command exits with 3 when the
  page was not ready in time, naming what it waited for, and with 4 when
  there is no browser to render with.
- **Remote content.** From the command line and `AppTest`, the images,
  videos and frames the page loads from elsewhere are fetched, intranet
  ones included, and the command lists their hosts. From a running app,
  nothing is fetched unless `blitnoi.export.renderRemoteContent = true`: the
  server would otherwise fetch URLs that the page's content chooses.
- **The browser** is Playwright's Chromium, or `blitnoi.export.browser =
  "chrome"`, `"msedge"` or a path. It runs in its sandbox, which Ubuntu
  23.10 and later refuse to unprivileged users, and which a container run as
  root lacks: there, set `blitnoi.export.browserSandbox = false`
  (`STREAMLIT_BLITNOI_EXPORT_BROWSER_SANDBOX=false`).
- **Several pages.** `--page` given several times, or `--all-pages`, puts
  pages of the app in one PDF, each on new sheets, numbered through the
  whole document; `AppTest.export("all.pdf", pages="all")` does the same.
  The pages run in turn in one session, as a viewer going from one to the
  next, and share its session state; the sidebar is the first page's.
  Not from a running app, whose session keeps its current page only.
- **In a running app**, with `blitnoi.export.inAppSnapshots`, one browser
  serves every session: it starts with the first render and stops after
  five minutes without one. At most `blitnoi.export.maxRenders` renders run
  at once (2), the others waiting their turn; a browser with one page open
  takes about 150 to 300 MB. A session keeps the messages of its run in
  progress up to 64 MB: a run that streams more, for hours, is not kept,
  and the snapshot stays that of the last complete run.

## The data as a workbook

For readers who rework the numbers rather than look at them, the `xlsx`
format writes the page's tables as one Excel workbook. It needs XlsxWriter,
pure Python, which `blitnoi[all]` includes, and no browser:

```bash
pip install "blitnoi[xlsx]"

blitnoi export report.py -o report.xlsx
blitnoi export report.py --query-string "region=EU" -o s3://reports/eu.xlsx
```

```python
at.export("reports/eu.xlsx")

st.download_button(
    "Download the data",
    data=functools.partial(bn.ext.export.snapshot, format="xlsx"),
    file_name="report.xlsx",
    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    on_click="ignore",
)
```

- **One sheet per table.** Every `st.dataframe`, `st.data_editor` and
  `st.table`, in the page's order, tabs and expanders included, named after
  the heading above it ("Table 1" without one). A lazy dataframe gives all
  its rows, up to Excel's 1,048,575.
- **As shown.** The columns a dataframe showed: its `column_order`, without
  the columns `column_config` hides, under its labels, with its index unless
  hidden.
- **Typed.** Numbers, booleans, dates and times stay what they are, in the
  reader's locale; a datetime with a time zone as its wall time; missing
  values as empty cells. Text stays text: `=1+1` is not a formula, `0123`
  keeps its zero.
- **Formats.** A `NumberColumn`'s `format` or `step` becomes the column's
  Excel number format: "percent", "dollar", "euro", "yen", "accounting",
  "localized", "scientific", "engineering", and printf-style formats with
  one `%d` or `%.2f`. Excel shows them with the reader's separators.
- **Each sheet** has a bold, frozen header with a filter, and columns as
  wide as their first hundred values. A first sheet, "Contents", lists the
  sheets with links to them, their rows and columns, and the page's
  metrics.
- **Left out**: the data of charts, which built-in charts reshape for
  Vega-Lite; a viewer's edits in a data editor, and the rows they sorted or
  filtered in the browser.
- The same page gives the same bytes. The command prints `(3 sheets,
  0.4 MB)`, warns when a table or a text went past Excel's limits, and
  exits with 4 without XlsxWriter.
