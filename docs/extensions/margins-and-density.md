# Page margins and density

The space above and below a page's content is Streamlit's: since 1.66,
`theme.paddingTop` and `theme.paddingBottom` set it, in `[theme]` or
`[theme.sidebar]`, as quoted lengths in rem or px (`"0"`, `"16"`,
`"1.5rem"`). The top padding is the gap below the header, whose height
Streamlit adds when one shows. Blitnoï's top and bottom margins went at
that upgrade: under a header that shows something, a former `margin_top`
of M becomes `paddingTop` = M less 3.75rem (60 px), or `"0"` when M is
smaller; elsewhere it is M as it was. `margin_bottom` becomes
`paddingBottom` as it was.

The margins set the space on the sides, which Streamlit has no setting for,
with a number of pixels, a length in px or rem such as `"20px"` or
`"1.5rem"`, or `"auto"` for Streamlit's own:

```python
st.set_page_config(layout="wide", margin_left=16, margin_right=16)
```

The options set them for every run, and a run's `st.set_page_config` calls
override them for that run only; a multipage app sets them in its
entrypoint, before `pg.run()`, for every page.

| Option | Environment variable | Default |
|---|---|---|
| `blitnoi.layout.marginLeft` | `STREAMLIT_BLITNOI_LAYOUT_MARGIN_LEFT` | `"auto"` |
| `blitnoi.layout.marginRight` | `STREAMLIT_BLITNOI_LAYOUT_MARGIN_RIGHT` | `"auto"` |

- In the centered layout, the column keeps its width, the side margins
  around it.
- Printing keeps Streamlit's layout.
- Blitnoï keeps what they do across its upgrades, which CSS written against
  Streamlit's class names cannot promise.

The density does the same inside the content
([specification](../specs/speci_issue_6867.md)): with
`blitnoi.layout.density = "compact"`, the page gets a style that halves the
space between elements and between columns, brings a widget's label closer
to its control, and trims the paddings of the sidebar, the expanders, the
tabs, the forms and the chat messages. `"comfortable"`, the default, is
Streamlit's spacing.

| Option | Environment variable | Default |
|---|---|---|
| `blitnoi.layout.density` | `STREAMLIT_BLITNOI_LAYOUT_DENSITY` | `"comfortable"` |

- Compact halves the gap of every block, the ones given a `gap` included:
  Streamlit 1.64 marks an explicit gap by a generated class only, which no
  style of Blitnoï may name. `st.container(gap="large")` is 8 px apart under
  compact, like the others.
- The fonts and the controls keep their size: `theme.baseFontSize` makes
  the text smaller, and the compact spacing scales with it.
- The margins apply on top of the density, and printing keeps Streamlit's
  spacing.
- A `theme.paddingTop` that reaches the sidebar, its own or the theme's,
  wins over compact for the gap below the sidebar's header.

A dense dashboard combines them with Streamlit's own settings:

```toml
[client]
toolbarMode = "minimal"

[theme]
baseFontSize = 14
paddingTop = "16"
paddingBottom = "16"

[blitnoi.layout]
density = "compact"
```

```python
st.set_page_config(layout="wide", margin_left=16, margin_right=16)
with st.container(gap="small"):
    st.dataframe(data, row_height=28)
```

A script that must also run on Streamlit uses extensions only where they
exist:

```python
import blitnoi as st  # or: import streamlit as st

if hasattr(st, "ext"):
    ...  # Blitnoï's commands and parameters
```
