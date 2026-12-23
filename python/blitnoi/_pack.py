# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""`blitnoi pack` (docs/specs/wasm_spike.md): an app as a folder any static
web server serves, where the app runs in the viewer's browser, with no
Python and no app server: the session frontend, the page shim and the
worker that holds Pyodide, the browser build of the native module, and
the app's files. The page speaks the session protocol to the worker.

    blitnoi pack app.py -o site/                     # Pyodide from its CDN
    blitnoi pack app.py -o site/ --vendor-pyodide    # packed with the page
    blitnoi pack src/app.py -o site/ --app-dir . --wheel mydb-*.whl \\
        --micropip plotly --component pkg.name=path/to/frontend/build

The browser wheel of blitnoi comes with the package (`_browser_assets/wheels/`,
which scripts/build-wasm-wheel.sh fills), or from `--wheel`. Pyodide comes
from its CDN as the page loads, or is packed with the page from the CDN
(`--vendor-pyodide`) or from a distribution on disk (`--pyodide`). The
custom components' folders are found by running the script once on the
host (`--discover`), or given by name.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

# The Pyodide release the browser wheel is built for, on its CDN, which the
# page loads from unless a distribution is packed with it.
PYODIDE_VERSION = "314.0.7"
PYODIDE_CDN = f"https://cdn.jsdelivr.net/pyodide/v{PYODIDE_VERSION}/full/"
# The packages of Pyodide's distribution the package needs, which the page
# loads before the wheels.
PACKAGES = (
    "protobuf",
    "numpy",
    "pandas",
    "pyarrow",
    "pillow",
    "altair",
    "orjson",
    "packaging",
    "typing-extensions",
)
# Where the app's files go in the browser, and the frontend's paths for the
# files of custom components, v1 and v2.
APP_ROOT = "/app"
COMPONENT_DIR = "component"
BIDI_COMPONENT_DIR = "_stcore/bidi-components"
_ASSETS = Path(__file__).resolve().parent / "_browser_assets"
# The runtime of Pyodide's distribution, besides its packages' wheels.
PYODIDE_RUNTIME = (
    "pyodide.mjs",
    "pyodide.asm.mjs",
    "pyodide.asm.wasm",
    "python_stdlib.zip",
    "pyodide-lock.json",
)
_SHIM_TAG = '<script src="./blitnoi-shim.js"></script>'
_IGNORED = shutil.ignore_patterns(
    "__pycache__", "*.pyc", ".git", "node_modules", ".venv"
)


@dataclass
class Options:
    """What goes in the folder besides the frontend and the app script."""

    # The browser wheels: blitnoi's, and the app's own native packages.
    wheels: list[Path]
    # The app's folder, packed whole; the script is under it. Without one,
    # the script alone.
    app_dir: Path | None = None
    # Pyodide packed with the page: a distribution on disk, or the runtime
    # and the packages the page needs, fetched from the CDN.
    pyodide: Path | None = None
    vendor_pyodide: bool = False
    # Pyodide's own packages to load, beyond those the package needs.
    packages: list[str] = field(default_factory=list)
    # Pure packages micropip installs from PyPI as the page loads, with and
    # without their dependencies.
    micropip: list[str] = field(default_factory=list)
    micropip_no_deps: list[str] = field(default_factory=list)
    # Folders under the app's, added to `sys.path`.
    sys_path: list[str] = field(default_factory=list)
    # A Python file run before the app's session starts.
    prelude: Path | None = None
    # The custom components' frontend folders, by the name the app declares.
    components: dict[str, Path] = field(default_factory=dict)
    bidi_components: dict[str, Path] = field(default_factory=dict)
    # Whether to run the script once on the host, first, to find them.
    discover: bool = False
    # Folders under the app's that the browser keeps between visits, in
    # IndexedDB; what the archive holds is their first state.
    persist: list[str] = field(default_factory=list)
    payload_cache_policy: str = "private"
    payload_cache_max_age_secs: int = 300
    local_media_max_bytes: int = 67108864


def pack(
    script: Path,
    output: Path,
    *,
    frontend_dir: Path,
    options: Options,
    force: bool = False,
) -> int:
    """Writes the app's folder at `output`; returns the number of files."""
    if options.payload_cache_policy not in {
        "private",
        "sensitive",
        "public",
        "private-fresh",
    }:
        raise ValueError(
            "blitnoi.protocol.cachePolicy must be private, sensitive, public or private-fresh"
        )
    if (
        not isinstance(options.payload_cache_max_age_secs, int)
        or isinstance(options.payload_cache_max_age_secs, bool)
        or not 0 <= options.payload_cache_max_age_secs <= 31536000
    ):
        raise ValueError(
            "blitnoi.protocol.cacheMaxAge must be between 0 and 31536000 seconds"
        )
    if (
        not isinstance(options.local_media_max_bytes, int)
        or isinstance(options.local_media_max_bytes, bool)
        or not 4096 <= options.local_media_max_bytes <= 1073741824
    ):
        raise ValueError(
            "blitnoi.protocol.localMediaMaxBytes must be between 4096 and 1073741824 bytes"
        )
    # The page speaks the session protocol over the worker's local channel,
    # which a session frontend built for it connects to.
    try:
        build = json.loads((frontend_dir / "BUILD.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(
            "blitnoi pack needs a source-built session frontend"
        ) from error
    if build.get("local_protocol") != 1:
        raise ValueError("rebuild the session frontend for the local protocol")
    if options.persist and options.app_dir is None:
        raise ValueError("--persist needs the app's folder (--app-dir)")
    for persisted in options.persist:
        if options.app_dir is not None and not (options.app_dir / persisted).is_dir():
            raise ValueError(
                f"--persist {persisted}: no such folder under {options.app_dir}"
            )
    wheels = list(options.wheels)
    if not any(wheel.name.startswith("blitnoi-") for wheel in wheels):
        packaged = packaged_wheel()
        if packaged is None:
            raise ValueError(
                "no browser wheel of blitnoi: build it with "
                "scripts/build-wasm-wheel.sh, or give it with --wheel"
            )
        wheels.insert(0, packaged)
    if output.exists():
        if not force:
            raise FileExistsError(f"{output} exists: --force replaces it")
        shutil.rmtree(output)
    shutil.copytree(frontend_dir, output)
    index = output / "index.html"
    html = index.read_text(encoding="utf-8")
    if "<head>" not in html:
        raise ValueError(f"{index} has no <head>")
    index.write_text(
        html.replace("<head>", "<head>\n    " + _SHIM_TAG, 1), encoding="utf-8"
    )
    shutil.copy(_ASSETS / "shim.js", output / "blitnoi-shim.js")
    shutil.copy(_ASSETS / "worker.js", output / "blitnoi-worker.js")
    shutil.copy(_ASSETS / "sw.js", output / "blitnoi-sw.js")
    (output / "wheels").mkdir()
    for wheel in wheels:
        shutil.copy(wheel, output / "wheels" / wheel.name)
    packages = [*PACKAGES, *options.packages]
    if options.micropip or options.micropip_no_deps:
        packages.append("micropip")
    packed = options.pyodide is not None or options.vendor_pyodide
    config: dict[str, object] = {
        "pyodide": "./pyodide/" if packed else PYODIDE_CDN,
        "packages": packages,
        "wheels": [f"./wheels/{wheel.name}" for wheel in wheels],
        "micropip": options.micropip,
        "micropip_no_deps": options.micropip_no_deps,
        "root": APP_ROOT,
        "sys_path": [f"{APP_ROOT}/{entry}" for entry in options.sys_path],
    }
    config["persist"] = list(options.persist)
    config["payload_cache_policy"] = options.payload_cache_policy
    config["payload_cache_max_age_secs"] = options.payload_cache_max_age_secs
    config["local_media_max_bytes"] = options.local_media_max_bytes
    if options.app_dir is None:
        (output / "app").mkdir()
        shutil.copy(script, output / "app" / script.name)
        files = {f"{APP_ROOT}/{script.name}": f"./app/{script.name}"}
        config["files"] = files
        config["script"] = f"{APP_ROOT}/{script.name}"
        # The script's own config, which `blitnoi run` would read.
        settings = script.resolve().parent / ".streamlit" / "config.toml"
        if settings.is_file():
            (output / "app" / ".streamlit").mkdir()
            shutil.copy(settings, output / "app" / ".streamlit" / "config.toml")
            files[f"{APP_ROOT}/.streamlit/config.toml"] = "./app/.streamlit/config.toml"
    else:
        app_dir = options.app_dir.resolve()
        relative = script.resolve().relative_to(app_dir)
        _zip_folder(app_dir, output / "app.zip")
        config["archive"] = "./app.zip"
        config["script"] = f"{APP_ROOT}/{relative.as_posix()}"
    if options.prelude is not None:
        shutil.copy(options.prelude, output / "blitnoi-prelude.py")
        config["prelude"] = "./blitnoi-prelude.py"
    components = dict(options.components)
    bidi_components = dict(options.bidi_components)
    if options.discover:
        found, bidi_found = discover_components(script, options)
        components = {**found, **components}
        bidi_components = {**bidi_found, **bidi_components}
    for name, folder in components.items():
        shutil.copytree(folder, output / COMPONENT_DIR / name, ignore=_IGNORED)
    for name, folder in bidi_components.items():
        shutil.copytree(folder, output / BIDI_COMPONENT_DIR / name, ignore=_IGNORED)
    if options.pyodide is not None:
        shutil.copytree(
            options.pyodide,
            output / "pyodide",
            ignore=shutil.ignore_patterns("*.d.ts", "*.html", "*.md", "package.json"),
        )
    elif options.vendor_pyodide:
        vendor_pyodide(output / "pyodide", packages)
    (output / "blitnoi-app.json").write_text(
        json.dumps(config, indent=1) + "\n", encoding="utf-8"
    )
    return sum(1 for path in output.rglob("*") if path.is_file())


def _zip_folder(folder: Path, archive: Path) -> None:
    """The folder's files, but caches and dependencies, as a zip file.
    Nothing in it is secret from the viewer: a `secrets.toml` stops the
    pack rather than go out."""
    skipped = {"__pycache__", ".git", "node_modules", ".venv", "target"}
    files = []
    for path in sorted(folder.rglob("*")):
        relative = path.relative_to(folder)
        if any(part in skipped for part in relative.parts):
            continue
        if path.is_file() and path.suffix not in {".pyc", ".lock"}:
            files.append((path, relative))
    secrets = [
        relative.as_posix() for _, relative in files if relative.name == "secrets.toml"
    ]
    if secrets:
        raise ValueError(
            "the folder holds secrets, which everyone who opens the page could "
            "read: move them out of the app's folder first: " + ", ".join(secrets)
        )
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zipped:
        for path, relative in files:
            zipped.write(path, relative.as_posix())


def packaged_wheel() -> Path | None:
    """The browser wheel of blitnoi that came with the package, if any."""
    found = sorted((_ASSETS / "wheels").glob("blitnoi-*wasm32.whl"))
    return found[-1] if found else None


def vendor_pyodide(folder: Path, packages: list[str]) -> None:
    """Writes at `folder` what the page loads of Pyodide's distribution:
    its runtime, and the wheels of `packages` and of what they depend on,
    fetched from the CDN once and kept in the user's cache."""
    folder.mkdir(parents=True)
    for name in PYODIDE_RUNTIME:
        shutil.copy(_cached_pyodide_file(name), folder / name)
    lock = json.loads((folder / "pyodide-lock.json").read_text(encoding="utf-8"))[
        "packages"
    ]
    wanted = list(packages)
    seen: set[str] = set()
    while wanted:
        name = wanted.pop()
        key = name.lower().replace("_", "-")
        if key in seen:
            continue
        seen.add(key)
        entry = lock.get(key)
        if entry is None:
            raise ValueError(f"Pyodide {PYODIDE_VERSION} has no package {name!r}")
        file_name = entry["file_name"]
        shutil.copy(
            _cached_pyodide_file(file_name, entry.get("sha256")), folder / file_name
        )
        wanted.extend(entry.get("depends", []))


def _cached_pyodide_file(name: str, sha256: str | None = None) -> Path:
    """A file of Pyodide's distribution, from the CDN the first time, and
    checked against `sha256`, which pyodide-lock.json gives of a package."""
    if not name or Path(name).name != name:
        raise ValueError(f"{name!r} is not the name of a file of Pyodide")
    cache = (
        Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
        / "blitnoi"
        / "pyodide"
        / PYODIDE_VERSION
    )
    path = cache / name
    if path.is_file() and (sha256 is None or _sha256(path) == sha256):
        return path
    cache.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(path.suffix + ".part")
    with (
        urllib.request.urlopen(PYODIDE_CDN + name, timeout=60) as response,  # noqa: S310
        partial.open("wb") as out,
    ):
        shutil.copyfileobj(response, out)
    if sha256 is not None and _sha256(partial) != sha256:
        partial.unlink()
        raise ValueError(f"{PYODIDE_CDN + name} does not have the SHA-256 it should")
    partial.replace(path)
    return path


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


# What a run of the script on the host prints, once it has registered its
# components: their frontend folders, v1 and v2, by name.
_DISCOVER = """\
import json, os, sys
os.environ["BLITNOI_BROWSER"] = "1"
options = json.loads(sys.argv[1])
os.chdir(options["cwd"])
sys.path[:0] = options["sys_path"]
if options["prelude"]:
    exec(compile(open(options["prelude"]).read(), options["prelude"], "exec"), {"__name__": "blitnoi_prelude"})
from blitnoi import _browser
from blitnoi.components._registry import registry
from blitnoi.components.v2.component_manager import get_bidi_component_manager
from blitnoi.proto.BackMsg_pb2 import BackMsg
session = _browser.start(options["script"], lambda data: None)
# One run, as the page's first rerun asks for it, with no page to send to.
session._handle_back(BackMsg(rerun_script={}).SerializeToString())
found = {
    "components": {c.name: c.abspath for c in registry.get_components() if c.abspath},
    "bidi_components": {
        name: str(path) for name, path in get_bidi_component_manager()._asset_roots.items()
    },
}
print("BLITNOI-COMPONENTS " + json.dumps(found))
"""


def discover_components(
    script: Path, options: Options
) -> tuple[dict[str, Path], dict[str, Path]]:
    """The custom components the script registers as it runs once on the
    host, with the browser build's names in place of the server's, as the
    page will run it: their frontend folders, v1 and v2, by name. The
    script runs with the host's packages: what it imports must be there."""
    app_dir = script.parent if options.app_dir is None else options.app_dir.resolve()
    arguments = {
        "script": str(script.resolve()),
        "cwd": str(app_dir),
        "sys_path": [str(app_dir / entry) for entry in options.sys_path],
        "prelude": None if options.prelude is None else str(options.prelude.resolve()),
    }
    run = subprocess.run(  # noqa: S603
        [sys.executable, "-c", _DISCOVER, json.dumps(arguments)],
        capture_output=True,
        text=True,
        check=False,
    )
    line = next(
        (
            line
            for line in run.stdout.splitlines()
            if line.startswith("BLITNOI-COMPONENTS ")
        ),
        None,
    )
    if line is None:
        raise ValueError(
            "the script did not run on the host, which --discover needs:\n"
            + (run.stderr.strip() or run.stdout.strip())[-2000:]
        )
    found = json.loads(line.removeprefix("BLITNOI-COMPONENTS "))
    return (
        {name: Path(folder) for name, folder in found["components"].items()},
        {name: Path(folder) for name, folder in found["bidi_components"].items()},
    )
