# Specifications

Each extension starts as a functional specification: what it gives an
app, its options, how it reaches the page, and what it delivers. The
[extensions policy](extensions_policy.md) sets the rules they follow, and
[New features](new_features.md) the order they come in.

## Policy and planning

- [Blitnoï extensions policy](extensions_policy.md)
- [New features: evaluation and order](new_features.md)

## Extensions

- [A 3D viewer of pythonocc shapes, with picking](occ_viewer.md)
- [Annotating images with boxes, polygons, lines and points](speci_issue_875.md)
- [The app as a standalone executable](speci_issue_1370.md)
- [The app in the browser: a feasibility spike](wasm_spike.md)
- [The app installed on a home screen](speci_issue_16157.md)
- [Background tasks that outlive a rerun](speci_issue_6687.md)
- [A compact density](speci_issue_6867.md)
- [Cross-filtering between charts and dataframes](speci_issue_12395.md)
- [The data of an app page as an Excel workbook](speci_issue_12325.md)
- [Files in object storage (uploads to a bucket, downloads and exports from it)](speci_issue_10827.md)
- [Focus on a widget](speci_issue_3899.md)
- [A grid layout, fixed and rearrangeable](speci_issue_11101.md)
- [A guard before the callbacks](session_guard.md)
- [`import streamlit` under `blitnoi run`](streamlit_imports.md)
- [Internationalization (i18n) of apps](speci_issue_1353.md)
- [The life of a session and of the server](speci_issue_7688.md)
- [Native asyncio in app scripts](speci_issue_8488.md)
- [Observability — run metrics, traces and structured logs](speci_issue_9159.md)
- [Overload: turning new sessions away](overload.md)
- [Page margins](speci_issue_6336.md)
- [The page's metadata, for search engines and link previews](speci_issue_7648.md)
- [Pages written from right to left](speci_issue_552.md)
- [PDF and image export of an app page](speci_issue_11832.md)
- [Required fields and validation in forms](speci_issue_7165.md)
- [A run under way, without ghosts](speci_issue_10126.md)
- [The runtime behind a gateway](gateway_contract.md)
- [Sessions that outlive a disconnection, a reload and a restart](speci_issue_6602.md)
- [A shared store for `st.cache_data` (Redis, object storage and custom backends)](speci_issue_5849.md)
- [Signing in with passwords the app manages, and with a company LDAP directory](speci_issue_8518.md)
- [Sparsified multi-level labels in tables](speci_issue_5370.md)
- [State shared by every session, with reruns when it changes](speci_issue_10067.md)
- [Static snapshots of an app page](speci_issue_611.md)
- [Storage in the browser — local storage and cookies](speci_issue_5105.md)
- [Telling the viewer that their session expired](speci_issue_1628.md)
- [Tooltips on the cells of a dataframe](speci_issue_7564.md)
- [Uploaded files on disk, with a path](speci_issue_904.md)
- [Where the persistent cache lives](speci_issue_3018.md)

## Session protocol

- [Interaction latency](ui-latency.md)
- [The previous element shows until a content fetched apart arrives](session_painted_signal.md)
- [Session protocol implementation checklist](session_protocol_implementation.md)
- [A session protocol of our own](session_protocol.md)
- [Session protocol: conformance audit of 2026-10-05](session_protocol_audit.md)

## Defects of Streamlit's frontend

- [A click that unchecks a dataframe's last selected row is lost](dataframe_stale_focus.md)
- [A session closed by the garbage collector blocks the thread that collected it](blocking_finalizers.md)
- [A tab clicked during a rerun keeps a focus ring for good](tabs_stale_focus.md)
