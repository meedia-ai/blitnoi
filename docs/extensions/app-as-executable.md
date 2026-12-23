# The app as an executable

The app as a folder, or a single file, that runs it on a machine with
nothing installed ([specification](../specs/speci_issue_1370.md),
[guide](../bundle.md)): a launcher of Blitnoï's own, a standalone Python from
python-build-standalone, Blitnoï, the app's packages, and the app's files.
Double-clicked, the launcher starts the server on a free port of the
loopback interface, opens the app in the browser, and ends with the server,
30 seconds after the last tab closed.

```bash
blitnoi bundle app.py -o dist/sales --wheel dist/blitnoi-0.31.0-cp313-*.whl   # for this machine
blitnoi bundle src/app.py -o dist/sales --app-dir . -r requirements.txt --slim
blitnoi bundle app.py -o dist/sales-win --target x86_64-pc-windows-msvc --onefile \
    --window --icon logo.png --wheel target/cross/wheels/blitnoi-*-win_amd64.whl
blitnoi bundle app.py -o dist/sales-again --lock dist/sales/bundle.json   # the same bundle again
```

- **Targets.** `x86_64-unknown-linux-gnu` and `x86_64-pc-windows-msvc`,
  each from the other: a Windows bundle is built on Linux from Windows'
  wheels and Python. `--python` picks the version, `3.14t` the
  free-threaded build; this interpreter's by default.
- **What goes in.** Only wheels, for the target: Blitnoï's (`--wheel`, until
  it is published), its dependencies, `--requirements` and `--package`,
  resolved by uv when it is on `PATH`, by pip otherwise, fetched once into
  the user's cache and checked against their SHA-256. `bundle.json` records
  the Python archive and every wheel by hash, the app's files, and what the
  launcher sets; `--lock` rebuilds from it with no resolution.
- **The launcher** passes `blitnoi run` `server.headless`, `server.address =
  127.0.0.1`, `server.port = 0`, `browser.gatherUsageStats = false`,
  `blitnoi.server.exitWhenIdle = 30` and `blitnoi.sessions.disconnectedTtl =
  0`, but those the app's `.streamlit/config.toml` sets, and points the
  uploads, the persistent cache and a file store of sessions to a data
  folder of the user's (`blitnoi.uploads.directory`,
  `blitnoi.cache.persistDir`, `blitnoi.sessions.storeUrl`). It shows the last
  lines the server printed if it stops before it listens, and writes them
  to `bundle.log`.
- **`server.port = 0`** binds a port the system chooses, for `blitnoi run`
  too: the URLs printed and `st.get_option("server.port")` name it.
- **`bn.ext.bundle.info()`** is `None` under `blitnoi run`; in a bundle, its
  `name`, the `version` of Blitnoï, the `target`, and `data_dir`, the
  user's folder for the app to write in.
- **`--onefile`** appends the folder to the launcher as a zip archive,
  unpacked into the user's cache on first run only. **`--window`**, for
  Windows, shows the app in a WebView2 window, with the browser as the
  fallback. **`--icon`** sets the Windows launcher's icon and the window's,
  and the bundle's `icon.png`; without it, they are Blitnoï's icon.
- **`--slim`** leaves out test suites, typing stubs, Cython declarations and
  the PyArrow modules an app does not load, as `scripts/measure-slim.py`
  checks against a corpus of apps.
- **Secrets.** A `secrets.toml` stops the build, unless
  `--include-secrets`: whoever gets the bundle can read everything in it.
