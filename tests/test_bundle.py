# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""`blitnoi bundle` (docs/specs/speci_issue_1370.md): what the build checks
before it downloads anything, the rules it applies, the launcher's one-file
archive, and bundles built and run for this machine (acceptance criteria 3
to 8, and 11).

The bundles need a wheel of Blitnoï built from this checkout, which the
tests do not build: `BLITNOI_TEST_WHEEL` names it (scripts/build-wheel.py
--out DIR), and `BLITNOI_TEST_WINDOWS_WHEEL` a Windows one, for the
cross-build (scripts/docker/run-windows.sh python3 scripts/build-wheel.py
--target x86_64-pc-windows-gnu -i python3.13 --features
pyo3/generate-import-lib --out target/cross/wheels). They also need the
network the first time, for python-build-standalone and PyPI; the cache
serves them after. Without them, those tests are skipped."""

import base64
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from blitnoi import _bundle

LINUX = "x86_64-unknown-linux-gnu"
WINDOWS = "x86_64-pc-windows-msvc"
LAUNCH = Path(_bundle.__file__).parent / "_bundle_assets" / "launch"
HOST_LAUNCHER = LAUNCH / LINUX / "blitnoi-launch"
WINDOWS_LAUNCHER = LAUNCH / WINDOWS / "blitnoi-launch.exe"
on_linux = pytest.mark.skipif(
    _bundle.host_target() != LINUX, reason="bundles run here on x86_64 Linux"
)
# A build looks for its launcher before it checks the app's folder.
with_launcher = pytest.mark.skipif(
    not HOST_LAUNCHER.is_file(), reason="scripts/build-launcher.sh linux"
)


def options(tmp_path, **given):
    return _bundle.Options(output=tmp_path / "out", **given)


# Checks made before anything is fetched (FR-2, FR-3, §4.11).


@with_launcher
def test_a_secrets_file_stops_the_build(tmp_path):
    app = tmp_path / "app"
    (app / ".streamlit").mkdir(parents=True)
    (app / "main.py").write_text("import blitnoi as st\n", encoding="utf-8")
    (app / ".streamlit" / "secrets.toml").write_text('key = "s"\n', encoding="utf-8")
    with pytest.raises(_bundle.BundleError, match="secrets"):
        _bundle.bundle(app / "main.py", options(tmp_path, app_dir=app))
    assert not (tmp_path / "out").exists()


def test_include_secrets_warns_with_the_file(tmp_path):
    app = tmp_path / "app"
    (app / ".streamlit").mkdir(parents=True)
    (app / ".streamlit" / "secrets.toml").write_text('key = "s"\n', encoding="utf-8")
    warnings = []
    _bundle._check_secrets(app / "app.py", app, True, warnings)
    assert "secrets.toml" in warnings[0]


@with_launcher
def test_a_virtual_environment_in_the_app_folder_stops_the_build(tmp_path):
    app = tmp_path / "app"
    (app / "env").mkdir(parents=True)
    (app / "env" / "pyvenv.cfg").write_text("home = /usr\n", encoding="utf-8")
    (app / "main.py").write_text("import blitnoi as st\n", encoding="utf-8")
    with pytest.raises(_bundle.BundleError, match="virtual environment"):
        _bundle.bundle(app / "main.py", options(tmp_path, app_dir=app))


@with_launcher
def test_the_script_must_be_in_the_app_folder(tmp_path):
    (tmp_path / "app").mkdir()
    script = tmp_path / "elsewhere.py"
    script.write_text("", encoding="utf-8")
    with pytest.raises(_bundle.UsageError, match="not in it"):
        _bundle.bundle(script, options(tmp_path, app_dir=tmp_path / "app"))


def test_only_the_offered_targets_are_taken(tmp_path):
    script = tmp_path / "app.py"
    script.write_text("", encoding="utf-8")
    with pytest.raises(_bundle.UsageError, match=WINDOWS):
        _bundle.bundle(script, options(tmp_path, target="aarch64-apple-darwin"))


def test_a_script_named_as_a_folder_of_the_bundle_takes_its_folders_name(tmp_path):
    project = tmp_path / "sales"
    (project / "src").mkdir(parents=True)
    assert _bundle._default_name(project / "app.py", None) == "sales"
    assert _bundle._default_name(project / "src" / "app.py", project) == "sales"
    assert _bundle._default_name(project / "report.py", None) == "report"
    script = project / "app.py"
    script.write_text("", encoding="utf-8")
    with pytest.raises(_bundle.UsageError, match="another name with --name"):
        _bundle.bundle(script, options(tmp_path, name="python", target=LINUX))


def test_a_window_is_offered_for_windows_only(tmp_path):
    script = tmp_path / "app.py"
    script.write_text("", encoding="utf-8")
    with pytest.raises(_bundle.UsageError, match="Windows only"):
        _bundle.bundle(script, options(tmp_path, target=LINUX, window=True))


def test_the_command_exits_2_for_invalid_arguments(tmp_path):
    script = tmp_path / "app.py"
    script.write_text("", encoding="utf-8")
    run = subprocess.run(
        [sys.executable, "-m", "blitnoi", "bundle", str(script), "-o",
         str(tmp_path / "out"), "--python", "three", "--target", LINUX],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert run.returncode == 2
    assert "expected a version" in run.stderr


# bn.ext.bundle (FR-23).


def test_info_is_none_outside_a_bundle(monkeypatch):
    import blitnoi as bn

    monkeypatch.delenv("BLITNOI_BUNDLE", raising=False)
    assert bn.ext.bundle.info() is None


def test_info_names_the_bundle_and_its_data_folder(tmp_path, monkeypatch):
    import blitnoi as bn

    manifest = tmp_path / "bundle.json"
    manifest.write_text(
        json.dumps(
            {"name": "sales", "target": LINUX, "blitnoi": {"version": "0.10.0"}}
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("BLITNOI_BUNDLE", str(manifest))
    monkeypatch.setenv("BLITNOI_BUNDLE_DATA", str(tmp_path / "data"))
    info = bn.ext.bundle.info()
    assert (info.name, info.version, info.target) == ("sales", "0.10.0", LINUX)
    assert info.data_dir == tmp_path / "data"


# The rules.


def test_the_launcher_sets_what_the_app_config_does_not(tmp_path):
    (tmp_path / ".streamlit").mkdir()
    (tmp_path / ".streamlit" / "config.toml").write_text(
        "[server]\nport = 9000\ndisconnectedSessionTTL = 60\n", encoding="utf-8"
    )
    flags, environment = _bundle._launcher_options(tmp_path)
    assert "server.port" not in flags
    assert "blitnoi.sessions.disconnectedTtl" not in flags
    assert flags["server.address"] == "127.0.0.1"
    assert flags["blitnoi.server.exitWhenIdle"] == "30"
    # A sensitive option cannot be a flag.
    assert "blitnoi.sessions.storeUrl" not in flags
    assert environment == {
        "STREAMLIT_BLITNOI_SESSIONS_STORE_URL": "{data_url}/sessions"
    }


def test_wheels_are_ranked_by_the_targets_tags():
    python = _bundle.PythonVersion.parse("3.13")
    linux = _bundle._tags(_bundle.TARGETS[LINUX], python)
    windows = _bundle._tags(_bundle.TARGETS[WINDOWS], python)
    native = "numpy-2.5.3-cp313-cp313-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl"
    pure = "six-1.17.0-py2.py3-none-any.whl"
    assert _bundle._wheel_rank(native, linux) < _bundle._wheel_rank(pure, linux)
    assert _bundle._wheel_rank(native, windows) is None
    assert (
        _bundle._wheel_rank("numpy-2.5.3-cp313-cp313-win_amd64.whl", windows)
        is not None
    )
    assert (
        _bundle._wheel_rank("orjson-3.12.0-cp39-abi3-win_amd64.whl", windows)
        is not None
    )
    # A glibc newer than Blitnoï's own wheels ask for is not taken.
    assert (
        _bundle._wheel_rank("x-1-cp313-cp313-manylinux_2_39_x86_64.whl", linux) is None
    )
    threaded = _bundle._tags(
        _bundle.TARGETS[LINUX], _bundle.PythonVersion.parse("3.14t")
    )
    assert (
        _bundle._wheel_rank("x-1-cp314-cp314t-manylinux_2_28_x86_64.whl", threaded)
        is not None
    )
    assert (
        _bundle._wheel_rank("x-1-cp314-cp314-manylinux_2_28_x86_64.whl", threaded)
        is None
    )
    assert (
        _bundle._wheel_rank("x-1-cp39-abi3-manylinux_2_28_x86_64.whl", threaded) is None
    )


@pytest.mark.parametrize(("python", "with_orjson"), [("3.13", True), ("3.15t", False)])
def test_orjson_goes_in_but_for_a_free_threaded_python(tmp_path, python, with_orjson):
    tmp_path.joinpath("work").mkdir()
    requirements = _bundle._requirements_input(
        options(tmp_path, packages=["six"]),
        [],
        _bundle.PythonVersion.parse(python),
        tmp_path / "work",
        by_path=False,
    ).read_text(encoding="utf-8")
    assert (_bundle.ORJSON in requirements.splitlines()) is with_orjson
    assert "six" in requirements.splitlines()


def test_pins_are_read_with_their_hashes():
    pins = _bundle._parse_pins(
        "numpy==2.5.3 \\\n    --hash=sha256:aa \\\n    --hash=sha256:bb\n"
        "tzdata==2026.1 ; sys_platform == 'win32' \\\n    --hash=sha256:cc\n"
    )
    assert [(p.name, p.version, p.hashes) for p in pins] == [
        ("numpy", "2.5.3", {"aa", "bb"}),
        ("tzdata", "2026.1", {"cc"}),
    ]


@pytest.mark.parametrize(
    ("path", "keep_parquet", "removed"),
    [
        ("pandas/tests/frame/test_api.py", False, True),
        ("numpy/testing/__init__.py", False, False),
        ("pyarrow/testing/x.py", False, True),
        ("numpy/__init__.pyi", False, True),
        ("pyarrow/lib.pxd", False, True),
        ("pyarrow/libarrow_flight.so.2500", False, True),
        ("pyarrow/arrow_python_flight.dll", False, True),
        ("pyarrow/_substrait.cp313-win_amd64.pyd", False, True),
        # PyArrow's core links these libraries: they stay.
        ("pyarrow/libparquet.so.2500", False, False),
        ("pyarrow/libarrow_substrait.so.2500", False, False),
        ("pyarrow/arrow_dataset.dll", False, False),
        ("pyarrow/_parquet.cpython-313-x86_64-linux-gnu.so", False, True),
        ("pyarrow/_parquet.cpython-313-x86_64-linux-gnu.so", True, False),
        ("pyarrow/lib.cpython-313-x86_64-linux-gnu.so", False, False),
    ],
)
def test_slim_leaves_out_what_an_app_never_loads(path, keep_parquet, removed):
    assert _bundle.slimmed(path, keep_parquet) is removed


def test_parquet_is_kept_for_an_app_that_reads_it():
    assert _bundle.keeps_parquet(["df = pd.read_parquet('x.parquet')"])
    assert _bundle.keeps_parquet(["pyarrow>=20\n"])
    assert not _bundle.keeps_parquet(["import blitnoi as st\n"])


def test_blitnoi_s_icon_fits_the_windows_launcher_and_the_window():
    png = _bundle.DEFAULT_ICON.read_bytes()
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    # IHDR: 256 by 256 pixels.
    assert png[16:24] == (256).to_bytes(4, "big") * 2
    side = _bundle.WINDOW_ICON_SIDE
    assert _bundle.DEFAULT_WINDOW_ICON.stat().st_size == side * side * 4


@pytest.mark.skipif(
    not WINDOWS_LAUNCHER.is_file(), reason="scripts/build-launcher.sh windows"
)
def test_the_windows_launcher_takes_blitnoi_s_icon():
    png = _bundle.DEFAULT_ICON.read_bytes()
    assert png in _bundle.set_exe_icon(WINDOWS_LAUNCHER.read_bytes(), png)


@pytest.mark.skipif(
    not WINDOWS_LAUNCHER.is_file(), reason="scripts/build-launcher.sh windows"
)
def test_the_windows_launcher_takes_the_apps_icon(tmp_path):
    from PIL import Image

    source = tmp_path / "icon.png"
    Image.new("RGBA", (300, 150), (10, 200, 30, 255)).save(source)
    png = _bundle._icon_png(source)
    patched = _bundle.set_exe_icon(WINDOWS_LAUNCHER.read_bytes(), png)
    assert len(patched) == WINDOWS_LAUNCHER.stat().st_size
    assert png in patched
    # The group's one entry names a 256-pixel, 32-bit PNG of that size.
    entry = (
        (0).to_bytes(4, "little")
        + bytes([1, 0, 32, 0])
        + len(png).to_bytes(4, "little")
    )
    assert entry in patched
    with pytest.raises(_bundle.BundleError, match="more than"):
        _bundle.set_exe_icon(WINDOWS_LAUNCHER.read_bytes(), b"x" * 400_000)


# The launcher's one-file archive (FR-17), without Python.


def _fake_onefile(tmp_path, entries, name="demo"):
    """A launcher with an archive whose manifest runs /bin/sh, which stops
    at once: what is checked is the unpacked folder."""
    folder = tmp_path / "folder"
    manifest = {
        "name": name,
        "python": {"executable": "/bin/sh"},
        "app": {"script": "app.py"},
        "launcher": {"options": {}},
    }
    manifest_bytes = json.dumps(manifest).encode()
    (folder / "app").mkdir(parents=True)
    (folder / "bundle.json").write_bytes(manifest_bytes)
    for relative, content in entries.items():
        path = folder / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, tuple):
            path.symlink_to(content[0])
        else:
            path.write_bytes(content)
    (folder / "app" / "run.sh").chmod(0o755)
    output = tmp_path / name
    _bundle._write_onefile(
        folder,
        HOST_LAUNCHER.read_bytes(),
        output,
        manifest_bytes,
        _bundle.TARGETS[LINUX],
        time.time(),
    )
    return output, hashlib.sha256(manifest_bytes).hexdigest()[:16]


def _run_launcher(path, cache):
    env = {"HOME": str(cache.parent), "XDG_CACHE_HOME": str(cache),
           "XDG_DATA_HOME": str(cache.parent / "data"), "PATH": "/usr/bin:/bin"}  # fmt: skip
    return subprocess.run(
        [str(path)], env=env, capture_output=True, text=True, timeout=120, check=False
    )


@on_linux
@pytest.mark.skipif(
    not HOST_LAUNCHER.is_file(), reason="scripts/build-launcher.sh linux"
)
def test_a_single_file_unpacks_once_with_zip64_links_and_modes(tmp_path):
    entries = {f"app/many/{i}.txt": str(i).encode() for i in range(70_000)}
    entries["app/run.sh"] = b"#!/bin/sh\n"
    entries["app/link.txt"] = ("many/7.txt",)
    output, identity = _fake_onefile(tmp_path, entries)
    cache = tmp_path / "cache"
    stale = cache / "blitnoi" / "bundles" / "demo-0123456789abcdef"
    stale.mkdir(parents=True)
    other_app = cache / "blitnoi" / "bundles" / "demo-app-0123456789abcdef"
    other_app.mkdir()
    run = _run_launcher(output, cache)
    # /bin/sh is no server: the launcher says the app stopped.
    assert run.returncode == 1
    assert "stopped before it started" in run.stderr
    folder = cache / "blitnoi" / "bundles" / f"demo-{identity}"
    assert (folder / "app" / "many" / "69999.txt").read_text(
        encoding="utf-8"
    ) == "69999"
    assert (folder / "app" / "link.txt").readlink() == Path("many/7.txt")
    assert (folder / "app" / "run.sh").stat().st_mode & stat.S_IXUSR
    # An older build of the app goes; another app's folder stays.
    assert not stale.exists()
    assert other_app.exists()
    # The second run finds it unpacked.
    marker = folder / "app" / "marker"
    marker.write_text("kept", encoding="utf-8")
    _run_launcher(output, cache)
    assert marker.read_text(encoding="utf-8") == "kept"


@on_linux
@pytest.mark.skipif(
    not HOST_LAUNCHER.is_file(), reason="scripts/build-launcher.sh linux"
)
def test_a_damaged_archive_is_refused(tmp_path):
    output, _ = _fake_onefile(tmp_path, {"app/run.sh": b"#!/bin/sh\n"})
    data = bytearray(output.read_bytes())
    # The first central directory entry's signature, broken.
    at = data.find(b"PK\x01\x02", len(HOST_LAUNCHER.read_bytes()))
    data[at] = 0
    output.write_bytes(bytes(data))
    run = _run_launcher(output, tmp_path / "cache")
    assert run.returncode == 1
    assert "damaged" in run.stderr
    assert not list((tmp_path / "cache" / "blitnoi" / "bundles").glob("*"))


# Bundles built and run for this machine.


def _wheel(variable):
    path = os.environ.get(variable)
    if not path or not Path(path).is_file():
        pytest.skip(f"{variable} names no wheel of this checkout's Blitnoï")
    return Path(path)


APP = """\
import blitnoi as bn

@bn.cache_data(persist="disk")
def squared(n):
    return n * n

info = bn.ext.bundle.info()
bn.write(f"bundle {info.name} for {info.target}, data in {info.data_dir}")
bn.write(f"squared {squared(12)}")
"""


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """A bundle of a small app, built for this machine."""
    if _bundle.host_target() != LINUX:
        pytest.skip("built and run on x86_64 Linux")
    wheel = _wheel("BLITNOI_TEST_WHEEL")
    root = tmp_path_factory.mktemp("bundle")
    (root / "src").mkdir()
    (root / "src" / "hello.py").write_text(APP, encoding="utf-8")
    output = root / "hello"
    run = subprocess.run(
        [sys.executable, "-m", "blitnoi", "bundle", str(root / "src" / "hello.py"),
         "-o", str(output), "--wheel", str(wheel), "--python",
         f"{sys.version_info.major}.{sys.version_info.minor}"],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    if run.returncode != 0:
        pytest.fail(run.stderr)
    return output, run


def test_the_build_reports_its_size_and_largest_packages(built):
    _, run = built
    assert re.search(r"Wrote .* \(\d[\d,]* MB on disk, [\d,]+ files\)", run.stdout)
    assert "Largest packages: pyarrow" in run.stdout


def test_the_folder_has_the_layout_of_the_specification(built):
    output, _ = built
    assert (output / "hello").stat().st_mode & stat.S_IXUSR
    assert (output / "python" / "bin" / "python3").exists()
    assert (output / "app" / "hello.py").read_text(encoding="utf-8") == APP
    manifest = json.loads((output / "bundle.json").read_text(encoding="utf-8"))
    assert manifest["target"] == LINUX
    assert manifest["app"]["script"] == "hello.py"
    assert manifest["launcher"]["options"]["server.port"] == "0"
    # Without --icon, the bundle carries Blitnoï's.
    assert (output / "icon.png").read_bytes() == _bundle.DEFAULT_ICON.read_bytes()
    stdlib = next((output / "python" / "lib").glob("python3.*"))
    for left_out in ("test", "idlelib", "ensurepip"):
        assert not (stdlib / left_out).exists()
    assert not list((stdlib / "site-packages").glob("pip"))


def test_the_manifest_hashes_are_those_of_the_installed_wheels(built):
    """Criterion 5: each wheel's hash is the file's in the cache, and every
    file its RECORD lists is installed as it says."""
    output, _ = built
    manifest = json.loads((output / "bundle.json").read_text(encoding="utf-8"))
    site = next((output / "python" / "lib").glob("python3.*")) / "site-packages"
    names = set()
    for wheel in manifest["wheels"]:
        cached = _bundle._cached_wheel(wheel["file"], wheel["sha256"])
        assert _bundle._sha256(cached) == wheel["sha256"]
        names.add(wheel["name"].lower().replace("-", "_"))
    for record in site.glob("*.dist-info/RECORD"):
        assert _bundle._distribution(record.parent).lower() in names
        for line in record.read_text(encoding="utf-8").splitlines():
            path, digest, _ = line.rsplit(",", 2)
            if not digest or ".data/" in path:
                continue
            algorithm, _, expected = digest.partition("=")
            content = (site / path).read_bytes()
            actual = base64.urlsafe_b64encode(hashlib.new(algorithm, content).digest())
            assert actual.rstrip(b"=").decode() == expected, path


def test_licenses_cover_every_package(built):
    """Criterion 6."""
    output, _ = built
    licenses = output / "licenses"
    site = next((output / "python" / "lib").glob("python3.*")) / "site-packages"
    missing = (
        (licenses / "MISSING.txt").read_text(encoding="utf-8")
        if (licenses / "MISSING.txt").exists()
        else ""
    )
    for dist_info in site.glob("*.dist-info"):
        package = _bundle._distribution(dist_info)
        assert (licenses / package).is_dir() or package in missing, package
    assert (licenses / "blitnoi" / "THIRD-PARTY-LICENSES").is_file()
    assert (licenses / "streamlit-frontend" / "LICENSE").is_file()
    assert list((licenses / "python").glob("LICENSE*"))


def test_a_lock_rebuilds_the_same_python_and_packages(built, tmp_path):
    """Criterion 5: the same bytes, the times aside."""
    output, _ = built
    again = tmp_path / "again"
    run = subprocess.run(
        [sys.executable, "-m", "blitnoi", "bundle", str(output / "app" / "hello.py"),
         "-o", str(again), "--lock", str(output / "bundle.json")],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert run.returncode == 0, run.stderr

    def tree(root):
        return {
            path.relative_to(root).as_posix(): (
                str(path.readlink()) if path.is_symlink() else path.read_bytes()
            )
            for path in sorted(root.rglob("*"))
            if (path.is_file() or path.is_symlink()) and "__pycache__" not in path.parts
        }

    assert tree(output / "python") == tree(again / "python")
    first = json.loads((output / "bundle.json").read_text(encoding="utf-8"))
    second = json.loads((again / "bundle.json").read_text(encoding="utf-8"))
    assert first["wheels"] == second["wheels"]
    assert first["python"] == second["python"]
    assert second["resolver"] == "lock"


# pytest.fail raises, which pylint does not know.
# pylint: disable-next=inconsistent-return-statements
def _start(launcher, home, cwd):
    """Starts a bundle's launcher as a double-click would, with no Python
    on PATH and no display; returns the process and the page's URL."""
    env = {
        "HOME": str(home),
        "XDG_DATA_HOME": str(home / "data"),
        "XDG_CACHE_HOME": str(home / "cache"),
        "PATH": "/usr/bin:/bin",
    }
    process = subprocess.Popen(
        [str(launcher)], cwd=cwd, env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )  # fmt: skip
    for line in process.stderr:
        if line.startswith("BLITNOI-URL "):
            return process, line.split()[1]
    process.wait()
    pytest.fail(f"no URL: exit {process.returncode}")


def test_the_bundle_runs_from_a_read_only_folder_and_stops_when_idle(built, tmp_path):
    """Criteria 1 and 11: a read-only bundle runs, answers its health
    check, writes the persistent cache and its log in the user's data
    directory, and stops once it has had no session for 30 seconds."""
    import urllib.request

    output, _ = built
    readonly = tmp_path / "readonly"
    shutil.copytree(output, readonly, symlinks=True)
    for path in (readonly, *readonly.rglob("*")):
        if not path.is_symlink():
            path.chmod(path.stat().st_mode & ~0o222)
    try:
        started = time.monotonic()
        process, url = _start(readonly / "hello", tmp_path / "home", tmp_path)
        with urllib.request.urlopen(f"{url}/_stcore/health", timeout=10) as response:
            assert response.read() == b"ok"
        with urllib.request.urlopen(f"{url}/", timeout=10) as response:
            assert b'<div id="root">' in response.read()
        process.wait(timeout=90)
        assert process.returncode == 0
        assert 29 < time.monotonic() - started < 60
        data = next((tmp_path / "home" / "data" / "blitnoi").glob("hello-*"))
        assert {"uploads", "cache", "sessions"} <= {p.name for p in data.iterdir()}
        assert (data / "bundle.log").is_file()
        assert not (readonly / "bundle.log").exists()
    finally:
        for path in (readonly, *readonly.rglob("*")):
            if not path.is_symlink():
                path.chmod(path.stat().st_mode | 0o200)


@pytest.fixture(scope="module")
def onefile(built, tmp_path_factory):
    output, _ = built
    root = tmp_path_factory.mktemp("onefile")
    single = root / "hello"
    run = subprocess.run(
        [sys.executable, "-m", "blitnoi", "bundle", str(output / "app" / "hello.py"),
         "-o", str(single), "--onefile", "--lock", str(output / "bundle.json")],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert run.returncode == 0, run.stderr
    assert "MB; unpacked," in run.stdout
    return single


def test_a_single_file_unpacks_on_first_run_only(onefile, tmp_path):
    """Criterion 7."""
    home = tmp_path / "home"
    for _ in range(2):
        process, _ = _start(onefile, home, tmp_path)
        process.terminate()
        process.wait(timeout=30)
    unpacked = list((home / "cache" / "blitnoi" / "bundles").iterdir())
    assert len(unpacked) == 1
    assert (unpacked[0] / "bundle.json").is_file()
    # A rebuilt file, another build, removes the previous folder.
    data = bytearray(onefile.read_bytes())
    data[-32:-24] = b"f" * 8  # another build's hash, the same archive
    rebuilt = tmp_path / "hello"
    rebuilt.write_bytes(bytes(data))
    rebuilt.chmod(0o755)
    process, _ = _start(rebuilt, home, tmp_path)
    process.terminate()
    process.wait(timeout=30)
    after = list((home / "cache" / "blitnoi" / "bundles").iterdir())
    assert len(after) == 1
    assert after[0] != unpacked[0]


def test_a_bundle_for_windows_is_built_on_linux(tmp_path):
    """Criterion 8, the folder: Windows' Python and launcher, and Windows
    wheels only. Running it is scripts/docker/smoke-windows.sh's job."""
    wheel = _wheel("BLITNOI_TEST_WINDOWS_WHEEL")
    script = tmp_path / "hello.py"
    script.write_text(APP, encoding="utf-8")
    output = tmp_path / "hello-win"
    run = subprocess.run(
        [sys.executable, "-m", "blitnoi", "bundle", str(script), "-o", str(output),
         "--target", WINDOWS, "--wheel", str(wheel), "--python", "3.13"],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert run.returncode == 0, run.stderr
    assert "cannot be tried on this machine" in run.stderr
    assert (output / "python" / "python.exe").is_file()
    assert (output / "hello.exe").read_bytes()[:2] == b"MZ"
    # Without --icon, the launcher's is Blitnoï's.
    assert _bundle.DEFAULT_ICON.read_bytes() in (output / "hello.exe").read_bytes()
    manifest = json.loads((output / "bundle.json").read_text(encoding="utf-8"))
    for entry in manifest["wheels"]:
        assert entry["file"].endswith(("win_amd64.whl", "none-any.whl")), entry["file"]
    assert not list(output.rglob("*.so"))
