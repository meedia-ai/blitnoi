# Functional specification: PDF and image export of an app page

| | |
|---|---|
| Source request | [streamlit/streamlit#11832](https://github.com/streamlit/streamlit/issues/11832), "Export to PDF" |
| Related requests | [#5020](https://github.com/streamlit/streamlit/issues/5020) (a true print to PDF feature, closed), [#297](https://github.com/streamlit/streamlit/issues/297) (add print to PDF, closed), [#10392](https://github.com/streamlit/streamlit/issues/10392) (full-page screenshots capture one screen), [#7815](https://github.com/streamlit/streamlit/issues/7815) (blank space at the start of a print, closed), [#611](https://github.com/streamlit/streamlit/issues/611) (standalone export, [delivered in Blitnoï](speci_issue_611.md); its Q7 asks for this specification) |
| Status | **Delivered on 2026-09-24** ([Extensions](../extensions/static-snapshots.md#pdfs-and-images)): every step of §7.3. §10 records what the delivery settled and learned |
| Date | 2026-09-24 |
| Baseline | Streamlit 1.68.0 (Python API, protobufs and frontend bundle as pinned in `frontend/SOURCE`) |
| Written against | Streamlit 1.64.0, and Blitnoï at `c4234b1` |
| Policy | [Blitnoï extensions policy](extensions_policy.md) |
| Builds on | [611](speci_issue_611.md): the snapshot of a page, `blitnoi export`, `AppTest.export()` and `bn.ext.export.snapshot()` |

---

## 1. Summary

A snapshot (611) answers the people who want to hand over an app page as it
is, interactive. Another group wants a document: a PDF that can be attached,
printed, filed, signed or archived, and an image that can be posted in a chat
or put in a slide. For them Streamlit offers the "Print" item of the app
menu, which opens the browser's print dialog. The item cannot be scripted,
cannot be made to choose "Save as PDF", prints only the active tab, and
prints only the rows of a dataframe that are on screen. Streamlit's
maintainers closed #5020 as solved by that item, and wrote that there is "no
plan for programmatic PDF export".

Blitnoï adds two formats to the export of 611:

- **`pdf`**: the page, laid out for paper, with its text selectable and
  searchable, a footer with page numbers, bookmarks from its headings, and
  tags for screen readers;
- **`png`**: the whole page as one image, however long it is.

Both come from the three entry points 611 already has, with no new API:
`blitnoi export report.py -o report.pdf`, `at.export("report.png")`, and
`bn.ext.export.snapshot(format="pdf")` behind a download button.

Both are the snapshot of 611, rendered by a headless Chromium that Blitnoï
drives through Playwright, an optional dependency. Before it prints, Blitnoï
rewrites the snapshot's messages into a **report layout**, so that the
document holds what a reader of paper cannot click to see: every tab, every
expander open, every row of every dataframe. A prototype on Streamlit
1.64.0's bundle printed a test page in under two seconds, with all 200 rows
of its dataframe as text where the stock print shows ten rows as a picture
(§2.4).

Nothing changes for a Streamlit script, and the app that `blitnoi run` serves
stays byte-identical to Streamlit's (policy P-1 and P-2).

---

## 2. Understanding the need

### 2.1 Demand signals

- **#11832** (jrieke, 2025-07-01, 12 reactions, open, `feature:app-menu`)
  asks for an "Export PDF" item in the app menu. The printing path works,
  but "you can't force the print dialog to choose the PDF printer by
  default, so we'd need to add our own PDF export feature (and a library for
  it)".
- **#5020** (msquaredds, 2022-07-22, 43 reactions, closed 2024-04-17) asked
  for "a true print to PDF feature": analysts share "the resulting pages of
  their analyses … in a static means, such as PDF". What they tried, and
  why it failed:
  - the browser's print, which "will do something like cut off part of the
    current page";
  - copying the results into another tool (JSON into PandaDoc or Google
    Slides), which duplicates visuals that already exist in the app;
  - screenshots, "obviously inefficient".
  The "preferred solution" in the post is to print several pages of an app
  into one PDF. matheusrempel (2022-08-25) had "to either pray that
  printing to pdf works … then having to botch something together using
  plotly and/or fpdf". andfanilo (2022-09-01) shared a CSS and html2canvas
  hack that rasterizes the page into jsPDF, with a list of its defects.
- The maintainers' answer to #5020 was to improve printing: the "Print…"
  menu item (2023), then layout fixes in 1.34 (#8502, sfc-gh-jcarroll,
  2024-04-17). jrieke closed the issue: "I don't see why we'd want to add
  any additional PDF export capability on top of that", and sfc-gh-jcarroll
  added: "a programmatic / API based support to do printing would be handy
  too but this covers the main case".
- **#297** (djouallah, 2019-10-07, 35 reactions, closed) is the same ask in
  2019: "a lot of users [for whom] all what they want just a pdf of the
  report". MarcSkovMadsen (2019-11-08) rejects the static HTML folder that
  tvst proposed: "Users can open pdf files not html". The last comment,
  "any print to pdf update on this???" (AveryData, 2021-01-25), has 32
  reactions.
- **#611** holds the counter-argument: PDF "loses the functionality and
  interactivity" (Samreay). Both hold: 611 serves the recipient who explores,
  this specification the one who files. 611 left PDF out of scope and asked
  for a separate specification built on the snapshot (its Q7).
- **#10392** (redfave, 2025-02-13, open): the browsers' full-page capture
  only takes the visible screen of a Streamlit app. kmcgrady (2025-02-17):
  "the main area is a scrollable container versus leveraging the full
  page".
- **Printing defects fixed one by one** show how fragile the print path is:
  blank first pages (#7722, #7815, fixed in 1.34), dark mode lost after the
  print dialog (#7879), the logo printed at the side (#10165, fixed by
  #10171).

In the three threads, 90 reactions ask for a PDF (12 + 43 + 35), not
counting the 32 on AveryData's comment.

### 2.2 Who needs it

| Persona | Need |
|---|---|
| **Report author** (analyst, data scientist) | Hand a stakeholder a PDF of the page, which looks like the app, without copying charts into another tool. |
| **Automation owner** (scheduled reports) | Produce the PDF from a job, with given inputs, and attach it to an email or put it in a store; know from the exit status when it failed. |
| **Record keeper** (regulated work, audits, engineering records) | File a document that any PDF reader opens in ten years, with the numbers as text. |
| **App viewer** | Click "Download as PDF" and get the page with the values they chose. |
| **Communicator** | Post an image of a dashboard in a chat, a wiki or a slide. |
| **Reader with a screen reader** | Read the PDF's text, headings and table cells in order. |

### 2.3 Needs derived from the discussion

- **N1. Programmatic.** A command or a function makes the file, with no
  dialog and no choice of printer (#11832, sfc-gh-jcarroll on #5020).
- **N2. Complete.** The document holds the whole page, not what fits on one
  screen (#5020's "cut off", #10392) nor what the viewer happened to have
  open: all tabs, collapsed expanders, all rows of the dataframes. On paper
  nothing can be clicked, so what is hidden behind a click is lost.
- **N3. Faithful.** Charts, metrics, colors and fonts look as in the app
  (#5020: the visuals are already good in the app).
- **N4. A real document.** Text is text: it can be selected, searched and
  read aloud. Pages break between elements rather than through them, and
  are numbered.
- **N5. Same inputs as the snapshot.** The command line's query string,
  `AppTest`'s scripted scenario, and the viewer's own page (611 FR-3 to
  FR-5).
- **N6. Not falsified.** When the report layout leaves something out (rows
  beyond a limit), the document says so where it happens.
- Two interpretations are **rejected**:
  - *Rasterizing the page in the viewer's browser* (andfanilo's
    html2canvas and jsPDF). The text becomes pixels, and the script it needs
    in the served page is an approach the policy rejects ("Scripts that
    watch and edit the DOM Streamlit renders").
  - *Rebuilding the report from the elements in Python* (the datapane or
    fpdf pattern, element by element). It is a second renderer that never
    looks like the app, which is what #5020 complains of.

### 2.4 What Streamlit 1.64 and Blitnoï do today

**Streamlit.**

| Feature | What it does | Limits for this need |
|---|---|---|
| App menu, "Print" | Calls `window.print()` on the app's window, or on the embedding window (`index.CcFifQPt.js`). The bundle has print styles: the main area's scroll container gets `overflow: visible`, the header and the particles are hidden, backgrounds print (`print-color-adjust: exact`). | A dialog: no scripting, no default PDF printer. Only the active tab, open expanders and visible dataframe rows. |
| Browser full-page capture | — | Captures one screen (#10392). |
| Dataframe toolbar | CSV of one table. | Data, not a document. |

**Blitnoï.** `blitnoi export` writes a snapshot as a `site`, a `zip` or a
single `html` file (611). Printing a snapshot works as printing the app
does, with the same limits.

**Measured.** A test page (title, three metrics, a Vega-Lite line chart, a
Plotly bar chart, two tabs, a collapsed expander, a 200-row
`st.dataframe`, a 30-row `st.table`, eight paragraphs, two widgets in the
sidebar) was exported with `blitnoi export` and printed by Chromium through
Playwright 1.63 (`page.pdf`, A4), on 2026-09-24:

| | The snapshot as it is | The report layout of FR-4 (prototype) |
|---|---|---|
| Pages | 3 | 7 |
| Second tab | Missing | Present |
| Collapsed expander's content | Missing | Present |
| Dataframe | 10 rows, as a raster image of the canvas (818 × 398 px) | 200 rows, as text |
| `st.table` | 30 rows, as text | 30 rows, as text |
| Charts | Vector (Plotly and Vega-Lite drew SVG) | Same |
| Fonts | Embedded subsets of Source Sans 3 | Same |
| Time, browser start included | 3.2 s (first run) | 1.9 s (a later run) |
| Size | 273 KB | 292 KB; 792 KB with tags and bookmarks |

- With `tagged=True`, `outline=True` and a footer template, Chromium wrote a
  tagged PDF (`Tagged: yes`), bookmarks from the headings (`/Outlines`),
  the page title as the document's title, and "1/7" … "7/7" in the footer.
- The prototype's report layout rewrote three things in `protos.pb` and
  nothing else: the expander's `expanded` set to true; the tab container
  turned into a vertical flex container, and each tab into an open
  expander with the tab's label (the delta paths of the tabs' children stay
  valid, since the blocks keep their places); the `dataframe` element
  replaced by a `table` element with the same Arrow data. The dataframe's
  heading was left alone at the bottom of page 1 in the stock print, a
  defect FR-6 addresses.
- The table's numbers printed with four decimals (`101.2600`) where the
  dataframe showed `101.26`: `st.table` formats floats its own way (FR-4).
- A full-page `page.screenshot(full_page=True)` of the snapshot gave
  1280 × 900 pixels, one screen, as #10392 says. After
  `emulate_media(media="print")`, the same call gave the whole page:
  1280 × 4061 CSS pixels (2560 × 19748 at a pixel ratio of 2, 1.6 MB).
- The first attempt printed `st.table` as empty grey boxes: the elements
  whose chunk loads lazily had not rendered yet when the network went idle.
  Waiting for the page to be ready needs a rule of its own (FR-9).

---

## 3. Goals and non-goals

### Goals

- **G1.** Produce a PDF and a PNG of one page of a Blitnoï app, from the
  command line, from `AppTest`, and from a running app, with the inputs of
  611.
- **G2.** Make the PDF complete for a reader who cannot click (N2), a real
  document (N4), and honest about what it leaves out (N6).
- **G3.** Render it with Streamlit's own frontend, so that it looks like the
  app (N3).
- **G4.** Keep every valid Streamlit 1.64 script behaving and rendering
  exactly as on Streamlit, and the served app unchanged.

### Non-goals

- An "Export PDF" item in the app menu. The menu's items are Streamlit's;
  adding one needs a patch of the bundle (Tier 3) for what a download
  button already does (FR-3).
- Several pages of a multipage app in one PDF (#5020's "preferred
  solution"). See §9, Q3; delivered later, §11.
- PDF/A or signed PDFs. See §9, Q4.
- Page layout controlled by the script: page breaks, headers, a cover page.
  See §9, Q6.
- Other document formats (DOCX, PPTX, Markdown), and the data of the page
  as a workbook. They are separate needs.
- Rendering custom components, which a snapshot cannot show (611 FR-10).
- Rendering without a browser.

---

## 4. Functional requirements

### 4.1 What a PDF or PNG export is

**FR-1. Content.** A PDF or PNG export of a page is the snapshot of that page
(611 FR-1, FR-9 to FR-12), rewritten into the layout of FR-4, loaded into a
headless Chromium, and printed (PDF) or captured (PNG). It holds what the
snapshot holds, with the same privacy rules (611 FR-9): no session state, no
secrets, no source code, and nothing that tells the server's paths or IDs.

**FR-2. Formats.** Two formats join `site`, `zip` and `html`:

| Format | What is written | How it is viewed |
|---|---|---|
| `pdf` | One PDF file: the page on as many sheets as it needs, with a footer (FR-7). | Any PDF reader. |
| `png` | One PNG image of the whole page (FR-8). | Any image viewer. |

`--format` and the `format` parameters accept them, and a path ending in
`.pdf` or `.png` gives them when no format is named, as `.zip` and `.html`
do (611 FR-3).

### 4.2 Entry points

**FR-3.** The three entry points of 611 accept the new formats, and gain the
options below. No new command, function or method is added.

```
blitnoi export SCRIPT [-o OUTPUT] [--format {site,zip,html,pdf,png}] ...   (611's options)
                     [--layout {report,screen}] [--max-rows N]
                     [--paper {a4,letter,legal,a3,a5,tabloid}] [--landscape] [--no-footer]
                     [--width PIXELS] [--pixel-ratio RATIO]
                     [--render-timeout SECONDS]
```

| Option | Formats | Meaning | Default |
|---|---|---|---|
| `--layout` | `pdf`, `png` | `report`: the layout of FR-4. `screen`: the page as the app showed it, with only the active tab and the open expanders, and dataframes as their grids. | `report` |
| `--max-rows` | `pdf`, `png` with `report` | Rows printed of each dataframe and data editor (FR-4). `0` means all. | 10,000 |
| `--paper` | `pdf` | The sheet's size. | `a4` (§9, Q1) |
| `--landscape` | `pdf` | Landscape sheets. | Portrait |
| `--no-footer` | `pdf` | No footer (FR-7). | Footer |
| `--width` | `png` | The width, in CSS pixels, at which the page is laid out. A PDF is laid out at the sheet's width. | 1280 |
| `--pixel-ratio` | `png` | Device pixels per CSS pixel. | 2 |
| `--render-timeout` | `pdf`, `png` | Seconds the browser may take to render and print, apart from the script's `--timeout`. | 60 |

- An option given with a format it does not apply to is an argument error
  (status 2): `--paper applies to the pdf format only.`
- `AppTest.export()` and `bn.ext.export.snapshot()` take the same options as
  keyword-only parameters: `layout`, `max_rows`, `paper`, `landscape`,
  `footer` (a bool), `width`, `pixel_ratio` and `render_timeout`, with the
  same defaults and rules (FR-12). `format="pdf"` and `format="png"` are
  accepted by `snapshot()`, whose `format` accepts `zip` and `html` today.

```python
st.download_button(
    "Download as PDF",
    data=functools.partial(bn.ext.export.snapshot, format="pdf"),
    file_name="report.pdf",
    mime="application/pdf",
    on_click="ignore",
)
```

```python
at = AppTest.from_file("kpi.py").run()
at.selectbox(key="region").select("EU").run()
at.export("reports/kpi-eu.pdf", paper="letter", landscape=True)
```

```bash
# Every Monday at 07:00, this week's KPI report as a PDF, into a store.
0 7 * * 1  cd /srv/kpi && blitnoi export kpi.py --query-string "week=$(date +\%G-W\%V)" \
             -o s3://reports/kpi/$(date +\%G-W\%V).pdf --force
```

- The command's line of success names the pages or the image's size:
  `Exported page "sales" of kpi.py to kpi.pdf (7 pages, 0.3 MB).`,
  `Exported page "sales" of kpi.py to kpi.png (2560 × 19748 pixels, 1.6
  MB).` It prints the warnings of 611 (FR-10, FR-12) and of FR-4.
- Exit status: 611's, and one more.

  | Status | Meaning |
  |---|---|
  | 0 | Written. |
  | 1 | The script raised an uncaught exception, as in 611. |
  | 2 | Invalid arguments, as in 611, and FR-3's option errors. |
  | 3 | The script's run exceeded `--timeout`, or the rendering exceeded `--render-timeout`. Nothing is written. |
  | 4 | No renderer: Playwright or its browser is missing, or the browser failed to start (FR-9). Nothing is written. |

- In a store (611, "In a store"), a PDF or a PNG is one object, as a zip
  is.

### 4.3 The report layout

**FR-4. What the report layout changes.** With `layout="report"`, the
snapshot's messages are rewritten before rendering. Only existing fields of
Streamlit's protobufs are written (Tier 0), and the delta paths of every
element stay the same:

| In the page | In the report layout |
|---|---|
| `st.expander`, `st.status` | Open (`expanded` set). |
| `st.tabs` | Every tab, in order, one below the other, each in an open expander whose label is the tab's label. |
| `st.popover` | Its content, in an open expander whose label is the popover's label. |
| `st.dataframe`, `st.data_editor` | A static table (`st.table`'s element) with the same Arrow data, cut to `max_rows` rows. Below a cut table, a caption: `Showing the first 10,000 of 1,250,000 rows.` |
| Everything else | Unchanged: widgets show their values, disabled, as in a snapshot. |

- **Dataframes.**
  - The table keeps the dataframe's columns as it showed them: the order of
    `column_order`, hidden columns left out, the labels of `column_config`,
    and `hide_index`.
  - Values are formatted as `st.table` formats them, which can differ from
    the grid (`101.2600` for `101.26`, §2.4). The `format` of a number or
    date column in `column_config` is applied where §9, Q5 settles it.
  - Columns that draw rather than write (charts, progress bars, images,
    checkboxes, links in `column_config`) print their values as text.
  - A lazy dataframe (611 FR-10) is embedded up to `max_rows` rows only.
- **Why a limit.** 611 chose not to cap snapshots, because cutting silently
  would falsify a report (611 Q6). Here the limit is stated in the document
  at the place of the cut, and the default keeps a million-row dataframe
  from becoming twenty thousand pages. The command prints: `Dataframe 2 of
  page "sales" was cut to 10,000 of 1,250,000 rows (--max-rows).`
- **Layout `screen`** skips this rewriting: the document shows what the
  app's viewer would see if they printed with the "Print" menu item, with
  Streamlit's print styles.

**FR-5. Sidebar.** As in 611 (FR-11): included by default, left out with
`--no-sidebar` or `sidebar=False`. Included, it prints as the app's print
styles show it (beside the page on the first sheet, in the prototype).

**FR-6. Page breaks** (PDF). In both layouts:

- an element that fits on one sheet is not split across two: a chart, an
  image, a metric, an alert, a code block, a row of columns, the header of
  an expander;
- a heading is kept on the same sheet as what follows it;
- a table split across sheets repeats its header row on each.

These rules come from a print stylesheet in the document the browser
renders (C-3). Content taller than a sheet (a long table, a long text)
breaks where it must.

### 4.4 The files

**FR-7. The PDF.**

- **Sheets.** The size of `--paper`, portrait or landscape. Fixed margins
  of 12 mm at the top, 16 mm at the bottom and 10 mm at the sides. The page
  is laid out at the sheet's width, with the app's print styles and those of
  FR-6.
- **Footer.** The page's title (`page_title`, or the page's name) on the
  left and `page / pages` on the right, in 8-point text. No date, no URL, no host name. `--no-footer` leaves it out.
- **Text.** Selectable and searchable: the text the page drew as text,
  table cells included. The fonts the page used are embedded as subsets.
- **Graphics.** Charts that their library draws in SVG print as vectors
  (Plotly and Vega-Lite in the prototype). What a page draws on a canvas
  prints as an image: deck.gl maps, Plotly's WebGL traces, and dataframes
  in the `screen` layout.
- **Structure.**
  - Tagged (a structure built from the page's HTML), so that screen
    readers read headings, paragraphs and table cells in order. The `alt`
    of an element becomes the figure's alternate text
    wherever they are the `alt` or the accessible name of the element.
  - Bookmarks from the page's headings.
  - Links stay clickable.
- **Metadata.** The title is the page's title. The creator and producer are
  those Chromium writes. The creation date is the time of the export (FR-11).
- **Theme.** The app's theme, as in the snapshot. Backgrounds print, as
  Streamlit's print styles ask.

**FR-8. The PNG.**

- The whole page, from its top to its end, at `--width` CSS pixels wide,
  times `--pixel-ratio`, with the print styles applied (§2.4: without them,
  only one screen is captured). The sidebar, when included, is at its side.
- 8-bit RGB. The page's background, from the theme, fills the image.
- A page taller than 65,535 device pixels fails with the error of FR-12
  (§9, Q7).

### 4.5 The renderer

**FR-9. The browser.**

- Rendering needs Playwright for Python and a Chromium it can drive. They
  are an optional extra, `blitnoi[pdf]`. The other formats need neither.
- The browser is chosen by `blitnoi.export.browser` (FR-13):
  - `chromium` (default): the Chromium that `playwright install chromium`
    downloads;
  - `chrome` or `msedge`: the browser installed on the machine, through
    Playwright's channels;
  - a path to a Chromium executable.
- When Playwright or the browser is missing, the command exits with 4 and
  says what to install: `The pdf format needs a browser: pip install
  "blitnoi[pdf]" && playwright install chromium`.
- The browser runs with its sandbox, headless, with no profile of the
  user's: a fresh context per export, which keeps no cookies or storage.
  Where the system gives Chromium no sandbox (Ubuntu 23.10 and later
  refuse unprivileged user namespaces; a container run as root), the
  export fails with 4 and says so, and `blitnoi.export.browserSandbox =
  false` runs it without one.

**FR-10. Rendering.**

- The browser loads the snapshot from Blitnoï's memory: the files of the
  snapshot are served to it by request interception, at an origin that
  resolves nowhere. No port is opened, and no file is written but the
  output.
- **Ready.** The page is printed or captured once:
  - the frontend is in its static mode's connected state and has applied
    every message (`data-test-connection-state` and
    `data-test-script-state` on the app's root);
  - no skeleton placeholder is left (`stSkeleton`, `stSkeletonElement`), so
    that every element whose chunk loads lazily has rendered;
  - the document's fonts are loaded (`document.fonts.ready`);
  - every image has loaded or failed, every Plotly and Vega-Lite chart has
    drawn, and the network has been idle for 500 ms;
  - the page's height is the same on two checks in a row, 100 ms apart, so
    that no chart still sizing itself moves what follows.
- A page not ready within `--render-timeout` gives status 3 and writes
  nothing: `The page was not ready after 60 seconds; waiting for: 2
  images from tile.openstreetmap.org.`
- **Remote content** (611 FR-12: external images, videos, iframes, map
  tiles, what `st.html` loads):
  - From the command line and `AppTest.export()`, the browser fetches it as
    a viewer's browser would, and the command lists the hosts, as for a
    snapshot.
  - From a running app, it is blocked unless
    `blitnoi.export.renderRemoteContent` is true: the server would
    otherwise fetch URLs that the page's content, which viewers can
    influence, chooses. Blocked content prints as the browser shows a
    failed load.
- JavaScript that the page's own content carries (`st.html`,
  `components.v1.html`) runs in the render as it runs in a snapshot.

**FR-11. Reproducibility.** Two exports of the same page give PDFs with the
same text, sheets and layout, and PNGs with the same pixels, given the same
browser version. They are not byte-identical: Chromium writes the time of
the export into the PDF, and 611's FR-14 does not extend to these formats.

### 4.6 From a running app

- `snapshot(format="pdf")` and `snapshot(format="png")` need
  `blitnoi.export.inAppSnapshots` (611 FR-15) and the renderer of FR-9.
- The server starts one browser process on the first render, reuses it for
  every session, and stops it after five minutes without a render. Each
  render gets its own context.
- At most `blitnoi.export.maxRenders` renders run at once (default 2). The
  others wait their turn, and the wait counts in their `render_timeout`.
  A browser process with one page open takes about 150 to 300 MB; the
  documentation says so.
- A render runs off the session's script thread: the page stays responsive,
  and the download starts when the file is ready.

### 4.7 Configuration

**FR-13.** Four options, in the `[blitnoi.export]` table, following policy
K-1 to K-5. None is scriptable (`config-option-not-scriptable`), since they
configure the server's renderer.

| Option | Type | Default | Meaning |
|---|---|---|---|
| `blitnoi.export.browser` | str | `"chromium"` | The browser of FR-9: `chromium`, `chrome`, `msedge`, or a path. |
| `blitnoi.export.maxRenders` | int | `2` | Renders at once in a running app (§4.6). |
| `blitnoi.export.renderRemoteContent` | bool | `false` | Whether a render from a running app fetches remote content (FR-10). |
| `blitnoi.export.browserSandbox` | bool | `true` | Whether the browser runs in its sandbox (FR-9). |

With the defaults and no PDF or PNG export, Blitnoï behaves exactly as
without the extension (P-2): no browser starts, and nothing is imported
from Playwright.

### 4.8 Validation and errors

**FR-12.** Invalid uses raise `StreamlitAPIException` with a stable
`error_id` (policy A-9). 611's errors stay as they are, the list of formats
in `export-invalid-format` growing by `pdf` and `png`.

| Condition | Message | `error_id` |
|---|---|---|
| A PDF or PNG option with another format | ``` `paper` applies to the pdf format only.``` | `export-option-format` |
| An invalid option value | ``` `paper` must be one of 'a4', 'letter', 'legal', 'a3', 'a5', 'tabloid', not 'b5'.``` (likewise for `layout`; `max_rows`, `width`, `pixel_ratio` and `render_timeout` must be positive, `max_rows` may be 0) | `export-invalid-option` |
| Playwright or the browser is missing | ``` The pdf format needs a browser: pip install "blitnoi[pdf]" && playwright install chromium``` | `export-no-renderer` |
| The browser failed to start | ``` The browser failed to start: <reason>.``` | `export-renderer-failed` |
| The page was not ready in time | ``` The page was not ready after <n> seconds; waiting for: <what>.``` | `export-render-timeout` |
| The page is taller than 65,535 device pixels (PNG) | ``` The page is <n> pixels tall, more than the 65,535 a PNG export holds: lower pixel_ratio, or use the pdf format.``` | `export-image-too-tall` |

The command line reports them on standard error, with the statuses of FR-3.

### 4.9 Interaction with existing behavior

- **Download buttons.** `mime="application/pdf"` and `mime="image/png"`.
  The file is made when the viewer clicks (611 FR-17).
- **Errors in the app.** With `--allow-errors`, the exception prints as it
  shows in the snapshot (611 FR-8).
- **Custom components.** The warning of 611 FR-10 prints in their place.
- **Dialogs.** A dialog open at the end of the runs prints as the app's
  print styles show it.
- **Internationalization.** The texts of FR-3's caption and of the footer
  come from Blitnoï's catalogs (1353), in the page's locale when
  `bn.ext.i18n` set one, in English otherwise.

---

## 5. Compatibility requirements

- **C-1. Streamlit scripts are unaffected** (policy P-1 and P-2).
  - A valid Streamlit 1.64 script cannot ask for a PDF or PNG export.
  - `blitnoi run` serves the same `index.html`, bundle and messages as
    before, with or without `blitnoi[pdf]` installed, and with the options of
    FR-13 at any value.
  - `tests/test_streamlit_parity.py` and `compat/run_e2e.py` give the same
    results.
- **C-2. Names** (policy A-3, A-8, K-1 and K-2).
  - The formats and options belong to Blitnoï's own `blitnoi export`
    subcommand (A-8), to Blitnoï's `AppTest.export()` (A-3) and to
    `bn.ext.export.snapshot()`.
  - The options live in Blitnoï's `blitnoi.export` section.
  - Nothing is added to `st.*`, and no parameter to a Streamlit command.
- **C-3. Frontend tier.**
  - The served app is at Tier 0: nothing changes in what `blitnoi run`
    serves.
  - The report layout of FR-4 writes existing fields of Streamlit's
    messages only (Tier 0), in the exported copy.
  - The print stylesheet of FR-6 is a `<style>` in the document the
    browser renders, which is an export artifact (the Tier 1 exception for
    `blitnoi export`). Its selectors use only `data-testid` attributes and
    `stXxx` class names, and a test runs each against the pinned bundle, as
    Tier 1 requires.
  - No script edits the DOM that Streamlit renders, and no browser global is
    overridden (policy, "Rejected approaches"). The readiness rule of FR-10
    reads attributes; it changes nothing.
- **C-4. Dependence on the frontend.** The readiness rule reads
  `data-test-connection-state`, `data-test-script-state` and the skeleton
  test IDs of the pinned bundle. `scripts/fetch-streamlit-frontend.py`, or a
  test, checks that they are still there at each bundle upgrade, as 611 C-4
  does for the static mode.
  *2026-11-24:* the frontend is built from source since 0.25.0, and the
  fetch script is removed: the browser tests check them.
- **C-5. Convergence** (policy A-5). If Streamlit ships an "Export PDF" item
  (#11832), it is Streamlit's and serves the viewer's browser; Blitnoï's
  formats stay, since they serve scripts and schedules. If Streamlit ships
  an API with the same purpose, Blitnoï adopts its names, and keeps its own
  as aliases for at least one minor release.
- **C-6. Dependencies and licenses.**
  - Playwright (Apache 2.0) is optional, in the `blitnoi[pdf]` extra. The
    browser is downloaded by Playwright's own command, never by Blitnoï, and
    never shipped in Blitnoï's wheel.
  - The PDF embeds subsets of the bundle's fonts that the page uses: Source
    Sans, Source Code and Source Serif (SIL Open Font License, which allows
    embedding in documents), KaTeX's (MIT) and Material Symbols (Apache
    2.0). It holds no code of Streamlit's frontend, so 611's NOTICES do not
    apply to it.

---

## 6. Documentation requirements

- **D-1.** The "Extensions" section and `docs/extensions.md` list the new
  formats and options under "Static snapshots", with the tier of C-3.
- **D-2.** The guide "Share an app as a report" (611 D-2) gains a part on
  PDFs and images: installing the renderer; the report layout and what it
  changes, with the table of FR-4; `--max-rows` and the caption; the
  sheets, footer and page breaks; the scheduled job and the download button
  of FR-3; the memory and the options of §4.6 for a server.
- **D-3.** The docstrings of `snapshot` and `AppTest.export` document the
  new formats and parameters, and the errors of FR-12.
- **D-4.** `examples/bn-ext/export_report.py` and `export_download.py`
  gain a PDF and a PNG.

---

## 7. How it can be delivered (non-normative)

### 7.1 Where the code goes

- **The report layout** is a function of `python/blitnoi/_export.py` that
  takes the snapshot's `ForwardMsgList` and rewrites it, beside the
  rewrites 611 already makes (`_hide_the_server`, `_embed_rows`, the
  sidebar). It needs the Arrow data of dataframes only to cut rows and pick
  columns, which pyarrow does without converting to pandas.
- **The renderer** is a new module, `python/blitnoi/_render.py`, imported
  only for these formats. It builds the `site` entries of the snapshot in
  memory (611's `_entries`), and:
  1. opens a context with the viewport of `--width` (PNG) and the pixel
     ratio;
  2. routes every request for `https://snapshot.blitnoi.invalid/` to the
     entries, and every other request to the network or to an abort
     (FR-10);
  3. adds the print stylesheet to the snapshot's `index.html`;
  4. waits for FR-10's readiness;
  5. for a PDF, calls `page.pdf(format=…, landscape=…, print_background=True,
     tagged=True, outline=True, display_header_footer=…, footer_template=…,
     margin=…)`; for a PNG, calls `page.emulate_media(media="print")`,
     then `page.screenshot(full_page=True)`.
- **In a running app**, the renderer uses Playwright's async API on a
  thread of its own, with one browser and a semaphore of
  `blitnoi.export.maxRenders`.
- **The command line** counts the sheets from the `/Count` of the PDF's
  page tree, with no PDF library.

### 7.2 Rejected alternatives

- **A renderer without a browser** (WeasyPrint, xhtml2pdf, ReportLab). They
  lay out HTML and CSS but run no JavaScript, so they cannot run Streamlit's
  frontend: there would be no page to print, only a second renderer (N3).
- **wkhtmltopdf.** Unmaintained since 2023, on a WebKit too old for the
  bundle's ES modules.
- **Chromium's own command line** (`--headless --print-to-pdf`). No
  readiness control beyond a fixed time budget: it cannot wait for the
  frontend to apply its messages, which is the empty-table defect of §2.4. It could
  serve as a fallback when Playwright is not wanted; not planned.
- **Rasterizing in the viewer's browser** (html2canvas and jsPDF, as in
  andfanilo's hack on #5020). Pixels instead of text, and a script in the
  served page (§2.3).
- **Unrolling tabs and expanders in the DOM** before printing. A script
  that edits the DOM Streamlit renders is a rejected approach, and the
  message rewrite of FR-4 does the same without one (§2.4).

### 7.3 Suggested delivery order

The feature is delivered whole; this is the order within it.

1. The renderer and the `pdf` format from the command line and
   `AppTest.export()`, with the `screen` layout: the smallest path from a
   snapshot to a PDF, and the readiness rule, which everything depends on.
2. The report layout (FR-4) and the page breaks (FR-6).
3. The `png` format.
4. PDFs and PNGs from a running app (§4.6), with the options of FR-13.

---

## 8. Acceptance criteria

- **AC-1. Parity.** `tests/test_streamlit_parity.py` and `compat/run_e2e.py`
  give the same results; `blitnoi run` serves the same `index.html` bytes
  and the same messages, with `blitnoi[pdf]` installed or not.
- **AC-2. PDF from the command line.** `blitnoi export report.py -o
  report.pdf`, on §2.4's test page, exits with 0 and writes a PDF whose
  text (extracted with `pdftotext`) contains:
  - the title, the three metrics and the chart titles;
  - the contents of both tabs and of the expander;
  - every row label of the 200-row dataframe;
  - "1/7"-style page numbers, when the page count is 7.
- **AC-3. Layout `screen`.** With `--layout screen`, the same page gives a
  PDF without the second tab's content or the expander's, and without the
  dataframe's rows past the first screen.
- **AC-4. Limit.** A 50,000-row dataframe gives, with the defaults, a
  table of 10,000 rows followed by the caption of FR-4, and the command's
  warning. With `--max-rows 0`, all rows.
- **AC-5. Columns.** A dataframe with `column_order`, a hidden column, a
  column label and `hide_index=True` prints the columns it showed, in its
  order, under its labels, without the index.
- **AC-6. Page breaks.** On a page with ten charts and ten headings, no
  chart is split across two sheets, and no heading is the last line of a
  sheet. A 300-row table repeats its header row on each sheet.
- **AC-7. Document.** The PDF has the page's title as its title, is tagged,
  has one bookmark per heading, and its links open their URLs. An
  `st.image` with `alt` gives a figure with that alternate text.
- **AC-8. PNG.** `blitnoi export report.py -o report.png` writes an image
  2560 pixels wide whose height is twice the page's height in CSS pixels
  (not one screen), and which shows `END-MARKER`, the page's last element.
- **AC-9. Readiness.** A page with an `st.table`, a Mermaid diagram and a
  Plotly chart, exported twenty times, never prints an empty table, a
  skeleton or a blank chart.
- **AC-10. Timeouts and errors.**
  - An `st.image` of a URL that never answers, with `--render-timeout 5`,
    gives status 3 and a message naming the host.
  - Without Playwright, `--format pdf` gives status 4 and the install
    command; `--format zip` still works.
  - `--paper a4 --format zip` gives status 2.
- **AC-11. In-app.** With `blitnoi.export.inAppSnapshots = true`, a viewer who
  picks "US" and clicks a download button with
  `functools.partial(bn.ext.export.snapshot, format="pdf")` gets a PDF
  whose text contains "US". Three sessions clicking at once, with
  `maxRenders = 2`, all get their file.
- **AC-12. Remote content.** In-app, with the defaults, a page with an
  image of an external URL gives a PDF, and the browser made no request to
  that host. From the command line, it fetched it, and the command listed
  the host.
- **AC-13. No trace.** The PDF's text and metadata contain no absolute
  path, no host name, no session ID and no URL of the render's origin.
- **AC-14. Options.** `browser = "chrome"` in `[blitnoi.export]`, with Chrome
  installed, renders with it. `st.set_option` on any of the three options
  raises `config-option-not-scriptable`. Streamlit 1.64 reports them as
  not valid and runs the app.
- **AC-15. Bundle upgrade.** The check of C-4 fails when one of the
  attributes or test IDs it reads is missing from a bundle.

---

## 9. Open questions

- **Q1. Default paper size.**
  - A4 is the size of most of the world, Letter that of North America,
    where Streamlit's own users and its print defaults are.
  - The recommendation is A4, stated in the command's help. Following the
    locale of 1353 would make the same command give different files on
    different machines.
- **Q2. `report` as the default layout.**
  - The report layout prints more than the viewer saw. For an in-app
    download, a viewer might expect what they see.
  - The recommendation is `report` everywhere: on paper a closed tab is
    lost information, and `layout="screen"` is one parameter away.
- **Q3. Several pages in one PDF** (#5020's preferred solution).
  - Rendering each page is FR-10 repeated; joining the PDFs needs a PDF
    library (pypdf) or one document holding every page, which the static
    mode cannot show (611 Q5).
  - The recommendation is a later step, after 611's Q5, with `--page`
    repeatable for `pdf` only.
  - Delivered on 2026-09-24 as one document, not a join of PDFs (§11).
- **Q4. PDF/A** for record keepers.
  - Chromium does not write PDF/A. Converting needs a post-processor
    (Ghostscript, veraPDF to check), heavy dependencies for one persona.
  - The recommendation is to defer until someone asks, and to document
    Ghostscript's conversion meanwhile.
- **Q5. Number and date formats of `column_config`.**
  - `st.table` does not read `column_config`, so FR-4's tables format
    values their own way. The exporter could apply `format` (printf-style
    and the named presets) by writing display values in the Arrow data's
    Styler field, which `st.table` renders.
  - The recommendation is to apply the named presets and printf-style
    formats that Python's own formatting reproduces exactly, and leave the
    others to `st.table`'s formatting.
- **Q6. Layout controlled by the script** (page breaks, a cover page, a
  header with a logo).
  - A `bn.ext.export.page_break()` would need an element that prints a
    break and shows nothing in the app: an `st.html` with a style, which is
    Tier 0.
  - The recommendation is to defer until users of the PDF ask for it, as
    611 deferred excluding elements (611 Q4).
- **Q7. Very tall images.**
  - Chromium caps the size of a capture. The prototype captured 2560 ×
    19748 pixels; the limit was not measured.
  - The recommendation is to measure it in step 3 of §7.3, and set FR-8's
    limit and FR-12's message from the measurement.
- **Q8. `blitnoi[pdf]` in `blitnoi[all]`.**
  - Playwright carries a Node.js driver (139 MB installed, measured with
    Playwright 1.63), and still needs a browser download to work.
  - The recommendation is to leave it out of `all`: `all` stays what an
    app's own code can use, and a renderer is a deployment's choice.

---

## Appendix A. Evidence

- **Issue #11832.** "Export to PDF" (jrieke, 2025-07-01), 12 reactions,
  open, labels `type:enhancement` and `feature:app-menu`; one comment, the
  bot's.
- **Issue #5020.** "A true print to PDF feature" (msquaredds, 2022-07-22),
  43 reactions, closed 2024-04-17. Comments: jrieke (2022-07-27, twice;
  2023-10-26; 2024-04-17), matheusrempel (2022-08-25), andfanilo
  (2022-09-01, 3 reactions), msquaredds (2022-10-11, 2023-10-27),
  sfc-gh-jcarroll (2024-04-17, twice).
- **Issue #297.** "add print to pdf" (djouallah, 2019-10-07), 35 reactions,
  closed 2019-11-07. Comments: MarcSkovMadsen (2019-10-11, 2019-11-08),
  tvst (2019-10-24, 2019-10-30), AveryData (2021-01-25, 32 reactions).
- **Issue #10392.** Full-page capture (redfave, 2025-02-13), open; kmcgrady
  (2025-02-17).
- **Issues #7722 and #7815** (blank first page, fixed by #8502 in 1.34),
  **#7879** (dark mode after printing), **#10171** (the logo in print).
- **Streamlit 1.64.0 frontend bundle,** `frontend/build/static/js-0e486fe2/`:
  - `index.CcFifQPt.js`: the "Print" callback and `window.print()`; the
    `@media print` rules (`print-color-adjust: exact`, `overflow: visible`
    on the main area, the hidden header); `data-test-connection-state` and
    `data-test-script-state`; `stSkeletonElement`.
  - `ComponentInstance.*.js`, `MermaidChart.*.js`: `stSkeleton`
    placeholders.
- **Vendored protobufs,** `crates/blitnoi-proto/proto/streamlit/proto/`:
  `Block.proto` (`Expandable.expanded`, `TabContainer`, `Tab.label`,
  `FlexContainer.direction`, `Popover`), `Element.proto` (`dataframe = 40`,
  `table = 39`), `Table.proto` (`arrow_data`, `hide_index`),
  `Dataframe.proto` (`columns`, `column_order`, `lazy_data`).
- **Prototype** (2026-09-24, not committed): §2.4's page exported with
  `blitnoi export` as `site` and `html`, the report layout written into a
  copy's `protos.pb` with Blitnoï's protobuf modules, served by
  `python -m http.server`, and printed with Playwright 1.63 and Chromium
  (Skia/PDF m153). Checked with `pdfinfo`, `pdftotext`, `pdffonts` and
  `pdfimages`.
- **Blitnoï:** `python/blitnoi/_export.py` (the snapshot's rewrites, the
  formats), `python/blitnoi/cli.py` (`blitnoi export`),
  `python/blitnoi/ext/export.py` (`snapshot()`), `pyproject.toml` (the
  `browser` dependency group, Playwright for the tests).

## Appendix B. Glossary

- **Report layout:** the snapshot's messages rewritten so that everything
  behind a click is shown (FR-4).
- **Renderer:** the headless Chromium, driven by Playwright, that prints or
  captures the snapshot (FR-9, FR-10).
- **Ready:** the state in which the frontend has drawn every element of the
  snapshot, and the renderer may print (FR-10).
- **Sheet:** one page of the PDF, as opposed to the app's page.
- **Tagged PDF:** a PDF whose content carries a structure (headings,
  paragraphs, tables, figures) that assistive technologies read.

---

## 10. What was delivered

Delivered on 2026-09-24, the four steps of §7.3 together.

- **§9's questions.** A4 (Q1) and the report layout (Q2) are the defaults,
  as the maintainer decided. Q5: the named presets and printf-style formats
  that Python writes as the grid does are applied, the grid's own default
  too (four decimals at most, a column's `step`), and the "localized",
  "percent" and currency presets as the renderer's locale, en-US, writes
  them; "compact", "scientific", "engineering" and "bytes" read as the
  default, and dates as pandas writes them. Q7: Chromium captured 160,000
  device pixels in a test; the limit is 65,535, which bounds a capture's
  memory (670 MB at 2560 pixels wide). Q3, Q4, Q6 are left for later, and
  Q8 as recommended: `blitnoi[pdf]` is not in `blitnoi[all]`.
- **The sandbox** (FR-9). Chromium refused to start with its sandbox on
  the development machine, as it does on Ubuntu 23.10 and later and in
  containers run as root. The sandbox stays the default, with a fourth
  option, `blitnoi.export.browserSandbox`, and an error that names it.
- **Remote content** (FR-10). The render's origin resolves nowhere, so
  Chromium counts it as public, and its local network access checks
  refused the page an image on the local network, which a viewer on the
  intranet sees. Remote requests are therefore fetched by Playwright and
  handed to the page, rather than let through; the origin is `http:`, so
  that `http:` content is not mixed content.
- **Page breaks** (FR-6). `st.table` draws an `inline-table` in a
  scrolling box, which Chromium cannot split: the table went to the next
  sheet whole, and its heading to a sheet of its own. The print stylesheet
  makes it a block `table` whose box does not scroll; Chromium then repeats
  its header row on each sheet.
- **The end of a run.** The page a session keeps (611) stops before the
  last `session_status_changed`, so the frontend showed the run as going
  on, and a render from a running app never became ready. Every snapshot
  now ends with the status of a finished run.
- **The expander's chevron** read as "keyboard_arrow_down" in the PDF's
  text, since it is a ligature of an icon font; the print stylesheet hides
  it, not the icons of a label, a status step or the content.
- **Frontend: Tier 0** for the messages, and a `<style>` in the exported
  copy of `index.html` only, its selectors checked against the bundle (C-3,
  C-4). The served app is unchanged.
- **Measured** on the page of §2.4: the PDF in 2.5 s from the command line,
  browser start included, 7 sheets; from a running app, 1.1 s once the
  browser runs.

---

## 11. Several pages in one PDF

Delivered on 2026-09-24, answering §9's Q3 and #5020's "preferred
solution": "print multiple streamlit pages to PDF at the same time".

**FR-19. Which pages.**

- `blitnoi export app.py -o all.pdf --page "" --page sales --page costs`
  puts these pages in one PDF, in this order; `--all-pages` puts every page
  of the app, in the order of its navigation. `--page` given once keeps its
  meaning for every format.
- `AppTest.export("all.pdf", pages=["", "sales"])`, or `pages="all"`.
- Each page runs in turn, in one session, as a viewer going from one to the
  next would: the session state the pages share carries over, and the query
  string applies to each. `AppTest.export()` then runs the page it was on
  again, so that the AppTest stays where it was.
- Several pages go in a PDF only: another format, `--all-pages` with
  `--page`, or an unknown page is an argument error (status 2), and
  `export-pages-format` or `export-unknown-page` from `AppTest.export()`.
  A page whose script raises stops the command with 1, as one page does,
  unless `--allow-errors`.
- Not from a running app: a session keeps its current page only (611), and
  running the others would run scripts in the viewer's session.

**FR-20. One document.** The pages are not rendered apart and joined: the
exporter makes one snapshot of them, which the browser prints once.

- Each page's main area goes in a block of its own, one below the other, in
  order; its elements keep their places inside it. The first page gives the
  session, the page's config (title, layout, theme), its sidebar and its
  dialogs; the others give their main areas. The navigation is hidden: its
  links lead nowhere in a document.
- Each page starts on a new sheet; the rules of FR-6 apply within it.
- So the footer numbers the sheets of the whole document (`1 / 9` to
  `9 / 9`), the bookmarks list the headings of every page, the tags run
  through it, and the report layout (FR-4) applies to each page.

**FR-21. The command** names the pages: `Exported pages "Home", "Sales",
"Costs" of app.py to all.pdf (9 pages, 0.6 MB).` A cut table's warning names
its page.

**FR-22. Delivery (non-normative).** The blocks carry the key
`blitnoipage<n>`, which the frontend turns into the class
`st-key-blitnoipage<n>`, and the print stylesheet breaks the sheet before
each block's wrapper but the first. Every element gets the first page's
script hash, since the frontend keeps only the elements of the page it
shows. Joining separate PDFs was rejected: the sheets would be numbered
page by page, and the tags and bookmarks would need a PDF library to merge.
