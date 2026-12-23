# The app as an executable

A guide to `blitnoi bundle`: from a script to a folder, or a single file, that
a colleague double-clicks on a machine with no Python. The options are in
[Extensions](extensions/app-as-executable.md), the reasons in the
[specification](specs/speci_issue_1370.md).

## What the user gets

A folder, or one file, for Linux x86_64 or Windows x86_64. Double-clicked,
the launcher starts the app's server on a free port of the machine's
loopback interface, opens the app in the default browser, and stops the
server 30 seconds after the last tab closes. Nothing is installed, nothing
listens on the network, and nothing is left running.

```
sales/
├── sales                 # the launcher (sales.exe on Windows)
├── bundle.json           # what went in: Python, every wheel, their hashes
├── app/                  # the app's files, as blitnoi run sees them
├── python/               # a standalone Python, with Blitnoï and the app's packages
└── licenses/             # every package's license, Python's, Blitnoï's
```

What the server writes goes to a folder of the user's, which the bundle's own
may not be: `~/.local/share/blitnoi/<name>-<build>/` on Linux,
`%LOCALAPPDATA%\blitnoi\<name>-<build>\` on Windows. Uploads spooled to disk,
`st.cache_data(persist="disk")`, durable sessions kept in a file store and,
when the bundle's own folder is read-only, the launcher's `bundle.log` are
there; a new build of the app starts a new folder. The app finds it with
`bn.ext.bundle.info().data_dir`.

## From a script to a file

The wheel that goes in the bundle has the frontend and the launchers. This
one is built from a checkout:

```bash
uv run scripts/build-wheel.py                        # dist/blitnoi-*-manylinux_2_34_x86_64.whl
uv run blitnoi bundle app.py -o dist/sales --name sales --wheel dist/blitnoi-0.31.0-cp313-*.whl
dist/sales/sales                                     # try it
```

`--requirements requirements.txt` and `--package NAME` add the app's
packages; `--app-dir .` copies the app's folder whole, `pages/`, data and
`.streamlit/config.toml` included, with the script under it. The script is
run as `blitnoi run` runs it: it imports `blitnoi`
([Getting started](getting-started.md)).

Only wheels go in, for the target's platform and Python, which is this
interpreter's version unless `--python 3.12` says otherwise. uv resolves
them when it is on `PATH`, pip otherwise; each wheel is fetched once into
`~/.cache/blitnoi/bundle/` and checked against its SHA-256. A requirement
with no wheel stops the build with its name and the platforms its wheels
are for: pick a version that has one, or build the wheel and give it with
`--wheel`.

## For Windows, from Linux

A Windows bundle is built on Linux, from Windows wheels and Windows'
Python: nothing runs during the build. Blitnoï's own Windows wheel and the
Windows launchers are cross-compiled with MinGW-w64 in a container, which
Docker builds from `scripts/docker/windows.Dockerfile` the first time:

```bash
scripts/build-launcher.sh                            # both launchers, into the package
scripts/docker/run-windows.sh python3 scripts/build-wheel.py \
    --target x86_64-pc-windows-gnu -i python3.13 \
    --features pyo3/generate-import-lib --out target/cross/wheels
uv run blitnoi bundle app.py -o dist/sales-win --target x86_64-pc-windows-msvc \
    --python 3.13 --wheel target/cross/wheels/blitnoi-0.31.0-cp313-cp313-win_amd64.whl
scripts/docker/smoke-windows.sh dist/sales-win       # runs it under Wine
```

The smoke test starts the launcher under Wine, checks that the server
answers and serves the page, and that it stops once idle. Wine is not
Windows: try the bundle on a Windows machine before sending it.

## One file

`--onefile` writes a single executable, the launcher with the folder
appended as a zip archive. The first run unpacks it into the user's cache,
`~/.cache/blitnoi/bundles/` or `%LOCALAPPDATA%\blitnoi\bundles\`, which takes
a second or two; later runs start from there at once, and a new build
removes the folder of the one before.

## A window

`--window`, for Windows, shows the app in a window of the system's web
view, WebView2, titled with `--name`, instead of the browser. Links out of
the app, `st.link_button` and downloads open in the default browser;
closing the window ends the server. `WebView2Loader.dll`, which the
launcher needs, goes beside it, under its license (`licenses/webview2/`).
Windows 10 and 11 have the WebView2 runtime; where it is missing, the
launcher opens the browser instead, and says so in `bundle.log`.

Linux has no `--window`: the launcher would need WebKitGTK to start at
all, on distributions that may not have it, and could not fall back to the
browser.

## Icons

`--icon logo.png` (or an `.ico`) becomes the icon of the Windows
launcher, which Explorer and the taskbar show, and of the window. On
Linux, an executable has no icon: the bundle carries it as `icon.png`, for
a desktop entry or an installer. Without `--icon`, the bundle takes
Blitnoï's icon.

## Size

Measured on 2026-09-27, a script that writes a line, Python 3.13:

| | Folder | `--slim` | `--onefile` | `--slim --onefile` |
|---|---|---|---|---|
| Linux x86_64 | 434 MB | 374 MB | 143 MB | 125 MB |
| Windows x86_64 | 294 MB | 250 MB | 99 MB | 86 MB |

PyArrow is a third of it, and a Streamlit app that shows a table needs it.
`--slim` leaves out what an app never loads: packages' test suites, typing
stubs, Cython declarations, and PyArrow's Flight and Substrait modules, and
its Parquet and dataset modules unless the app names Parquet or requires
pyarrow. PyArrow's core links the Parquet, dataset and Substrait
libraries: they stay. `scripts/measure-slim.py` runs the apps of
`compat/corpus.toml` and Blitnoï's examples and fails if one loads a file
`--slim` removes; the rules change only with it.

## Rebuilding the same bundle

`bundle.json` records the Python archive and every wheel by hash.
`blitnoi bundle app.py -o dist/sales-again --lock dist/sales/bundle.json`
rebuilds from it, with no resolution: the same `python/`, byte for byte, file
times aside. Give the other options again, such as `--slim`. A wheel given
with `--wheel` is taken from this machine's cache, as the manifest has no URL
for it. Keep the manifest with the release.

## Signing

The launcher is an ordinary executable, and signing it is the developer's
step. On Windows, `signtool sign /fd SHA256 /a sales.exe`; on Linux, with
[osslsigncode](https://github.com/mtrojnar/osslsigncode),
`osslsigncode sign -pkcs12 cert.pfx -in sales.exe -out sales-signed.exe`.
A single file is signed as it is: its archive stays inside the signature,
and the launcher finds it before the certificates. Sign `python.exe` and
`pythonw.exe` of a folder too if the organization's policy wants every
executable signed.

## Installers

The folder is what installer tools take.

- **Windows**: [Inno Setup](https://jrsoftware.org/isinfo.php), with
  `[Files] Source: "dist\sales\*"; DestDir: "{app}"; Flags: recursesubdirs`
  and a `[Icons]` entry for `{app}\sales.exe`. The bundle runs from
  `Program Files`: what it writes goes to the user's data folder.
- **Linux**: an AppImage with
  [appimagetool](https://github.com/AppImage/appimagetool), from an
  `AppDir` holding the folder, an `AppRun` that executes the launcher, the
  bundle's `icon.png` and a `.desktop` file.

## Troubleshooting

- **The app does not start.** The launcher shows the last lines the server
  printed, in a dialog on Windows and on stderr on Linux, and writes them
  all to `bundle.log`, beside it or in the data folder.
- **An old Linux.** The launcher is linked statically, and Python needs
  glibc 2.17, but Blitnoï's wheel needs 2.34: Ubuntu 22.04, Debian 12,
  RHEL 9 and later.
- **Secrets.** A `secrets.toml` in the app's folder stops the build:
  whoever gets the bundle can read it. `--include-secrets` bundles it all
  the same, with a warning.
- **The source is readable.** The app's Python is in `app/` in clear, as in
  every Python bundle.
