# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""`blitnoi pack` (docs/specs/wasm_spike.md): the folder it writes, its
manifest, the app's archive, and the custom components it finds by
running the script once."""

import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from blitnoi import _blitnoi, _pack, cli

FRONTEND = cli._SESSION_FRONTEND_DIR


@pytest.fixture
def wheel(tmp_path, monkeypatch):
    """A stand-in for the browser wheel, which a checkout may lack."""
    fake = tmp_path / "blitnoi-0.0.0-cp314-cp314-pyemscripten_2026_0_wasm32.whl"
    fake.write_bytes(b"PK\x05\x06" + b"\0" * 18)
    monkeypatch.setattr(_pack, "packaged_wheel", lambda: fake)
    return fake


@pytest.fixture
def frontend():
    if not (FRONTEND / "index.html").is_file():
        pytest.skip("no frontend bundle in this checkout")
    return FRONTEND


def test_local_protocol_requires_compatible_frontend_before_replacing_output(
    tmp_path, wheel
):
    source = tmp_path / "frontend"
    source.mkdir()
    (source / "index.html").write_text("<html><head></head></html>", encoding="utf-8")
    script = tmp_path / "app.py"
    script.write_text("import blitnoi as st\n", encoding="utf-8")
    output = tmp_path / "site"
    output.mkdir()
    (output / "keep.txt").write_text("keep", encoding="utf-8")
    for manifest in (None, {"snapshot_format": 1}):
        if manifest is not None:
            (source / "BUILD.json").write_text(json.dumps(manifest), encoding="utf-8")
        with pytest.raises(ValueError, match="frontend"):
            _pack.pack(
                script,
                output,
                frontend_dir=source,
                options=_pack.Options(wheels=[]),
                force=True,
            )
        assert (output / "keep.txt").read_text(encoding="utf-8") == "keep"
    (source / "BUILD.json").write_text(
        json.dumps({"local_protocol": 1}), encoding="utf-8"
    )
    _pack.pack(
        script,
        output,
        frontend_dir=source,
        options=_pack.Options(wheels=[]),
        force=True,
    )
    index = (output / "index.html").read_text(encoding="utf-8")
    assert index.index("<head>") < index.index("blitnoi-shim.js")


@pytest.mark.parametrize("cache_override", [False, True])
def test_pack_uses_script_protocol_config_and_cli_override(
    tmp_path, wheel, monkeypatch, cache_override
):
    from blitnoi import _config

    script = tmp_path / "app.py"
    script.write_text("import blitnoi as st\n", encoding="utf-8")
    settings = tmp_path / ".streamlit"
    settings.mkdir()
    (settings / "config.toml").write_text(
        '[blitnoi.protocol]\ncachePolicy = "sensitive"\ncacheMaxAge = 41\nlocalMediaMaxBytes = 16384\n',
        encoding="utf-8",
    )
    source = tmp_path / "frontend"
    source.mkdir()
    (source / "index.html").write_text("<html><head></head></html>", encoding="utf-8")
    (source / "BUILD.json").write_text(
        json.dumps({"local_protocol": 1}), encoding="utf-8"
    )
    monkeypatch.setattr(cli, "_SESSION_FRONTEND_DIR", source)
    output = tmp_path / "site"
    args = ["pack", str(script), "-o", str(output)]
    if cache_override:
        args += [
            "--blitnoi.protocol.cachePolicy",
            "private-fresh",
            "--blitnoi.protocol.cacheMaxAge",
            "73",
            "--blitnoi.protocol.localMediaMaxBytes",
            "8192",
        ]
    try:
        with pytest.raises(SystemExit) as result:
            cli.main(args)
        assert result.value.code == 0
        manifest = json.loads((output / "blitnoi-app.json").read_text(encoding="utf-8"))
        assert "session_protocol" not in manifest
        assert manifest["payload_cache_policy"] == (
            "private-fresh" if cache_override else "sensitive"
        )
        assert manifest["payload_cache_max_age_secs"] == (73 if cache_override else 41)
        assert manifest["local_media_max_bytes"] == (8192 if cache_override else 16384)
    finally:
        _config.load(None, {})


@pytest.mark.parametrize(
    ("policy", "age"),
    [
        ("unknown", 300),
        ("private", -1),
        ("public", 31536001),
        ("private", True),
        ("sensitive", 0.5),
    ],
)
def test_pack_rejects_invalid_cache_policy_before_replacing_output(
    tmp_path, policy, age
):
    output = tmp_path / "site"
    output.mkdir()
    (output / "keep").write_text("keep", encoding="utf-8")
    with pytest.raises(ValueError, match=r"blitnoi\.protocol\.cache"):
        _pack.pack(
            tmp_path / "app.py",
            output,
            frontend_dir=tmp_path / "frontend",
            options=_pack.Options(
                wheels=[],
                payload_cache_policy=policy,
                payload_cache_max_age_secs=age,
            ),
            force=True,
        )
    assert (output / "keep").read_text(encoding="utf-8") == "keep"


@pytest.mark.parametrize("budget", [True, 4095, 1073741825, 4096.5])
def test_pack_rejects_invalid_media_budget_before_replacing_output(tmp_path, budget):
    output = tmp_path / "site"
    output.mkdir()
    (output / "keep").write_text("keep", encoding="utf-8")
    with pytest.raises(ValueError, match="localMediaMaxBytes"):
        _pack.pack(
            tmp_path / "app.py",
            output,
            frontend_dir=tmp_path / "frontend",
            options=_pack.Options(wheels=[], local_media_max_bytes=budget),
            force=True,
        )
    assert (output / "keep").read_text(encoding="utf-8") == "keep"


def test_a_script_alone_is_packed_with_the_frontend_and_the_shim(
    tmp_path, wheel, frontend
):
    script = tmp_path / "app.py"
    script.write_text("import blitnoi as st\nst.write('hi')\n", encoding="utf-8")
    output = tmp_path / "site"
    files = _pack.pack(
        script, output, frontend_dir=frontend, options=_pack.Options(wheels=[])
    )
    assert files > 100
    index = (output / "index.html").read_text(encoding="utf-8")
    assert index.index("blitnoi-shim.js") < index.index('<script type="module"')
    for name in ("blitnoi-shim.js", "blitnoi-worker.js", "blitnoi-sw.js"):
        assert (output / name).is_file()
    assert (output / "wheels" / wheel.name).is_file()
    assert (output / "app" / "app.py").read_text(encoding="utf-8") == script.read_text(
        encoding="utf-8"
    )
    manifest = json.loads((output / "blitnoi-app.json").read_text(encoding="utf-8"))
    assert manifest["script"] == "/app/app.py"
    assert manifest["files"] == {"/app/app.py": "./app/app.py"}
    assert manifest["wheels"] == [f"./wheels/{wheel.name}"]
    assert manifest["pyodide"] == _pack.PYODIDE_CDN
    assert "protobuf" in manifest["packages"]
    assert "micropip" not in manifest["packages"]


def test_an_app_folder_is_packed_as_an_archive(tmp_path, wheel, frontend):
    app = tmp_path / "app"
    (app / "src").mkdir(parents=True)
    (app / "src" / "main.py").write_text("import blitnoi as st\n", encoding="utf-8")
    (app / "data").mkdir()
    (app / "data" / "rows.csv").write_text("a\n1\n", encoding="utf-8")
    (app / "src" / "__pycache__").mkdir()
    (app / "src" / "__pycache__" / "x.pyc").write_bytes(b"")
    (app / "data" / "rows.csv.lock").write_text("", encoding="utf-8")
    output = tmp_path / "site"
    _pack.pack(
        app / "src" / "main.py",
        output,
        frontend_dir=frontend,
        options=_pack.Options(
            wheels=[], app_dir=app, micropip=["plotly"], sys_path=["lib"]
        ),
    )
    manifest = json.loads((output / "blitnoi-app.json").read_text(encoding="utf-8"))
    assert manifest["script"] == "/app/src/main.py"
    assert manifest["archive"] == "./app.zip"
    assert manifest["root"] == "/app"
    assert manifest["sys_path"] == ["/app/lib"]
    assert manifest["micropip"] == ["plotly"]
    assert "micropip" in manifest["packages"]
    names = sorted(zipfile.ZipFile(output / "app.zip").namelist())
    assert names == ["data/rows.csv", "src/main.py"]


def test_the_output_is_replaced_only_when_forced(tmp_path, wheel, frontend):
    script = tmp_path / "app.py"
    script.write_text("import blitnoi as st\n", encoding="utf-8")
    output = tmp_path / "site"
    output.mkdir()
    (output / "old").write_text("", encoding="utf-8")
    with pytest.raises(FileExistsError):
        _pack.pack(
            script, output, frontend_dir=frontend, options=_pack.Options(wheels=[])
        )
    _pack.pack(
        script,
        output,
        frontend_dir=frontend,
        options=_pack.Options(wheels=[]),
        force=True,
    )
    assert not (output / "old").exists()


def test_the_components_a_script_declares_are_found_and_packed(
    tmp_path, wheel, frontend
):
    component = tmp_path / "widget" / "build"
    component.mkdir(parents=True)
    (component / "index.html").write_text("<html></html>", encoding="utf-8")
    script = tmp_path / "app.py"
    script.write_text(
        "import blitnoi as st\n"
        "from blitnoi.components import v1 as components\n"
        f"widget = components.declare_component('widget', path={str(component)!r})\n"
        "widget(key='w')\n",
        encoding="utf-8",
    )
    output = tmp_path / "site"
    _pack.pack(
        script,
        output,
        frontend_dir=frontend,
        options=_pack.Options(wheels=[], discover=True),
    )
    assert (output / "component" / "app.widget" / "index.html").is_file()


def test_the_browser_wheel_is_of_this_version():
    # The browser tests run the wheel as it was last built, which git
    # ignores: one of an older version runs an older package, and what broke
    # since in the browser goes unseen. A wheel of 0.17.0 hid for five
    # versions that a multipage app no longer started there.
    packaged = _pack.packaged_wheel()
    if packaged is None:
        pytest.skip("no browser wheel in this checkout")
    assert packaged.name.split("-")[1] == _blitnoi.__version__, (
        "the browser wheel is stale: rebuild it with scripts/build-wasm-wheel.sh"
    )


def test_the_command_line_packs_and_reports(tmp_path, frontend):
    if _pack.packaged_wheel() is None:
        pytest.skip("no browser wheel in this checkout")
    script = tmp_path / "app.py"
    script.write_text("import blitnoi as st\nst.write('hi')\n", encoding="utf-8")
    run = subprocess.run(
        [
            str(Path(sys.executable).parent / "blitnoi"),
            "pack",
            str(script),
            "-o",
            str(tmp_path / "site"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == 0, run.stderr
    assert run.stdout.startswith("Wrote ")


def test_a_persisted_folder_goes_in_the_manifest_and_needs_the_app_folder(
    tmp_path, wheel, frontend
):
    app = tmp_path / "app"
    (app / "data").mkdir(parents=True)
    (app / "app.py").write_text("import blitnoi as st\n", encoding="utf-8")
    output = tmp_path / "site"
    _pack.pack(
        app / "app.py",
        output,
        frontend_dir=frontend,
        options=_pack.Options(wheels=[], app_dir=app, persist=["data"]),
    )
    assert json.loads((output / "blitnoi-app.json").read_text(encoding="utf-8"))[
        "persist"
    ] == ["data"]
    with pytest.raises(ValueError, match="--app-dir"):
        _pack.pack(
            app / "app.py",
            tmp_path / "other",
            frontend_dir=frontend,
            options=_pack.Options(wheels=[], persist=["data"]),
        )
    with pytest.raises(ValueError, match="no such folder"):
        _pack.pack(
            app / "app.py",
            tmp_path / "other",
            frontend_dir=frontend,
            options=_pack.Options(wheels=[], app_dir=app, persist=["missing"]),
        )


def test_a_secrets_file_stops_the_pack(tmp_path, wheel, frontend):
    app = tmp_path / "app"
    (app / ".streamlit").mkdir(parents=True)
    (app / ".streamlit" / "secrets.toml").write_text('token = "x"\n', encoding="utf-8")
    (app / "app.py").write_text("import blitnoi as st\n", encoding="utf-8")
    with pytest.raises(ValueError, match="secrets"):
        _pack.pack(
            app / "app.py",
            tmp_path / "site",
            frontend_dir=frontend,
            options=_pack.Options(wheels=[], app_dir=app),
        )
    assert not (tmp_path / "site" / "app.zip").exists()


def test_the_script_config_goes_with_a_script_alone(tmp_path, wheel, frontend):
    (tmp_path / ".streamlit").mkdir()
    (tmp_path / ".streamlit" / "config.toml").write_text(
        '[theme]\nprimaryColor = "#123456"\n', encoding="utf-8"
    )
    script = tmp_path / "app.py"
    script.write_text("import blitnoi as st\n", encoding="utf-8")
    output = tmp_path / "site"
    _pack.pack(script, output, frontend_dir=frontend, options=_pack.Options(wheels=[]))
    manifest = json.loads((output / "blitnoi-app.json").read_text(encoding="utf-8"))
    assert (
        manifest["files"]["/app/.streamlit/config.toml"]
        == "./app/.streamlit/config.toml"
    )
    assert (
        (output / "app" / ".streamlit" / "config.toml")
        .read_text(encoding="utf-8")
        .startswith("[theme]")
    )
