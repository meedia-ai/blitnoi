# Functional specification: the app as a standalone executable

| | |
|---|---|
| Source request | [streamlit/streamlit#1370](https://github.com/streamlit/streamlit/issues/1370), "Make Streamlit easy to deploy as a standalone executable (e.g. PyInstaller, Electron)" |
| Related requests | [#1362](https://github.com/streamlit/streamlit/issues/1362) (PyInstaller compatibility, closed to the forum), [#3276](https://github.com/streamlit/streamlit/issues/3276) (an executable file, closed), [#3018](https://github.com/streamlit/streamlit/issues/3018) (a configurable location for the persistent cache), [#662](https://github.com/streamlit/streamlit/issues/662) (run a module), the forum thread ["Using PyInstaller (or similar) to create an executable"](https://discuss.streamlit.io/t/using-pyinstaller-or-similar-to-create-an-executable/902), [stlite desktop](https://github.com/whitphx/stlite/tree/main/packages/desktop), [streamlit-desktop-app](https://github.com/ohtaman/streamlit-desktop-app), [PyApp](https://github.com/ofek/pyapp) |
| Status | Delivered on 2026-09-27 for `x86_64-unknown-linux-gnu` and `x86_64-pc-windows-msvc`, steps 1 to 5 of §7.3; the macOS targets are not offered. §10 records what was built and the answers to §9 |
| Date | 2026-09-26 |
| Baseline | Streamlit 1.69.0 |
| Written against | The Streamlit release of that date, and Blitnoï at `1408996` |
| Policy | [Blitnoï extensions policy](extensions_policy.md) |
| Builds on | [The app in the browser](wasm_spike.md) (`blitnoi pack`: the app's files, the vendored runtime, the manifest), [904](speci_issue_904.md) (uploads on disk), [6602](speci_issue_6602.md) (when a session ends) |

---

## 1. Summary

A Streamlit app is a Python script that needs Python, a virtual
environment and a terminal. That excludes the people the app is most often
made for: the manager, the physicist, the engineer of another trade, who
have a laptop and no Python. Six years of #1370 tell the same story: people
want to send a file, and have the app open when it is double-clicked.

Streamlit cannot do this well. Its server is Tornado in the user's Python,
its frontend lives in a package data folder, and PyInstaller has to be
taught, by hand, which hidden modules and data files to take. The community
tools (§2.4) are recipes on top of PyInstaller, or a rewrite of the runtime
in the browser.

Blitnoï already ships the app's server as a compiled extension with the
frontend inside it, and `blitnoi pack` already assembles an app with a
runtime it does not have on the machine. `blitnoi bundle` is the same idea
with a native interpreter instead of Pyodide:

- **`blitnoi bundle app.py -o dist/myapp`** writes a folder that runs the
  app on a machine with nothing installed: a launcher, a standalone Python
  from [python-build-standalone](https://github.com/astral-sh/python-build-standalone),
  Blitnoï, the app's packages, and the app's files.
- **A launcher of Blitnoï's own**, a small native executable: it starts the
  server on a free local port, opens the browser, and stops the server once
  the browser has gone.
- **`--target`** builds for another operating system than the build
  machine's, from the wheels published for it.
- **`--onefile`** makes a single file that unpacks itself on first run.
- **`--window`**, later, shows the app in a window of the system's web
  view instead of the browser.

No frontend work: the bundle serves the pinned Streamlit bundle exactly as
`blitnoi run` does (Tier 0). A script that is never bundled sees nothing new.

---

## 2. Understanding the need

### 2.1 Demand signals

Counted on 2026-09-26.

- **#1370**, opened 2020-04-21 by DylanModesitt, 85 👍, labelled
  `type:enhancement`, `area:deployment` and **`status:unlikely`**. The
  opening post asks for `streamlit electron app.py`, so that the apps a
  team sends "to management / non-technical members of the organization
  *constantly*" run on those people's machines instead of a scaled-up
  instance. On 2023-05-24 MathCatsAnd asked to broaden the title to
  standalone executables, since "the abstract interest here is that it
  would be nice to package up the app for users to execute locally"; that
  comment has 24 👍, the most in the thread, and jrieke renamed the issue
  on 2024-05-15. tconkling triaged it in 2020; no design followed, and the
  `status:unlikely` label says the maintainers do not plan it.
- **#1362**, opened 2020-04-19, 10 👍, "Compatibility of Streamlit app
  with pyinstaller": closed on 2021-03-26 in favor of the forum thread.
  Three years later a commenter still reports an executable that works
  from the virtual environment and not outside it, the canonical
  PyInstaller failure.
- **The forum thread**, 2019 onwards, is the reference the maintainers
  point to: a recipe of hook files, hidden imports and copied data
  folders, re-discovered at each Streamlit release.
- **Alternatives named in the thread**: SimonBiggs's `pymedphys bundle`
  (2020, an Electron installer with an embedded Windows Python), his
  Enopios template (2022, PyOxidizer), stlite desktop (2022, whitphx,
  Electron with Pyodide), streamlit-desktop-app (2025, PyInstaller with a
  native window, "Python ^3.10,<3.13"), and a request for Tauri rather
  than Electron, "a bit heavy" (3 👍).
- **What people say they need**: "the file size can be smaller" (FHU-yezi,
  2021, 2 👍); "No docker please, it's night mare to run docker on low end
  windows pc" (2025); "give a customer a very quick prototype that doesn't
  send data over network" (fredmontet, 2021); running "in the user's
  security context" (MathCatsAnd, 2023).

### 2.2 Who needs it

- **The analyst who ships a tool to colleagues.** Their users have Windows
  laptops managed by IT, no Python, and a policy against unknown servers.
  A folder or an installer they can put on a share is the format IT knows.
- **The consultant who demonstrates a prototype.** The data must not leave
  the customer's machine; a link to a hosted app is not acceptable, and a
  Docker image is not either.
- **The research group and the teacher.** A tool students or peers run
  without an environment to set up, on the three desktop systems at once.
- **The team whose app is heavy.** Loading a model or a dataset per user on
  a shared server is what the opening post objects to; on each user's
  machine the resources are theirs.

### 2.3 Needs derived from the discussion

- **N1.** One command, no recipe: the developer names the script and gets
  something to send.
- **N2.** Nothing to install on the user's machine: no Python, no browser
  requirement beyond the one they have, no Docker.
- **N3.** The three desktop platforms, built from one machine where the
  packages allow it.
- **N4.** The app's own packages come along, including compiled ones, with
  their versions pinned.
- **N5.** Double-click opens the app; closing it leaves no process behind.
- **N6.** As small as the packages allow, and not slower to start than
  `blitnoi run`.
- **N7.** The app's files stay real files: `__file__`, relative paths,
  `pages/`, data folders and custom components work as they do with
  `blitnoi run`, without the `sys._MEIPASS` dance PyInstaller imposes.
- **N8.** Reproducible: the same inputs give the same bundle, and a record
  says what went in.
- **N9.** A native window is a wish, not a need: SimonBiggs, who built one,
  settled for the browser on `localhost`.

### 2.4 What Streamlit and Blitnoï do today

**Streamlit** has no packaging command. Its `hello`, `run`, `cache`,
`config`, `init` and `test` commands assume an installed environment.
PyInstaller can freeze it with hooks the community maintains; each release
that moves a data folder breaks the recipe.

**Community tools.**
- *stlite desktop* wraps Pyodide and Electron: two runtimes, an npm
  project and `electron-builder` for the developer, and the limits of the
  browser build (no threads, no sockets, only the packages Pyodide or
  micropip can load).
- *streamlit-desktop-app* wraps PyInstaller and a pywebview window:
  one command, but bound to PyInstaller's Python range and to its
  hidden-import failures.
- *PyApp* (Rust, v0.29.0 of 2025-10-15) is a launcher that downloads a
  standalone Python and installs the project at first run: the right
  shape, but it needs a Rust toolchain to build the launcher, and the
  user's machine needs the network on first run.
- *PyOxidizer* has not moved since 2024-12.

**Blitnoï.**
- `blitnoi run` (`blitnoi/cli.py`) starts the Rust server through the
  compiled extension `blitnoi._blitnoi`, serves the frontend from
  `blitnoi/_frontend` in an installed wheel, and opens the browser unless
  `server.headless` says otherwise. The server reports the port it bound
  (`crates/blitnoi-py/src/server.rs`, `ready`), so an ephemeral port is one
  option away.
- `blitnoi pack` (`blitnoi/_pack.py`) already does most of the assembly this
  specification needs, for the browser: copies the script or the app
  folder, refuses a `secrets.toml`, vendors a runtime it downloads and
  caches with a checksum (`_cached_pyodide_file`), takes wheels and
  packages by name, and writes a manifest.
- The Python package depends on altair, numpy, pandas, pillow, pyarrow,
  orjson and packaging, with Streamlit's bounds (`pyproject.toml`), and the
  extension is built per interpreter (`cp310` to `cp315t`), not abi3.
- Wheels exist for `manylinux_2_34_x86_64` only (`dist/`), built locally by
  `scripts/build-wheel.py`; there is no CI and no Windows or macOS build.
  Six `cfg(unix)` sites in the crates (signals, uploads, the scheduler)
  have never run on Windows.
- Sizes measured on 2026-09-26, Python 3.13, Linux x86_64 (Appendix A):
  the runtime dependencies take 290 MB on disk, 152 MB of them PyArrow;
  the extension 24 MB, the frontend 24 MB; a stripped standalone Python
  35 MB compressed.

---

## 3. Goals and non-goals

### Goals

- **G1.** `blitnoi bundle app.py -o DIR` produces, in one command, a folder
  that runs the app on a machine of the same platform with nothing
  installed (N1, N2).
- **G2.** The folder carries the app's packages, pinned, from wheels (N4).
- **G3.** A launcher opens the app on double-click and ends the server
  when the app is closed (N5).
- **G4.** The app's files are laid out as `blitnoi run` sees them (N7).
- **G5.** Another platform can be targeted from one build machine, when
  every package has a wheel for it (N3).
- **G6.** A manifest records everything that went in, and a bundle can be
  rebuilt from it (N8).
- **G7.** A single-file form, for the cases where a folder cannot be sent
  (N1).
- **G8.** A native window, as an option, when the platform's web view is
  available (N9).

### Non-goals

- **Installers** (`.msi`, `.pkg`, `.dmg`, `.deb`, AppImage). The folder is
  what installer tools take; the documentation names them. A later
  specification may add `--installer`.
- **Code signing and notarization.** The launcher is an ordinary
  executable that `signtool` and `codesign` accept; signing is the
  developer's step, documented, not automated.
- **Hiding the source.** The app's Python is in the folder in clear, as in
  every Python bundle. Compiling it away (Nuitka, Cython) is out of scope.
- **A self-updating bundle.** PyApp's management commands are not copied.
- **Building packages from source for the target.** Only wheels go in; a
  dependency without a wheel for the target stops the build with its name.
- **Running on a platform Blitnoï's server has not been ported to.** A
  target is offered once a Blitnoï wheel exists for it and its tests pass
  there (§9, Q1).
- **Electron.** Two runtimes for one app is what the thread came to
  regret; the native window, when it comes, is the system's web view.

---

## 4. Functional requirements

### 4.1 The command

**FR-1. `blitnoi bundle`** (policy A-8: `bundle` is not a Streamlit command
name).

```
blitnoi bundle app.py -o dist/myapp                       # this machine's platform
blitnoi bundle src/app.py -o dist/myapp --app-dir . \
    --requirements requirements.txt --name "My App"
blitnoi bundle app.py -o dist/myapp-win --target x86_64-pc-windows-msvc
blitnoi bundle app.py -o dist/myapp --onefile             # one file, §4.6
```

| Option | Meaning |
|---|---|
| `script` | The app's main script, as for `blitnoi run` |
| `-o`, `--output` | The folder to write; with `--onefile`, the file |
| `--app-dir DIR` | A folder copied whole, as `blitnoi pack --app-dir`: `pages/`, data, `.streamlit/config.toml`; the script must be inside it |
| `--name NAME` | The launcher's name and the window's title; the script's stem by default |
| `--icon FILE` | The launcher's icon (`.ico`, `.icns` or `.png`, converted as the target needs) |
| `--requirements FILE` | A requirements file, as `pip` reads it; repeatable |
| `--package SPEC` | A requirement, repeatable, as `blitnoi pack --package` |
| `--wheel FILE` | A wheel to install, repeatable: Blitnoï's own until it is published, or a private package |
| `--index-url URL`, `--extra-index-url URL`, `--find-links DIR` | Where wheels come from, as for `pip` |
| `--python VERSION` | `3.13`, `3.14`, `3.14t`, …; the build machine's interpreter version by default |
| `--target TRIPLE` | The platform to bundle for (§4.5); the build machine's by default |
| `--onefile` | A single self-extracting file (§4.6) |
| `--window` | A launcher that opens a window instead of the browser (§4.7) |
| `--lock FILE` | Rebuild from a manifest instead of resolving (§4.4) |
| `--force` | Replace the output |

**FR-2. Exit codes.** 0 once written; 1 for a build that failed (a package
without a wheel, a download that failed, a script that is not a file), with
the reason on stderr; 2 for invalid arguments. A failure leaves no partial
output.

**FR-3. Secrets.** A `secrets.toml` in the app folder stops the build, as
`blitnoi pack` does: a bundle is copied around, and a secret in it is
public. `--include-secrets` includes it, with a warning that names the
file.

### 4.2 What the folder holds

**FR-4. Layout.** The output folder holds:

```
myapp/
├── myapp                     # the launcher (myapp.exe on Windows, myapp.app/ on macOS with --window)
├── bundle.json               # the manifest (§4.4)
├── app/                      # the app's files, as blitnoi run sees them
│   ├── app.py
│   ├── pages/…
│   └── .streamlit/config.toml
├── python/                   # python-build-standalone, install_only_stripped
│   ├── bin/python3 | python.exe
│   └── lib/python3.13/site-packages/   # blitnoi, its dependencies, the app's packages
└── licenses/                 # every package's license files, Python's, Blitnoï's (§4.8)
```

The frontend comes with Blitnoï's wheel (`blitnoi/_frontend`); nothing is
copied twice. Custom components' frontends are inside their packages, as
`declare_component(path=...)` expects; unlike the browser build, no
discovery is needed.

**FR-5. Python.** The interpreter is a python-build-standalone release,
`install_only_stripped` variant, for the target triple and the requested
version, free-threaded when the version ends in `t`. It is downloaded from
the project's GitHub releases, verified against the release's published
SHA-256, and cached under the user's cache directory as `blitnoi pack`
caches Pyodide. `--python-dist FILE` takes a downloaded archive instead,
for a machine without the network. The release is pinned in the code, and
`--python-build DATE` overrides it.

**FR-6. Packages.** Blitnoï, its dependencies and the app's requirements are
resolved and installed into the bundle's `site-packages` as wheels only,
for the target platform and Python version. The resolver is `uv`, with
`--python-platform` and `--python-version`, when it is found or bundled
with Blitnoï; otherwise `pip download --platform --only-binary=:all:`
followed by an install into the folder. Every wheel's hash is recorded.
Nothing from the build machine's `site-packages` is copied.

**FR-7. What is left out.** `__pycache__` folders, the Python
distribution's `test` package and `idlelib`, and `pip` and `ensurepip`
unless `--keep-pip`. Each package's `dist-info` stays whole: FR-19 and
the manifest read its `RECORD` and license files. Packages' own `tests`
folders stay too; removing them is `--slim`'s job (§4.9).

### 4.3 The launcher

**FR-8. What it is.** A native executable of Blitnoï's own, `blitnoi-launch`,
built from a Rust crate of the workspace, prebuilt for each target and
shipped inside Blitnoï's wheel (`blitnoi/_bundle_assets/launch/<triple>`),
as the browser wheel ships in `_browser_assets`. It has no console on
Windows and macOS; on Linux, it is a plain binary. It is small: no Python
is embedded in it.

**FR-9. What it does.**
1. Finds its own folder, and from it `python/`, `app/` and `bundle.json`.
2. Starts `python/bin/python3 -I -m blitnoi.cli run app/<script>` as a
   child process, with `PYTHONHOME` and `PYTHONPATH` pointing into the
   bundle only, `PYTHONNOUSERSITE=1`, the working directory set to `app/`,
   and these options unless the app's `config.toml` sets them:
   `server.headless=true`, `server.address=127.0.0.1`, `server.port=0`,
   `browser.gatherUsageStats=false`, `blitnoi.server.exitWhenIdle=30`.
3. Reads the URL the server prints once it listens, waits for
   `/_stcore/health`, and opens the URL in the default browser (or the
   window, §4.7).
4. Waits for the child; forwards `SIGTERM`/`SIGINT` and, on Windows,
   console and window close events; exits with the child's status.

**FR-10. An ephemeral port.** `server.port = 0` binds a free port, and the
server prints the URL with the port it got, as it already reports the port
to `blitnoi run`. Two bundles, or a bundle next to a `blitnoi run`, never
collide.

**FR-11. Idle exit.** `blitnoi.server.exitWhenIdle` ([7688](speci_issue_7688.md),
FR-6) stops the server once it has had no session, parked ones included,
for that many seconds, counted from its start or from its last session's
end. The launcher sets it to 30 s for bundles; `blitnoi run` keeps the
default, never. A slow browser is covered by the count starting at the
server's start: 30 s is enough for it to open the page.

**FR-12. Errors the user sees.** If Python fails to start, or the script
raises before the server listens, the launcher shows the last lines of the
child's stderr: a native message box on Windows and macOS, stderr on
Linux, and always the log file `bundle.log` next to the launcher when the
folder is writable, or in the user's data directory otherwise.

### 4.4 The manifest

**FR-13. `bundle.json`** records: Blitnoï's version and wheel hash, the
target triple, the Python version, build date and archive hash, every
wheel with its name, version and hash, the app's files with their hashes,
the options the launcher sets, and the `blitnoi bundle` command line.

**FR-14. `--lock bundle.json`** rebuilds from a manifest: the same Python
archive and the same wheels, by hash, fetched again if not cached. Two
builds from the same manifest give the same `python/` and `site-packages/`
byte for byte, up to the file timestamps, which are set to the build's
start.

### 4.5 Targets

**FR-15. Triples.** `--target` takes one of
`x86_64-unknown-linux-gnu`, `aarch64-unknown-linux-gnu`,
`x86_64-pc-windows-msvc`, `x86_64-apple-darwin`, `aarch64-apple-darwin`.
A target is *offered* only when Blitnoï publishes a wheel for it and ships a
launcher for it; asking for another one fails with the list.

**FR-16. Cross-bundling.** A bundle for another target is built from the
target's wheels and Python archive; nothing runs on the target during the
build. It cannot be smoke-tested on the build machine, and the command
says so once. Windows bundles built on Linux or macOS get the `.exe`
launcher and `python.exe` from the archive; file modes are set as the
target expects when the folder is zipped.

### 4.6 One file

**FR-17. `--onefile`** writes a single executable: the launcher with the
folder appended as a zip archive. On first run the launcher unpacks the
archive into the user's cache directory, under a name derived from the
manifest's hash, and runs from there; later runs find it unpacked. It does
not unpack at every start, which is what makes PyInstaller's one-file
bundles slow to open, and it removes the unpacked folders of older builds
of the same app. The archive is Zstandard-compressed when the launcher
carries the decoder, else deflate.

### 4.7 A window

**FR-18. `--window`** builds a launcher that opens the app in a window of
the platform's web view (WebView2 on Windows, WKWebView on macOS,
WebKitGTK on Linux) instead of the browser, through the `wry` crate, with
the name and icon of FR-1. Closing the window ends the server at once.
Downloads and `st.link_button` targets open in the default browser.
Without the web view on the machine (WebView2 missing on an old Windows),
the launcher falls back to the browser and says so in the log. On macOS
the output is a `.app` folder, which is what the Finder opens.

### 4.8 Licenses

**FR-19.** `licenses/` holds Blitnoï's `LICENSE`, `NOTICE` and
`THIRD-PARTY-LICENSES`, Streamlit's `LICENSE` and `NOTICES` from the
frontend, the Python distribution's license files, and each installed
wheel's license files, found through its `dist-info` as
`scripts/generate-third-party-licenses.py` finds them, each in a folder
named after the package. A wheel with no license file is listed in
`licenses/MISSING.txt`.

### 4.9 Size

**FR-20. Reporting.** The command prints the bundle's size on disk and,
with `--onefile`, the file's, and the five largest packages: the developer
sees where the bytes go.

**FR-21. `--slim`.** Removes what a Streamlit app never loads: the
`tests` and `testing` folders of installed packages, `*.pyi` and `*.pxd`
files, PyArrow's Flight and Substrait libraries and, when no requirement
pulls it, its Parquet and dataset libraries. It is measured against a
corpus of apps (`scripts/fetch-corpus.py`) before each file kind joins the
list; a kind that breaks an app of the corpus stays out.

### 4.10 Writable locations and the app's data

**FR-22.** A bundle may be installed where the user cannot write
(`Program Files`, `/Applications`, a read-only share). The launcher gives
the server a per-user data directory
(`$XDG_DATA_HOME/blitnoi/<name>-<manifest hash>`, `%LOCALAPPDATA%\blitnoi\…`,
`~/Library/Application Support/blitnoi/…`) and sets there, unless the app's
config sets them: `blitnoi.uploads.directory` (904), the durable sessions'
file store (6602) and the persistent cache. For the last one, this
specification adds **`blitnoi.cache.persistDir`** (#3018, Tier 0): the
folder of `st.cache_data(persist="disk")`, Streamlit's `.streamlit/cache`
under the working directory by default.

**FR-23.** `bn.ext.bundle` (policy A-2) exposes `info()`: `None` under
`blitnoi run`, else the manifest's name, version, target and the data
directory of FR-22. The documentation shows it as the way to find a
writable place, and says that `__file__` and relative paths need nothing
special (N7).

### 4.11 Validation and errors

- A requirement without a wheel for the target: build fails, naming the
  package, the target and the versions that do have wheels.
- A Python version Blitnoï has no wheel for: build fails, listing the ones
  it has.
- `--window` for a target whose launcher has no web view: build fails.
- `--app-dir` not containing the script, or containing a virtual
  environment (`pyvenv.cfg`): build fails, since copying a venv is never
  meant.
- Network failures are reported with the URL; the cache is used first.

---

## 5. Compatibility requirements

- **C-1.** `blitnoi run`, `blitnoi pack` and every other command are
  unchanged. `blitnoi.server.exitWhenIdle` and `blitnoi.cache.persistDir` default to
  today's behavior (P-2).
- **C-2.** The bundle runs the app exactly as `blitnoi run` would with the
  same `config.toml`, the launcher's defaults aside (FR-9); the frontend is
  the pinned bundle, untouched (Tier 0).
- **C-3.** The app's config is read from `app/.streamlit/config.toml`
  first, then from the user's `~/.streamlit/config.toml`, as Streamlit
  does; environment variables win, as they do for `blitnoi run`.
- **C-4.** A script that uses `bn.ext.bundle.info()` on Streamlit fails
  with an `AttributeError` on `st.ext`, and the portability pattern (A-7)
  applies.
- **C-5.** `AppTest` is untouched: a bundle is not something a test runs
  in-process.
- **C-6.** The free-threaded interpreter, `--python 3.14t`, keeps the
  parallel backend's behavior and the same wheels' constraints: a package
  without a free-threaded wheel stops the build as in §4.11.

---

## 6. Documentation requirements

- **D-1.** `docs/extensions.md` gains "The app as an executable", with a
  row in the table, the command, the folder layout, `--target`,
  `--onefile`, `--window`, the size figures, the writable locations, and
  the two options.
- **D-2.** A guide, `docs/bundle.md`: from a script to a file a colleague
  double-clicks; signing on Windows and macOS with the platform tools;
  making an installer from the folder with Inno Setup, `create-dmg` and
  `appimagetool`; what to do when a package has no wheel.
- **D-3.** The README's "Extensions" section lists it, Tier 0.
- **D-4.** `blitnoi bundle --help` documents every option in one line
  each, as `blitnoi pack --help` does.

---

## 7. Delivery (non-normative)

### 7.1 Python

- `blitnoi/_bundle.py`, after `_pack.py`: the options dataclass, the
  download and cache of the Python archive, the resolution and install of
  the wheels, the copy of the app, the licenses, the manifest, the zip for
  `--onefile`.
- `blitnoi/cli.py`: the `bundle` parser, the URL printed once the server
  listens (needed by the launcher, and harmless for `blitnoi run`).
- `blitnoi/ext/bundle.py`: `info()`.

### 7.2 Rust

- `crates/blitnoi-launch`: the launcher, `wry` behind a feature so that the
  browser-only launcher stays small and needs no GTK on Linux.
- `crates/blitnoi-server`: `server.port = 0` accepted and reported; the idle
  exit comes from 7688.
- `scripts/build-wheel.py`: builds the launcher for the host and puts it
  in `_bundle_assets`; CI, once it exists, builds the five.

### 7.3 Suggested delivery order

1. **The folder, for the host** (M). FR-1 to FR-7 without `--target`,
   the launcher for Linux, FR-9 to FR-13, FR-19, FR-20, FR-22, FR-23. Blitnoï's wheel comes from `--wheel`
   until it is published. Value from day one on Linux, and the machinery
   for the rest.
2. **Targets** (M, gated). FR-15 and FR-16, once Windows and macOS wheels
   exist (roadmap step 7) and the server's tests pass on Windows (§9, Q1).
   The launchers for the five triples, built in CI.
3. **One file** (S). FR-17.
4. **Slim and lock** (S). FR-14, FR-21 with the corpus measurement.
5. **The window** (M). FR-18, behind `--window`, macOS `.app` included.

---

## 8. Acceptance criteria

1. `blitnoi bundle examples/hello.py -o /tmp/hello` on Linux writes a
   folder; `/tmp/hello/hello` started from another directory, with
   `PATH` empty of any Python, prints a URL, answers `/_stcore/health` with
   `ok`, serves the page, and exits within 30 s of the last WebSocket
   closing.
2. The same with `--app-dir` on a multipage app: the pages, a data file
   read by a relative path, and a custom component v1 from an installed
   package all work.
3. A `secrets.toml` stops the build; `--include-secrets` includes it with
   a warning.
4. A requirement with no wheel for the target fails the build with the
   package's name and no output folder.
5. `bundle.json` lists every wheel with a hash that matches the file in
   `site-packages`'s `RECORD`; `--lock` rebuilds `python/` and
   `site-packages/` identically, timestamps aside.
6. `licenses/` has a folder for every installed package, and
   `MISSING.txt` names those without a license file.
7. `--onefile` gives one file; its first run unpacks and opens the app,
   the second run does not unpack again, and a rebuilt file removes the
   previous unpacked folder.
8. `--target x86_64-pc-windows-msvc` on Linux gives a folder with
   `python.exe`, `hello.exe` and Windows wheels only; run on Windows, it
   passes criterion 1.
9. `--window` opens a window titled by `--name`; closing it ends the
   server within 2 s.
10. With `blitnoi run`, no option set: no behavior differs from today, and
    the parity scenarios pass unchanged.
11. `st.cache_data(persist="disk")` from a bundle installed in a read-only
    folder writes under the data directory of FR-22.

Tests: `tests/test_bundle.py` builds for the host with the wheel fixture
of `test_pack.py`, runs the launcher and checks 1, 3 to 7 and 11; a test
marked as needing the network checks 8's folder; 9 is a browser test of
`tests/*_browser.py`'s kind, skipped without a display.

---

## 9. Open questions

- **Q1. Windows and macOS.** The server has never run on Windows: signal
  handling in `blitnoi-py/src/server.rs`, file handling in `uploads.rs`,
  and the scheduler have `cfg(unix)` paths. Step 2 waits for a port and a
  CI matrix; the port is its own work item, and this specification does
  not size it. macOS is closer: the crates are pure Rust with rustls on
  ring, and Python's build of the extension needs only a runner.
- **Q2. The launcher's build.** Prebuilt binaries in the wheel make the
  wheel five launchers heavier (about 1 MB each without `wry`, more with
  it). The alternative, downloading the launcher for the target at build
  time from Blitnoï's releases, keeps the wheel small and needs a release
  channel. Recommendation: in the wheel for the host triple and downloaded
  for the others, until the size says otherwise.
- **Q3. `uv` or `pip`.** `uv` resolves for another platform in one step
  and is fast; it is a separate executable the developer may not have.
  Recommendation: use `uv` when found on `PATH`, fall back to `pip`, and
  say which was used in the manifest. Bundling `uv` with Blitnoï is not
  proposed.
- **Q4. PyArrow's size.** 152 MB of 290, and a Streamlit app that shows a
  table needs it. There is no slim PyArrow wheel on PyPI. `--slim` (FR-21)
  cuts the libraries an app never loads; whether the `pyarrow-core`
  packaging effort lands on PyPI decides the rest.
- **Q5. Idle exit and the browser's own reconnects.** Streamlit's
  frontend reconnects when the tab is put to sleep and woken; 30 s of no
  session is long enough for a reconnect and short enough for a closed
  tab. To be checked with the `disconnectedTtl` of 6602, so that a parked
  session and the idle timer do not disagree.
- **Q6. `--window` on Linux.** WebKitGTK is a runtime dependency the user's
  distribution may not have. Either the launcher checks and falls back
  (FR-18), or `--window` is not offered for Linux in the first version.

---

## 10. Delivery

Delivered on 2026-09-27, for Linux x86_64 and Windows x86_64, both built
from Linux: `blitnoi/_bundle.py`, `blitnoi/ext/bundle.py`, the `bundle`
command of `blitnoi/cli.py`, `crates/blitnoi-launch`, the scripts
`build-launcher.sh`, `measure-slim.py` and `docker/` (the Windows
container, its runner and a smoke test under Wine), and
[the guide](../bundle.md). Tests: `tests/test_bundle.py` and
`tests/test_bundle_browser.py` check criteria 1 to 8 and 11 on Linux;
`scripts/docker/smoke-windows.sh` runs criterion 1 on a Windows bundle
under Wine 10. Criterion 9, the window, needs WebView2, which Wine does
not have: it is checked on Windows by hand.

What was decided on the way:

- **Q1, Windows.** The six `cfg(unix)` sites already had their fallbacks;
  the server built for `x86_64-pc-windows-gnu` with MinGW-w64 and ran
  under Wine unchanged. One fix: a `file://` store on Windows,
  `file:///C:/data`, named `/C:/data` (`blitnoi-storage`). Blitnoï's Windows
  wheel is built with maturin in the container
  (`pyo3/generate-import-lib`), not yet in CI.
- **Q2, the launchers.** In the wheel, all of them: the Linux one, static
  with musl (820 kB), so that no glibc newer than the build machine's is
  asked for; the Windows one (920 kB, with room for the icon of `--icon`
  in its resources); and the Windows one with a window (1.4 MB) with
  `WebView2Loader.dll`.
- **Q3, the resolver.** uv when on `PATH`, else pip; the manifest names
  which. uv only resolves: the wheels are chosen by their tags from the
  index's JSON (PEP 691), since uv does not say which it picked, and are
  cached by hash. uv takes no free-threaded version: it resolves for the
  GIL's build, and the wheels are then chosen for the free-threaded one.
- **Q4, PyArrow.** Measured on pyarrow 25: its core module links
  `libparquet`, `libarrow_dataset` and `libarrow_substrait`, which
  therefore stay; `--slim` leaves out Flight, the C++ tests and the
  Substrait module, and the Parquet and dataset modules unless the app
  names Parquet. On the 331 apps of the corpus and the examples, none
  loads a file `--slim` removes. 434 MB become 374 MB on Linux, 294 MB
  250 MB on Windows.
- **Q5, idle exit.** The launcher sets `blitnoi.sessions.disconnectedTtl =
  0` with `exitWhenIdle = 30`: no session is parked, and the idle timer
  alone decides. A tab closed ends the app within 30 seconds; a reconnect
  after a sleep of the laptop gets a new session.
- **Q6, the window on Linux.** Not offered: a launcher linked to WebKitGTK
  does not start without it, so it cannot fall back to the browser.
- **Options the launcher sets.** As flags of `blitnoi run`, but the
  sensitive `blitnoi.sessions.storeUrl`, which no flag may set: as its
  environment variable, unless the user's environment has it.
- **Names.** A script whose stem is a name the folder has, as `app.py`,
  gives the launcher the name of the app's folder.
- **One file.** Deflate, not Zstandard: the launcher carries no Zstandard
  decoder. A single file signed with Authenticode keeps working: the
  launcher finds its trailer before the certificates. With `--window`, the
  single file starts with the launcher that opens the browser, which hands
  over to the folder's once unpacked, since the WebView2 loader must be
  beside the executable that links it.
- **Licenses.** `THIRD-PARTY-LICENSES` lists the crates of the three
  platforms Blitnoï ships to, each resolved on its own, the launchers'
  included.

## Appendix A. Evidence

Measured on 2026-09-26, in `.venv313` of the checkout at `1408996`,
Python 3.13, Linux x86_64.

| Component | On disk |
|---|---|
| pyarrow (of which `libarrow.so` 53 MB, `libarrow_flight.so` 29 MB, `libarrow_compute.so` 18 MB, `libparquet.so` 13 MB) | 152 MB |
| numpy, with `numpy.libs` | 60 MB |
| pandas | 50 MB |
| pillow, with `pillow.libs` | 20 MB |
| altair | 9.4 MB |
| orjson, packaging | 1.1 MB |
| Blitnoï's extension, `_blitnoi.cpython-313-x86_64-linux-gnu.so` | 24 MB |
| The frontend bundle, `frontend/build` | 24 MB |
| python-build-standalone 3.13.15, `install_only_stripped`, compressed: Linux x86_64 35 MB, Linux aarch64 29 MB, macOS 25 MB, Windows 22 MB | |

python-build-standalone's latest release on that day: `20260924`, 897
assets, with free-threaded variants for every triple of FR-15.

Streamlit's tracker on that day: #1370 open, 85 👍, `status:unlikely`;
5 issues mention PyInstaller, 3 closed.

## Appendix B. Glossary

- **Bundle**: the folder or file `blitnoi bundle` writes, which runs the app
  with nothing installed.
- **Launcher**: the native executable in the bundle that starts the
  server and opens the app.
- **Target, triple**: the platform a bundle is built for, named as Rust
  and python-build-standalone name it.
- **python-build-standalone**: redistributable CPython builds, maintained
  by Astral, that run from any folder.
- **Manifest**: `bundle.json`, the record of what went into a bundle.
