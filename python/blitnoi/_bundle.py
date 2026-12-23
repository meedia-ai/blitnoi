# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""`blitnoi bundle` (docs/specs/speci_issue_1370.md): the app as a folder, or
a single file, that runs it on a machine with nothing installed: a
launcher of Blitnoï's own, a standalone Python from python-build-standalone,
Blitnoï, the app's packages, and the app's files.

    blitnoi bundle app.py -o dist/myapp --wheel dist/blitnoi-*.whl
    blitnoi bundle src/app.py -o dist/myapp --app-dir . -r requirements.txt
    blitnoi bundle app.py -o dist/myapp-win --target x86_64-pc-windows-msvc
    blitnoi bundle app.py -o dist/myapp --onefile

Only wheels go in, for the target's platform and Python: the resolver is
uv when it is on PATH, else pip; the wheels themselves are chosen by their
tags, fetched once into the user's cache and checked against their SHA-256.
Nothing of the build machine's site-packages is copied. `bundle.json`
records everything that went in, and `--lock bundle.json` rebuilds the same
Python and the same packages from it.
"""

from __future__ import annotations

import hashlib
import json
import os
import posixpath
import re
import shutil
import stat
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

# The python-build-standalone release the bundles are built with, and where
# its archives are (FR-5); `--python-build` takes another.
PYTHON_BUILD = "20260924"
PYTHON_RELEASES = (
    "https://github.com/astral-sh/python-build-standalone/releases/download"
)
DEFAULT_INDEX = "https://pypi.org/simple"
# Blitnoï's `fast` extra, which a bundle takes where it builds.
ORJSON = "orjson>=3.10"
MANIFEST = "bundle.json"
MANIFEST_FORMAT = 1

_ASSETS = Path(__file__).resolve().parent / "_bundle_assets"
# What `--window` adds beside the launcher on Windows: the WebView2 loader
# it links; and the window's icon, as RGBA pixels.
WEBVIEW2_LOADER = "WebView2Loader.dll"
WINDOW_ICON = "window-icon.rgba"
WINDOW_ICON_SIDE = 64
# Blitnoï's icon (scripts/render-icons.py), which a bundle takes when `--icon`
# names none: a PNG of 256 pixels, and the window's RGBA pixels.
_DEFAULT_ICONS = Path(__file__).resolve().parent / "_icons"
DEFAULT_ICON = _DEFAULT_ICONS / "app-256.png"
DEFAULT_WINDOW_ICON = _DEFAULT_ICONS / f"window-{WINDOW_ICON_SIDE}.rgba"

# The config options the launcher gives `blitnoi run`, but those the app's
# own config.toml sets (FR-9, FR-11, FR-22): a free port of the loopback
# interface, no browser the server opens, since the launcher does, and a
# server that stops 30 seconds after the last session, which ends as its
# browser goes, so that the idle timer alone decides (Q5). `{data}` is the
# user's data directory for the bundle, `{data_url}` the same as a file://
# URL.
LAUNCHER_OPTIONS = {
    "server.headless": "true",
    "server.address": "127.0.0.1",
    "server.port": "0",
    "browser.gatherUsageStats": "false",
    "blitnoi.server.exitWhenIdle": "30",
    "blitnoi.sessions.disconnectedTtl": "0",
    "blitnoi.uploads.directory": "{data}/uploads",
    "blitnoi.cache.persistDir": "{data}/cache",
    "blitnoi.sessions.storeUrl": "{data_url}/sessions",
}
# The folders of the data directory the launcher makes before the server
# starts: a file:// store needs its directory.
LAUNCHER_FOLDERS = ["uploads", "cache", "sessions"]
# Options that another option also sets, which then keeps the launcher's
# out: Streamlit's name of the session's time to live.
_ALSO_SET_BY = {
    "blitnoi.sessions.disconnectedTtl": ("server.disconnectedSessionTTL",),
}

# What the app's folder never brings: caches, dependencies, the user store
# of sign-in providers, and version control.
_SKIPPED_DIRS = frozenset(
    {
        "__pycache__",
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        ".venv",
        "venv",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".blitnoi",
        "target",
    }
)
_SKIPPED_SUFFIXES = frozenset({".pyc", ".pyo"})
# The license files of a package's dist-info, by the start of their names
# (FR-19), as scripts/generate-third-party-licenses.py finds a crate's.
_LICENSE_NAMES = ("LICENSE", "LICENCE", "COPYING", "NOTICE", "AUTHORS", "UNLICENSE")


class BundleError(ValueError):
    """A bundle that cannot be built: exit code 1 (FR-2)."""


class UsageError(BundleError):
    """Arguments that cannot make a bundle: exit code 2 (FR-2)."""


@dataclass(frozen=True)
class Target:
    """A platform to bundle for (FR-15)."""

    triple: str
    windows: bool
    # uv's name for it, with the oldest glibc the wheels may ask for.
    uv_platform: str
    # pip's platform tags, the best first.
    platforms: tuple[str, ...]

    @property
    def exe_suffix(self) -> str:
        return ".exe" if self.windows else ""


# Linux bundles run where glibc is 2.34 or later: Blitnoï's wheels are
# manylinux_2_34, and python-build-standalone asks for 2.17.
_MANYLINUX = (
    *(f"manylinux_2_{minor}_x86_64" for minor in range(34, 16, -1)),
    "manylinux2014_x86_64",
    "manylinux2010_x86_64",
    "manylinux1_x86_64",
)
TARGETS = {
    "x86_64-unknown-linux-gnu": Target(
        "x86_64-unknown-linux-gnu", False, "x86_64-manylinux_2_34", _MANYLINUX
    ),
    # The launcher is built with MinGW-w64 from Linux: an executable as any
    # other, for Python's MSVC build.
    "x86_64-pc-windows-msvc": Target(
        "x86_64-pc-windows-msvc", True, "x86_64-pc-windows-msvc", ("win_amd64",)
    ),
}


def host_target() -> str:
    """The build machine's triple."""
    machine = os.uname().machine if hasattr(os, "uname") else "AMD64"
    if sys.platform.startswith("linux") and machine == "x86_64":
        return "x86_64-unknown-linux-gnu"
    if sys.platform == "win32" and machine.upper() in {"AMD64", "X86_64"}:
        return "x86_64-pc-windows-msvc"
    return f"{machine}-{sys.platform}"


@dataclass(frozen=True)
class PythonVersion:
    """`3.13`, or `3.14t` for the free-threaded build."""

    major: int
    minor: int
    freethreaded: bool = False

    @classmethod
    def parse(cls, text: str) -> PythonVersion:
        found = re.fullmatch(r"(\d+)\.(\d+)(t?)", text.strip())
        if found is None:
            raise UsageError(f"--python {text}: expected a version as 3.13 or 3.14t")
        return cls(int(found[1]), int(found[2]), bool(found[3]))

    @classmethod
    def host(cls) -> PythonVersion:
        return cls(
            sys.version_info.major,
            sys.version_info.minor,
            bool(sysconfig.get_config_var("Py_GIL_DISABLED")),
        )

    def __str__(self) -> str:
        return f"{self.major}.{self.minor}{'t' if self.freethreaded else ''}"

    @property
    def interpreter(self) -> str:
        return f"cp{self.major}{self.minor}"

    @property
    def abi(self) -> str:
        return self.interpreter + ("t" if self.freethreaded else "")


@dataclass
class Options:
    """What goes in the bundle besides the app's script (FR-1)."""

    output: Path
    app_dir: Path | None = None
    name: str | None = None
    icon: Path | None = None
    requirements: list[Path] = field(default_factory=list)
    packages: list[str] = field(default_factory=list)
    wheels: list[Path] = field(default_factory=list)
    index_url: str | None = None
    extra_index_urls: list[str] = field(default_factory=list)
    find_links: list[Path] = field(default_factory=list)
    python: str | None = None
    python_dist: Path | None = None
    python_build: str = PYTHON_BUILD
    target: str | None = None
    onefile: bool = False
    window: bool = False
    lock: Path | None = None
    slim: bool = False
    keep_pip: bool = False
    include_secrets: bool = False
    launcher: Path | None = None
    force: bool = False
    # The command line, for the manifest (FR-13).
    command: list[str] = field(default_factory=list)


@dataclass
class Report:
    """What the command prints once the bundle is written (FR-20)."""

    output: Path
    target: str
    files: int
    size: int
    onefile_size: int | None
    largest: list[tuple[str, int]]
    resolver: str
    warnings: list[str]


@dataclass
class Wheel:
    """A wheel that goes in, from the cache."""

    name: str
    version: str
    file: str
    sha256: str
    url: str | None
    path: Path


# The build.


def bundle(script: Path, options: Options) -> Report:
    """Writes the bundle; returns what to report. Nothing is left at the
    output when the build fails (FR-2)."""
    started = time.time()
    lock = _read_lock(options.lock) if options.lock is not None else None
    triple = options.target or (lock["target"] if lock else host_target())
    if triple not in TARGETS:
        raise UsageError(
            f"--target {triple}: not a target Blitnoï bundles for; the targets "
            f"are {', '.join(TARGETS)}"
        )
    target = TARGETS[triple]
    if lock is not None:
        version = PythonVersion.parse(lock["python"]["series"])
        if options.python and PythonVersion.parse(options.python) != version:
            raise UsageError(
                f"--python {options.python}: the lock is for Python {version}"
            )
        if options.target and options.target != lock["target"]:
            raise UsageError(
                f"--target {options.target}: the lock is for {lock['target']}"
            )
    else:
        version = (
            PythonVersion.parse(options.python)
            if options.python
            else PythonVersion.host()
        )
    name = options.name or (
        lock["name"] if lock else _default_name(script, options.app_dir)
    )
    if not name.strip() or any(c in name for c in '/\\:*?"<>|'):
        raise UsageError(f"--name {name!r}: not a file name")
    if name.lower() in _RESERVED_NAMES:
        raise UsageError(
            f"the bundle's folder has a {name} of its own: give the launcher "
            "another name with --name"
        )
    launcher, outer = _launchers(target, options.launcher, options.window)
    icon = (
        _icon_png(options.icon)
        if options.icon is not None
        else DEFAULT_ICON.read_bytes()
    )
    app_dir, relative_script = _app_folder(script, options.app_dir)
    warnings: list[str] = []
    _check_secrets(script, app_dir, options.include_secrets, warnings)
    output = options.output
    if options.onefile and target.windows and output.suffix.lower() != ".exe":
        output = output.with_name(output.name + ".exe")
    if output.exists() and not options.force:
        raise BundleError(f"{output} exists: --force replaces it")
    output.parent.mkdir(parents=True, exist_ok=True)
    staging = output.parent / f".{output.name}.blitnoi-{os.getpid()}"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir()
    try:
        layout = _Layout(staging, target, version)
        python = _install_python(layout, version, triple, options, lock)
        if lock is not None:
            wheels, resolver = _locked_wheels(lock), "lock"
        else:
            wheels, resolver = _resolve(target, version, options)
        _check_blitnoi(wheels, target, version)
        for wheel in wheels:
            _install_wheel(wheel.path, layout.site_packages, target)
        if not options.keep_pip:
            _remove_pip(layout)
        app_files = _copy_app(script, app_dir, relative_script, staging / "app")
        if options.slim:
            _slim(layout, app_files, staging / "app", options)
        _write_licenses(layout, staging / "licenses")
        flags, environment = _launcher_options(staging / "app")
        executable = f"{name}{target.exe_suffix}"
        window = None
        if options.window:
            window = {"title": name}
            shutil.copyfile(
                launcher.with_name(WEBVIEW2_LOADER), staging / WEBVIEW2_LOADER
            )
            (staging / "licenses" / "webview2").mkdir()
            shutil.copyfile(
                launcher.with_name("WebView2-LICENSE.txt"),
                staging / "licenses" / "webview2" / "LICENSE.txt",
            )
            (staging / WINDOW_ICON).write_bytes(
                _icon_pixels(options.icon, WINDOW_ICON_SIDE)
                if options.icon is not None
                else DEFAULT_WINDOW_ICON.read_bytes()
            )
            window |= {"icon": WINDOW_ICON, "icon_side": WINDOW_ICON_SIDE}
        if not target.windows:
            # For desktop entries and installers: a Linux executable has
            # no icon of its own.
            (staging / "icon.png").write_bytes(icon)
        manifest = _manifest(
            name=name,
            target=target,
            version=version,
            python=python,
            wheels=wheels,
            resolver=resolver,
            layout=layout,
            script=relative_script,
            app_files=app_files,
            flags=flags,
            environment=environment,
            executable=executable,
            window=window,
            launcher=launcher,
            bundle_options=options,
            started=started,
        )
        manifest_bytes = (
            json.dumps(manifest, indent=1, sort_keys=False) + "\n"
        ).encode()
        (staging / MANIFEST).write_bytes(manifest_bytes)
        launcher_path = staging / executable
        launcher_path.write_bytes(_with_icon(launcher, icon, target))
        launcher_path.chmod(0o755)
        _set_times(staging, started)
        files, size, largest = _measure(staging, layout)
        onefile_size = None
        if options.onefile:
            _write_onefile(
                staging,
                _with_icon(outer, icon, target),
                output,
                manifest_bytes,
                target,
                started,
            )
            shutil.rmtree(staging)
            onefile_size = output.stat().st_size
        else:
            if output.is_dir():
                shutil.rmtree(output)
            elif output.exists():
                output.unlink()
            staging.rename(output)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    if triple != host_target():
        warnings.append(
            f"The bundle is for {triple}: it cannot be tried on this machine."
        )
    return Report(
        output=output,
        target=triple,
        files=files,
        size=size,
        onefile_size=onefile_size,
        largest=largest,
        resolver=resolver,
        warnings=warnings,
    )


# What the bundle's folder holds besides the launcher, which cannot take
# one of these names.
_RESERVED_NAMES = frozenset(
    {"app", "python", "licenses", MANIFEST, "bundle.log", "icon.png"}
)


def _default_name(script: Path, app_dir: Path | None) -> str:
    """The script's stem, or, when it is a name the folder already has, as
    `app.py`'s, the name of the app's folder."""
    if script.stem.lower() not in _RESERVED_NAMES:
        return script.stem
    return (app_dir or script.parent).resolve().name


class _Layout:
    """Where things are in the bundle's folder, for a target and a Python."""

    def __init__(self, root: Path, target: Target, version: PythonVersion) -> None:
        self.root = root
        self.python = root / "python"
        if target.windows:
            self.executable = "python/python.exe"
            self.stdlib = self.python / "Lib"
        else:
            self.executable = "python/bin/python3"
            self.stdlib = (
                self.python
                / "lib"
                / f"python{version.major}.{version.minor}{'t' if version.freethreaded else ''}"
            )
        self.site_packages = self.stdlib / "site-packages"


def _launchers(target: Target, given: Path | None, window: bool) -> tuple[Path, Path]:
    """The launcher that goes in the folder, and the one a single file
    starts with, which unpacks the folder and, for a window, hands over to
    the folder's (FR-8, FR-17, FR-18): `--launcher`, else those Blitnoï's
    wheel carries, which scripts/build-launcher.sh puts in
    `_bundle_assets/launch/<triple>/`."""
    folder = _ASSETS / "launch" / target.triple
    browser = folder / f"blitnoi-launch{target.exe_suffix}"
    if window and not target.windows:
        raise UsageError(
            "--window is offered for Windows only: on Linux, the launcher would "
            "need WebKitGTK to start at all, and could not fall back to the browser"
        )
    wanted = folder / "blitnoi-launch-window.exe" if window else browser
    if given is not None:
        if not given.is_file():
            raise UsageError(f"--launcher {given}: not a file")
        wanted = given
        if not window:
            browser = given
    for path in [wanted, browser] + (
        [wanted.with_name(WEBVIEW2_LOADER)] if window else []
    ):
        if not path.is_file():
            offered = [
                triple
                for triple, t in TARGETS.items()
                if (
                    _ASSETS / "launch" / triple / f"blitnoi-launch{t.exe_suffix}"
                ).is_file()
            ]
            raise BundleError(
                f"no {path.name} for {target.triple} comes with this Blitnoï"
                + (f" (it has launchers for {', '.join(offered)})" if offered else "")
                + ": give one with --launcher, or build it with scripts/build-launcher.sh"
            )
    return wanted, browser


def _app_folder(script: Path, app_dir: Path | None) -> tuple[Path | None, str]:
    """The app's folder, if any, and the script's path under `app/`."""
    if not script.is_file():
        raise UsageError(f"{script} is not a file")
    if app_dir is None:
        return None, script.name
    if not app_dir.is_dir():
        raise UsageError(f"--app-dir {app_dir}: not a folder")
    folder = app_dir.resolve()
    try:
        relative = script.resolve().relative_to(folder)
    except ValueError:
        raise UsageError(
            f"--app-dir {app_dir}: the script {script} is not in it"
        ) from None
    for path in _app_paths(folder):
        if path.name == "pyvenv.cfg":
            raise BundleError(
                f"--app-dir {app_dir} holds a virtual environment "
                f"({path.relative_to(folder).as_posix()}), which a bundle never "
                "copies: its packages come from --requirements"
            )
    return folder, relative.as_posix()


def _app_paths(folder: Path) -> list[Path]:
    """The files of the app's folder that go in, sorted."""
    found = []
    for directory, dirs, files in os.walk(folder):
        dirs[:] = sorted(d for d in dirs if d not in _SKIPPED_DIRS)
        for name in sorted(files):
            path = Path(directory) / name
            if path.suffix not in _SKIPPED_SUFFIXES:
                found.append(path)
    return found


def _check_secrets(
    script: Path, app_dir: Path | None, include: bool, warnings: list[str]
) -> None:
    """A secrets.toml stops the build, as `blitnoi pack` does: a bundle is
    copied around, and a secret in it is public (FR-3)."""
    if app_dir is not None:
        found = [p for p in _app_paths(app_dir) if p.name == "secrets.toml"]
    else:
        candidate = script.resolve().parent / ".streamlit" / "secrets.toml"
        found = [candidate] if candidate.is_file() else []
    if not found:
        return
    names = ", ".join(str(path) for path in found)
    if not include:
        raise BundleError(
            f"the app's folder holds secrets, which everyone who gets the bundle "
            f"could read: {names}; --include-secrets bundles them all the same"
        )
    warnings.append(
        f"The bundle includes secrets that anyone who gets it can read: {names}"
    )


# Python (FR-5).


def _cache_dir(*parts: str) -> Path:
    """A folder of Blitnoï's in the user's cache, as `blitnoi pack` keeps
    Pyodide."""
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    folder = base.joinpath("blitnoi", "bundle", *parts)
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _download(url: str, destination: Path, sha256: str | None = None) -> None:
    """Fetches `url` to `destination`, checked against `sha256`, through a
    partial file: an interrupted download leaves nothing."""
    partial = destination.with_name(destination.name + f".part-{os.getpid()}")
    print(f"Downloading {url}", file=sys.stderr, flush=True)  # noqa: T201 (blitnoi bundle's progress)
    # The URL is the lock's, python-build-standalone's or the index's the
    # user names, and the file is checked against its SHA-256 when one is
    # known.
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "blitnoi-bundle"})  # noqa: S310
        with (
            urllib.request.urlopen(request, timeout=60) as response,  # noqa: S310
            partial.open("wb") as out,
        ):
            shutil.copyfileobj(response, out, 1 << 20)
    except OSError as error:  # urllib's URLError too
        partial.unlink(missing_ok=True)
        raise BundleError(f"cannot download {url}: {error}") from None
    if sha256 is not None and _sha256(partial) != sha256:
        partial.unlink(missing_ok=True)
        raise BundleError(f"{url} does not have the SHA-256 it should, {sha256}")
    partial.replace(destination)


def _check_members(archive: Path, members: list[tarfile.TarInfo]) -> None:
    """Refuses what the "data" extraction filter refuses and a Python
    without it would extract: a name that leaves the folder, a link whose
    target does, and a device or a pipe."""

    def leaves(name: str) -> bool:
        path = posixpath.normpath(name)
        return path == ".." or path.startswith(("/", "../"))

    for member in members:
        target = member.linkname
        if member.issym():
            target = posixpath.join(posixpath.dirname(member.name), member.linkname)
        if (
            leaves(member.name)
            or ((member.issym() or member.islnk()) and leaves(target))
            or not (
                member.isfile() or member.isdir() or member.issym() or member.islnk()
            )
        ):
            raise BundleError(
                f"{archive} has a member it cannot extract: {member.name}"
            )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _release_sums(build: str) -> dict[str, str]:
    """The SHA-256 of each archive of a python-build-standalone release,
    from its SHA256SUMS, cached."""
    path = _cache_dir("python") / f"SHA256SUMS-{build}"
    if not path.is_file():
        _download(f"{PYTHON_RELEASES}/{build}/SHA256SUMS", path)
    sums = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        digest, _, name = line.strip().partition(" ")
        if name:
            sums[name.strip().lstrip("*")] = digest
    return sums


def _python_archive(
    version: PythonVersion, build: str, triple: str
) -> tuple[Path, str, str, str]:
    """The archive of the release for the version and target: its path in
    the cache, its name, its URL and its full version."""
    sums = _release_sums(build)
    flavor = "freethreaded-" if version.freethreaded else ""
    pattern = re.compile(
        rf"cpython-({version.major}\.{version.minor}\.\d+)\+{re.escape(build)}-"
        rf"{re.escape(triple)}-{flavor}install_only_stripped\.tar\.gz"
    )
    found = [(m[1], name) for name in sums if (m := pattern.fullmatch(name))]
    if not found:
        raise BundleError(
            f"python-build-standalone {build} has no Python {version} for {triple}"
        )
    full, name = found[0]
    path = _cache_dir("python") / name
    url = f"{PYTHON_RELEASES}/{build}/{urllib.parse.quote(name)}"
    if not path.is_file() or _sha256(path) != sums[name]:
        _download(url, path, sums[name])
    return path, name, url, full


def _install_python(
    layout: _Layout,
    version: PythonVersion,
    triple: str,
    options: Options,
    lock: dict[str, Any] | None,
) -> dict[str, Any]:
    """Unpacks the standalone Python into `python/`, without what an app
    never uses (FR-7); returns what the manifest says of it."""
    if options.python_dist is not None:
        archive, url = options.python_dist, None
        name = archive.name
        found = re.match(r"cpython-(\d+\.\d+\.\d+)\+(\d+)-", name)
        full, build = (found[1], found[2]) if found else ("", "")
        if found and not full.startswith(f"{version.major}.{version.minor}."):
            raise UsageError(f"--python-dist {archive}: Python {full}, not {version}")
    elif lock is not None:
        entry = lock["python"]
        name, url, full, build = (
            entry["archive"],
            entry["url"],
            entry["version"],
            entry["build"],
        )
        archive = _cache_dir("python") / name
        if not archive.is_file() or _sha256(archive) != entry["sha256"]:
            _download(url, archive, entry["sha256"])
    else:
        build = options.python_build
        archive, name, url, full = _python_archive(version, build, triple)
    digest = _sha256(archive)
    if lock is not None and digest != lock["python"]["sha256"]:
        raise BundleError(f"{archive} is not the archive the lock names")
    with tarfile.open(archive) as tar:
        members = tar.getmembers()
        if not all(m.name == "python" or m.name.startswith("python/") for m in members):
            raise BundleError(
                f"{archive} is not an install_only archive of python-build-standalone"
            )
        if hasattr(tarfile, "data_filter"):
            tar.extractall(layout.root, filter="data")
        else:  # Python < 3.11.4, which has no extraction filter.
            _check_members(archive, members)
            tar.extractall(layout.root)  # noqa: S202 (checked just above)
    if not (layout.root / layout.executable).exists():
        raise BundleError(f"{archive} has no {layout.executable}")
    for removed in ("test", "idlelib", "turtledemo", "__phello__"):
        shutil.rmtree(layout.stdlib / removed, ignore_errors=True)
    for cache in sorted(layout.python.rglob("__pycache__"), reverse=True):
        shutil.rmtree(cache, ignore_errors=True)
    layout.site_packages.mkdir(parents=True, exist_ok=True)
    return {
        "version": full,
        "series": str(version),
        "build": build,
        "archive": name,
        "url": url,
        "sha256": digest,
        "executable": layout.executable,
    }


def _remove_pip(layout: _Layout) -> None:
    """pip and ensurepip, and pip's commands: a bundle installs nothing."""
    shutil.rmtree(layout.stdlib / "ensurepip", ignore_errors=True)
    for path in list(layout.site_packages.glob("pip")) + list(
        layout.site_packages.glob("pip-*.dist-info")
    ):
        shutil.rmtree(path, ignore_errors=True)
    for scripts in (layout.python / "bin", layout.python / "Scripts"):
        for path in scripts.glob("pip*"):
            path.unlink(missing_ok=True)


# The packages (FR-6).


def _tags(target: Target, version: PythonVersion) -> dict[Any, int]:
    """The wheel tags the target's Python takes, by rank, the best first."""
    from packaging import tags  # noqa: PLC0415

    python = (version.major, version.minor)
    abis = [version.abi]
    supported = list(tags.cpython_tags(python, abis, list(target.platforms)))
    if not version.freethreaded:
        # abi3 wheels of older versions, which cpython_tags leaves out once
        # it is given the ABIs.
        supported += [
            tags.Tag(f"cp{version.major}{minor}", "abi3", platform)
            for minor in range(version.minor, 1, -1)
            for platform in target.platforms
        ]
    supported += list(
        tags.compatible_tags(python, version.interpreter, list(target.platforms))
    )
    ranks: dict[Any, int] = {}
    for tag in supported:
        ranks.setdefault(tag, len(ranks))
    return ranks


def _wheel_rank(filename: str, ranks: dict[Any, int]) -> int | None:
    from packaging.utils import (  # noqa: PLC0415
        InvalidWheelFilename,
        parse_wheel_filename,
    )

    try:
        _, _, _, tags = parse_wheel_filename(filename)
    except InvalidWheelFilename:
        return None
    found = [ranks[tag] for tag in tags if tag in ranks]
    return min(found) if found else None


def _wheel_identity(filename: str) -> tuple[str, str]:
    from packaging.utils import parse_wheel_filename  # noqa: PLC0415

    name, version, _, _ = parse_wheel_filename(filename)
    return str(name), str(version)


def _find_uv() -> str | None:
    return shutil.which("uv")


def _local_wheels(
    options: Options, ranks: dict[Any, int], target: Target, version: PythonVersion
) -> list[Wheel]:
    """The wheels given with --wheel, in the cache, each for the target."""
    wheels = []
    for path in options.wheels:
        if not path.is_file():
            raise UsageError(f"--wheel {path}: not a file")
        if _wheel_rank(path.name, ranks) is None:
            raise BundleError(
                f"--wheel {path.name} is not a wheel for {target.triple} and Python "
                f"{version}"
            )
        wheels.append(_keep(path))
    return wheels


def _declared_requirements(wheel: Path) -> list[str]:
    """What a wheel requires, but its extras', from its METADATA."""
    from packaging.requirements import Requirement  # noqa: PLC0415

    with zipfile.ZipFile(wheel) as archive:
        metadata = next(
            name
            for name in archive.namelist()
            if name.count("/") == 1 and name.endswith(".dist-info/METADATA")
        )
        text = archive.read(metadata).decode("utf-8", errors="replace")
    found = []
    for line in text.split("\n\n", 1)[0].splitlines():
        if line.startswith("Requires-Dist:"):
            requirement = Requirement(line.removeprefix("Requires-Dist:").strip())
            if requirement.marker is None or "extra" not in str(requirement.marker):
                found.append(str(requirement))
    return found


def _requirements_input(
    options: Options,
    local: list[Wheel],
    version: PythonVersion,
    work: Path,
    *,
    by_path: bool,
) -> Path:
    """The requirements to resolve, as a requirements file: Blitnoï by
    version unless a wheel given is Blitnoï, the app's, and the given
    wheels, by path for pip, by what they require for uv, which would
    otherwise judge their tags for the GIL's build of the Python. And
    orjson, Blitnoï's `fast` extra, but for a free-threaded Python, which
    it refuses to build for."""
    from blitnoi import _blitnoi  # noqa: PLC0415

    lines = []
    for wheel in local:
        if by_path:
            lines.append(f"{wheel.name} @ {wheel.path.resolve().as_uri()}")
        else:
            lines += _declared_requirements(wheel.path)
    if not any(wheel.name == "blitnoi" for wheel in local):
        lines.append(f"blitnoi=={_blitnoi.__version__}")
    if not version.freethreaded:
        lines.append(ORJSON)
    lines += options.packages
    for requirements in options.requirements:
        if not requirements.is_file():
            raise UsageError(f"--requirements {requirements}: not a file")
        lines.append(f"-r {requirements.resolve()}")
    path = work / "requirements.in"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _index_urls(options: Options) -> list[str]:
    return [options.index_url or DEFAULT_INDEX, *options.extra_index_urls]


def _resolve(
    target: Target, version: PythonVersion, options: Options
) -> tuple[list[Wheel], str]:
    """The wheels of Blitnoï, its dependencies and the app's requirements
    for the target, in the cache: resolved by uv, else by pip."""
    from packaging.utils import canonicalize_name  # noqa: PLC0415

    ranks = _tags(target, version)
    local = _local_wheels(options, ranks, target, version)
    names = {canonicalize_name(wheel.name) for wheel in local}
    with tempfile.TemporaryDirectory(prefix="blitnoi-bundle-") as work_dir:
        work = Path(work_dir)
        uv = _find_uv()
        if uv is not None:
            requirements = _requirements_input(
                options, local, version, work, by_path=False
            )
            links = work / "links"
            links.mkdir()
            for wheel in local:
                shutil.copyfile(wheel.path, links / wheel.file)
            pins = _uv_compile(uv, requirements, target, version, options, links, work)
            resolver = _tool_version([uv, "--version"]) or "uv"
            wheels = local + [
                _fetch_pin(pin, ranks, target, version, options)
                for pin in pins
                if canonicalize_name(pin.name) not in names
            ]
        else:
            requirements = _requirements_input(
                options, local, version, work, by_path=True
            )
            wheels = _pip_download(requirements, target, version, options, work, ranks)
            resolver = (
                _tool_version([sys.executable, "-m", "pip", "--version"]) or "pip"
            )
    return sorted(wheels, key=lambda wheel: canonicalize_name(wheel.name)), resolver


def _tool_version(command: list[str]) -> str | None:
    try:
        run = subprocess.run(command, capture_output=True, text=True, check=False)  # noqa: S603
    except OSError:
        return None
    return " ".join(run.stdout.split()[:2]) or None


@dataclass
class _Pin:
    name: str
    version: str | None
    url: str | None
    hashes: set[str]


def _uv_compile(
    uv: str,
    requirements: Path,
    target: Target,
    version: PythonVersion,
    options: Options,
    links: Path,
    work: Path,
) -> list[_Pin]:
    """Resolves with `uv pip compile` for the target's platform and Python,
    wheels only. uv takes no free-threaded version: the markers are the
    same, and the wheels are chosen for it after."""
    command = [
        uv,
        "pip",
        "compile",
        str(requirements),
        "--python-platform",
        target.uv_platform,
        "--python-version",
        f"{version.major}.{version.minor}",
        "--only-binary",
        ":all:",
        "--generate-hashes",
        "--no-header",
        "--no-annotate",
        "--quiet",
        "--index-url",
        _index_urls(options)[0],
        "-o",
        str(work / "requirements.txt"),
    ]
    for url in options.extra_index_urls:
        command += ["--extra-index-url", url]
    for folder in (links, *options.find_links):
        command += ["--find-links", str(folder)]
    run = subprocess.run(command, capture_output=True, text=True, check=False)  # noqa: S603
    if run.returncode != 0:
        raise BundleError(
            f"the requirements have no wheels for {target.triple}, Python "
            f"{version}:\n{run.stderr.strip()}"
        )
    return _parse_pins((work / "requirements.txt").read_text(encoding="utf-8"))


def _parse_pins(text: str) -> list[_Pin]:
    """The pins of a compiled requirements file with hashes."""
    pins = []
    for line in re.sub(r"\\\s*\n", " ", text).splitlines():
        entry = line.split("#", 1)[0].strip()
        if not entry:
            continue
        parts = entry.split()
        hashes = {
            p.removeprefix("--hash=sha256:")
            for p in parts
            if p.startswith("--hash=sha256:")
        }
        spec = " ".join(p for p in parts if not p.startswith("--hash="))
        if " @ " in spec:
            name, _, url = spec.partition(" @ ")
            pins.append(_Pin(name.strip(), None, url.strip(), hashes))
        else:
            name, _, pinned = spec.partition("==")
            name = name.split("[", 1)[0].strip()
            pinned = pinned.split(";", 1)[0].strip()
            pins.append(_Pin(name, pinned, None, hashes))
    return pins


_index_pages: dict[tuple[str, str], list[dict[str, Any]]] = {}


def _index_files(index: str, name: str) -> list[dict[str, Any]]:
    """The files of a project on a PEP 691 index, as JSON."""
    from packaging.utils import canonicalize_name  # noqa: PLC0415

    key = (index, str(canonicalize_name(name)))
    if key not in _index_pages:
        url = f"{index.rstrip('/')}/{key[1]}/"
        request = urllib.request.Request(  # noqa: S310 (the index the user names)
            url,
            headers={
                "Accept": "application/vnd.pypi.simple.v1+json",
                "User-Agent": "blitnoi-bundle",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310
                page = json.load(response)
        except urllib.error.HTTPError as error:
            if error.code == 404:
                page = {"files": []}
            else:
                raise BundleError(f"cannot read {url}: {error}") from None
        except (OSError, ValueError) as error:
            raise BundleError(f"cannot read {url}: {error}") from None
        files = page.get("files", [])
        for file in files:
            file["url"] = urllib.parse.urljoin(url, file["url"])
        _index_pages[key] = files
    return _index_pages[key]


def _cached_wheel(filename: str, sha256: str) -> Path:
    return _cache_dir("wheels", sha256[:2]) / f"{sha256}-{filename}"


def _keep(path: Path, sha256: str | None = None) -> Wheel:
    """A local wheel, copied into the cache, so that a lock finds it."""
    digest = sha256 or _sha256(path)
    cached = _cached_wheel(path.name, digest)
    if not cached.is_file():
        shutil.copyfile(path, cached)
    name, version = _wheel_identity(path.name)
    return Wheel(name, version, path.name, digest, None, cached)


def _fetch_pin(
    pin: _Pin,
    ranks: dict[Any, int],
    target: Target,
    version: PythonVersion,
    options: Options,
) -> Wheel:
    """The wheel of a pin for the target, the best its tags allow, from a
    path, the find-links folders or the indexes, checked against the pin's
    hashes."""
    from packaging.utils import canonicalize_name  # noqa: PLC0415
    from packaging.version import Version  # noqa: PLC0415

    if pin.url is not None:
        path = Path(urllib.request.url2pathname(urllib.parse.urlparse(pin.url).path))
        if not path.is_file():
            raise BundleError(f"{pin.name}: {pin.url} is not a wheel on this machine")
        if _wheel_rank(path.name, ranks) is None:
            raise BundleError(
                f"{path.name} is not a wheel for {target.triple} and Python {version}"
            )
        return _keep(path)
    wanted = canonicalize_name(pin.name)
    candidates: list[tuple[int, str, str, str | None, Path | None]] = []
    for folder in options.find_links:
        for path in sorted(folder.glob("*.whl")):
            rank = _wheel_rank(path.name, ranks)
            name, found_version = _wheel_identity(path.name)
            if (
                rank is not None
                and canonicalize_name(name) == wanted
                and Version(found_version) == Version(pin.version or "0")
            ):
                candidates.append((rank, path.name, "", None, path))
    if not candidates:
        for index in _index_urls(options):
            for file in _index_files(index, pin.name):
                filename = file["filename"]
                digest = file.get("hashes", {}).get("sha256", "")
                rank = _wheel_rank(filename, ranks)
                if rank is None or file.get("yanked"):
                    continue
                name, found_version = _wheel_identity(filename)
                if canonicalize_name(name) != wanted or Version(
                    found_version
                ) != Version(pin.version or "0"):
                    continue
                if pin.hashes and digest not in pin.hashes:
                    continue
                candidates.append((rank, filename, digest, file["url"], None))
            if candidates:
                break
    if not candidates:
        raise BundleError(
            f"{pin.name} {pin.version} has no wheel for {target.triple} and Python "
            f"{version}{_other_wheels(pin.name, options)}"
        )
    _, filename, digest, url, local = min(candidates)
    if local is not None:
        return _keep(local)
    assert url is not None  # noqa: S101 (a candidate has a URL or a file)
    cached = _cached_wheel(filename, digest)
    if not cached.is_file() or _sha256(cached) != digest:
        _download(url, cached, digest)
    name, found_version = _wheel_identity(filename)
    return Wheel(name, found_version, filename, digest, url, cached)


def _other_wheels(name: str, options: Options) -> str:
    """The versions of a package that do have wheels, and their platforms,
    for the error (§4.11)."""
    try:
        files = _index_files(_index_urls(options)[0], name)
    except BundleError:
        return ""
    by_version: dict[str, set[str]] = {}
    for file in files:
        if file["filename"].endswith(".whl"):
            _, version = _wheel_identity(file["filename"])
            platform = file["filename"][:-4].rsplit("-", 1)[-1]
            by_version.setdefault(version, set()).add(platform)
    if not by_version:
        return "; it has no wheels at all"
    from packaging.version import Version  # noqa: PLC0415

    latest = sorted(by_version, key=Version)[-3:]
    return "; its wheels: " + "; ".join(
        f"{v} ({', '.join(sorted(by_version[v])[:6])})" for v in latest
    )


def _pip_download(
    requirements: Path,
    target: Target,
    version: PythonVersion,
    options: Options,
    work: Path,
    ranks: dict[Any, int],
) -> list[Wheel]:
    """Without uv: `pip download` for the target's platforms. pip evaluates
    environment markers for the build machine, which uv does not."""
    folder = work / "wheels"
    command = [
        sys.executable,
        "-m",
        "pip",
        "download",
        "--quiet",
        "--disable-pip-version-check",
        "-d",
        str(folder),
        "-r",
        str(requirements),
        "--only-binary=:all:",
        "--implementation",
        "cp",
        "--python-version",
        f"{version.major}{version.minor}",
        "--abi",
        version.abi,
        "--abi",
        "abi3",
        "--abi",
        "none",
        "--index-url",
        _index_urls(options)[0],
    ]
    for platform in target.platforms:
        command += ["--platform", platform]
    for url in options.extra_index_urls:
        command += ["--extra-index-url", url]
    for link in options.find_links:
        command += ["--find-links", str(link)]
    run = subprocess.run(command, capture_output=True, text=True, check=False)  # noqa: S603
    if run.returncode != 0:
        if "No module named pip" in run.stderr:
            raise BundleError("neither uv nor pip is here to resolve the requirements")
        raise BundleError(
            f"the requirements have no wheels for {target.triple}, Python "
            f"{version}:\n{run.stderr.strip()}"
        )
    wheels = []
    for path in sorted(folder.glob("*.whl")):
        if _wheel_rank(path.name, ranks) is None:
            raise BundleError(f"{path.name} is not a wheel for {target.triple}")
        wheels.append(_keep(path))
    return wheels


def _check_blitnoi(wheels: list[Wheel], target: Target, version: PythonVersion) -> None:
    if not any(wheel.name == "blitnoi" for wheel in wheels):
        raise BundleError(
            f"no wheel of blitnoi for {target.triple} and Python {version}: give "
            "it with --wheel (scripts/build-wheel.py builds it)"
        )


def _install_wheel(wheel: Path, site_packages: Path, target: Target) -> None:
    """Unpacks a wheel into site-packages, as an installer does for the
    purelib and platlib schemes; scripts, headers and data are left out, as
    a bundle has no command line."""
    with zipfile.ZipFile(wheel) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            parts = info.filename.split("/")
            if parts[0].endswith(".data") and len(parts) > 2:
                if parts[1] not in {"purelib", "platlib"}:
                    continue
                parts = parts[2:]
            if any(part in {"", ".", ".."} for part in parts) or ":" in parts[0]:
                raise BundleError(
                    f"{wheel.name} has a path outside site-packages: {info.filename}"
                )
            destination = site_packages.joinpath(*parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as source, destination.open("wb") as out:
                shutil.copyfileobj(source, out, 1 << 20)
            executable = (info.external_attr >> 16) & 0o111
            if not target.windows:
                destination.chmod(0o755 if executable else 0o644)


def _read_lock(path: Path) -> dict[str, Any]:
    try:
        lock = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise UsageError(f"--lock {path}: {error}") from None
    if lock.get("format") != MANIFEST_FORMAT:
        raise UsageError(f"--lock {path}: not a bundle manifest of this Blitnoï")
    return cast("dict[str, Any]", lock)


def _locked_wheels(lock: dict[str, Any]) -> list[Wheel]:
    """The wheels a manifest names, by hash: from the cache, else fetched
    again (FR-14)."""
    wheels = []
    for entry in lock["wheels"]:
        cached = _cached_wheel(entry["file"], entry["sha256"])
        if not cached.is_file() or _sha256(cached) != entry["sha256"]:
            if not entry.get("url"):
                raise BundleError(
                    f"{entry['file']} is not in the cache, and the lock has no URL for it: "
                    "give it again with --wheel, without --lock"
                )
            _download(entry["url"], cached, entry["sha256"])
        wheels.append(
            Wheel(
                entry["name"],
                entry["version"],
                entry["file"],
                entry["sha256"],
                entry.get("url"),
                cached,
            )
        )
    return wheels


# The app (FR-4).


def _copy_app(
    script: Path, app_dir: Path | None, relative_script: str, destination: Path
) -> dict[str, str]:
    """Copies the app's files; returns their SHA-256, by path under `app/`.
    Without a folder: the script, its config, and its `pages/`, as
    `blitnoi run` would see them."""
    destination.mkdir()
    if app_dir is not None:
        sources = [(path, path.relative_to(app_dir)) for path in _app_paths(app_dir)]
    else:
        folder = script.resolve().parent
        sources = [(script.resolve(), Path(script.name))]
        config = folder / ".streamlit" / "config.toml"
        if config.is_file():
            sources.append((config, Path(".streamlit/config.toml")))
        if (folder / "pages").is_dir():
            sources += [
                (p, p.relative_to(folder)) for p in _app_paths(folder / "pages")
            ]
    files = {}
    for source, relative in sources:
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        files[relative.as_posix()] = _sha256(target)
    if relative_script not in files:
        raise BundleError(f"the script {relative_script} was not copied")
    return files


def _app_config(app: Path) -> dict[str, Any]:
    """The options the app's `.streamlit/config.toml` sets, by name."""
    path = app / ".streamlit" / "config.toml"
    if not path.is_file():
        return {}
    import tomllib  # noqa: PLC0415

    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except ValueError as error:
        raise BundleError(f"{path}: {error}") from None
    options: dict[str, Any] = {}

    def walk(prefix: str, table: dict[str, Any]) -> None:
        for key, value in table.items():
            name = f"{prefix}.{key}" if prefix else key
            if isinstance(value, dict):
                walk(name, value)
            else:
                options[name] = value

    walk("", data)
    return options


def _launcher_options(app: Path) -> tuple[dict[str, str], dict[str, str]]:
    """The options the launcher sets, but those the app's config sets
    (FR-9, C-3): as flags of `blitnoi run`, and the sensitive ones, which
    no flag may set, as environment variables."""
    from blitnoi._config import OPTIONS  # noqa: PLC0415

    config = _app_config(app)
    flags, environment = {}, {}
    for key, value in LAUNCHER_OPTIONS.items():
        if key in config or any(other in config for other in _ALSO_SET_BY.get(key, ())):
            continue
        _, _, _, sensitive, _, env_var = OPTIONS[key]
        if sensitive:
            environment[env_var] = value
        else:
            flags[key] = value
    return flags, environment


# Slim (FR-21).

# What a Streamlit app never loads, checked against the apps of
# scripts/fetch-corpus.py and Blitnoï's examples before a kind joins.
_SLIM_DIRS = frozenset({"tests", "testing"})
_SLIM_SUFFIXES = (".pyi", ".pxd")
# Packages whose `testing` module their own import needs.
_KEEP_TESTING = frozenset({"numpy", "pandas"})
# The parts of PyArrow an app does not load, by their files' names,
# measured on pyarrow 25 for Linux and Windows: Flight's libraries and
# module, which nothing else links, the C++ tests, and the Substrait
# module; and, unless the app reads Parquet, the Parquet and dataset
# modules. Their C++ libraries stay: PyArrow's core links them.
_ARROW_UNUSED = re.compile(
    r"^(_flight|_substrait|_pyarrow_cpp_tests|(lib)?arrow(_python)?_flight)[._]"
)
_ARROW_PARQUET = re.compile(r"^_(parquet|dataset)[._]")


def slimmed(relative: str, keep_parquet: bool) -> bool:
    """Whether `--slim` leaves out a file of site-packages, by its path
    there, with `/` separators."""
    parts = relative.split("/")
    for depth, part in enumerate(parts[:-1]):
        if part in _SLIM_DIRS and not (
            part == "testing" and depth > 0 and parts[0] in _KEEP_TESTING
        ):
            return True
    name = parts[-1].lower()
    if name.endswith(_SLIM_SUFFIXES):
        return True
    if len(parts) == 2 and parts[0] == "pyarrow":
        return bool(
            _ARROW_UNUSED.match(name)
            or (not keep_parquet and _ARROW_PARQUET.match(name))
        )
    return False


def keeps_parquet(texts: list[str]) -> bool:
    """Whether an app reads Parquet, by the texts of its sources, config
    and requirements: it names Parquet, or requires pyarrow itself."""
    return any("parquet" in text.lower() or "pyarrow" in text.lower() for text in texts)


def _slim(
    layout: _Layout, app_files: dict[str, str], app: Path, options: Options
) -> None:
    """Removes the tests of installed packages, typing stubs and Cython
    declarations, and the parts of PyArrow an app does not load: Flight
    and Substrait always, Parquet and datasets unless the app mentions
    Parquet or requires pyarrow itself (FR-21)."""
    texts = [
        (app / relative).read_text(encoding="utf-8", errors="replace")
        for relative in app_files
        if relative.endswith((".py", ".toml"))
    ]
    texts += [
        path.read_text(encoding="utf-8", errors="replace")
        for path in options.requirements
    ]
    texts += options.packages
    keep_parquet = keeps_parquet(texts)
    site = layout.site_packages
    for directory, _, files in os.walk(site, topdown=False):
        here = Path(directory)
        for name in files:
            path = here / name
            if slimmed(path.relative_to(site).as_posix(), keep_parquet):
                path.unlink()
        if here != site and not any(here.iterdir()):
            here.rmdir()


# Licenses (FR-19).


def _distribution(dist_info: Path) -> str:
    """The distribution's name of a `name-version.dist-info` folder."""
    return dist_info.name.removesuffix(".dist-info").rsplit("-", 1)[0]


def _write_licenses(layout: _Layout, folder: Path) -> None:
    """Each package's license files, Python's, and those of Streamlit's
    frontend; `MISSING.txt` names the packages that have none."""
    folder.mkdir()
    python_licenses = sorted(
        {
            *layout.python.glob("LICENSE*"),
            *layout.stdlib.glob("LICENSE*"),
            *(layout.python / "share").rglob("LICENSE*"),
        }
    )
    if python_licenses:
        (folder / "python").mkdir()
        for path in python_licenses:
            shutil.copyfile(path, folder / "python" / path.name)
    frontend = layout.site_packages / "blitnoi" / "_frontend_session"
    if (frontend / "LICENSE").is_file():
        (folder / "streamlit-frontend").mkdir()
        for name in ("LICENSE", "NOTICES"):
            if (frontend / name).is_file():
                shutil.copyfile(frontend / name, folder / "streamlit-frontend" / name)
    missing = []
    for dist_info in sorted(layout.site_packages.glob("*.dist-info")):
        package = _distribution(dist_info)
        found = [
            path
            for path in sorted(dist_info.rglob("*"))
            if path.is_file()
            and (
                path.relative_to(dist_info).parts[0] == "licenses"
                or path.name.upper().startswith(_LICENSE_NAMES)
            )
        ]
        if not found:
            missing.append(package)
            continue
        for path in found:
            relative = path.relative_to(dist_info)
            if relative.parts[0] == "licenses":
                relative = Path(*relative.parts[1:])
            destination = folder / package / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, destination)
    if missing:
        (folder / "MISSING.txt").write_text(
            "Packages in this bundle whose wheels have no license file:\n\n"
            + "".join(f"{package}\n" for package in missing),
            encoding="utf-8",
        )


# The manifest (FR-13).


def _manifest(
    *,
    name: str,
    target: Target,
    version: PythonVersion,
    python: dict[str, Any],
    wheels: list[Wheel],
    resolver: str,
    layout: _Layout,
    script: str,
    app_files: dict[str, str],
    flags: dict[str, str],
    environment: dict[str, str],
    executable: str,
    window: dict[str, Any] | None,
    launcher: Path,
    bundle_options: Options,
    started: float,
) -> dict[str, Any]:
    blitnoi_wheel = next(wheel for wheel in wheels if wheel.name == "blitnoi")
    return {
        "format": MANIFEST_FORMAT,
        "name": name,
        "target": target.triple,
        "built": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started)),
        "blitnoi": {
            "version": blitnoi_wheel.version,
            "wheel": blitnoi_wheel.file,
            "sha256": blitnoi_wheel.sha256,
        },
        "python": python,
        "resolver": resolver,
        "wheels": [
            {
                "name": wheel.name,
                "version": wheel.version,
                "file": wheel.file,
                "sha256": wheel.sha256,
                "url": wheel.url,
            }
            for wheel in wheels
        ],
        "app": {"script": script, "files": app_files},
        "launcher": {
            "executable": executable,
            "sha256": _sha256(launcher),
            "onefile": bundle_options.onefile,
            "window": window,
            "options": flags,
            "environment": environment,
            "folders": LAUNCHER_FOLDERS,
        },
        "slim": bundle_options.slim,
        "keep_pip": bundle_options.keep_pip,
        "command": bundle_options.command,
    }


# Output.


def _set_times(root: Path, when: float) -> None:
    """Every file's time, the build's start: two builds from one lock differ
    by that alone (FR-14)."""
    for directory, dirs, files in os.walk(root):
        for name in files + dirs:
            os.utime(Path(directory) / name, (when, when), follow_symlinks=False)


def _measure(root: Path, layout: _Layout) -> tuple[int, int, list[tuple[str, int]]]:
    """The files, the bytes on disk, and the five largest packages, by the
    files their RECORD lists (FR-20)."""
    files = size = 0
    for directory, _, names in os.walk(root):
        for name in names:
            files += 1
            size += os.lstat(Path(directory) / name).st_size
    packages = []
    for record in layout.site_packages.glob("*.dist-info/RECORD"):
        total = 0
        for line in record.read_text(encoding="utf-8", errors="replace").splitlines():
            path = layout.site_packages / line.split(",", 1)[0]
            if path.is_file():
                total += path.stat().st_size
        packages.append((_distribution(record.parent), total))
    packages.sort(key=lambda item: -item[1])
    return files, size, packages[:5]


# Icons (FR-1).


def _icon_image(path: Path, side: int) -> Any:
    """The icon as a square RGBA image of `side` pixels, its largest size
    for an .ico, fitted and centered on a transparent square."""
    try:
        from PIL import IcoImagePlugin, Image  # noqa: PLC0415
    except ImportError:  # pragma: no cover - pillow is a dependency
        raise BundleError("--icon needs Pillow") from None
    try:
        with Image.open(path) as opened:
            if isinstance(opened, IcoImagePlugin.IcoImageFile):
                opened.size = max(opened.ico.sizes())
            image = opened.convert("RGBA")
    except OSError as error:
        raise UsageError(f"--icon {path}: {error}") from None
    image.thumbnail((side, side), Image.Resampling.LANCZOS)
    square = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    square.paste(image, ((side - image.width) // 2, (side - image.height) // 2))
    return square


def _icon_png(path: Path) -> bytes:
    """The icon as a PNG of 256 pixels, what Windows shows at its largest."""
    import io  # noqa: PLC0415

    buffer = io.BytesIO()
    _icon_image(path, 256).save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def _icon_pixels(path: Path, side: int) -> bytes:
    """The icon's RGBA pixels, row by row, for the window's."""
    return cast("bytes", _icon_image(path, side).tobytes())


def _with_icon(launcher: Path, icon: bytes, target: Target) -> bytes:
    """The launcher, with the app's icon on Windows."""
    data = launcher.read_bytes()
    if not target.windows:
        return data
    return set_exe_icon(data, icon)


def set_exe_icon(exe: bytes, png: bytes) -> bytes:
    """A Windows executable with its icon replaced by a PNG, in place: the
    launcher carries an icon resource of an uncompressed 256-pixel image
    (crates/blitnoi-launch/build.rs), whose room the PNG takes."""
    import struct  # noqa: PLC0415

    data = bytearray(exe)

    def u16(at: int) -> int:
        return cast("int", struct.unpack_from("<H", data, at)[0])

    def u32(at: int) -> int:
        return cast("int", struct.unpack_from("<I", data, at)[0])

    if data[:2] != b"MZ" or data[u32(0x3C) : u32(0x3C) + 4] != b"PE\0\0":
        raise BundleError("the launcher is not a Windows executable")
    pe = u32(0x3C)
    sections, optional_size = u16(pe + 6), u16(pe + 20)
    optional = pe + 24
    directories = optional + (112 if u16(optional) == 0x20B else 96)
    resources_rva = u32(directories + 2 * 8)
    table = optional + optional_size
    mapping = [
        (u32(at + 12), u32(at + 8), u32(at + 20))
        for at in range(table, table + 40 * sections, 40)
    ]

    def offset(rva: int) -> int:
        for start, size, raw in mapping:
            if start <= rva < start + size:
                return raw + rva - start
        raise BundleError("the launcher's resources are damaged")

    root = offset(resources_rva)

    def first_leaf(kind: int) -> int:
        """The data entry of the first resource of a type, first language."""
        directory = root
        for level in range(3):
            count = u16(directory + 12) + u16(directory + 14)
            entries = [
                (u32(e), u32(e + 4))
                for e in range(directory + 16, directory + 16 + 8 * count, 8)
            ]
            if level == 0:
                entries = [entry for entry in entries if entry[0] == kind]
            if not entries:
                raise BundleError(f"the launcher has no icon resource ({kind})")
            target_offset = entries[0][1]
            if level < 2:
                directory = root + (target_offset & 0x7FFFFFFF)
            else:
                return root + target_offset
        raise AssertionError

    icon_entry = first_leaf(3)
    group_entry = first_leaf(14)
    room = u32(icon_entry + 4)
    if len(png) > room:
        raise BundleError(
            f"--icon: the image takes {len(png)} bytes, more than the launcher's {room}"
        )
    icon_at = offset(u32(icon_entry))
    data[icon_at : icon_at + room] = png + bytes(room - len(png))
    struct.pack_into("<I", data, icon_entry + 4, len(png))
    group = offset(u32(group_entry))
    # The group's one entry: 256 pixels (0), 32 bits, the PNG's size.
    struct.pack_into("<BBBBHHI", data, group + 6, 0, 0, 0, 0, 1, 32, len(png))
    return bytes(data)


# The trailer the launcher reads (crates/blitnoi-launch/src/onefile.rs).
_ONEFILE_MAGIC = b"BLITNOZ1"


def _write_onefile(
    folder: Path,
    launcher: bytes,
    output: Path,
    manifest: bytes,
    target: Target,
    started: float,
) -> None:
    """The launcher, the folder as a zip archive, and the trailer: the
    build's hash, which names its folder once unpacked, and the archive's
    length (FR-17)."""
    partial = output.with_name(output.name + f".part-{os.getpid()}")
    date = time.gmtime(max(started, 315532800))[:6]
    try:
        with partial.open("wb") as out:
            out.write(launcher)
            start = out.tell()
            with zipfile.ZipFile(
                out, "w", zipfile.ZIP_DEFLATED, compresslevel=6
            ) as archive:
                for directory, dirs, names in os.walk(folder):
                    dirs.sort()
                    for name in sorted(names):
                        path = Path(directory) / name
                        relative = path.relative_to(folder).as_posix()
                        info = zipfile.ZipInfo(relative, date)
                        info.create_system = 3
                        mode = os.lstat(path).st_mode
                        if stat.S_ISLNK(mode) and not target.windows:
                            info.external_attr = (stat.S_IFLNK | 0o777) << 16
                            archive.writestr(
                                info, str(path.readlink()), zipfile.ZIP_STORED
                            )
                            continue
                        info.external_attr = (
                            stat.S_IFREG | (stat.S_IMODE(mode) or 0o644)
                        ) << 16
                        info.compress_type = zipfile.ZIP_DEFLATED
                        with path.open("rb") as source, archive.open(info, "w") as sink:
                            shutil.copyfileobj(source, sink, 1 << 20)
            length = out.tell() - start
            identity = hashlib.sha256(manifest).hexdigest()[:16].encode()
            out.write(identity + length.to_bytes(8, "little") + _ONEFILE_MAGIC)
        partial.chmod(0o755)
        if output.is_dir():
            shutil.rmtree(output)
        elif output.exists():
            output.unlink()
        partial.replace(output)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
