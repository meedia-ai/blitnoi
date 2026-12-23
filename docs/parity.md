# Parity testing

Blitnoï promises that a script behaves as on Streamlit 1.69
([Compatibility](compatibility.md)). This page tells how that promise is
checked; [`compat/README.md`](../compat/README.md) has the commands.

Parity is checked by
[`tests/test_streamlit_parity.py`](../tests/test_streamlit_parity.py), which
runs the same script on Streamlit and on Blitnoï and compares the elements the
browser receives, including the errors that invalid calls raise.
[`compat/run_e2e.py`](../compat/README.md) does the same with the apps of
Streamlit's own end-to-end tests, on their first run, after an interaction with
each of their widgets, and on each other page of multipage apps: of the 227 of
Streamlit 1.69.0 that both can run, 221 give the same pages. Four differ in the
docstrings `st.help` shows, by design; `hello_app.py` in its texts, which name
Blitnoï, and in the code its Mapping demo displays, where Blitnoï's copy has a
branch for a missing pydeck; and `widget_state_persistence.py` in the harness
alone, which sends one widget's state at a time, as a browser never does: in a
browser, both show the same values at every step. With `--corpus apps`, it runs
popular open-source apps instead, those of
[`compat/corpus.toml`](../compat/corpus.toml): the example of each API in
Streamlit's documentation, the demos of its releases that still run, its demos
and templates, and a community app. Of the 274 that both can run, 272 give the
same pages, and the other two differ only in `st.help` too.

Both speak Blitnoï's [session protocol](session-protocol.md) through a test
adapter, [`tests/session_socket.py`](../tests/session_socket.py), which
gives them the `ForwardMsg` Streamlit sends, message for message, so that
the pages compare element by element; Blitnoï does not serve Streamlit's
protocol. Media URLs are compared by their order on the page:
Blitnoï's are scoped to the session, and differ from Streamlit's.

The packages of components are checked by
[`compat/run_components.py`](../compat/README.md#packages-of-components),
which runs an app for each of 19 popular packages with Streamlit and
with `blitnoi run`, and compares in Chromium what the page shows: the run's
end, the exceptions, the components' iframes and the values they send back.

The agent API is checked by parity scenarios (widgets of every
kind, forms, dialogs, fragments, multipage apps with bound query
parameters, charts, tables, media, caching, errors, timeouts, limits and
the MCP methods), which answer byte for byte as Streamlit's but for session
IDs, times and media IDs, and Streamlit's own end-to-end tests of the API
pass against Blitnoï.

A difference found by these tools is either fixed or recorded, with its
reason, in [Things that differ](compatibility.md#things-that-differ).
