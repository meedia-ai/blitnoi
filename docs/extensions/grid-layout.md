# Grid layout

**Delivered, Tiers 1 and 2.** `bn.ext.grid` is a container whose children,
the tiles, are placed by column and row, and span several of each
([specification](../specs/speci_issue_11101.md)). With `draggable` or
`resizable`, the viewer moves and resizes the tiles, and the layout they
leave is a value the script reads, stores and gives back.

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

- **`bn.ext.grid(*, columns=12, row_height=80, gap="small", draggable=False,
  resizable=False, layout=None, key=None, breakpoint=640, border=None,
  height="content", on_change=None, args=None, kwargs=None)`** returns a
  `Grid`. `columns` is 1 to 24; `row_height` is a number of pixels, or
  `"auto"` for rows as tall as their content; `gap`, `border` and `height`
  are those of `st.container`.
- **`grid.item(name, *, x=None, y=None, w=1, h=1, static=False,
  border=False)`** opens a tile, used with `with`, at column `x` and row `y`,
  from 0, over `w` columns and `h` rows. Anything goes inside: widgets,
  `st.columns`, a form, a fragment, another grid. Without `x` or `y`, the
  tile goes to the first free place after the previous one, which is all a
  gallery needs. `name` identifies the tile in a layout.
- **Overlaps are errors.** Two tiles the script places on the same cell, or
  a tile past the last column, raise before anything reaches the browser.
- **Below `breakpoint`** pixels of width, the tiles stack in one column, in
  the order the script declares them, as `st.columns` stacks at 640 pixels;
  no handle is offered. `breakpoint=0` keeps the grid at every width.

## The layout as a value

A layout is a list of `{"i": name, "x": column, "y": row, "w": columns,
"h": rows}`, the shape of Solara's `GridDraggable` and of
`react-grid-layout`, so that one arranged in the browser pastes back into the
code as the new default.

- `grid.layout` gives it, in the order the tiles were drawn: the script's
  coordinates for a fixed grid, what the viewer left for an arranged one.
- `bn.ext.grid(layout=...)` starts from one. A tile the layout names takes
  its place there; a tile it does not name keeps the place `item` gives it,
  or the first free one; a tile it names that the script does not draw is
  left out.
- `bn.ext.grid_layout(layout, columns=None)` checks a layout, such as one
  read from storage, with the errors below (a tile past the last column only
  when `columns` is given), and returns it.

## Arranging

With `draggable=True` or `resizable=True` the grid is a widget, whose `key`
is required:

- Each tile gets a grip at the top, which moves it, and a corner at the
  bottom right, which resizes it. The tiles it runs into move down; a
  `static=True` tile stays, and a tile cannot be dropped on it.
- When a gesture ends, the app reruns once, `on_change` is called, and
  `st.session_state[key]` holds the whole layout.
- `st.session_state[key] = layout`, before the grid is drawn, arranges it
  from the script; `grid.reset()` puts the tiles back where `item` places
  them, in the same run when called while the grid is drawn, in the next one
  from a callback. Either way, what the browser still holds is left behind.
- An arrangement that no longer fits, because the script changed its
  columns or its tiles, is dropped, and the script's layout shows.
- Nothing is stored by Blitnoï: keep the layout per viewer with
  `bn.ext.local_storage`, per app in the app's own database, or per session
  in `st.session_state`, where it already is.

The grid shows the three layouts worth having: a gallery, a fixed dashboard,
and a dashboard its viewer arranges and finds again after a reload.

```python
# A gallery: no coordinates, rows as tall as their content.
gallery = bn.ext.grid(columns=4, row_height="auto")
for card in cards:
    with gallery.item(card.id, border=True):
        bn.image(card.image, alt=card.caption)
        bn.caption(card.caption)

# An arranged dashboard, kept in the viewer's browser.
saved = bn.ext.local_storage.get("dash")
grid = bn.ext.grid(
    key="dash",
    draggable=True,
    resizable=True,
    layout=saved,
    on_change=lambda: bn.ext.local_storage.update(dash=bn.session_state["dash"]),
)
```

## Coming from `st.columns`

A dashboard of nested columns guesses proportions, and a tile that should
be twice as tall as its neighbor has no way to say so:

```python
top_left, top_right = st.columns([2, 1])  # before
with top_left:
    st.line_chart(sales)
with top_right:
    st.dataframe(orders)
st.metric("Revenue", total)

grid = bn.ext.grid(columns=12)  # after
with grid.item("sales", x=0, y=0, w=8, h=4):
    bn.line_chart(sales)
with grid.item("orders", x=8, y=0, w=4, h=4):
    bn.dataframe(orders)
with grid.item("kpi", x=0, y=4, w=12, h=2):
    bn.metric("Revenue", total)
```

Every tile has a place, a width and a height in the same units, the tiles line
up across rows, and a tile spans rows as easily as columns. A gallery of cards
that only needs to wrap is Streamlit's `st.container(horizontal=True)`; the
grid is for cards that must also line up in columns, or for a card that spans
two.

## Accessibility

The grip and the corner are buttons, named "Move sales" and "Resize sales",
reached with Tab. The arrow keys move or resize the tile by one cell, the
change is announced ("sales moved to column 5, row 1"), and it is reported
once the keys rest, or with Enter; Escape takes it back. An app that offers
arrangement should keep the script's layout meaningful on its own, since
some viewers will never change it.

## Options, tests and Streamlit

In `AppTest`, `at.ext_grid` gives the grids (`at.grid` is Streamlit's
`st.grid`): `items`, `item(name)`, `layout`, and `set_layout([...])`, which the
next `.run()` reports as a gesture would.

| Option | Environment variable | Default |
|---|---|---|
| `blitnoi.layout.gridColumns` | `STREAMLIT_BLITNOI_LAYOUT_GRID_COLUMNS` | `12` |
| `blitnoi.layout.gridRowHeight` | `STREAMLIT_BLITNOI_LAYOUT_GRID_ROW_HEIGHT` | `80` |
| `blitnoi.layout.gridBreakpoint` | `STREAMLIT_BLITNOI_LAYOUT_GRID_BREAKPOINT` | `640` |

A script that must also run on Streamlit draws columns there:

```python
if hasattr(st, "ext"):
    grid = st.ext.grid(columns=12)
    left = grid.item("sales", x=0, y=0, w=8, h=4)
    right = grid.item("orders", x=8, y=0, w=4, h=4)
else:
    left, right = st.columns([2, 1])
```

On Streamlit itself, `streamlit-elements` wraps `react-grid-layout`, at the
cost of drawing Material UI components rather than Streamlit's elements.

[`grid_dashboard.py`](../../examples/bn-ext/grid_dashboard.py) is a dashboard
of nine tiles the viewer rearranges and finds again after a reload. A
gallery, whose cards have no place of their own, is Streamlit's `st.grid`.

| Error | When |
|---|---|
| `grid-layout-overlap` | Two tiles the script places on the same cell |
| `grid-layout-out-of-bounds` | A tile past the last column |
| `grid-item-duplicate` | Two tiles of the same name |
| `grid-key-required` | `draggable` or `resizable` without a key |
| `grid-layout-invalid` | A layout, or a tile's coordinates, that are not whole numbers from 0 |
| `grid-columns-invalid` | `columns` outside 1 to 24 |
| `grid-row-height-invalid` | `row_height="auto"` with `resizable`, or a height that is not a number of pixels |
| `grid-breakpoint-invalid` | A breakpoint that is not a width in pixels |
| `grid-item-other-run` | A tile drawn by a run, or a fragment, that did not draw the grid |

How the grid reaches the page is in the developer guide
([How extensions work](../extension-internals.md#the-grid-layout)).
