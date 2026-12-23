# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Static snapshots of an app page, a Blitnoï extension
(docs/specs/speci_issue_611.md): what a snapshot holds and hides, its
formats, AppTest.export() and `blitnoi export`."""

import base64
import gzip
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from blitnoi import _export
from blitnoi.cli import _SESSION_FRONTEND_DIR
from blitnoi.errors import StreamlitAPIException
from blitnoi.proto.ForwardMsg_pb2 import ForwardMsg, ForwardMsgList
from blitnoi.testing.v1 import AppTest

FRONTEND = Path(_SESSION_FRONTEND_DIR)
SNAPSHOT_FORMAT = '<meta name="blitnoi-snapshot-format" content="1">'
SCRIPT = """\
import numpy as np
import blitnoi as bn

bn.title("Sales report")
bn.sidebar.selectbox("Region", ["EU", "US"])
bn.image(np.zeros((2, 2, 3), dtype=np.uint8))
bn.button("Refresh")
"""


pytestmark = pytest.mark.skipif(
    not (FRONTEND / "BUILD.json").is_file(), reason="build the frontend first"
)


@pytest.fixture(autouse=True)
def rendered(monkeypatch):
    """The messages each export renders into its Snapshot, as the page
    showed them once the server is hidden: what the tests read. The
    Snapshot's own rendering has its browser tests
    (test_session_protocol_browser.py)."""
    renders = []
    render = _export._blitnoi.render_snapshot

    def recorded(protos, widgets=None):
        output = render(protos, widgets)
        renders.append((protos, output))
        return output

    monkeypatch.setattr(_export._blitnoi, "render_snapshot", recorded)
    return renders


@pytest.fixture
def app(tmp_path):
    script = tmp_path / "report.py"
    script.write_text(SCRIPT, encoding="utf-8")
    return script


def messages_of(site, rendered):
    """The messages the site's Snapshot was rendered from."""
    protos, output = rendered[-1]
    assert (site / "data" / "protos.pb").read_bytes() == output
    return ForwardMsgList.FromString(protos).messages


def elements(messages):
    return [
        message.delta.new_element
        for message in messages
        if message.HasField("delta") and message.delta.HasField("new_element")
    ]


def test_a_site_holds_the_bundle_the_page_and_its_media(app, tmp_path, rendered):
    at = AppTest.from_file(str(app)).run()

    site = at.export(tmp_path / "out")

    assert site == tmp_path / "out"
    for name in ("favicon.png", "LICENSE", "NOTICES"):
        assert (site / name).read_bytes() == (FRONTEND / name).read_bytes()
    bundle = sorted(path.relative_to(FRONTEND) for path in FRONTEND.rglob("*.js"))
    assert (
        sorted(path.relative_to(site) for path in site.glob("static/**/*.js")) == bundle
    )
    index = (site / "index.html").read_text(encoding="utf-8")
    assert "staticAppId" in index
    assert index.replace(f"\n    {_export._SCRIPT}", "", 1).replace(
        SNAPSHOT_FORMAT, "", 1
    ) == (FRONTEND / "index.html").read_text(encoding="utf-8")
    assert "Sales report" in [
        element.heading.body for element in elements(messages_of(site, rendered))
    ]
    assert len(list((site / "data" / "media").iterdir())) == 1


def test_the_snapshot_hides_the_server(app, tmp_path, rendered):
    site = AppTest.from_file(str(app)).run().export(tmp_path / "out")

    [started] = [m for m in messages_of(site, rendered) if m.HasField("new_session")]
    session = started.new_session
    assert session.main_script_path == "report.py"
    assert started.metadata.run.script_run_id == "snapshot"
    assert session.initialize.session_id == "snapshot"
    assert session.initialize.user_info.installation_id == ""
    assert session.initialize.environment_info.python_version == ""
    assert str(tmp_path) not in (site / "data" / "protos.pb").read_text(
        errors="ignore", encoding="utf-8"
    )


def test_the_sidebar_can_be_left_out(app, tmp_path, rendered):
    site = AppTest.from_file(str(app)).run().export(tmp_path / "out", sidebar=False)

    paths = [
        list(m.metadata.delta_path)
        for m in messages_of(site, rendered)
        if m.HasField("delta")
    ]
    assert paths
    assert all(path[:1] != [1] for path in paths)


def test_custom_components_are_replaced():
    component = ForwardMsg()
    component.metadata.delta_path.extend([0, 0])
    component.delta.new_element.component_instance.component_name = "stars"

    page = _export.snapshot([component], script_path="app.py")

    [message] = ForwardMsgList.FromString(page.protos).messages
    assert message.delta.new_element.alert.body == (
        "This custom component cannot be shown in a snapshot."
    )
    assert page.replaced_components == 1


def test_a_zip_is_the_same_for_the_same_page(app, tmp_path):
    first = AppTest.from_file(str(app)).run().export(tmp_path / "a.zip")
    second = AppTest.from_file(str(app)).run().export(tmp_path / "b.zip")

    assert first.read_bytes() == second.read_bytes()
    with zipfile.ZipFile(first) as archive:
        names = archive.namelist()
    assert names == sorted(names)
    assert "index.html" in names
    assert "data/protos.pb" in names


@pytest.mark.parametrize(
    ("path", "format", "message", "error_id"),
    [
        (
            "out",
            "docx",
            (
                "`format` must be one of 'site', 'zip', 'html', 'pdf', 'png', "
                "'xlsx', not 'docx'."
            ),
            "export-invalid-format",
        ),
    ],
)
def test_formats_are_checked(app, tmp_path, path, format, message, error_id):
    at = AppTest.from_file(str(app)).run()

    with pytest.raises(StreamlitAPIException) as info:
        at.export(tmp_path / path, format=format)

    assert str(info.value) == message
    assert info.value.error_id == error_id


def test_there_is_nothing_to_export_before_a_run(app, tmp_path):
    with pytest.raises(StreamlitAPIException) as info:
        AppTest.from_file(str(app)).export(tmp_path / "out")

    assert info.value.error_id == "export-no-page"


def blitnoi_export(*args, cwd):
    return subprocess.run(
        [sys.executable, "-m", "blitnoi", "export", *(str(arg) for arg in args)],
        capture_output=True,
        text=True,
        cwd=cwd,
        timeout=120,
        check=False,
    )


def test_the_command_writes_a_snapshot(app, tmp_path):
    result = blitnoi_export(app, "-o", "report.zip", cwd=tmp_path)

    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith(
        'Exported page "report" of report.py to report.zip ('
    )
    assert result.stdout.rstrip().endswith("MB, 1 media files).")
    assert zipfile.is_zipfile(tmp_path / "report.zip")

    again = blitnoi_export(app, "-o", "report.zip", cwd=tmp_path)
    assert again.returncode == 2
    assert "Output report.zip exists; use --force to replace it." in again.stderr
    assert (
        blitnoi_export(app, "-o", "report.zip", "--force", cwd=tmp_path).returncode == 0
    )


def test_force_replaces_only_what_an_export_wrote(app, tmp_path):
    assert blitnoi_export(app, "-o", "site", cwd=tmp_path).returncode == 0
    assert (tmp_path / "site" / "index.html").is_file()
    assert blitnoi_export(app, "-o", "site", "--force", cwd=tmp_path).returncode == 0

    # A folder of the user's, the project itself among them, is never removed.
    mine = tmp_path / "mine"
    mine.mkdir()
    (mine / "notes.txt").write_text("keep", encoding="utf-8")
    for output in ("mine", "."):
        result = blitnoi_export(app, "-o", output, "--force", cwd=tmp_path)
        assert result.returncode == 2
        assert "not a site that an export wrote" in result.stderr
    assert (mine / "notes.txt").read_text(encoding="utf-8") == "keep"
    assert app.is_file()

    # Nor a folder where a file was named.
    with pytest.raises(StreamlitAPIException) as raised:
        _export.check_replaceable(mine, "zip")
    assert raised.value.error_id == "export-output-not-replaceable"
    # Nor a file where a site was named.
    with pytest.raises(StreamlitAPIException, match="is a file, not a site"):
        _export.check_replaceable(mine / "notes.txt", "site")
    # What does not exist yet is fine, as is a file of a file format.
    _export.check_replaceable(tmp_path / "new", "site")
    _export.check_replaceable(mine / "notes.txt", "zip")


def test_the_command_reports_what_went_wrong(tmp_path):
    assert blitnoi_export(tmp_path / "missing.py", cwd=tmp_path).returncode == 2

    failing = tmp_path / "failing.py"
    failing.write_text(
        "import blitnoi as bn\nbn.text('before')\nraise ValueError('no data')\n",
        encoding="utf-8",
    )
    result = blitnoi_export(failing, "-o", "out", cwd=tmp_path)
    assert result.returncode == 1
    assert not (tmp_path / "out").exists()
    assert (
        blitnoi_export(failing, "-o", "out", "--allow-errors", cwd=tmp_path).returncode
        == 0
    )

    slow = tmp_path / "slow.py"
    slow.write_text(
        "import time\nimport blitnoi as bn\ntime.sleep(10)\n", encoding="utf-8"
    )
    assert blitnoi_export(slow, "--timeout", "1", cwd=tmp_path).returncode == 3


def test_a_single_file_holds_everything(app, tmp_path):
    at = AppTest.from_file(str(app)).run()

    first = at.export(tmp_path / "report.html")
    second = at.export(tmp_path / "again.htm")

    html = first.read_text(encoding="utf-8")
    assert first.read_bytes() == second.read_bytes()
    assert 'id="blitnoi-snapshot"' in html
    assert html.startswith(
        f"<!--\n{(FRONTEND / 'NOTICES').read_text(encoding='utf-8')}\n-->\n"
    )
    assert "modulepreload" not in html
    assert "./static/" not in html
    assert "./favicon.png" not in html
    # Fonts in older formats, and Source Serif, which no text here asks for,
    # are left out.
    assert 'format("woff")' not in html
    assert "font-family:Source Serif;" not in html


def test_a_single_file_keeps_source_serif_for_a_serif_theme():
    theme = ForwardMsg()
    theme.new_session.custom_theme.body_font = "serif"
    protos = ForwardMsgList(messages=[theme]).SerializeToString()

    html = _export._html(_export.Snapshot(protos)).decode()

    assert "font-family:Source Serif;" in html


def test_a_single_file_holds_the_page_s_media(app, tmp_path):
    at = AppTest.from_file(str(app)).run()

    html = at.export(tmp_path / "report.html").read_text(encoding="utf-8")

    packed = html.split('id="blitnoi-snapshot">', 1)[1].split("</script>", 1)[0]
    payload = json.loads(gzip.decompress(base64.b64decode(packed)))
    protos = base64.b64decode(payload["protos"])
    assert b"data:image/jpeg;base64," in protos
    assert b"/media/" not in protos
    assert payload["entry"] in payload["js"]
    assert not any(name.startswith("PlotlyChart.") for name in payload["js"])


def test_a_single_file_leaves_out_the_modules_the_page_does_not_need():
    modules = {
        "index.js": 'import"./a.js";import("./PlotlyChart.x.js")',
        "a.js": "",
        "PlotlyChart.x.js": 'import"./plotly.js"',
        "plotly.js": "",
    }
    empty = ForwardMsgList().SerializeToString()

    assert _export._needed_modules(modules, "index.js", empty, modules.__getitem__) == {
        "index.js",
        "a.js",
    }
    plotly = ForwardMsg()
    plotly.delta.new_element.plotly_chart.spec = "{}"
    with_plotly = ForwardMsgList(messages=[plotly]).SerializeToString()
    assert _export._needed_modules(
        modules, "index.js", with_plotly, modules.__getitem__
    ) == set(modules)


def test_a_schema_s_url_names_no_host(tmp_path):
    chart = ForwardMsg()
    chart.delta.new_element.vega_lite_chart.spec = (
        '{"$schema": "https://vega.github.io/schema/vega-lite/v6.json",'
        ' "data": {"url": "https://example.com/data.csv"}}'
    )

    assert _export.snapshot([chart], script_path=str(tmp_path / "report.py")).hosts == [
        "example.com"
    ]


@pytest.mark.parametrize("sidebar", [False, True])
def test_snapshot_owns_its_messages_and_preserves_order_and_payloads(sidebar):
    main = ForwardMsg()
    main.metadata.delta_path.extend([0, 0])
    main.delta.new_element.dataframe.arrow_data.data = b"arrow data" * 10_000
    side = ForwardMsg()
    side.metadata.delta_path.extend([1, 0])
    side.delta.new_element.markdown.body = "Sidebar"
    component = ForwardMsg()
    component.metadata.delta_path.extend([0, 1])
    component.delta.new_element.component_instance.component_name = "custom"
    last = ForwardMsg()
    last.metadata.delta_path.extend([0, 2])
    last.delta.new_element.text.body = "Last"
    messages = [side, main, side, component, last, side]
    original = [message.SerializeToString(deterministic=True) for message in messages]
    page = _export.snapshot(messages, script_path="app.py", sidebar=sidebar)
    result = ForwardMsgList.FromString(page.protos).messages
    expected_paths = (
        [[1, 0], [0, 0], [1, 0], [0, 1], [0, 2], [1, 0]]
        if sidebar
        else [[0, 0], [0, 1], [0, 2]]
    )
    assert [list(message.metadata.delta_path) for message in result] == expected_paths
    assert (
        next(
            message
            for message in result
            if message.delta.new_element.HasField("dataframe")
        )
        == main
    )
    assert page.replaced_components == 1
    assert [
        message.SerializeToString(deterministic=True) for message in messages
    ] == original
    assert (
        _export.snapshot(messages, script_path="app.py", sidebar=sidebar).protos
        == page.protos
    )
    main.delta.new_element.dataframe.arrow_data.data = b"changed"
    assert (
        next(
            message
            for message in result
            if message.delta.new_element.HasField("dataframe")
        ).delta.new_element.dataframe.arrow_data.data
        == b"arrow data" * 10_000
    )


def test_excluded_sidebar_still_reports_browser_storage_without_mutating_input():
    message = ForwardMsg()
    message.metadata.delta_path.extend([1, 0])
    message.delta.new_element.text.body = "Sidebar"
    # Unknown length-delimited field 1003, as emitted by the Rust server.
    encoded = message.SerializeToString() + b"\xda\x3e\x01x"
    message.ParseFromString(encoded)
    before = message.SerializeToString(deterministic=True)
    page = _export.snapshot([message], script_path="app.py", sidebar=False)
    assert page.used_client_storage
    assert not ForwardMsgList.FromString(page.protos).messages
    assert message.SerializeToString(deterministic=True) == before


def test_module_loading_skips_excluded_and_unreachable_files_and_handles_cycles():
    modules = {
        "index.js": 'import"./a.js";import("./a.js");import("./PlotlyChart.x.js")',
        "a.js": 'import"./index.js"',
        "PlotlyChart.x.js": 'import"./plotly.js"',
        "plotly.js": "",
        "unused.js": "",
    }
    reads = []

    def read(name):
        reads.append(name)
        assert name in {"index.js", "a.js"}
        return modules[name]

    result = _export._needed_modules(modules, "index.js", b"", read)
    assert result == {"index.js", "a.js"}
    assert reads == ["index.js", "a.js"]


def test_html_reads_only_embedded_modules_once_and_refreshes_between_exports(
    monkeypatch,
):
    reads = []
    revision = "first"
    original = Path.read_text

    def read(path, *args, **kwargs):
        text = original(path, *args, **kwargs)
        if path.suffix == ".js":
            reads.append(path.name)
            text += f"\n// export revision {revision}\n"
        return text

    monkeypatch.setattr(Path, "read_text", read)
    page = _export.Snapshot(b"")
    for revision in ("first", "second"):
        reads.clear()
        html = _export._html(page).decode()
        packed = html.split('id="blitnoi-snapshot">', 1)[1].split("</script>", 1)[0]
        payload = json.loads(gzip.decompress(base64.b64decode(packed)))
        assert set(reads) == set(payload["js"])
        assert len(reads) == len(set(reads))
        assert all(
            f"// export revision {revision}" in text for text in payload["js"].values()
        )
        assert not any(name.startswith("PlotlyChart.") for name in reads)
