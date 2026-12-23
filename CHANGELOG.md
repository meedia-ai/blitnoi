# Changelog

Each section is a tagged version, newest first. Until 1.0, a minor version
may change an extension's names or options.

## 0.31.0 — 2026-12-23

The first public release.

Blitnoï runs Streamlit apps as they are written, on a server, sessions and a
protocol rebuilt in Rust: `import blitnoi as st` in place of
`import streamlit as st`.

- **Streamlit's API**: nearly all of Streamlit 1.69.0's, with its signatures,
  widget IDs and error messages, and its own frontend, built from its
  sources ([what differs](docs/compatibility.md)).
- **Performance**: clicks answered sooner, and many more users per server
  ([the measures, and their method](docs/performance.md)). On free-threaded
  Python, the scripts of several users run at once.
- **Extensions**, which wait until a script or the deployment asks for them
  ([all of them](docs/extensions/README.md)):
  - for the page: translations, form validation, cross-filtering, a grid
    layout, image annotation, a 3D viewer of CAD shapes, cell tooltips,
    margins and density;
  - for the scripts: native asyncio, background tasks, state shared by the
    sessions, browser storage, session hooks;
  - to take an app elsewhere: exports to HTML, PDF, PNG and Excel, the app in
    the browser without a server, the app as an executable;
  - in production: durable sessions, a cache shared by the replicas, object
    storage, metrics and traces, protection against overload, a gateway,
    accounts and sign-in.
- **Python** 3.11 to 3.15, and free-threaded 3.14t and 3.15t, on Linux, macOS
  and Windows.

Blitnoï is in beta, under the Apache 2.0 license.
