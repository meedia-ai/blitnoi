# A click that unchecks a dataframe's last selected row is lost

| | |
|---|---|
| Scope | `st.dataframe` with a row selection (`on_select` set, `selection_mode` with `"single-row"` or `"multi-row"`) |
| Status | **Fixed on 2026-10-14** in both frontends: `frontend/patches/dataframe-stale-focus.toml` and patch 0025 (§4) |
| Date | 2026-10-14 |
| Found by | A production app: after a dialog was closed, the first click on a checked row did nothing, the second unchecked it |
| Baseline | Streamlit 1.69.0 (frontend as pinned in `frontend/SOURCE`); an earlier release shows the same defect |

---

## 1. What happens

A row of a dataframe is checked. The pointer leaves the grid: a click on a
button, on a dialog, on any text of the page. Back on the grid, a click on
the checkbox of that row, when it is the only row checked, does nothing:
the grid keeps it checked, the selection the server holds is unchanged and
`on_select` is not called. A second click unchecks it. A click that checks
another row, or unchecks a row while others stay checked, works the first
time.

It happens whenever the click comes right after the pointer enters the
grid: always under Playwright, whose `mouse.click` moves the pointer and
presses the button at once, and for a viewer whose pointer jumps onto the
checkbox, from a touchpad tap for instance. The dialog of the ticket only
took the pointer out of the grid.

## 2. The cause

`DataFrame.tsx` guards `onGridSelectionChange` against stray cell
selections from clicks outside the grid: it applies a new selection only
when `isFocused` is true, on a touch device, or when the new selection
holds a row or a column. `isFocused` is React state, set by `onMouseMove`:
false once the pointer leaves the grid, true again when it moves over it.

1. The pointer leaves the grid: `isFocused` becomes false.
2. The pointer enters the grid onto the checkbox and the button is pressed
   in the same instant. `onMouseMove` asks for `isFocused` to be true, but
   React renders that later; the click's `onGridSelectionChange` still sees
   false.
3. Unchecking the only checked row makes an empty selection: no row, no
   column. None of the guard's conditions holds, and the change is
   dropped. The grid keeps the row checked.

The guard's own comment says why non-empty selections pass: `isFocused`
may be stale when the user clicks back into the grid. An empty selection
was left out.

## 3. What the fix keeps

The pointer's position as of its last move is kept outside React as well,
updated in the same `onMouseMove`, and the guard accepts a change when it
says the pointer is over the grid. A click outside the grid, which is what
the guard is for, still finds the pointer out of it: stray cell selections
are still dropped.

## 4. The patches

- `frontend/patches/dataframe-stale-focus.toml`, on the bundle the default
  protocol serves: `onMouseMove` records the pointer in a `WeakMap` keyed by
  the grid's `isFocused` setter, which React keeps for the grid's lifetime,
  and `onGridSelectionChange` reads it.
- Patch 0025, on the sources of the session frontend:
  `frontend/lib/src/components/widgets/DataFrame/DataFrame.tsx`, a ref,
  `isPointerOverGridRef`; a test in `DataFrame.test.tsx`.

*2026-11-24:* Blitnoï removed the bundle and its `.toml` patch; the source
patch is the only one.

## 5. `selection_default` after the first run

The ticket asks whether `selection_default` is applied again when its value
changes for a dataframe already shown. It is not, in Streamlit as in
Blitnoï:

- with a `key`, the widget's identity is its key, its selection mode and
  whether selection is on (`_data.py`, `key_as_main_identity`):
  `selection_default` does not change it;
- the browser applies `selection_default` only when it holds no value for
  the widget (`useWidgetState.ts`, the grid's initial selection), and it
  holds one from the first time the widget shows: the default it applied,
  or what the viewer chose since, an empty selection included;
- the server uses it only when the browser sent no value
  (`_DataframeSelectionSerde.deserialize`).

A new `selection_default` therefore applies only to a new widget: one
without a key whose other arguments changed, one under a new key, or one
shown again after a run that did not show it. An app that wants to set the
selection of a shown dataframe sets `st.session_state[key]`.

## 6. Acceptance criteria

`tests/test_dataframe_stale_focus_browser.py`, on both frontends: a row is
checked, the pointer clicks text outside the grid, then one click on the
checkbox of that row unchecks it: the selection becomes empty, and
`on_select` runs.
