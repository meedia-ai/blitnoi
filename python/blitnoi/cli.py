# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The `blitnoi` command, which mirrors `streamlit`."""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import logging
import mimetypes
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from blitnoi import (
    __version__,
    _app,
    _audit,
    _blitnoi,
    _cli_docs,
    _cli_init,
    _client_storage,
    _config,
    _density,
    _disk_files,
    _gateway,
    _i18n,
    _manifest,
    _margins,
    _observability,
    _page_meta,
    _run_display,
    _secrets,
    _streamlit_alias,
    _watcher,
    runtime,
)
from blitnoi.errors import StreamlitAPIException

_LOGGER = logging.getLogger(__name__)

# What `blitnoi --version` and `blitnoi version` print: Blitnoï's version, the
# package's, then that of the Streamlit whose API Blitnoï has, which is what
# `st.__version__` gives a script (docs/specs/extensions_policy.md, P-4).
_VERSION_LINE = f"Blitnoï, version {_blitnoi.__version__} (Streamlit API {__version__})"

# A wheel holds the frontend (scripts/build-wheel.py); a source checkout has
# it where scripts/build-session-frontend.py builds it.
_PACKAGED_SESSION_FRONTEND = Path(__file__).resolve().parent / "_frontend_session"
_SESSION_FRONTEND_DIR = (
    _PACKAGED_SESSION_FRONTEND
    if (_PACKAGED_SESSION_FRONTEND / "index.html").is_file()
    else Path(__file__).resolve().parents[2] / "frontend" / "build-session"
)
_MISSING_FRONTEND = (
    "the frontend is missing from {}; in a source checkout, run "
    "scripts/build-session-frontend.py"
)


def _frontend_dir() -> Path:
    """The frontend the server serves; it stops the server when it is not
    built."""
    if not (_SESSION_FRONTEND_DIR / "index.html").is_file():
        raise SystemExit(_MISSING_FRONTEND.format(_SESSION_FRONTEND_DIR))
    return _SESSION_FRONTEND_DIR


def main(argv: list[str] | None = None) -> None:
    try:
        _main(argv)
    except StreamlitAPIException as error:
        # A config file that cannot be read stops every command, before it
        # could go on with the defaults (an auth gate among them).
        if getattr(error, "error_id", None) != "config-toml-invalid":
            raise
        print(f"Error: {error}", file=sys.stderr)
        raise SystemExit(2) from None


def _main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="blitnoi", description="Run Streamlit apps on the Blitnoï runtime."
    )
    parser.add_argument(
        "--version",
        action="version",
        version=_VERSION_LINE,
        help="show the version and exit",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser(
        "run",
        help="run a Python script as an app",
        description=(
            "Run a Python script as an app. As with `streamlit run`, Streamlit's "
            "config options can be given as flags, such as --server.port 8502."
        ),
    )
    # As `streamlit run`: streamlit_app.py, or STREAMLIT_RUN_TARGET, by default.
    run.add_argument(
        "script",
        nargs="?",
        default=os.environ.get("STREAMLIT_RUN_TARGET", "streamlit_app.py"),
        help="path to the app script (default: streamlit_app.py)",
    )
    export = commands.add_parser(
        "export",
        help="write a static snapshot, a PDF, an image or a workbook of an app page",
        description=(
            "Run a script once, headlessly, and write a snapshot of its page, "
            "which any static web server serves, with no Python and no app "
            "server, a PDF or PNG of it, which a headless browser renders, or an "
            "Excel workbook of its tables: a Blitnoï extension. Streamlit's config options can be given as "
            "flags, as with `blitnoi run`."
        ),
    )
    export.add_argument("script", help="path to the app script")
    export.add_argument(
        "-o",
        "--output",
        help=(
            "where to write: a folder, a .zip, .html, .pdf, .png or .xlsx file, "
            "or a "
            "storage location, such as s3://bucket/report.zip or "
            "s3://bucket/site/"
        ),
    )
    export.add_argument(
        "--format", choices=["site", "zip", "html", "pdf", "png", "xlsx"]
    )
    export.add_argument(
        "--page",
        action="append",
        help=(
            "the page to export, by its URL path name; given several times, "
            "a PDF of these pages in this order"
        ),
    )
    export.add_argument(
        "--all-pages",
        action="store_true",
        help="a PDF of all the app's pages, in the order of its navigation",
    )
    export.add_argument("--query-string", default="", help="the page's query string")
    export.add_argument(
        "--no-sidebar", action="store_true", help="leave the sidebar out"
    )
    export.add_argument(
        "--timeout", type=float, default=300, help="seconds the run may take"
    )
    export.add_argument(
        "--allow-errors",
        action="store_true",
        help="write the snapshot even when the script raised an exception",
    )
    export.add_argument("--force", action="store_true", help="replace the output")
    # PDF and PNG (docs/specs/speci_issue_11832.md, FR-3): None is the
    # default, so that an option given with another format is an error.
    rendered = export.add_argument_group("pdf and png")
    rendered.add_argument(
        "--layout",
        help=(
            "report (default): every tab, expander and dataframe row shown; "
            "screen: the page as the app showed it"
        ),
    )
    rendered.add_argument(
        "--max-rows",
        type=int,
        help="rows printed of each dataframe in the report layout, 0 for all "
        "(default 10000)",
    )
    rendered.add_argument(
        "--paper", help="pdf: a4 (default), letter, legal, a3, a5 or tabloid"
    )
    rendered.add_argument(
        "--landscape", action="store_true", default=None, help="pdf: landscape sheets"
    )
    rendered.add_argument(
        "--no-footer",
        dest="footer",
        action="store_false",
        default=None,
        help="pdf: no footer with the title and page numbers",
    )
    rendered.add_argument(
        "--width", type=int, help="png: the page's width in CSS pixels (default 1280)"
    )
    rendered.add_argument(
        "--pixel-ratio", type=float, help="png: device pixels per CSS pixel (default 2)"
    )
    rendered.add_argument(
        "--render-timeout",
        type=float,
        help="seconds the browser may take to render (default 60)",
    )
    pack = commands.add_parser(
        "pack",
        help="write the app as a folder where it runs in the browser (spike)",
        description=(
            "Write a folder any static web server serves, where the app runs "
            "in the viewer's browser with Pyodide, with no Python and no app "
            "server: a Blitnoï spike (docs/specs/wasm_spike.md). It takes the "
            "browser build of the native module, and a Pyodide distribution "
            "to pack with the page, else the page loads Pyodide from its CDN."
        ),
    )
    pack.add_argument("script", help="path to the app script")
    pack.add_argument("-o", "--output", required=True, help="the folder to write")
    pack.add_argument(
        "--wheel",
        action="append",
        default=[],
        help=(
            "a browser wheel (wasm32): the app's native packages, and blitnoi's "
            "when the package does not hold it"
        ),
    )
    pack.add_argument(
        "--app-dir", help="the app's folder, packed whole; the script is under it"
    )
    pack.add_argument(
        "--pyodide", help="a Pyodide distribution to pack, such as npm's pyodide/"
    )
    pack.add_argument(
        "--vendor-pyodide",
        action="store_true",
        help="pack Pyodide's runtime and the packages the page needs, from its CDN",
    )
    pack.add_argument(
        "--package", action="append", default=[], help="a Pyodide package to load"
    )
    pack.add_argument(
        "--micropip",
        action="append",
        default=[],
        help="a pure package micropip installs from PyPI as the page loads",
    )
    pack.add_argument(
        "--micropip-no-deps",
        action="append",
        default=[],
        help="as --micropip, without the package's dependencies",
    )
    pack.add_argument(
        "--sys-path",
        action="append",
        default=[],
        help="a folder under the app's, added to sys.path",
    )
    pack.add_argument("--prelude", help="a Python file run before the app's session")
    pack.add_argument(
        "--persist",
        action="append",
        default=[],
        metavar="DIR",
        help=(
            "a folder under the app's that the browser keeps between visits, in "
            "its IndexedDB; the packed files are its first state"
        ),
    )
    pack.add_argument(
        "--component",
        action="append",
        default=[],
        metavar="NAME=DIR",
        help="a custom component's frontend folder, by its declared name",
    )
    pack.add_argument(
        "--bidi-component",
        action="append",
        default=[],
        metavar="NAME=DIR",
        help="as --component, for a components.v2 component",
    )
    pack.add_argument(
        "--discover",
        action="store_true",
        help=(
            "run the script once here, first, to find the custom components it "
            "declares and pack their folders"
        ),
    )
    pack.add_argument("--force", action="store_true", help="replace the output")
    _add_bundle_parser(commands)
    cache = commands.add_parser(
        "cache",
        help="manage the caches",
        description="Manage st.cache_data and st.cache_resource caches.",
    )
    cache_commands = cache.add_subparsers(dest="cache_command", required=True)
    clear = cache_commands.add_parser(
        "clear",
        help="clear st.cache_data and st.cache_resource caches",
        description=(
            "Clear st.cache_data and st.cache_resource caches, as `streamlit "
            "cache clear` does. When the config selects a shared cache, also "
            "clear every entry of its namespace: a Blitnoï extension."
        ),
    )
    clear.add_argument("script", nargs="?", help="the app script, whose config is read")
    from blitnoi import _auth_cli  # noqa: PLC0415

    _auth_cli.add_parser(commands)
    docs = commands.add_parser(
        "docs",
        help="print a command's signature and docstring, or open the docs",
        description=(
            "Print the signature and docstring of a public command, as "
            "`streamlit docs` does: `st.number_input`, `number_input`, "
            "`st.column_config.NumberColumn`, and Blitnoï's `bn.ext.end`. "
            "Without a command, open the documentation in the browser."
        ),
    )
    docs.add_argument("name", nargs="?", metavar="COMMAND", help="the command")
    config = commands.add_parser(
        "config",
        help="show the configuration options",
        description="Show the configuration options, as `streamlit config show` does.",
    )
    config_commands = config.add_subparsers(dest="config_command", required=True)
    config_show = config_commands.add_parser(
        "show",
        help="print every option, with its description, default and value",
        description=(
            "Print every option, with its description, its default and the "
            "value the config files, the environment and the flags give it: "
            "Streamlit's, then Blitnoï's `blitnoi.*` options."
        ),
    )
    config_show.add_argument(
        "script", nargs="?", help="the app script, whose config files are read"
    )
    commands.add_parser(
        "hello",
        help="run Streamlit's demo",
        description="Run Streamlit's demo, as `streamlit hello` does, on Blitnoï.",
    )
    init = commands.add_parser(
        "init",
        help="create a new app",
        description=(
            "Create a new app, requirements.txt and streamlit_app.py, in "
            "DIRECTORY or the current folder, as `streamlit init` does."
        ),
    )
    init.add_argument("directory", nargs="?", help="the folder of the new app")
    commands.add_parser("help", help="print this help")
    skills = commands.add_parser(
        "skills",
        help="install the skill that teaches AI agents to build apps on Blitnoï",
        description=(
            "Install developing-with-blitnoi, Streamlit's skill for AI agents "
            "adapted to Blitnoï, with a reference of Blitnoï's extensions, as "
            "`streamlit skills` installs Streamlit's. Project mode links "
            ".agents/skills/ and .claude/skills/ to this installation's "
            "skill; global mode installs a meta-skill in your home folder, "
            "which finds each project's Blitnoï. Starting an app with a newer "
            "Blitnoï release updates an unmodified global install "
            "automatically, unless the app runs headless."
        ),
    )
    skills.add_argument(
        "-g", "--global", dest="global_mode", action="store_true",
        help="install globally (in your home folder)",
    )  # fmt: skip
    skills.add_argument(
        "-y", "--yes", action="store_true", help="skip the confirmation prompt"
    )
    commands.add_parser(
        "version",
        help="print Blitnoï's version number",
        description=(
            "Print Blitnoï's version, and that of the Streamlit whose API it "
            "has, which `st.__version__` gives a script."
        ),
    )
    argv = sys.argv[1:] if argv is None else list(argv)
    # Config options may come anywhere before the script's own arguments.
    try:
        flags, rest = _config.options_from_command_line(argv)
    except ValueError as error:
        run.error(str(error))
    args, script_args = parser.parse_known_args(rest)
    if args.command == "export":
        raise SystemExit(_export_page(args, flags, script_args))
    if args.command == "pack":
        raise SystemExit(_pack_app(args, flags))
    if args.command == "bundle":
        raise SystemExit(_bundle_app(args, argv))
    if args.command == "cache":
        raise SystemExit(_clear_caches(args, flags))
    if args.command == "auth":
        raise SystemExit(_auth_cli.run(args, flags))
    if args.command == "skills":
        from blitnoi import _skills  # noqa: PLC0415

        raise SystemExit(_skills.install(global_mode=args.global_mode, yes=args.yes))
    if args.command == "docs":
        raise SystemExit(_cli_docs.docs(args.name))
    if args.command == "config":
        _config.load(str(Path(args.script).resolve()) if args.script else None, flags)
        print(_cli_docs.show_config())
        raise SystemExit(0)
    if args.command == "version":
        print(_VERSION_LINE)
        return
    if args.command == "help":
        parser.print_help()
        return
    if args.command == "hello":
        args.script = str(_cli_init.hello_script())
    if args.command == "init":
        app = _cli_init.init(args.directory)
        if app is None:
            return
        args.script = str(app)

    script = Path(args.script).resolve()
    if not script.is_file():
        parser.error(f"file does not exist: {args.script}")
    if not (_SESSION_FRONTEND_DIR / "index.html").is_file():
        parser.error(_MISSING_FRONTEND.format(_SESSION_FRONTEND_DIR))
    # The script continues with its own arguments, as with
    # `streamlit run app.py -- ARGS`.
    if script_args[:1] == ["--"]:
        script_args = script_args[1:]
    # As in Streamlit, a script that assigns an ASGI app, such as `st.App`,
    # is a launcher: the app is what runs.
    # `streamlit.App` is Blitnoï's too, once `streamlit` imports as Blitnoï.
    _load_config(script, flags)
    _install_streamlit_alias()
    discovered = _app.discover_asgi_app(script)
    if discovered is not None:
        _run_launcher(script, discovered, script_args, flags)
        return
    _serve(script, script_args)


def _clear_caches(args: Any, flags: dict[str, Any]) -> int:
    """`blitnoi cache clear`: what `streamlit cache clear` does, silently, and
    with a shared cache, every entry of its namespace too
    (docs/specs/speci_issue_5849.md, FR-16). 0 once cleared, 1 when the
    configuration or the store fails. A local folder that cannot be cleared
    does not keep the shared namespace from being cleared: both are tried."""
    from blitnoi import _caching, _shared_cache  # noqa: PLC0415

    script = str(Path(args.script).resolve()) if args.script else None
    _config.load(script, flags)
    local_failed = False
    try:
        _caching._LocalCacheStorageManager().clear_all()
    except OSError as error:
        print(f"Error clearing the persistent cache: {error}", file=sys.stderr)
        local_failed = True
    else:
        # The folder `blitnoi.cache.persistDir` names is reported, so that
        # what was cleared is known (docs/specs/speci_issue_3018.md, FR-4);
        # Streamlit's own stays silent, as `streamlit cache clear` is.
        if _config.get_option("blitnoi.cache.persistDir"):
            print(f"Cleared persistent cache entries in {_caching._disk_cache_dir()}.")
    try:
        shared = _shared_cache.resolve(script_path=script)
    except StreamlitAPIException as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    if shared is None:
        return 1 if local_failed else 0
    where, namespace = shared.settings.where, shared.settings.namespace
    try:
        removed = shared.clear_namespace()
    except NotImplementedError:
        print(
            f"Cannot clear the shared cache at {where}: its manager has no "
            "clear_all() method.",
            file=sys.stderr,
        )
        return 1
    except Exception as error:  # noqa: BLE001 (the store's failure, reported)
        print(
            f"Cannot clear the shared cache at {where}: "
            f"{type(error).__name__}: {error}",
            file=sys.stderr,
        )
        return 1
    if removed is None:
        print(f'Cleared namespace "{namespace}" of the shared cache at {where}.')
    else:
        entries = "entry" if removed == 1 else "entries"
        print(
            f'Removed {removed} {entries} of namespace "{namespace}" from the '
            f"shared cache at {where}."
        )
    return 1 if local_failed else 0


def _named_folders(entries: list[str]) -> dict[str, Path]:
    """`NAME=DIR` entries, as a dict."""
    folders = {}
    for entry in entries:
        name, separator, folder = entry.partition("=")
        if not separator or not name or not folder:
            raise ValueError(f"expected NAME=DIR, got {entry!r}")
        folders[name] = Path(folder)
    return folders


def _pack_app(args: Any, flags: dict[str, Any] | None = None) -> int:
    """`blitnoi pack`: the app as a folder where it runs in the browser."""
    from blitnoi import _pack  # noqa: PLC0415

    script = Path(args.script)
    if not script.is_file():
        print(f"Error: {script} is not a file.", file=sys.stderr)
        return 2
    try:
        _config.load(str(script.resolve()), flags or {})
        frontend_dir = _frontend_dir()
        options = _pack.Options(
            wheels=[Path(wheel) for wheel in args.wheel],
            app_dir=None if args.app_dir is None else Path(args.app_dir),
            pyodide=None if args.pyodide is None else Path(args.pyodide),
            vendor_pyodide=args.vendor_pyodide,
            packages=args.package,
            micropip=args.micropip,
            micropip_no_deps=args.micropip_no_deps,
            sys_path=args.sys_path,
            prelude=None if args.prelude is None else Path(args.prelude),
            components=_named_folders(args.component),
            bidi_components=_named_folders(args.bidi_component),
            discover=args.discover,
            persist=args.persist,
            payload_cache_policy=_config.get_option("blitnoi.protocol.cachePolicy"),
            payload_cache_max_age_secs=_config.get_option(
                "blitnoi.protocol.cacheMaxAge"
            ),
            local_media_max_bytes=_config.get_option(
                "blitnoi.protocol.localMediaMaxBytes"
            ),
        )
        files = _pack.pack(
            script,
            Path(args.output),
            frontend_dir=frontend_dir,
            options=options,
            force=args.force,
        )
    except (OSError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    print(f"Wrote {args.output} ({files} files).")
    return 0


def _add_bundle_parser(commands: Any) -> None:
    """`blitnoi bundle`'s options, one line of help each
    (docs/specs/speci_issue_1370.md, D-4)."""
    bundle = commands.add_parser(
        "bundle",
        help="write the app as a folder or a file that runs it with nothing installed",
        description=(
            "Write a folder, or a single file, that runs the app on a machine "
            "with nothing installed: a launcher that opens it in the browser, "
            "a standalone Python, Blitnoï, the app's packages, and the app's "
            "files: a Blitnoï extension (docs/bundle.md)."
        ),
    )
    bundle.add_argument("script", help="path to the app script")
    bundle.add_argument(
        "-o",
        "--output",
        required=True,
        help="the folder to write; with --onefile, the file",
    )
    bundle.add_argument(
        "--app-dir", help="the app's folder, copied whole; the script is under it"
    )
    bundle.add_argument(
        "--name", help="the launcher's name; the script's stem by default"
    )
    bundle.add_argument("--icon", help="the launcher's icon, .ico or .png (Windows)")
    bundle.add_argument(
        "-r", "--requirements", action="append", default=[], help="a requirements file"
    )
    bundle.add_argument(
        "--package", action="append", default=[], help="a requirement, as pip takes one"
    )
    bundle.add_argument(
        "--wheel",
        action="append",
        default=[],
        help="a wheel to install: Blitnoï's own until it is published, or a private package",
    )
    bundle.add_argument("--index-url", help="the package index, PyPI's by default")
    bundle.add_argument(
        "--extra-index-url", action="append", default=[], help="another package index"
    )
    bundle.add_argument(
        "--find-links", action="append", default=[], help="a folder of wheels"
    )
    bundle.add_argument(
        "--python", help="3.13, 3.14t, ...; this interpreter's version by default"
    )
    bundle.add_argument(
        "--python-dist", help="a python-build-standalone archive, for a machine offline"
    )
    bundle.add_argument(
        "--python-build",
        help="the python-build-standalone release, as 20260924",
    )
    bundle.add_argument(
        "--target",
        help=(
            "the platform, x86_64-unknown-linux-gnu or x86_64-pc-windows-msvc; "
            "this machine's by default"
        ),
    )
    bundle.add_argument(
        "--onefile", action="store_true", help="a single file that unpacks itself once"
    )
    bundle.add_argument(
        "--window",
        action="store_true",
        help="open the app in a window, not the browser",
    )
    bundle.add_argument(
        "--lock", help="rebuild from a bundle.json instead of resolving"
    )
    bundle.add_argument(
        "--slim",
        action="store_true",
        help="leave out tests, stubs and the Arrow libraries an app does not load",
    )
    bundle.add_argument(
        "--keep-pip", action="store_true", help="keep pip in the bundle's Python"
    )
    bundle.add_argument(
        "--include-secrets",
        action="store_true",
        help="bundle a secrets.toml, which anyone who gets the bundle can read",
    )
    bundle.add_argument(
        "--launcher", help="a launcher executable to use for the target"
    )
    bundle.add_argument("--force", action="store_true", help="replace the output")


def _bundle_app(args: Any, argv: list[str]) -> int:
    """`blitnoi bundle`: 0 once written, 1 for a build that failed, 2 for
    invalid arguments (docs/specs/speci_issue_1370.md, FR-2)."""
    from blitnoi import _bundle  # noqa: PLC0415

    def path(value: str | None) -> Path | None:
        return None if value is None else Path(value)

    options = _bundle.Options(
        output=Path(args.output),
        app_dir=path(args.app_dir),
        name=args.name,
        icon=path(args.icon),
        requirements=[Path(value) for value in args.requirements],
        packages=args.package,
        wheels=[Path(value) for value in args.wheel],
        index_url=args.index_url,
        extra_index_urls=args.extra_index_url,
        find_links=[Path(value) for value in args.find_links],
        python=args.python,
        python_dist=path(args.python_dist),
        python_build=args.python_build or _bundle.PYTHON_BUILD,
        target=args.target,
        onefile=args.onefile,
        window=args.window,
        lock=path(args.lock),
        slim=args.slim,
        keep_pip=args.keep_pip,
        include_secrets=args.include_secrets,
        launcher=path(args.launcher),
        force=args.force,
        command=["blitnoi", *argv],
    )
    try:
        report = _bundle.bundle(Path(args.script), options)
    except _bundle.UsageError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
    except (OSError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    for warning in report.warnings:
        print(f"Warning: {warning}", file=sys.stderr)
    size = f"{report.size / 1e6:,.0f} MB on disk, {report.files:,} files"
    if report.onefile_size is not None:
        size = f"{report.onefile_size / 1e6:,.0f} MB; unpacked, {size}"
    print(
        f"Wrote {report.output} for {report.target} ({size}), resolved with {report.resolver}."
    )
    if report.largest:
        print(
            "Largest packages: "
            + ", ".join(
                f"{name} {bytes_ / 1e6:,.1f} MB" for name, bytes_ in report.largest
            )
            + "."
        )
    return 0


def _export_page(args: Any, flags: dict[str, Any], script_args: list[str]) -> int:
    """`blitnoi export`: 0 once written, 1 when the script raised, 2 for
    invalid arguments, 3 when the run took too long."""
    from urllib import parse  # noqa: PLC0415

    from blitnoi import _export, _render  # noqa: PLC0415
    from blitnoi.testing.v1 import AppTest  # noqa: PLC0415

    render = {
        "layout": args.layout,
        "max_rows": args.max_rows,
        "paper": args.paper,
        "landscape": args.landscape,
        "footer": args.footer,
        "width": args.width,
        "pixel_ratio": args.pixel_ratio,
        "render_timeout": args.render_timeout,
    }
    script = Path(args.script).resolve()
    if not script.is_file():
        print(f"File does not exist: {args.script}", file=sys.stderr)
        return 2
    kind = args.format or "site"
    if args.output is None:
        default = {"site": f"{script.stem}-snapshot"}
        output = Path(default.get(kind, f"{script.stem}.{kind}"))
    else:
        output = Path(args.output)
    # A location in a store (Blitnoï extension, docs/specs/speci_issue_10827.md,
    # FR-14), with the environment's credentials.
    stored = None
    try:
        if args.output is not None and "://" in args.output:
            stored = _export.store_output(args.output, args.format)
            kind = stored.format if stored else kind
        else:
            kind = _export.format_of(output, args.format)
        _render.options(kind, render, flags=True)
    except StreamlitAPIException as error:
        print(error, file=sys.stderr)
        return 2
    # Several pages in one PDF (docs/specs/speci_issue_11832.md, FR-19).
    wanted = args.page or []
    if args.all_pages and wanted:
        print("--all-pages and --page cannot be used together.", file=sys.stderr)
        return 2
    if (args.all_pages or len(wanted) > 1) and kind != "pdf":
        print(
            f"--page names several pages for the pdf format only, not {kind}.",
            file=sys.stderr,
        )
        return 2
    try:
        exists = _export.store_exists(stored) if stored else output.exists()
    except OSError as error:
        print(error, file=sys.stderr)
        return 2
    if exists and not args.force:
        if stored:
            print(
                f"{stored.url} already exists: pass --force to replace it.",
                file=sys.stderr,
            )
        else:
            print(
                f"Output {output} exists; use --force to replace it.", file=sys.stderr
            )
        return 2
    if exists and not stored:
        # Before the script runs: --force replaces an export, nothing else.
        try:
            _export.check_replaceable(output, kind)
        except StreamlitAPIException as error:
            print(error, file=sys.stderr)
            return 2
    if script_args[:1] == ["--"]:
        script_args = script_args[1:]
    sys.argv = [str(script), *script_args]
    _load_config(script, flags)
    prepare_environment(script)
    at = AppTest.from_file(str(script), default_timeout=args.timeout)
    if args.query_string:
        at.query_params = parse.parse_qs(args.query_string)
    runs: list[list[Any]] = []
    raised = False
    try:
        at.run()
        names = list(_export.pages(at._last_messages)) if args.all_pages else wanted
        if names:
            for name in names:
                runs += _export.run_pages(at, [name])
                raised |= bool(at.exception)
        else:
            runs = [list(at._last_messages)]
            raised = bool(at.exception)
    except StreamlitAPIException as error:
        if getattr(error, "error_id", None) != "export-unknown-page":
            raise
        print(error, file=sys.stderr)
        return 2
    except RuntimeError as error:
        if "timed out" not in str(error):
            raise
        print(f"The script ran longer than {args.timeout:g} seconds.", file=sys.stderr)
        return 3
    if raised and not args.allow_errors:
        print(
            "The script raised an exception; nothing was written. Use "
            "--allow-errors to write the snapshot anyway.",
            file=sys.stderr,
        )
        return 1
    try:
        written, page, size = _export.export(
            runs[0],
            args.output if stored else output,
            script_path=str(script),
            format=kind,
            sidebar=not args.no_sidebar,
            render=render,
            flags=True,
            more_pages=runs[1:],
        )
    except StreamlitAPIException as error:
        # The renderer's errors (docs/specs/speci_issue_11832.md, FR-3).
        error_id = getattr(error, "error_id", None)
        status = _RENDER_STATUSES.get(error_id) if error_id else None
        if status is None:
            raise
        print(error, file=sys.stderr)
        return status
    finally:
        _render.shutdown()
    megabytes = f"{size / 1e6:.1f} MB"
    if page.pages is not None:
        detail = f"{page.pages} page{'s' if page.pages != 1 else ''}, {megabytes}"
    elif page.pixels is not None:
        detail = f"{page.pixels[0]} × {page.pixels[1]} pixels, {megabytes}"
    elif page.sheets is not None:
        detail = f"{page.sheets} sheet{'s' if page.sheets != 1 else ''}, {megabytes}"
    else:
        media = sum(name.startswith("media/") for name in page.files)
        detail = f"{megabytes}, {media} media files"
    if len(page.page_names) > 1:
        listed = ", ".join(f'"{name}"' for name in page.page_names)
        what = f"pages {listed}"
    else:
        what = f'page "{page.page_name}"'
    print(f"Exported {what} of {script.name} to {written} ({detail}).")
    return 0


# The exit status of each error of the renderer.
_RENDER_STATUSES = {
    "export-render-timeout": 3,
    "export-no-renderer": 4,
    "export-renderer-failed": 4,
    "export-image-too-tall": 2,
    # A workbook's writer (docs/specs/speci_issue_12325.md, FR-9).
    "export-no-xlsxwriter": 4,
}


def _run_launcher(
    launcher: Path,
    discovered: tuple[str, str],
    script_args: list[str],
    flags: dict[str, Any],
) -> None:
    """Imports the launcher, which gives the ASGI app to serve."""
    import importlib  # noqa: PLC0415

    module_name, app_name = discovered
    sys.path.insert(0, str(launcher.parent))
    sys.argv = [str(launcher), *script_args]
    _app.launcher_path = str(launcher)
    asgi_app = getattr(importlib.import_module(module_name), app_name)
    if isinstance(asgi_app, _app.App):
        run_app(asgi_app, launcher, script_args, flags, config_loaded=True)
    else:
        prepare_environment(launcher)
        _serve_asgi(asgi_app)


def run_app(
    app: _app.App,
    launcher: Path,
    script_args: list[str],
    flags: dict[str, Any],
    *,
    config_loaded: bool = False,
) -> None:
    """Serves an `st.App`, launched by `launcher`: with Blitnoï's server alone
    when the app has no routes, middleware or exception handlers of its own,
    and else as an ASGI app."""
    _app.launcher_path = str(launcher)
    if not config_loaded:
        _load_config(launcher, flags)
    # The script path resolves against the launcher, now known.
    app._resolved_script_path = None
    app._resolved_script_path = app._resolve_script_path()
    sys.argv = [str(launcher), *script_args]
    if not app._is_plain():
        _serve_asgi(app)
        return
    script = app._prepare()
    lifespan = _app.LifespanThread(app)
    lifespan.start()
    try:
        _serve(script, script_args, argv0=launcher)
    finally:
        lifespan.stop()


_environment_prepared = False
_config_loaded = False


def _load_config(script: Path, flags: dict[str, Any]) -> None:
    """Reads the config for `script`, once."""
    global _config_loaded  # noqa: PLW0603
    _config.load(str(script), flags)
    _config_loaded = True


# glibc's `M_ARENA_MAX` option, and the number of arenas Blitnoï asks for.
_M_ARENA_MAX = -8
_MALLOC_ARENAS = 2


def _limit_malloc_arenas() -> None:
    """Asks glibc's malloc for two arenas, as `MALLOC_ARENA_MAX=2` does.

    glibc gives each new thread an arena of its own, up to eight per core,
    and keeps the memory freed in them. Each script run has a thread of its
    own, so every run that ran at the same time as others left its working
    memory behind. A setting of the environment wins.
    """
    if not sys.platform.startswith("linux") or "MALLOC_ARENA_MAX" in os.environ:
        return
    if "glibc.malloc.arena_max" in os.environ.get("GLIBC_TUNABLES", ""):
        return
    mallopt = getattr(ctypes.CDLL(None), "mallopt", None)
    if mallopt is not None:
        mallopt(_M_ARENA_MAX, _MALLOC_ARENAS)


def _keep_arrow_on_malloc() -> None:
    """Has pyarrow allocate with malloc, as `ARROW_DEFAULT_MEMORY_POOL=system`
    does.

    pyarrow's own allocator keeps memory for each thread that allocated, and
    the script threads live on between runs: each kept the memory of the
    dataframes its runs converted. pyarrow reads the variable when it first
    allocates, after startup. A setting of the environment wins.
    """
    os.environ.setdefault("ARROW_DEFAULT_MEMORY_POOL", "system")


def max_concurrent_runs() -> int:
    """How many script runs execute at once; 0 for any number.

    While the interpreter has its lock, one thread runs Python at a time:
    runs that execute together only take turns with it, which costs each a
    thread switch, so one runs at a time, and the others wait their turn in
    order. A run that waits on something else, such as the network, lets
    the next one go. A free-threaded interpreter runs as many at once as
    the process has cores: more would only take turns with the cores, and
    contend for what the runs share. `BLITNOI_MAX_CONCURRENT_RUNS` sets the
    number.
    """
    setting = os.environ.get("BLITNOI_MAX_CONCURRENT_RUNS", "").strip()
    if setting:
        try:
            return max(int(setting), 0)
        except ValueError:
            print(
                f"Ignoring BLITNOI_MAX_CONCURRENT_RUNS={setting!r}: "
                "expected a whole number, 0 for any number of runs.",
                file=sys.stderr,
            )
    gil_enabled = getattr(sys, "_is_gil_enabled", None)
    if gil_enabled is None or gil_enabled():
        return 1
    return getattr(os, "process_cpu_count", os.cpu_count)() or 1


def _install_streamlit_alias() -> None:
    """The packages of components import `streamlit`: they get Blitnoï, which
    serves the page, and so does the script's own `import streamlit`
    (docs/specs/streamlit_imports.md)."""
    if _config.get_option(_streamlit_alias.OPTION):
        _streamlit_alias.install()


def prepare_environment(script: Path) -> None:
    """What Streamlit does at startup, once the config is read: web file
    types, pydeck's environment, the client settings, and secrets."""
    global _environment_prepared  # noqa: PLW0603
    if _environment_prepared:
        return
    # As in Streamlit 1.69 (#18176), a wrong environment variable stops the
    # startup of an app an ASGI server runs, as it stops `blitnoi run`.
    try:
        _config.validate_env_vars()
    except ValueError as error:
        raise RuntimeError(str(error)) from None
    # An app an ASGI server runs directly, without `blitnoi run`, reads the
    # config of its launcher's folder. One that cannot be read is an error
    # each time the app is asked for, never the defaults the second time.
    if not _config_loaded:
        _load_config(script, {})
    _environment_prepared = True
    _limit_malloc_arenas()
    _keep_arrow_on_malloc()
    _install_streamlit_alias()
    _fix_mimetypes()
    # As in Streamlit, pydeck throws unless the variable exists.
    os.environ.setdefault("MAPBOX_API_KEY", "")
    _config.push_client_settings()
    # As in Streamlit, secrets are read at startup, which puts them in the
    # environment; a file that cannot be read is logged.
    _secrets.mark_runtime_started()
    _secrets.secrets_singleton.load_at_startup()
    # As Streamlit's runtime does: the components v2 installed packages
    # declare.
    from blitnoi.components.v2.component_manager import (  # noqa: PLC0415
        get_bidi_component_manager,
    )

    get_bidi_component_manager().discover_and_register_components()


def _watch_sources(script: Path) -> None:
    """As in Streamlit, changes to the sources rerun the app, or offer to; not
    those of a callable entrypoint: the process holds the function, and would
    run the old one again."""
    if not _app.serves_callable():
        _watcher.sources_watcher.start(str(script))


def start_background_server(script: Path, forwarded_token: str) -> Any:
    """Starts Blitnoï's server for `st.App`, on a port of the loopback
    interface, behind the app's proxy, which proves itself with
    `forwarded_token` when it speaks for the browser."""
    port = _config.get_option("server.port")
    frontend_dir = _frontend_dir()
    # Before anything logs (docs/specs/speci_issue_9159.md, FR-20).
    _observability.configure()
    _watch_sources(script)
    runtime._set_exists(True)
    _disk_files.configure()
    _blitnoi.keep_pages(bool(_config.get_option("blitnoi.export.inAppSnapshots")))
    _client_storage.configure(str(script))
    sessions_ttl, durable = configure_sessions(script)
    configure_auth(script)
    gateway = _gateway.configure()
    _audit.configure()
    page_style, page_files, page_title = _page_parts(script)
    return _blitnoi.start(
        str(script),
        str(frontend_dir),
        port=port,
        max_upload_size_mb=_config.get_option("server.maxUploadSize"),
        xsrf_protection=_xsrf_enabled(),
        disconnected_session_ttl=sessions_ttl,
        run_on_save=bool(_config.get_option("server.runOnSave")),
        http_options={
            **_http_options(str(script), port),
            "forwarded_client_ip": True,
            "forwarded_token": forwarded_token,
            "gateway": gateway,
        },
        max_concurrent_runs=max_concurrent_runs(),
        overload_max_wait=float(_config.get_option("blitnoi.overload.maxWait")),
        overload_max_sessions=int(_config.get_option("blitnoi.overload.maxSessions")),
        page_style=page_style,
        page_files=page_files,
        page_title=page_title,
        page_langs=_page_langs(script),
        durable_sessions=durable,
    )


def _page_parts(
    script: Path,
) -> tuple[str | None, list[tuple[str, bytes]], str | None]:
    """What Blitnoï adds to the page it serves, the files it serves beside
    it, and the page's title: the density's style, then the margins'
    (docs/specs/speci_issue_6867.md, FR-2, C-2), then how a run under way
    shows (docs/specs/speci_issue_10126.md, FR-5), then the link to the web
    app manifest and its files (docs/specs/speci_issue_16157.md, FR-3, FR-4),
    then the page's metadata and its preview (docs/specs/speci_issue_7648.md,
    FR-3, FR-4); no addition, no file and the page's own title when all
    leave the page to Streamlit."""
    manifest, files = _manifest.page_parts(script)
    meta, preview, title = _page_meta.page_parts(script)
    parts = [
        _density.page_style(),
        _margins.page_style(),
        _run_display.page_style(),
        manifest,
        meta,
    ]
    return "".join(part for part in parts if part) or None, files + preview, title


def _listen_address() -> tuple[str, str, int]:
    """The address to listen on, the one configured, and the port."""
    # Without an address, Streamlit listens on all interfaces: on IPv6 and
    # IPv4 alike, unless the machine has no IPv6.
    server_address = _config.get_option("server.address") or "0.0.0.0"  # noqa: S104
    if server_address.startswith("unix://"):
        # Streamlit 1.66's server has none either.
        raise RuntimeError("Unix sockets are not supported with Starlette currently.")
    bind_address = server_address
    if server_address == "0.0.0.0" and not _config.is_manually_set(  # noqa: S104
        "server.address"
    ):
        bind_address = "::"
    return bind_address, server_address, _config.get_option("server.port")


def _check_ssl_options() -> tuple[str | None, str | None]:
    cert_file = _config.get_option("server.sslCertFile")
    key_file = _config.get_option("server.sslKeyFile")
    if bool(cert_file) != bool(key_file):
        # Logged, then the command fails, as in Streamlit.
        print(
            "Options 'server.sslCertFile' and 'server.sslKeyFile' must be set "
            "together. Set missing options or delete existing options.",
            file=sys.stderr,
        )
        sys.exit(1)
    return cert_file or None, key_file or None


def _websockets_decodes_headers_as_latin1(version: str) -> bool:
    """Whether a websockets release decodes headers as ISO-8859-1: 16.1,
    and 17 on, 16.1.1 having reverted it."""
    from packaging.version import Version  # noqa: PLC0415

    parsed = Version(version)
    return parsed >= Version("17") or Version("16.1") <= parsed < Version("16.1.1")


def _warn_of_uvicorn_websockets_mismatch() -> None:
    """Warns, as Streamlit 1.66 does (#17115), when uvicorn before 0.52.0
    serves the browser's WebSocket with a websockets that decodes headers as
    ISO-8859-1: a proxy that forwards a non-ASCII header aborts the
    handshake."""
    from importlib.metadata import PackageNotFoundError, version  # noqa: PLC0415

    from packaging.version import InvalidVersion, Version  # noqa: PLC0415

    try:
        websockets_version = version("websockets")
        uvicorn_version = version("uvicorn")
        affected = _websockets_decodes_headers_as_latin1(websockets_version) and (
            Version(uvicorn_version) < Version("0.52.0")
        )
    except (PackageNotFoundError, InvalidVersion):
        return
    if affected:
        _LOGGER.warning(
            "Installed websockets %s with uvicorn %s can abort the "
            "/_blitnoi/session handshake when a reverse proxy forwards non-ASCII "
            "headers. Upgrade uvicorn to >= 0.52.0, or, on websockets 16.1, "
            "upgrade websockets to >= 16.1.1 and < 17.",
            websockets_version,
            uvicorn_version,
        )


def _serve_asgi(asgi_app: Any) -> None:
    """Serves an ASGI app with uvicorn, as `streamlit run` does."""
    try:
        import uvicorn  # noqa: PLC0415
    except ImportError:
        raise RuntimeError(
            "Serving an st.App with routes, middleware or exception handlers, "
            "or another ASGI app, needs uvicorn: pip install uvicorn"
        ) from None
    _warn_of_uvicorn_websockets_mismatch()
    _raise_open_files_limit()
    cert_file, key_file = _check_ssl_options()
    bind_address, server_address, port = _listen_address()
    listener = _listening_socket(bind_address, server_address, port)
    if port == 0:
        port = _chosen_port(listener)
    _announce_when_listening(bind_address, port)
    # The supervisor's ready file, once the socket listens
    # (docs/specs/gateway_contract.md, FR-12).
    ready = _gateway.ready_file(
        server_address,
        port,
        (_config.get_option("server.baseUrlPath") or "").strip("/"),
    )
    _gateway.write_ready_file(ready)
    config = uvicorn.Config(
        asgi_app,
        ssl_certfile=cert_file,
        ssl_keyfile=key_file,
        log_level="warning",
        ws_max_size=int(_config.get_option("server.maxMessageSize") * 1e6),
    )
    try:
        with contextlib.suppress(KeyboardInterrupt):
            uvicorn.Server(config).run(sockets=[listener])
    finally:
        _gateway.remove_ready_file(ready)


def _listening_socket(bind_address: str, fallback: str, port: int) -> socket.socket:
    """A socket listening on the address, as Blitnoï's server listens: on
    IPv6 and IPv4 alike for the IPv6 wildcard, or on the IPv4 one when the
    machine has no IPv6."""
    try:
        infos = socket.getaddrinfo(
            bind_address, port, type=socket.SOCK_STREAM, flags=socket.AI_PASSIVE
        )
        family, kind, proto, _, address = infos[0]
        listener = socket.socket(family, kind, proto)
    except OSError:
        if bind_address == fallback:
            raise
        print(
            f"Could not bind IPv6 wildcard address {bind_address}; "
            f"falling back to {fallback}.",
            file=sys.stderr,
        )
        return _listening_socket(fallback, fallback, port)
    # A port a server has just left is taken again at once. Not on Windows,
    # where the option lets a second server take a port another listens on.
    if os.name != "nt":
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if family == socket.AF_INET6:
        listener.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
    listener.bind(address)
    listener.listen(1024)
    listener.setblocking(False)
    return listener


def _chosen_port(listener: socket.socket) -> int:
    """The port the system chose for `server.port = 0`, which the option
    then holds, so that the URLs printed and `st.get_option` name it
    (docs/specs/speci_issue_1370.md, FR-10: a Blitnoï extension)."""
    port: int = listener.getsockname()[1]
    _config._set_option("server.port", port, "the port the system chose")
    return port


def configure_sessions(script: Path) -> tuple[float, Any]:
    """Checks the options of durable sessions and opens their store, once:
    a wrong configuration stops the server (docs/specs/speci_issue_6602.md,
    FR-12). Returns how long a session waits for its browser, and what the
    server does of durable sessions."""
    from blitnoi import _sessions  # noqa: PLC0415

    try:
        return _sessions.configure(str(script))
    except StreamlitAPIException as error:
        raise SystemExit(f"Error: {error}") from None


def configure_auth(script: Path) -> None:
    """Checks the options of the sign-in providers and of the gate, and
    opens the user store, once: a wrong configuration stops the server
    (docs/specs/speci_issue_8518.md, FR-28). Nothing happens, and nothing is
    imported, unless they are in use (C-1)."""
    if not (
        _config.get_option("blitnoi.auth.providers")
        or _config.get_option("blitnoi.auth.required")
    ):
        return
    from blitnoi import _auth_local  # noqa: PLC0415

    try:
        _auth_local.configure(str(script), serving=True)
    except StreamlitAPIException as error:
        raise SystemExit(f"Error: {error}") from None


def _configure_cache(script: Path) -> None:
    """Selects the store of st.cache_data, once: a wrong configuration stops
    the server (docs/specs/speci_issue_5849.md, FR-23)."""
    from blitnoi import (
        _caching,  # noqa: PLC0415
        _server_state,  # noqa: PLC0415
    )

    try:
        _caching.configure_storage(script_path=str(script))
        # And the store of bn.ext.server_state (docs/specs/speci_issue_10067.md).
        _server_state.configure()
    except StreamlitAPIException as error:
        raise SystemExit(f"Error: {error}") from None


def _page_langs(script: Path) -> tuple[list[str], str, str, bool] | None:
    """What the page declares of the request's language and direction: a
    wrong configuration stops the server (docs/specs/speci_issue_552.md,
    FR-1)."""
    try:
        return _i18n.page_langs(str(script))
    except StreamlitAPIException as error:
        raise SystemExit(f"Error: {error}") from None


def _exit_when_idle() -> float:
    """After how long without a session the server stops, in seconds, 0 for
    never: a negative value stops it at startup
    (docs/specs/speci_issue_7688.md, FR-7)."""
    seconds = float(_config.get_option("blitnoi.server.exitWhenIdle"))
    if seconds < 0:
        raise SystemExit(
            f"Error: blitnoi.server.exitWhenIdle must be 0, for never, or a number "
            f"of seconds, not {seconds:g}."
        )
    return seconds


# What the limit of open files is raised to, when the system allows as much.
_OPEN_FILES = 65536


def _raise_open_files_limit() -> None:
    """Raises the soft limit of open files towards the hard one, as servers
    do: a session takes a socket and, once it has run, the three descriptors
    of its event loop, so that the usual soft limit of 1,024 would refuse
    browsers from some 250 sessions on. Not beyond `_OPEN_FILES`: programs the
    app starts inherit the limit, and some walk every descriptor it allows."""
    try:
        import resource  # noqa: PLC0415
    except ImportError:  # Windows has no such limit.
        return
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        wanted = (
            _OPEN_FILES if hard == resource.RLIM_INFINITY else min(hard, _OPEN_FILES)
        )
        if soft != resource.RLIM_INFINITY and soft < wanted:
            resource.setrlimit(resource.RLIMIT_NOFILE, (wanted, hard))
    except (OSError, ValueError):
        # The system keeps its limit: macOS has one of its own below the
        # hard limit it reports.
        _LOGGER.debug("The limit of open files stays as it is.", exc_info=True)


def _serve(script: Path, script_args: list[str], *, argv0: Path | None = None) -> None:
    """Serves the app script with Blitnoï's server, until interrupted."""
    prepare_environment(script)
    _raise_open_files_limit()
    frontend_dir = _frontend_dir()
    # The metrics, the tracer and the log's format, before anything logs
    # (docs/specs/speci_issue_9159.md, FR-1).
    _observability.configure()
    _configure_cache(script)
    sessions_ttl, durable = configure_sessions(script)
    configure_auth(script)
    # Behind a gateway (docs/specs/gateway_contract.md): its keys and the
    # control endpoint's token, and the audit log.
    gateway = _gateway.configure()
    _audit.configure()
    page_langs = _page_langs(script)
    page_style, page_files, page_title = _page_parts(script)
    exit_when_idle = _exit_when_idle()
    cert_file, key_file = _check_ssl_options()
    key_file = _config.get_option("server.sslKeyFile")
    _watch_sources(script)
    bind_address, server_address, port = _listen_address()
    # A free port the system chooses: the socket is bound here, and handed
    # to the server, so that nothing takes the port in between.
    listener = None
    if port == 0:
        listener = _listening_socket(bind_address, server_address, 0)
        port = _chosen_port(listener)
    sys.argv = [str(argv0 or script), *script_args]
    _announce_when_listening(bind_address, port)
    runtime._set_exists(True)
    _disk_files.configure()
    _blitnoi.keep_pages(bool(_config.get_option("blitnoi.export.inAppSnapshots")))
    _client_storage.configure(str(script))
    with contextlib.suppress(KeyboardInterrupt):
        _blitnoi.run(
            str(script),
            str(frontend_dir),
            _socket_address(bind_address, port),
            fallback_address=None
            if bind_address == server_address
            else _socket_address(server_address, port),
            max_upload_size_mb=_config.get_option("server.maxUploadSize"),
            xsrf_protection=_xsrf_enabled(),
            disconnected_session_ttl=sessions_ttl,
            run_on_save=bool(_config.get_option("server.runOnSave")),
            http_options={**_http_options(str(script), port), "gateway": gateway},
            ssl_cert_file=cert_file or None,
            ssl_key_file=key_file or None,
            max_concurrent_runs=max_concurrent_runs(),
            overload_max_wait=float(_config.get_option("blitnoi.overload.maxWait")),
            overload_max_sessions=int(
                _config.get_option("blitnoi.overload.maxSessions")
            ),
            page_style=page_style,
            page_files=page_files,
            page_title=page_title,
            page_langs=page_langs,
            durable_sessions=durable,
            exit_when_idle=exit_when_idle,
            listener=listener,
            ready_file=_gateway.ready_file(
                server_address,
                port,
                (_config.get_option("server.baseUrlPath") or "").strip("/"),
            ),
        )
    _end_unless_runs_ended()


# How long the script runs still under way once the server stopped get to
# end, on top of the five seconds the server gave its sessions.
_RUNS_END_TIMEOUT = 2.0


def _end_unless_runs_ended() -> None:
    """Ends the process without finalizing the interpreter when a script
    run outlived the server: one blocked in a call that ignores the stop.
    Python 3.11 to 3.13 end its thread under it, which is undefined for the
    native frames it runs through, and later versions hang on it."""
    if _blitnoi.script_runs_ended(_RUNS_END_TIMEOUT):
        return
    _LOGGER.warning(
        "A script was still running when Blitnoï stopped: "
        "the process ends without waiting for it."
    )
    logging.shutdown()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)


def _fix_mimetypes() -> None:
    """As Streamlit does at startup: the types of web files, whatever the
    system's mimetypes say."""
    mimetypes.add_type("text/html", ".html")
    mimetypes.add_type("application/javascript", ".js")
    mimetypes.add_type("application/javascript", ".mjs")
    mimetypes.add_type("text/css", ".css")
    mimetypes.add_type("image/webp", ".webp")


def _xsrf_enabled() -> bool:
    """Streamlit's `is_xsrf_enabled`: `server.enableXsrfProtection`, or an
    `[auth]` section in the secrets, which turns it on."""
    if _config.get_option("server.enableXsrfProtection"):
        return True
    return (
        _secrets.secrets_singleton.load_if_toml_exists()
        and _secrets.secrets_singleton.get("auth", None) is not None
    )


def _warn_of_same_site_none() -> None:
    """Streamlit's warnings of a `server.xsrfCookieSameSite="none"` that has
    no effect, or needs HTTPS."""
    if not _xsrf_enabled():
        _LOGGER.warning(
            "The config option 'server.xsrfCookieSameSite=\"none\"' has no "
            "effect because XSRF protection is disabled, so no XSRF cookie "
            "is set. Enable it via 'server.enableXsrfProtection' or an "
            "[auth] section in your secrets."
        )
    elif not _config.get_option("server.sslCertFile"):
        _LOGGER.warning(
            "The config option 'server.xsrfCookieSameSite=\"none\"' marks "
            "the XSRF cookie as 'Secure', so your app must be served over "
            "HTTPS (either directly via 'server.sslCertFile' or through a "
            "TLS-terminating proxy). Otherwise, browsers will drop the "
            "cookie and cross-origin embedding (e.g. st.file_uploader in an "
            "iframe) will not work."
        )


def _socket_address(host: str, port: int) -> str:
    """`host:port`, with an IPv6 host in brackets."""
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


# Streamlit's `server.xsrfCookieSameSite` values, as cookies write them.
_SAME_SITE = {"lax": "Lax", "strict": "Strict", "none": "None"}


# The administrative limits of the session protocol, by option name; the
# server validates their bounds and consistency (docs/session-protocol.md).
PROTOCOL_LIMITS = (
    "creditBytes",
    "frameBytes",
    "snapshotBytes",
    "ackDelayMs",
    "pendingCommands",
    "pendingCommandBytes",
    "maxNodes",
    "maxPathDepth",
    "stateBytes",
    "logBytes",
    "logAgeMs",
    "outcomeAgeMs",
    "effectAgeMs",
    "effectBytes",
    "pendingEffects",
    "inlineBytes",
    "contentBytes",
    "contentEntries",
    "memoryBytes",
    "chunkRetainedBytes",
    "chunkWorkers",
    "updateBatchSize",
    "updateBatchDelayMs",
    "updateKeepDelayMs",
    "ackTimeoutSecs",
    "commandRatePerSec",
)


def _host_allowed_origins() -> list[str]:
    """The origins whose messages an embedding page may send, as
    `/_stcore/host-config` gives them. Streamlit's default origins are
    Community Cloud domains, which have no business controlling a
    self-hosted Blitnoï app: only a list the user sets is served."""
    origins = (
        [str(origin) for origin in _config.get_option("client.allowedOrigins") or []]
        if _config.is_manually_set("client.allowedOrigins")
        else []
    )
    if (
        _config.get_option("global.developmentMode")
        and "http://localhost" not in origins
    ):
        origins.append("http://localhost")
    return origins


# A source of `frame-ancestors` (CSP 3): a scheme such as `https:`, or a
# host, with its scheme, a leading `*.`, a port and a path if need be.
_FRAME_SOURCE = re.compile(
    r"[A-Za-z][A-Za-z0-9+.-]*:"
    r"|(?:[A-Za-z][A-Za-z0-9+.-]*://)?(?:\*\.)?[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*"
    r"(?::(?:[0-9]+|\*))?(?:/[^\s;,']*)?"
)
_FRAME_KEYWORDS = {"self": "'self'", "none": "'none'"}


def _frame_ancestors() -> list[str]:
    """The sources of `frame-ancestors`: `blitnoi.security.frameAncestors`,
    `self` and `none` with their quotes or without, then the origins of
    `client.allowedOrigins`, whose pages talk to the app they frame. Empty
    for `*`: any page may frame the app, and no header says otherwise."""
    option = "blitnoi.security.frameAncestors"
    sources: list[str] = []
    for value in _config.get_option(option) or []:
        text = str(value).strip()
        source = _FRAME_KEYWORDS.get(text.strip("'").lower(), text)
        if source == "*":
            return []
        if source not in _FRAME_KEYWORDS.values() and not _FRAME_SOURCE.fullmatch(
            source
        ):
            raise SystemExit(
                f"{option}: {text!r} is not a source of frame-ancestors, such "
                "as 'self', 'none', https://intranet.example.org or *"
            )
        if source not in sources:
            sources.append(source)
    if "'none'" in sources:
        if len(sources) > 1:
            raise SystemExit(f"{option}: 'none' goes alone")
        return sources
    for origin in _host_allowed_origins():
        # Streamlit's option takes any text; what CSP would not read is left
        # out rather than stopping the server.
        if _FRAME_SOURCE.fullmatch(origin) and origin not in sources:
            sources.append(origin)
    return sources


def _http_options(script: str, port: int) -> dict[str, Any]:
    """The `server.*` options the Rust server applies to HTTP and the
    WebSocket, as Streamlit applies them."""
    get = _config.get_option
    base_url_path = (get("server.baseUrlPath") or "").strip("/")
    same_site_option = get("server.xsrfCookieSameSite")
    same_site = _SAME_SITE.get(
        same_site_option.lower() if isinstance(same_site_option, str) else "lax",
        "Lax",
    )
    if same_site == "None":
        _warn_of_same_site_none()
    # The host names WebSocket origins may have besides the local ones.
    allowed_origin_hosts = [_internal_ip()]
    if _config.is_manually_set("browser.serverAddress"):
        hostname = _hostname(get("browser.serverAddress"))
        if hostname:
            allowed_origin_hosts.append(hostname)
    browser_port = (
        get("browser.serverPort")
        if _config.is_manually_set("browser.serverPort")
        else port
    )
    scheme = "https" if get("server.sslCertFile") else "http"
    base = f"/{base_url_path}" if base_url_path else ""
    ping_interval = get("server.websocketPingInterval")
    if ping_interval is None:
        ping_interval = 30
    cache_policy = get("blitnoi.protocol.cachePolicy")
    if cache_policy not in {"private", "sensitive", "public", "private-fresh"}:
        raise SystemExit(
            "blitnoi.protocol.cachePolicy must be private, sensitive, public or private-fresh"
        )
    cache_age = get("blitnoi.protocol.cacheMaxAge")
    if (
        not isinstance(cache_age, int)
        or isinstance(cache_age, bool)
        or not 0 <= cache_age <= 31536000
    ):
        raise SystemExit(
            "blitnoi.protocol.cacheMaxAge must be between 0 and 31536000 seconds"
        )
    media_snapshot_max_bytes = get("blitnoi.protocol.mediaSnapshotMaxBytes")
    if (
        not isinstance(media_snapshot_max_bytes, int)
        or isinstance(media_snapshot_max_bytes, bool)
        or not 4096 <= media_snapshot_max_bytes <= (1 << 64) - 1
    ):
        raise SystemExit(
            "blitnoi.protocol.mediaSnapshotMaxBytes must be between 4096 and "
            "18446744073709551615 bytes"
        )
    checkpoint_media_max_bytes = get("blitnoi.protocol.checkpointMediaMaxBytes")
    if (
        not isinstance(checkpoint_media_max_bytes, int)
        or isinstance(checkpoint_media_max_bytes, bool)
        or not 0 <= checkpoint_media_max_bytes <= 1 << 30
    ):
        raise SystemExit(
            "blitnoi.protocol.checkpointMediaMaxBytes must be between 0 and "
            "1073741824 bytes"
        )
    protocol_limits = {}
    for name in PROTOCOL_LIMITS:
        value = get(f"blitnoi.protocol.{name}")
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise SystemExit(
                f"blitnoi.protocol.{name} must be a non-negative whole number"
            )
        protocol_limits[name] = value
    hsts_max_age = get("blitnoi.security.hstsMaxAge")
    if (
        not isinstance(hsts_max_age, int)
        or isinstance(hsts_max_age, bool)
        or not 0 <= hsts_max_age < 1 << 63
    ):
        raise SystemExit(
            "blitnoi.security.hstsMaxAge must be a non-negative whole number of seconds"
        )
    return {
        "base_url_path": base_url_path,
        "cross_origin_isolation": bool(get("blitnoi.protocol.crossOriginIsolation")),
        "frame_ancestors": _frame_ancestors(),
        "hsts_max_age_secs": hsts_max_age,
        "hsts_include_subdomains": bool(get("blitnoi.security.hstsIncludeSubDomains")),
        "payload_cache_policy": cache_policy,
        "payload_cache_max_age_secs": cache_age,
        "media_snapshot_max_bytes": media_snapshot_max_bytes,
        "checkpoint_media_max_bytes": checkpoint_media_max_bytes,
        "protocol_limits": protocol_limits,
        "allow_all_origins": not get("server.enableCORS"),
        "cors_allowed_origins": [
            str(o).strip() for o in get("server.corsAllowedOrigins")
        ],
        "allowed_hosts": [str(h) for h in get("server.allowedHosts") or []],
        "allowed_origin_hosts": allowed_origin_hosts,
        "app_static_dir": (
            str(Path(script).resolve().parent / "static")
            if get("server.enableStaticServing")
            else None
        ),
        "xsrf_cookie_same_site": same_site,
        # Only a real True, as Streamlit 1.68 reads it (#17886).
        "xsrf_cookie_partitioned": get("server.xsrfCookiePartitioned") is True,
        "secure_cookies": bool(get("server.sslCertFile")),
        "browser_url": f"{scheme}://{get('browser.serverAddress')}:{browser_port}{base}",
        "max_message_bytes": int(get("server.maxMessageSize") * 1e6),
        "max_widget_state_bytes": int(get("server.maxWidgetStateSize") * 1e6),
        # Streamlit pings every 30 s and waits as long for pongs, or as often
        # as `server.websocketPingInterval` says, and as long.
        "websocket_ping_interval_secs": int(ping_interval),
        "websocket_ping_timeout_secs": int(ping_interval),
        # permessage-deflate, as Uvicorn's `ws_per_message_deflate`: on by
        # default, and then not for a browser on the server's own machine,
        # which only an option that was set compresses for.
        "websocket_compression": bool(get("server.enableWebsocketCompression")),
        "websocket_compression_local": not _config.is_default(
            "server.enableWebsocketCompression"
        ),
        "script_health_check": bool(get("server.scriptHealthCheckEnabled")),
        # The agent API (Streamlit 1.67), whose routes answer either way.
        "agent_api": bool(get("server.enableAgentApi")),
        "trusted_user_headers": bool(get("server.trustedUserHeaders")),
        "host_allowed_origins": _host_allowed_origins(),
        # Streamlit's e2e tests close the socket from the browser.
        "debug_messages": bool(get("global.developmentMode") or get("global.e2eTest")),
        "metrics_user_attributes": [
            str(name) for name in get("server.unsafeMetricsUserAttributes") or []
        ],
        "forwarded_client_ip": False,
        # The sign-in pages and the gate (docs/specs/speci_issue_8518.md).
        "auth_pages": bool(
            get("blitnoi.auth.providers") or get("blitnoi.auth.required")
        ),
        "auth_required": bool(get("blitnoi.auth.required")),
        "auth_public_paths": [
            str(path) for path in get("blitnoi.auth.publicPaths") or []
        ],
        # The run metrics and the endpoint's token
        # (docs/specs/speci_issue_9159.md, FR-2, FR-25).
        **_observability.http_options(),
    }


def _headless() -> bool:
    """`server.headless`, whose default is Streamlit's: on Linux and BSD
    without a display."""
    headless = _config.get_option("server.headless")
    if headless is not None:
        return bool(headless)
    return (
        sys.platform.startswith(("linux", "freebsd", "openbsd", "netbsd"))
        and not os.getenv("DISPLAY")
        and not os.getenv("WAYLAND_DISPLAY")
    )


def _url(host: str) -> str:
    """Streamlit's `server_util.get_url`: the app's URL on `host`."""
    get = _config.get_option
    scheme = "https" if get("server.sslCertFile") else "http"
    port = (
        get("browser.serverPort")
        if _config.is_manually_set("browser.serverPort")
        else get("server.port")
    )
    base = (get("server.baseUrlPath") or "").strip("/")
    return f"{scheme}://{host.strip('/')}:{port}{f'/{base}' if base else ''}"


def _announce_when_listening(bind_address: str, port: int) -> None:
    """Once the server listens, prints its URLs and, unless headless, opens
    them in a browser, as Streamlit does."""
    get = _config.get_option
    # A browser cannot go to a wildcard address: Streamlit names it all the
    # same, and Blitnoï names the addresses it stands for (Blitnoï extension).
    browser_server_address = (
        get("browser.serverAddress")
        if _config.is_manually_set("browser.serverAddress")
        and get("browser.serverAddress") not in _WILDCARD_ADDRESSES
        else None
    )
    headless = _headless()

    def named_urls() -> list[tuple[str, str]]:
        if browser_server_address is not None:
            return [("URL", _url(browser_server_address))]
        if (
            _config.is_manually_set("server.address")
            and get("server.address") not in _WILDCARD_ADDRESSES
        ):
            return [("URL", _url(get("server.address")))]
        urls = [
            ("Local URL", _url("localhost")),
            ("Network URL", _url(_internal_ip())),
        ]
        if headless:
            external = _external_ip()
            if external is not None:
                urls.append(("External URL", _url(external)))
        return urls

    if browser_server_address is not None:
        browser_address = browser_server_address
    elif _config.is_manually_set("server.address"):
        address = get("server.address")
        browser_address = "localhost" if address in _WILDCARD_ADDRESSES else address
    else:
        browser_address = "localhost"
    host = "127.0.0.1" if bind_address in _WILDCARD_ADDRESSES else bind_address

    def announce() -> None:
        deadline = time.monotonic() + 30
        while True:
            try:
                with socket.create_connection((host, port), timeout=1):
                    break
            except OSError:
                if time.monotonic() > deadline:
                    return
                time.sleep(0.05)
        # A bundle's launcher opens the page itself, at the URL this line
        # gives, whatever the welcome message says or hides
        # (docs/specs/speci_issue_1370.md, FR-9).
        if os.environ.get(_BUNDLE_ENV):
            print(f"{_BUNDLE_URL_PREFIX}{_url(browser_address)}", flush=True)
        if not get("logger.hideWelcomeMessage"):
            lines = ["", "  You can now view your Blitnoï app in your browser.", ""]
            urls = named_urls()
            lines += [f"  {name}: {url}" for name, url in urls]
            if get("server.enableAgentApi"):
                # As Streamlit 1.69 (#18335): the schema, which tells how to
                # call the API, and the MCP server, at the first URL.
                base = f"{urls[0][1]}/_stcore/agent"
                lines += [
                    "",
                    f"  Agent API: {base}/openapi.json",
                    f"  MCP Server: {base}/mcp",
                ]
            print("\n".join([*lines, ""]), flush=True)
        # Where the metrics are served and where traces go
        # (docs/specs/speci_issue_9159.md, FR-24).
        _observability.announce(f"{_url(browser_address)}/_stcore/metrics")
        # As Streamlit 1.68 (#18019): the meta-skill an older Blitnoï put in
        # the home folder is brought up to date, unless headless.
        from blitnoi import _skills  # noqa: PLC0415 (only once started)

        # No terminal to run a command in for who opens a bundle.
        if not os.environ.get(_BUNDLE_ENV):
            _skills.print_recommendation()
        _skills.update_global_skills_in_background(headless=headless)
        if not headless:
            _open_browser(_url(browser_address))

    threading.Thread(target=announce, name="Announce", daemon=True).start()


# The manifest of the bundle the launcher runs, which it names in this
# variable, and the prefix of the line that tells it the page's URL.
_BUNDLE_ENV = "BLITNOI_BUNDLE"
_BUNDLE_URL_PREFIX = "BLITNOI-URL "


def _open_browser(url: str) -> None:
    """Opens `url` as Streamlit's `cli_util.open_browser` does."""
    if sys.platform.startswith("darwin"):
        command = "open"
    elif sys.platform.startswith("win"):
        command = None
    else:
        command = "xdg-open" if shutil.which("xdg-open") else None
    if command is None:
        webbrowser.open(url)
        return
    subprocess.Popen(  # noqa: S603
        [command, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )


def _hostname(url: str) -> str | None:
    """Streamlit's `url_util.get_hostname`."""
    return urlparse(url if "://" in url else f"http://{url}").hostname


_WILDCARD_ADDRESSES = frozenset({"0.0.0.0", "::"})  # noqa: S104

# Where Streamlit asks for the machine's address on the internet.
_CHECK_IP_URLS = ("http://checkip.amazonaws.com", "https://checkip.amazonaws.com")


def _external_ip() -> str | None:
    """The machine's address on the internet, as Streamlit's
    `net_util.get_external_ip` finds it: best effort, a second per try."""
    import ipaddress  # noqa: PLC0415 (only for a headless server)
    import urllib.request  # noqa: PLC0415

    for url in _CHECK_IP_URLS:
        try:
            with urllib.request.urlopen(url, timeout=1) as response:  # noqa: S310
                text: str = response.read().decode().strip()
        except (OSError, ValueError):
            continue
        try:
            ipaddress.ip_address(text)
        except ValueError:
            break
        return text
    print(
        "Did not auto detect external IP.\n"
        "Please go to https://docs.streamlit.io/ for debugging hints.",
        file=sys.stderr,
    )
    return None


def _internal_ip() -> str:
    """The machine's address on its network, as Streamlit finds it."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            sock.connect(("8.8.8.8", 1))
        except OSError:
            return "127.0.0.1"
        address: str = sock.getsockname()[0]
        return address
