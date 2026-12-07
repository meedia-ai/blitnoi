# Roadmap

Blitnoï keeps three things from Streamlit: the scripts, which run unchanged,
the rendering, element by element, and the behavior a viewer or a script
can observe. Everything beneath them is being rebuilt: the server, the
sessions, the protocol between the server and the browser, the way the page
starts and the frontend's connection and page tree, for security and
performance. Compatibility with Streamlit's wire protocol, and with the
infrastructure behind it, is not a goal: it was a means of serving
Streamlit's bundle unchanged, and the frontend is now built from
Streamlit's sources, its components untouched
([Extensions policy](specs/extensions_policy.md) §5, Tier 4).

1. **Foundations** (done). Rust server, WebSocket protocol, the Streamlit
   frontend served from memory, a Python script runner, core text elements,
   a parity test against Streamlit, and benchmarks.
2. **Widgets and state** (done). Every input widget, with `bind` and
   `persist_state`, `st.session_state`, callbacks, `st.rerun` and `st.stop`,
   stopping a running script, forms and `st.query_params`.
3. **Data and charts** (done). Arrow-based DataFrames,
   `st.table`, the Vega-Lite, Plotly and Matplotlib charts, images, audio
   and video, `st.logo`, the Graphviz and deck.gl charts, dataframe
   selections, `st.data_editor`, `st.column_config`, lazy dataframes,
   `st.html`, `st.iframe`, `st.mermaid_chart`, `st.help`, `st.write_stream`.
4. **Caching and layout** (done). `st.cache_data`, `st.cache_resource`,
   with disk persistence and background refresh, containers, the sidebar,
   dialogs, fragments, parallel fragments, `st.progress`, `st.toast`,
   `st.status`, `st.empty`, chat elements.
5. **Multipage, config and components** (done). `config.toml`, themes,
   `st.set_page_config`, multipage apps, `st.secrets`, `st.connection`,
   `st.context`, `st.user` with `st.login`, the server options, metrics,
   `components.v1`, `components.v2`, `st.App` and `AppTest`.
6. **Parallel execution** (done). The free-threaded backend, which runs as
   many scripts at once as there are cores, and turning new sessions away
   when the server cannot keep up.

   **Sub-interpreters were dropped on 2026-09-17.** A backend that isolates
   runs in interpreters of their own has to import pandas, PyArrow and NumPy
   in each of them, and their support for a per-interpreter GIL is uneven; a
   backend that cannot import the libraries an app is built on serves
   nobody. The free-threaded build gives the same parallelism, where the
   ecosystem is heading and where the benchmarks already measure Blitnoï. On
   a build with the GIL, runs take their turn, and the gains the benchmarks
   show there do not depend on this backend.
7. **A session protocol of our own** (done; the default since 0.24.0, the
   only one browsers get since 0.25.0). The browser keeps a
   versioned copy of the server's page: a rerun sends only what changed and
   ends exactly, a reconnection resumes without rerunning, large payloads
   are content-addressed blobs fetched over HTTP, the first page comes
   from a snapshot, and the transport is replaceable
   ([spec](specs/session_protocol.md), [guide](session-protocol.md)). The
   frontend is built from Streamlit's sources, with a patch series in place
   of the patches on the minified bundle, which 0.25.0 removed with that
   bundle. 0.25.0 also removed Streamlit's WebSocket protocol from the
   server: `/_stcore/stream` answers 404, and the repository's tests and
   tools speak the session protocol.
8. **1.0.** Full coverage of the stable Streamlit API, prebuilt packages,
   published benchmarks.

## Non-goals

- **A new API.** Blitnoï does not add its own programming model. Its
  extensions are keyword-only parameters of Streamlit's commands and names
  under `bn.ext`, which change nothing until used: see
  [Extensions](extensions/README.md).
- **A new look.** We reuse Streamlit's element and widget components on
  purpose, built from its sources: visual parity matters more than
  reinventing the UI. An extension departs from them only by adding a style
  to the page, shipping a component, or patching an element, the tiers 1 to
  3 of the [extensions policy](specs/extensions_policy.md). The layers
  beneath the components, connection, protocol and page tree, are Blitnoï's
  (Tier 4).
- **Streamlit's wire protocol.** Blitnoï does not promise to speak it, to
  Streamlit's frontend or to any other client.
- **Speeding up user code.** Python code still runs as Python. Blitnoï removes
  the runtime overhead around it.
- **A hosting platform.** Blitnoï is a runtime. Deploy it wherever you deploy a
  web server.
