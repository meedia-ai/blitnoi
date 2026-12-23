# Functional specification: a grid layout, fixed and rearrangeable

| | |
|---|---|
| Source request | [streamlit/streamlit#11101](https://github.com/streamlit/streamlit/issues/11101), "Grid layout" |
| Related requests | [#6867](https://github.com/streamlit/streamlit/issues/6867) (compact layout, 71 👍), [#5466](https://github.com/streamlit/streamlit/issues/5466) (customisable layout sizes, 39 👍), [#16661](https://github.com/streamlit/streamlit/issues/16661) (resizable `st.columns`, specced in PR [#14687](https://github.com/streamlit/streamlit/pull/14687)), [#7034](https://github.com/streamlit/streamlit/issues/7034) (sticky containers), [#10895](https://github.com/streamlit/streamlit/issues/10895) and [#5353](https://github.com/streamlit/streamlit/issues/5353) (cited by #11101), [#6592](https://github.com/streamlit/streamlit/issues/6592) and [#5003](https://github.com/streamlit/streamlit/issues/5003) (column responsiveness), the [Solara `GridDraggable` and `GridFixed` components](https://solara.dev/documentation/components/layout/griddraggable) |
| Status | **Delivered on 2026-09-18** ([Extensions](../extensions/grid-layout.md)), the four steps of §7.3, with no patch: Q2's grid of styles holds for placement, and a component of `st.components.v2` arranges it. §10 records how the delivery reads the open points; Streamlit's `st.grid` (PR #15185, open) would cover galleries: [§11](#11-convergence-with-streamlit-prepared) |
| Date | 2026-09-17 |
| Baseline | Streamlit 1.69.0 |
| Written against | The Streamlit release of that date, and Blitnoï at `3ad3b3c` |
| Policy | [Blitnoï extensions policy](extensions_policy.md) |
| Builds on | B1 (page additions), B2 (the patch set), [6336](speci_issue_6336.md) (page margins, the first layout extension), [5105](speci_issue_5105.md) (storing a layout per viewer, optional) |

---

## 1. Summary

Streamlit lays out a page in rows. `st.columns` splits a row, and a
dashboard of nine tiles is nine `st.columns` calls whose proportions are
guessed, retyped and re-deployed every time someone wants a chart wider.
jrieke opened #11101 to ask for "a proper grid layout … e.g. as `st.grid`",
for two cases: cards in a gallery, and "complex dashboard layouts in a grid,
where elements … can span multiple cells". He linked `react-grid-layout`,
which is the library that made this a solved problem everywhere else.

Solara ships both halves: `GridFixed`, where the author places the tiles,
and `GridDraggable`, where the viewer drags and resizes them and the
resulting layout — a list of `{i, x, y, w, h}` — can be copied straight back
into the code as the new default.

Blitnoï adds **`bn.ext.grid`**, a container whose children are placed on a
grid:

```python
import blitnoi as bn

grid = bn.ext.grid(columns=12, row_height=80, key="dash", draggable=True)

with grid.item("sales", x=0, y=0, w=8, h=4):
    bn.line_chart(sales, alt="Monthly sales")
with grid.item("orders", x=8, y=0, w=4, h=4):
    bn.dataframe(orders)
with grid.item("kpi", x=0, y=4, w=12, h=2):
    bn.metric("Revenue", total)

bn.ext.local_storage["dash"] = grid.layout  # the viewer's arrangement, kept
```

- The children are ordinary Streamlit elements, not a component's contents:
  charts, dataframes, widgets, every one of them, with their own reruns.
- With `draggable=True` or `resizable=True`, the viewer rearranges the page
  and `grid.layout` is what they arranged, ready to be stored, shared or
  pasted back into the code.
- With neither, it is a plain grid: the answer to a dashboard built from
  nested `st.columns` whose proportions are guesswork. A gallery of equal
  cards does not need it — `st.container(horizontal=True)` already wraps
  (§2.4) — and the documentation says which to reach for (D-3).

It is the most invasive extension specified so far: a grid that holds real
Streamlit elements cannot be a component, so it is Tier 3, a patch on the
block that lays out children. §3 and §9 say what that costs.

---

## 2. Understanding the need

### 2.1 Demand signals

Counted on 2026-09-17.

- **#11101**, opened 2025-04-15 by jrieke, 24 👍, labelled `area:layout`:
  "Add a proper grid layout to Streamlit, e.g. as `st.grid`", with the two
  use cases quoted in §1, a "How? TBD!", and a link to
  `react-grid-layout`. Five comments, no design.
- **#6867**, dcbb, 2023-06-20, **71 👍**: "Streamlit's overall layout and
  individual components are quite wasteful with screen space — there is a
  lot of white space everywhere." It is the loudest layout request of the
  tracker, and a grid is one of the two answers to it; the other, page
  margins, is [6336](speci_issue_6336.md), already delivered.
- **#5466**, CharlyWargnier, 2022-10-03, 39 👍: beyond `centered` and
  `wide`, with the `st.columns([1, 2, 2, 1])` padding trick named as the
  workaround.
- **#16661**, lukasmasuch, 2026-08-26, 3 👍, **specced in PR #14687**: a
  `resizable: bool = False` parameter on `st.columns`, "purely client-side
  and does not trigger a rerun", motivated by "dashboard customization, data
  exploration … adjusting proportions live during demos". This is Streamlit
  moving on the *resize* half, for columns only, without persistence: it
  narrows what Blitnoï should build (§3, and C-5).
- **#7034** (30 👍) and #9545 (21 👍) want sticky containers, and #11101's
  own references #10895 and #5353 want galleries. All of them are people
  laying out a page with the tools of a document.
- **Solara**: `GridDraggable` — "Child components are laid out on a grid,
  which can be dragged and resized" — takes a layout of
  `{"i": …, "x": …, "y": …, "w": …, "h": …}` objects, offers "Allow
  resizing" and "Allow dragging" as separate switches, and its documentation
  shows the resulting layout being copied back into the code as the new
  initial layout. `GridFixed` is the same placement without the handles.

### 2.2 Who needs it

| Persona | Need |
|---|---|
| **Dashboard author** | Nine tiles placed once, by coordinates, instead of nested `st.columns` whose proportions are guesswork. |
| **Its viewer** | Making the chart they care about bigger, without asking for a deployment. |
| **Gallery author** (#11101's first case) | Cards of equal size, aligned on a grid rather than merely flowed — which `st.container(horizontal=True)` does not give (§2.4). |
| **Author of a dense operations screen** (#6867) | Every pixel used, with elements that span cells. |
| **Team lead** | The arrangement a colleague made, shared as a link or stored per viewer. |

### 2.3 Needs derived from the discussion

- **N1. Place a child by coordinates and span**, not by splitting rows.
- **N2. Real Streamlit elements as children**, with their widgets, their
  selections and their fragment reruns intact.
- **N3. Drag and resize**, as two switches (Solara's two checkboxes).
- **N4. Get the layout back**, in a form that can be stored and pasted.
- **N5. Restore a layout**, from code, from session state, or from the
  browser.
- **N6. Responsive**: a grid that becomes one column on a phone.
- **N7. Nothing changes** for apps that do not use it.

### 2.4 What Streamlit and Blitnoï do today

**Streamlit**, and Blitnoï, which matches it:

- Layout is a tree of blocks: `st.container`, `st.columns`,
  `st.tabs`, `st.expander`, `st.popover`. A `Block` protobuf describes each,
  and the frontend renders it as a flex layout. `st.columns` takes
  `spec, *, gap, vertical_alignment, border, width, wrap`; `st.container`
  takes `border, key, width, height, horizontal, wrap, horizontal_alignment,
  vertical_alignment, gap, autoscroll`.
- **Streamlit already has a flow layout**: `st.container(horizontal=True)` lays
  elements out horizontally and, with `wrap=True` (its default), "wrap[s]
  onto additional rows when they don't fit within the container's width".
  That covers a good part of #11101's *first* use case, a gallery of equal
  cards, and this specification says so rather than claiming the whole
  issue. `st.columns(wrap=True)`, separately, means stacking on viewports of
  at most 640 px.
- What is still missing is #11101's *second* use case: **coordinates and
  spans**. There is no grid, no `grid-area`, no way for a child to occupy
  two columns and three rows, and no way for a child to say where it goes.
  A flow layout places elements in order; a grid places them where the
  author, or the viewer, put them.
- Nothing in the layout reports anything back: a block is not a widget, and
  the frontend never tells the server how the page ended up looking.
- `st.components.v2` renders a component's own markup. It cannot host
  Streamlit elements as children: a component's subtree is the component's,
  not the app's. This is why the grid cannot be Tier 2, and it is the single
  most important fact in this specification.
- PR #14687 proposes a `resizable` on `st.columns`, client-side only.

**Blitnoï today**:

- 6336 sends a style with a run and adds one to `index.html`, through B1,
  with tests that check every selector against the pinned bundle.
- B2, the patch set, is built: Blitnoï protobuf fields from 1000, appended to
  Streamlit's messages, read by patched chunks, with `compat/run_e2e.py` run
  against the patched bundle.
- 875's component (B3) showed how to ship JavaScript in the wheel and serve
  it from Blitnoï, with no network access.
- No extension yet sends a value **from** a patched chunk **to** the server.
  The grid is the first, and 5105's storage operations are the second.

---

## 3. Goals and non-goals

### Goals

- **G1.** `bn.ext.grid`: a container that places Streamlit elements by
  coordinates and span (N1, N2).
- **G2.** Dragging and resizing, each behind its own switch (N3).
- **G3.** The arranged layout, readable and serializable (N4), and
  restorable from any source (N5).
- **G4.** A responsive fallback (N6).
- **G5.** Every valid Streamlit script behaves exactly as on Streamlit
  (P-1, P-2).

### Non-goals

- **Resizable `st.columns`** (#16661). Streamlit has specced it in PR
  #14687; Blitnoï waits and converges (A-5). This specification is about a
  grid, which that parameter does not give.
- **A layout editor**: no palette, no add/remove of tiles by the viewer, no
  serialized app. The tiles are the ones the script drew.
- **Saving a layout for everyone.** `grid.layout` is a value; storing it
  per viewer is [5105](speci_issue_5105.md), per app is the app's database,
  and per session is `st.session_state`. Blitnoï stores nothing by itself.
- **Free-form positioning** in pixels. The grid is a grid: columns, rows,
  spans.
- **Sticky or floating tiles** (#7034, #10669).
- **Changing how any existing block renders.** The patch touches a block
  only when it carries the grid field (C-4).

---

## 4. Functional requirements

### 4.1 The grid

**FR-1. `bn.ext.grid(*, columns=12, row_height=80, gap="small",
draggable=False, resizable=False, layout=None, key=None,
breakpoint=640, border=False, height=None)`** returns a `Grid`.

| Parameter | Meaning |
|---|---|
| `columns` | The number of columns, 1 to 24. |
| `row_height` | The height of one row, in pixels, or `"auto"` for rows that fit their content (fixed grids only). |
| `gap` | `"none"`, `"small"`, `"medium"` or `"large"`, as Streamlit's containers use it. |
| `draggable` | The viewer may move tiles (N3). |
| `resizable` | The viewer may resize tiles (N3). |
| `layout` | A layout to start from (FR-4), overriding the coordinates given to `item`. |
| `key` | Required when `draggable` or `resizable`: the key under which the arrangement is reported (FR-5). |
| `breakpoint` | Below this width, in pixels, the grid becomes one column, in the order the items were declared (FR-6). The default, 640, is the width at which `st.columns(wrap=True)` already stacks, so a page mixing the two breaks at one place. |
| `border`, `height` | As on `st.container`, with its defaults (`border=None`, `height="content"`). |

**FR-2. `grid.item(name, *, x=None, y=None, w=1, h=1, static=False)`**
returns a container, used with `with`, whose contents are placed at `(x, y)`
over `w` columns and `h` rows.

- `name` identifies the tile in a layout. It must be unique in the grid.
- `x=None` or `y=None` places the tile after the previous one, wrapping at
  `columns`: a gallery needs neither coordinate.
- `static=True` pins a tile: the viewer can move and resize the others
  around it, not it.
- The container is a Streamlit container in every other way: anything may go
  inside it, including `st.columns`, a fragment, a form, or another grid.

```python
grid = bn.ext.grid(columns=4, row_height="auto")
for card in cards:  # aligned columns, where a flow layout only wraps
    with grid.item(card.id):
        bn.image(card.image, alt=card.caption)
        bn.caption(card.caption)
```

**FR-3. Overlap and bounds.**

- Two tiles that overlap, or a tile that runs past `columns`, raise
  `grid-layout-overlap` or `grid-layout-out-of-bounds`, naming both tiles.
  A grid is not a place for a silently wrong result.
- The grid's height is the lowest row used, unless `height` says otherwise.

### 4.2 The layout as a value

**FR-4. The layout format** is a list of dictionaries, one per tile, in
Solara's and `react-grid-layout`'s shape:

```python
[
    {"i": "sales", "x": 0, "y": 0, "w": 8, "h": 4},
    {"i": "orders", "x": 8, "y": 0, "w": 4, "h": 4},
]
```

- `grid.layout` returns it, always: for a fixed grid it is what the script
  asked for, for an arranged one it is what the viewer left.
- `bn.ext.grid(layout=...)` starts from one. A tile in the layout that no
  `item` draws is ignored; a tile drawn that the layout does not mention
  keeps the coordinates its `item` gave, or is appended.
- `bn.ext.grid_layout(...)`, a helper, validates a layout and raises the
  errors of FR-9 before it is used, for a layout read from storage.

**FR-5. Reporting an arrangement.** With `draggable` or `resizable`, the
grid is a widget in every respect that matters:

- `st.session_state[key]` holds the current layout, in the format of FR-4.
- A drag or a resize that ends triggers a rerun, as a widget interaction
  does, and `on_change` is called if given.
- `bn.ext.grid(..., on_change=fn, args=..., kwargs=...)` follows Streamlit's
  widget conventions exactly.
- Setting `st.session_state[key]` before the grid is drawn restores a layout,
  as it does for any widget.
- `grid.reset()` returns the tiles to the coordinates the script gave.

The rerun matters: #16661's resizable columns are deliberately client-side
and report nothing, which is why they cannot be saved. A grid that cannot be
saved is a toy (N4).

### 4.3 Responsiveness and the page

**FR-6. Below `breakpoint`**, the grid becomes one column, tiles in
declaration order, each as tall as its content; dragging and resizing are
off. This is the behavior every responsive grid library has, and the reason
#11101's gallery case works on a phone.

**FR-7. Interaction with the page.** The grid is a block among blocks: it
sits in the flow, in the sidebar, inside a column, inside a tab, inside a
dialog. Its own children keep every behavior they have elsewhere —
selections (12395), fragments, forms, `st.empty`, lazy dataframes.

### 4.4 Configuration

**FR-8.** In a `[blitnoi.layout]` table, beside 6336's margins (K-1).

| Option | Environment variable | Type | Default | Meaning |
|---|---|---|---|---|
| `blitnoi.layout.gridColumns` | `STREAMLIT_BLITNOI_LAYOUT_GRID_COLUMNS` | `int` | `12` | The default of `columns`. |
| `blitnoi.layout.gridRowHeight` | `STREAMLIT_BLITNOI_LAYOUT_GRID_ROW_HEIGHT` | `int` | `80` | The default of `row_height`, in pixels. |
| `blitnoi.layout.gridBreakpoint` | `STREAMLIT_BLITNOI_LAYOUT_GRID_BREAKPOINT` | `int` | `640` | The default of `breakpoint`. |

### 4.5 Validation and errors

**FR-9.** Invalid use raises `StreamlitAPIException` with a stable
`error_id` (A-9).

| Condition | Message | `error_id` |
|---|---|---|
| Two tiles overlapping | ``The grid items "<a>" and "<b>" overlap at (<x>, <y>).`` | `grid-layout-overlap` |
| A tile past the edge | ``The grid item "<a>" spans to column <n>, past columns=<c>.`` | `grid-layout-out-of-bounds` |
| A duplicate name | ``The grid already has an item named "<a>".`` | `grid-item-duplicate` |
| `draggable` or `resizable` without a key | ``bn.ext.grid(draggable=True) needs a key, so the arrangement can be read back.`` | `grid-key-required` |
| An invalid layout | ``A grid layout is a list of {"i", "x", "y", "w", "h"}; item <n> is <value>.`` | `grid-layout-invalid` |
| `columns` out of range | ``columns must be between 1 and 24, not <n>.`` | `grid-columns-invalid` |
| `row_height="auto"` with `resizable` | ``row_height="auto" cannot be resized; give a number of pixels.`` | `grid-row-height-invalid` |

### 4.6 Interaction with existing behavior

**FR-10.**

- **`st.columns`**, `st.container` and every other block: unchanged. The
  grid is a new block, not a change to an old one.
- **Page margins (6336)**: they compose; a dense dashboard uses both, and
  the documentation shows the pair (D-2).
- **Printing and static export (611)**: an exported page keeps the layout it
  had at export, and is not draggable. The exporter records the layout, not
  the handles.
- **Text alternatives**: the children keep their `alt`. The grid itself
  is a `<div role="group">` with an accessible name from `name`, and the
  drag and resize handles are keyboard-operable and labelled (D-4).
- **`AppTest`**: `at.ext_grid[...]` exposes the tiles, `at.ext_grid[0].layout`
  the layout, and `at.ext_grid[0].set_layout([...])` simulates an arrangement,
  because a layout that only a mouse can produce cannot be tested.
- **Themes**: the handles take their colors from the variables Streamlit's
  theme already exposes.

---

## 5. Compatibility requirements

- **C-1. Inert until used** (P-2). No block carries the grid field, no
  style is added and no handler is attached until a script calls
  `bn.ext.grid`. With the field absent, the patched chunk renders exactly as
  the stock one, as B2 requires.
- **C-2. Not ambient** (P-3). Nothing about an existing layout changes.
- **C-3. Portability** (A-7). On Streamlit, `bn.ext` raises
  `AttributeError`. `streamlit-elements` and `st.columns` remain the way
  there; the documentation shows the `hasattr` fallback that draws
  `st.columns` instead of a grid (D-5).
- **C-4. Frontend: Tier 3, and the largest one yet.** A block that carries
  Blitnoï's grid field is laid out with CSS grid instead of the flex layout
  Streamlit gives it, and, when arranged, gets pointer and keyboard handlers
  that report a layout. It is bigger than the patches 5370 needs,
  and §9, Q1 asks whether it is too big.
  - The patch never changes a block without the field.
  - The drag and resize logic ships in Blitnoï's own module, served from
    Blitnoï, built reproducibly from the repository, with no network access —
    the rules B3 set for 875 — and the patch only mounts it.
  - Every selector is tested against the pinned bundle (B1's rule), and
    `compat/run_e2e.py` runs against the patched bundle.
- **C-5. Convergence** (A-5). If Streamlit ships `st.grid` (#11101), Blitnoï
  adopts its name and semantics at the baseline upgrade and keeps
  `bn.ext.grid` as an alias for at least one minor release. If it ships
  `resizable` on `st.columns` (#16661) first, Blitnoï takes that parameter as
  Streamlit defines it and this specification is unaffected.

---

## 6. Documentation requirements

- **D-1.** A "Grid layout" section of `docs/extensions.md`: `bn.ext.grid`,
  `grid.item`, the layout format, and the two switches.
- **D-2.** The three layouts worth showing: a responsive gallery, a fixed
  dashboard of nine tiles, and an arrangeable dashboard whose layout is kept
  per viewer with `bn.ext.local_storage` (5105).
- **D-3.** Coming from `st.columns`: what a nested-columns dashboard looks
  like as a grid, and what stops being guesswork.
- **D-4.** Accessibility: the handles are reachable and operable by
  keyboard, every tile has a name, and an app that only offers a mouse
  arrangement should keep the code-given layout meaningful.
- **D-5.** Portability: the `hasattr` fallback, and the packages people use
  on Streamlit today.

---

## 7. Delivery (non-normative)

### 7.1 Python

- `bn.ext.grid` builds a container block and appends a Blitnoï `Grid` message
  to its `Block` protobuf: columns, row height, gap, breakpoint, the flags,
  and one entry per tile. The message is declared in
  `crates/blitnoi-proto/proto/blitnoi/`, with field numbers taken from the
  1000–1999 registry, and its encoding is appended to Streamlit's, as B2
  requires; Streamlit's own `.proto` files stay unmodified.
- `grid.item` opens a child container carrying its name and placement.
- Overlap and bounds are checked in Python, before anything is sent (FR-3).
- With a key, the grid registers as a widget, so that `st.session_state`,
  `on_change` and `AppTest` work without new machinery.

### 7.2 Frontend (Tier 3 plus a Blitnoï module)

- One patch on the chunk that lays out a block's children: when the Blitnoï
  grid field is present, apply `display: grid` with the declared template
  and give each child its `grid-area`.
- One Blitnoï module, served from the wheel, that attaches drag and resize
  handles when the flags ask, keeps a live preview, and, when a gesture
  ends, sends the layout as the block's widget value.
- The patch mounts the module; it contains no layout logic itself, so that
  the part that must be re-ported at every baseline upgrade stays small.

### 7.3 Suggested delivery order

1. **The fixed grid** (FR-1 to FR-4, FR-6, FR-8): the placement patch alone.
   It answers #11101's second use case — spans and coordinates — and much of
   #5466 and #6867, with no widget value and no gesture handling. This is
   where most of the value is, for a fraction of the risk.
2. **Reporting a layout** (FR-5), still without gestures: `layout=` from
   session state, a script that rearranges itself.
3. **Dragging and resizing** (FR-5's gestures, the Blitnoï module), with the
   keyboard operation of D-4.
4. **`AppTest`, the documentation and the examples** (FR-10, §6).

Step 1 should ship and be lived with before step 3 is started.

---

## 8. Acceptance criteria

- **AC-1. Inert.** Without a grid, the parity tests and
  `compat/run_e2e.py` give today's results against the patched bundle, and
  no block carries the field.
- **AC-2. Placement.** Nine tiles at declared coordinates render at those
  coordinates, measured in the browser, with the declared gap and row
  height.
- **AC-3. Flow.** A gallery of 20 items with no coordinates fills four
  columns in order and wraps.
- **AC-4. Real children.** A tile containing `st.dataframe` with
  `on_select`, a form, a fragment and a lazy dataframe behaves exactly as
  the same code outside a grid: selections, reruns and scrolling all work.
- **AC-5. Arranging.** Dragging a tile and resizing another leaves
  `st.session_state[key]` holding the new layout, in the format of FR-4,
  after exactly one rerun each; `on_change` is called once.
- **AC-6. Restoring.** Passing that layout back as `layout=` reproduces the
  arrangement exactly.
- **AC-7. Static tiles.** A `static=True` tile cannot be moved or resized,
  and the others move around it.
- **AC-8. Responsive.** Below `breakpoint`, the grid is one column in
  declaration order, and no handle is offered.
- **AC-9. Keyboard.** Every tile's handles are reachable with Tab and
  operable with the arrow keys, and each announces its name and its new
  size.
- **AC-10. Errors.** Each row of FR-9 gives its message and `error_id`,
  raised before anything reaches the browser.
- **AC-11. Export.** An exported page (611) keeps the layout and offers no
  handles.
- **AC-12. Baseline.** The patch's selectors are checked against the pinned
  bundle, and a bundle where they no longer match fails the fetch.

---

## 9. Open questions

- **Q1. Is Tier 3 justified here?** This is the largest patch specified: it
  changes how a block lays out its children, which is the part of the
  frontend most likely to be rewritten upstream. Every baseline upgrade pays
  for it.
  - **Recommendation:** build step 1 only (§7.3) and measure the re-port
    cost across one Streamlit upgrade before committing to steps 2 and 3. If
    the placement patch survives an upgrade untouched, continue; if it
    breaks, this feature is a package for `streamlit-elements` users, not an
    extension, and the specification should say so.
- **Q2. A grid with no patch at all.** `st.container` accepts a `height` and
  a `width`, and a Tier 1 style could place children by `nth-child`
  selectors, with no protobuf field and no patch — at the cost of brittle
  selectors and no gestures.
  - **Recommendation:** prototype it alongside step 1. If a Tier 1 grid
    holds up under the pinned-bundle tests, it is strictly better, and only
    the arrangeable grid needs Tier 3.
- **Q3. The layout as a widget value.** A block that reports a value is new
  in Streamlit's model: blocks are not widgets.
  - **Recommendation:** make the grid a widget whose element happens to be a
    block, so that `st.session_state`, `on_change` and `AppTest` need no new
    concepts. Verify that widget cleanup, forms and fragment scoping behave.
- **Q4. `w` and `h` in rows, or in content?** `row_height="auto"` cannot be
  resized (FR-9), which is a sharp edge.
  - **Recommendation:** keep both: pixel rows for dashboards, `"auto"` for
    galleries, and refuse the combination that cannot work.
- **Q5. Sharing an arrangement.** A layout in a query parameter would make
  an arranged dashboard a link.
  - **Recommendation:** not in this specification; `grid.layout` is a value,
    and `st.query_params` takes it in two lines. Revisit with 12395's Q3,
    which asks the same question for filters.
- **Q6. Naming.** `bn.ext.grid` and `grid.item` against Solara's
  `GridFixed`/`GridDraggable` and #11101's `st.grid`.
  - **Recommendation:** one command with two switches rather than two
    commands, because a grid often starts fixed and becomes arrangeable;
    `st.grid` is the name to converge on (A-4).

---

## 10. Delivery notes

What the delivery of 2026-09-18 settled where this specification left room,
and where it departs from §7.

- **No Tier 3** (Q1, Q2, C-4). The fixed grid is Q2's grid of styles, and it
  holds without `nth-child`: `st.container(key=...)` gives a block the class
  `st-key-<key>`, so the grid and each tile are keyed containers, and a
  style-only `st.html` inside each places them. The grid's style is its
  first child and sets `display: grid`, the template and the rows, and
  `display: contents` on the `stLayoutWrapper` Streamlit puts around each
  block, so that the tile's own block is the grid's item; each tile's style
  is the tile's first child and gives it its `grid-area`, on its own
  `st-key-*` class. Both are hidden, the gap is the container's own, and the
  rules sit in `@media (min-width: <breakpoint>px)`, below which the grid is
  Streamlit's column of blocks (FR-6). The selectors name `stVerticalBlock`,
  `stElementContainer`, `st-key-*` and `data-testid="stLayoutWrapper"`,
  which `tests/test_grid_browser.py` checks against the pinned bundle
  (AC-12). No protobuf field is added, `FIELDS.md` is unchanged, and no
  chunk is patched: a baseline upgrade costs a run of that test, not a
  re-port.
- **One rule per tile, matched by class.** A first version placed the
  wrapper with `:has(> .st-key-<tile>)`, and `:nth-child` was tried: both
  put every tile's rule in the browser's bucket for the wrapper's
  attribute, which each wrapper then tests. With 800 tiles, a full style
  recalculation took 116 ms (86 ms with `:nth-child`), against 3.5 ms for
  the same tiles in a plain container; with the rule on each tile's class
  it takes 16 ms, and a rerun costs what the container's does, within
  noise. The handles, which the wrapper can no longer hold as a box, are
  items of the grid over their tile's cells.
- **The arrangement is a component** (Q3, §7.2). The Blitnoï module of §7.2
  is a component of `st.components.v2`, `blitnoi.grid`, shipped in the wheel
  (`blitnoi/ext/_grid/grid.js`) and hidden in the grid as its second child.
  It adds the handles to the tiles, previews a gesture with an inline
  `grid-area`, and reports `{"arrangement": {"layout": [...]}}` with
  `setStateValue`, which reruns the app: the grid is a widget whose element
  happens to be a component, as Q3 recommends, and `st.session_state`,
  `on_change` and `AppTest` need nothing new. The preview gives way to the
  styles of the rerun, or after ten seconds when the script keeps the tiles
  where they were.
- **Replacing an arrangement** (FR-5). A browser keeps sending the state it
  holds, so a layout set by the script (`st.session_state[key] = ...`,
  `grid.reset()`) would lose to it on the next run. The revision of the
  script's layout, kept in the session, is part of the widget's ID: a new
  revision is a new widget, and what the browser holds for the old one is
  left behind, as for a widget whose parameters change. The component takes
  the new ID in the run that sets the layout, so that a gesture made before
  the next run is not lost.
- **Collisions.** A tile moved or resized onto others pushes them down, and
  those push the ones below them in turn; a static tile never moves, and a
  gesture that would cover it is refused (AC-7). Nothing floats back up: the
  layout stays as the viewer made it.
- **Placement** (FR-2, FR-4). A tile without coordinates goes to the first
  free place after the previous one, row by row; with only `x`, in that
  column, and with only `y`, in that row or after it. With a layout in
  effect, the cells it gives its tiles stay reserved until they are drawn,
  so that a tile it does not name never lands on one drawn later; such a
  tile, or one whose place is taken, goes to the first free place instead of
  raising. Overlap errors are for the coordinates the script alone gives. An
  arrangement from the browser that no longer fits the grid's columns, or
  overlaps, is dropped for the script's layout; a static tile keeps the
  script's place over an arrangement.
- **Additions.** `grid.item` takes `border`, as `st.container` does, for
  dashboards of cards. Two error identifiers were added:
  `grid-breakpoint-invalid`, for a breakpoint that is not a width in pixels,
  and `grid-item-other-run`, for a tile drawn by a run or fragment other than
  the one that drew the grid, which Streamlit would wrap in a block of its
  own. A grid without a key is named by its rank among the grids its
  fragment, or the script, draws.
- **`grid.reset()`** also forgets `layout=` for the run, which is the
  script's too: a page that keeps the layout in local storage deletes it
  with the reset, as the example does.
- **Keyboard** (D-4, AC-9). Arrow keys move or resize by a cell, each step
  is announced in a live region, and the change is reported 700 ms after the
  last key, on Enter or when the handle loses the focus; Escape takes back
  what was not reported.
- **Export** (AC-11). A snapshot drops the grid's component without the
  warning other components get: the styles keep the layout, with no handle.
- **`AppTest`** (FR-10). `at.ext_grid` (`at.grid` until Streamlit had its own,
  §11) gives the grids, each with its tiles (`items`, `item(name)`), `layout`,
  the options it was drawn with, and `set_layout`, which the next `run()`
  reports as a gesture would. The styles and the component are not elements of
  the tree.

---

## 11. Convergence with Streamlit (prepared)

Prepared on 2026-10-12, before the release that brings it. Streamlit's
specification `specs/2026-05-14-grid-layout` (merged on 2026-10-08,
#15188) answers #11101 with `st.grid`, and PR
[#15185](https://github.com/streamlit/streamlit/pull/15185) implements it
(open; read at `7e7908a`, 2026-10-08). This section says what Blitnoï does
when it lands, to be checked against the release.

**What Streamlit brings.** A responsive grid with automatic placement:

```python
grid = st.grid(4, border=True)  # up to four columns, reflowing
with grid.cell(column_span=2):
    st.metric("Revenue", "$1.2M", "+8%")
with grid.cell(column_span="all"):
    st.markdown("**Featured**")
```

- `st.grid(columns="auto" | 1…24, *, min_column_width, wrap=True, gap,
  vertical_alignment, border, row_height="content" | px, width, height,
  key, dense=False)`, which returns a `GridContainer`; `grid.cell(*,
  column_span=1 | "all", row_span=1)` gives the next cell, and any element
  written directly into the grid is a cell.
- An integer `columns` is a maximum: the grid wraps to fewer when a cell
  would be narrower than `min_column_width` (about 200 px by default), so
  `st.grid(4)` gives three columns in the centered layout. `wrap=False`
  keeps the count and scrolls.
- `border` frames each cell, where Blitnoï's frames the grid. `gap` takes a
  pair `(row_gap, column_gap)` and pixels.
- `Block.grid_container` = 19 (`GridContainer`) and `Block.grid_cell` = 18
  (`GridCell`) in `Block.proto`; `AppTest.get("grid")` returns the grids.
- Out of its scope, by its specification: draggable, resizable or saved
  layouts, explicit placement by line (`column_start`), named templates.
  Its follow-ups list weighted columns, `st.card`, sticky regions and named
  mosaic templates.

| Need | Streamlit (#15185) | Blitnoï |
|---|---|---|
| A gallery, a wall of cards | `st.grid`, which reflows to the width | `bn.ext.grid` without `x` and `y`, one column below `breakpoint` |
| A tile over several columns or rows | `grid.cell(column_span=..., row_span=...)` | `grid.item(name, w=..., h=...)` |
| A tile at a given place | no | `grid.item(name, x=..., y=...)`, overlaps refused |
| The viewer moves and resizes tiles | no | `draggable`, `resizable`, the layout in `st.session_state` |
| The layout as a value to store | no | `grid.layout`, `bn.ext.grid_layout` |

**What Blitnoï does.** The rule is the one of policy A-5: what Streamlit
does is Streamlit's, as it does it, and Blitnoï keeps only what Streamlit
does not do and is worth having.

- **Galleries are `st.grid`'s.** A grid whose tiles have no place —
  equal cards, metric walls, a featured card over two columns — is what
  `st.grid` does. Blitnoï stops presenting `bn.ext.grid` for it:
  `examples/bn-ext/grid_gallery.py` is removed rather than ported (it would
  only show Streamlit's command), and the documentation sends galleries to
  `st.grid`. Placing a tile after the previous one stays in `bn.ext.grid`
  only as what it needs for itself: the place of a tile that a stored
  layout does not mention yet.
- **`bn.ext.grid` keeps what `st.grid` leaves out**: tiles at given places
  (`x`, `y`), overlaps refused, the viewer moving and resizing tiles, the
  layout as a value to store and restore, and the stacking below
  `breakpoint` that a grid of coordinates needs on a phone. It is not
  rebuilt on `GridContainer`, which places cells automatically and has no
  coordinates. Its parameters are unchanged: `gap` stays `st.container`'s.
- **`AppTest`: `"grid"` is Streamlit's.** Blitnoï's `Grid` nodes have the
  type `"grid"` today, which `at.get("grid")` would return where
  Streamlit's tests expect `st.grid`'s. At the upgrade, `at.get("grid")`
  returns `st.grid`'s containers, as on Streamlit; Blitnoï's nodes take the
  type `"ext_grid"`, and `at.grid`, Blitnoï's property, becomes
  `at.ext_grid`, with no alias, so that it never hides an `at.grid`
  Streamlit may add.
- **The selectors.** PR #15185 rewrites `Block.tsx`, `FlexContext` and
  `useLayoutStyles`, which lay out the blocks whose classes the styles of
  §10 name (`stVerticalBlock`, `stLayoutWrapper`).
  `tests/test_grid_browser.py` is the gate of that upgrade (AC-12): it runs
  on the release's bundle before the pin moves.

**The work, at that baseline upgrade.**

1. Port `st.grid`, `GridContainer.cell`, their checks and messages, and the
   `"grid"` name of `AppTest.get`.
2. Rename Blitnoï's node type and `at.grid` to `"ext_grid"` and
   `at.ext_grid`.
3. Remove `grid_gallery.py` and its test; present `bn.ext.grid` as the grid
   of placed and arrangeable tiles in `docs/extensions.md` (D-3) and in §1.
4. Run `tests/test_grid_browser.py` on the new bundle; fix the selectors if
   a block's structure changed.
5. Write the release notes.

---

## Appendix A. Evidence

- streamlit/streamlit, counted on 2026-09-17:
  - #11101, jrieke, 2025-04-15, open, 24 👍, 5 comments, label
    `area:layout`; the two use cases and the `react-grid-layout` link;
  - #6867, dcbb, 2023-06-20, open, **71 👍**, 4 comments, labels
    `area:layout` and `area:widgets`; the sentence quoted in §2.1;
  - #5466, CharlyWargnier, 2022-10-03, open, 39 👍, 2 comments;
  - #16661, lukasmasuch, 2026-08-26, open, 3 👍, with PR #14687 and the
    quoted "purely client-side and does not trigger a rerun"; its related
    #5003 and #6592;
  - #7034, open, 30 👍; #9545, open, 21 👍; #10895 and #5353, cited by
    #11101.
- Solara: `documentation/components/layout/griddraggable` — "Child
  components are laid out on a grid, which can be dragged and resized"; the
  layout as `{"i", "x", "y", "w", "h", "moved"}`; the "Allow resizing" and
  "Allow dragging" switches; the documented practice of copying the
  resulting layout back into the code. `GridFixed` for the same placement
  without handles.
- Blitnoï at `3ad3b3c`: the `Block` protobuf and the container commands in
  `python/blitnoi/_layouts.py`; 6336's style injection
  ([page margins](speci_issue_6336.md), `python/blitnoi/_margins.py`,
  `crates/blitnoi-server/src/assets.rs`); B2's patch set in
  `frontend/patches` with `scripts/fetch-streamlit-frontend.py`; 875's
  component rules for shipping and serving Blitnoï's own JavaScript.

## Appendix B. Glossary

- **Grid:** a container whose children are placed by column and row rather
  than stacked (FR-1).
- **Tile:** one child of a grid, opened with `grid.item` (FR-2).
- **Layout:** the list of `{i, x, y, w, h}` that describes where every tile
  is (FR-4).
- **Arrangeable grid:** a grid with `draggable` or `resizable`, which
  reports what the viewer left (FR-5).
- **Static tile:** a tile the viewer cannot move or resize (FR-2).
