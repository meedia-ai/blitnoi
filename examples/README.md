# Examples

Small apps written for Streamlit, to run on Streamlit and on Blitnoï and
compare them.

| Example | What it shows |
|---|---|
| [`hello.py`](hello.py) | Text, the common widgets, session state and callbacks |
| [`dashboard.py`](dashboard.py) | Sidebar filters, `st.cache_data`, metrics, built-in and Altair charts, a styled table, a download |
| [`layout.py`](layout.py) | Columns, tabs, expander, popover, horizontal container, form and dialog |
| [`chat.py`](chat.py) | `st.chat_message`, `st.chat_input` and `st.write_stream` |
| [`live.py`](live.py) | A fragment with `run_every`, progress bar, status, toast and spinner |
| [`editor.py`](editor.py) | `st.data_editor` and row selections in `st.dataframe` |
| [`plots.py`](plots.py) | Plotly with selections, Matplotlib, Graphviz and Vega-Lite |
| [`grid.py`](grid.py) | 800 small widgets on one page: 40 columns × 20 rows of checkboxes, toggles and buttons |
| [`multipage/app.py`](multipage/app.py) | `st.navigation` with file and function pages, `st.switch_page` and `st.page_link` |

The apps in [`bn-ext/`](bn-ext/README.md) use what Blitnoï adds to
Streamlit's API, its extensions: they run on Blitnoï only.

[`gateway/gateway.py`](gateway/gateway.py) is not an app: it is a gateway
in front of one, which signs who the viewer is and drives the app's control
endpoint, as [Behind a gateway](../docs/gateway.md) describes.

## Run side by side

From the root of the checkout, once `uv sync` has built Blitnoï and
`scripts/fetch-streamlit-frontend.py` has fetched the frontend:

```bash
uv run python examples/compare.py dashboard.py
```

This serves the example with Streamlit at http://localhost:8501 and with
Blitnoï at http://localhost:8502; Ctrl+C stops both. For Blitnoï, it runs a
temporary copy of the examples where `import streamlit as st` becomes
`import blitnoi as st`, and nothing else changes. Options:

- `--only streamlit` or `--only blitnoi` runs one of them;
- `--streamlit-port` and `--blitnoi-port` change the ports.

Since Blitnoï runs a copy, edits to an example reach it after a restart of
`compare.py`.

The two pages differ by design in the name they show: Blitnoï's tab has its
own title and favicon, its main menu shows Blitnoï's version, and its
error messages tell to run `blitnoi` ([Compatibility](../docs/compatibility.md)).

## Run one by hand

With Streamlit, as is:

```bash
uv run streamlit run examples/hello.py
```

With Blitnoï, after changing the import to `import blitnoi as st`:

```bash
uv run blitnoi run examples/hello.py
```
