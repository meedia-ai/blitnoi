# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""PDF and PNG exports of an app page, a Blitnoï extension
(docs/specs/speci_issue_11832.md): their options, the report layout, and
the command's statuses; what needs no browser."""

import io
import json
import math
import re
import subprocess
import sys
from pathlib import Path

import pyarrow as pa
import pytest

import blitnoi as bn
from blitnoi import _config, _export, _render, _report
from blitnoi.cli import _SESSION_FRONTEND_DIR
from blitnoi.errors import StreamlitAPIException
from blitnoi.proto.Block_pb2 import Block
from blitnoi.testing.v1 import AppTest

SCRIPT = """\
import pandas as pd
import blitnoi as bn

bn.title("Report")
first, second = bn.tabs(["Summary", "Details"])
first.write("In the first tab")
second.write("In the second tab")
with bn.expander("More"):
    bn.write("In the expander")
with bn.popover("Filters"):
    bn.write("In the popover")
frame = pd.DataFrame(
    {"week": range(1, 201), "sales": [100 + i / 3 for i in range(200)],
     "secret": ["x"] * 200, "label": [f"ROW-{i:03d}" for i in range(1, 201)]}
)
bn.dataframe(
    frame,
    column_order=["label", "sales", "week"],
    column_config={
        "secret": None,
        "sales": bn.column_config.NumberColumn("Sales (€)", format="euro"),
        "week": "Week",
    },
    hide_index=True,
)
"""


def page_of(script=SCRIPT, **options):
    at = AppTest.from_string(script).run()
    return _export.snapshot(at._last_messages, script_path=None, **options)


def deltas(page):
    from blitnoi.proto.ForwardMsg_pb2 import ForwardMsgList

    return [
        message.delta
        for message in ForwardMsgList.FromString(page.protos).messages
        if message.HasField("delta")
    ]


def blocks(page):
    return [delta.add_block for delta in deltas(page) if delta.HasField("add_block")]


def elements(page):
    return [
        delta.new_element for delta in deltas(page) if delta.HasField("new_element")
    ]


def read(data):
    return pa.ipc.open_stream(io.BytesIO(data)).read_all()


# The options (FR-3, FR-12).


def test_the_defaults_are_a4_and_the_report_layout():
    options = _render.options("pdf", {})
    assert options == _render.RenderOptions()
    assert (options.layout, options.paper, options.max_rows) == ("report", "a4", 10_000)
    assert _render.options("zip", {}) is None


@pytest.mark.parametrize(
    ("format", "given", "message"),
    [
        ("zip", {"paper": "a4"}, "`paper` applies to the pdf format only."),
        ("png", {"landscape": True}, "`landscape` applies to the pdf format only."),
        ("pdf", {"width": 800}, "`width` applies to the png format only."),
        (
            "html",
            {"layout": "screen"},
            "`layout` applies to the pdf and png formats only.",
        ),
        (
            "pdf",
            {"layout": "screen", "max_rows": 5},
            "`max_rows` applies to the report layout only.",
        ),
    ],
)
def test_an_option_of_another_format_is_refused(format, given, message):
    with pytest.raises(StreamlitAPIException) as info:
        _render.options(format, given)
    assert str(info.value) == message
    assert info.value.error_id == "export-option-format"


def test_the_command_names_its_flags():
    with pytest.raises(StreamlitAPIException, match=r"^--paper applies"):
        _render.options("zip", {"paper": "a4"}, flags=True)
    with pytest.raises(StreamlitAPIException, match=r"^--no-footer applies"):
        _render.options("png", {"footer": False}, flags=True)


@pytest.mark.parametrize(
    ("given", "message"),
    [
        (
            {"paper": "b5"},
            (
                "`paper` must be one of 'a4', 'letter', 'legal', 'a3', 'a5', "
                "'tabloid', not 'b5'."
            ),
        ),
        (
            {"layout": "print"},
            "`layout` must be one of 'report', 'screen', not 'print'.",
        ),
        ({"max_rows": -1}, "`max_rows` must be a whole number, 0 or more, not -1."),
        ({"render_timeout": 0}, "`render_timeout` must be a positive number, not 0."),
    ],
)
def test_an_invalid_value_is_refused(given, message):
    with pytest.raises(StreamlitAPIException) as info:
        _render.options("pdf", given)
    assert str(info.value) == message
    assert info.value.error_id == "export-invalid-option"


def test_names_and_case():
    assert _render.options("pdf", {"paper": "Letter"}).paper == "letter"
    assert _render.options("png", {"width": 800.0}).width == 800
    with pytest.raises(StreamlitAPIException) as info:
        _render.options("png", {"width": 0})
    assert info.value.error_id == "export-invalid-option"


def test_the_format_follows_the_path():
    assert _export.format_of("report.pdf", None) == "pdf"
    assert _export.format_of("report.PNG", None) == "png"
    with pytest.raises(StreamlitAPIException, match="'pdf', 'png', 'xlsx', not 'jpg'"):
        _export.format_of("report.jpg", "jpg")


# The report layout (FR-4).


def test_the_report_layout_opens_what_a_reader_of_paper_cannot_click():
    page = page_of(report=True, max_rows=0)

    kinds = [block.WhichOneof("type") for block in blocks(page)]
    assert "tab_container" not in kinds
    assert "tab" not in kinds
    assert "popover" not in kinds
    assert Block.FlexContainer.VERTICAL in [
        block.flex_container.direction
        for block in blocks(page)
        if block.HasField("flex_container")
    ]
    expanders = {
        block.expandable.label: block.expandable.expanded
        for block in blocks(page)
        if block.HasField("expandable")
    }
    assert expanders == {
        "Summary": True,
        "Details": True,
        "More": True,
        "Filters": True,
    }


def test_the_screen_layout_leaves_the_page_as_it_is():
    page = page_of()
    kinds = [block.WhichOneof("type") for block in blocks(page)]
    assert {"tab_container", "tab", "popover"} <= set(kinds)
    assert [element.WhichOneof("type") for element in elements(page)].count(
        "dataframe"
    ) == 1


def test_the_report_layout_keeps_the_delta_paths():
    at = AppTest.from_string(SCRIPT).run()
    plain = _export.snapshot(at._last_messages, script_path=None)
    report = _export.snapshot(at._last_messages, script_path=None, report=True)
    from blitnoi.proto.ForwardMsg_pb2 import ForwardMsgList

    def paths(page):
        return [
            list(message.metadata.delta_path)
            for message in ForwardMsgList.FromString(page.protos).messages
            if message.HasField("delta")
        ]

    assert paths(plain) == paths(report)


def test_a_dataframe_becomes_a_table_of_the_columns_it_showed():
    page = page_of(report=True, max_rows=0)

    [table] = [element.table for element in elements(page) if element.HasField("table")]
    assert "dataframe" not in [element.WhichOneof("type") for element in elements(page)]
    assert table.hide_index
    data = read(table.arrow_data.data)
    assert [name for name in data.column_names if not name.startswith("__")] == [
        "label",
        "Sales (€)",
        "Week",
    ]
    assert data.num_rows == 200
    shown = read(table.arrow_data.styler.display_values).to_pandas()
    assert list(shown.iloc[0]) == ["ROW-001", "€100.00", "1"]
    assert shown.iloc[1, 1] == "€100.33"
    assert not table.arrow_data.styler.caption


def test_a_table_is_cut_and_says_so():
    page = page_of(report=True, max_rows=50)

    [table] = [element.table for element in elements(page) if element.HasField("table")]
    assert read(table.arrow_data.data).num_rows == 50
    assert read(table.arrow_data.styler.display_values).num_rows == 50
    assert table.arrow_data.styler.caption == "Showing the first 50 of 200 rows."
    assert [cut[:3] for cut in page.cuts] == [(1, 50, 200)]


def test_the_command_warns_of_a_cut(capsys):
    page = page_of(report=True, max_rows=50)
    _export.warn(page)
    assert 'Warning: Dataframe 1 of page "' in capsys.readouterr().err


def test_a_lazy_dataframe_loads_only_the_rows_it_shows():
    script = (
        "import pandas as pd\nimport blitnoi as bn\n"
        "bn.dataframe(pd.DataFrame({'n': range(50_000)}), lazy=True)\n"
    )
    page = page_of(script, report=True, max_rows=10_000)

    [table] = [element.table for element in elements(page) if element.HasField("table")]
    assert read(table.arrow_data.data).num_rows == 10_000
    assert table.arrow_data.styler.caption == (
        "Showing the first 10,000 of 50,000 rows."
    )


def test_a_styled_dataframe_keeps_its_display_values():
    script = (
        "import pandas as pd\nimport blitnoi as bn\n"
        "frame = pd.DataFrame({'x': [1.5, 2.25, 3.0]})\n"
        "bn.dataframe(frame.style.format('{:.3f} kg'))\n"
    )
    page = page_of(script, report=True, max_rows=2)

    [table] = [element.table for element in elements(page) if element.HasField("table")]
    shown = read(table.arrow_data.styler.display_values).to_pandas()
    assert list(shown["x"]) == ["1.500 kg", "2.250 kg"]
    assert table.arrow_data.styler.caption == "Showing the first 2 of 3 rows."


def test_a_data_editor_prints_as_a_table():
    script = (
        "import pandas as pd\nimport blitnoi as bn\n"
        "bn.data_editor(pd.DataFrame({'x': [1, 2]}))\n"
    )
    page = page_of(script, report=True)
    assert [element.WhichOneof("type") for element in elements(page)] == ["table"]


# The text of a cell, as the grid writes it (§9, Q5).


@pytest.mark.parametrize(
    ("value", "format", "step", "text"),
    [
        (101.26, None, None, "101.26"),
        (1 / 3, None, None, "0.3333"),
        (0.0000123, None, None, "0.00001"),
        (3.0, None, None, "3"),
        (12345.678, None, None, "12345.678"),
        (2.5, None, 1, "3"),
        (2.456, None, 0.01, "2.46"),
        (1234.5, "plain", None, "1234.5"),
        (1234.5678, "localized", None, "1,234.568"),
        (0.1234, "percent", None, "12.34%"),
        (0.5, "percent", None, "50%"),
        (1234.5, "dollar", None, "$1,234.50"),
        (-1234.5, "dollar", None, "-$1,234.50"),
        (1234.5, "euro", None, "€1,234.50"),
        (1234.5, "yen", None, "¥1,235"),
        (-1234.5, "accounting", None, "(1,234.50)"),
        (math.pi, "%.2f kg", None, "3.14 kg"),
        (42.9, "%d items", None, "42 items"),
        (5.0, "%.1f%%", None, "5.0%"),
        (1234.5, "%e", None, "1234.5"),
        (1234.5, "compact", None, "1234.5"),
        (math.nan, None, None, "None"),
        (7, None, None, "7"),
        (True, None, None, "True"),
        ("text", None, None, "text"),
    ],
)
def test_cells_read_as_in_the_grid(value, format, step, text):
    assert _report._text(value, format, step) == text


# The renderer's pieces.


def test_a_pdf_counts_its_sheets_from_its_page_tree():
    pdf = (
        b"<</Type /Pages /Kids [3 0 R 4 0 R] /Count 7>> "
        b"<</Type /Pages /Parent 2 0 R /Count 4>> "
        b"<</Type /Outlines /Count 12>>"
    )
    assert _render.page_count(pdf) == 7


def test_the_print_stylesheet_goes_in_the_snapshot_s_own_page():
    index = (Path(_SESSION_FRONTEND_DIR) / "index.html").read_bytes()
    styled = _render.with_print_style(index)
    assert styled.count(b"@media print") == 1
    assert styled.replace(_render.PRINT_STYLE.encode() + b"\n  ", b"", 1) == index


def test_the_bundle_has_what_the_renderer_reads():
    # C-4: the stylesheet's test IDs and the attributes of readiness.
    bundle = "".join(
        path.read_text(encoding="utf-8")
        for path in (Path(_SESSION_FRONTEND_DIR) / "static").glob("js/*.js")
    )
    for test_id in _render.TEST_IDS:
        assert f"`{test_id}`" in bundle, test_id
    for attribute in _render.APP_ATTRIBUTES:
        assert f'"{attribute}"' in bundle, attribute
    assert "STATIC_CONNECTED=`STATIC_CONNECTED`" in bundle
    assert "NOT_RUNNING=`notRunning`" in bundle
    for script in (_render._PENDING, _render._HEIGHT):
        assert set(re.findall(r'data-testid="(\w+)"', script)) <= set(_render.TEST_IDS)


def test_the_caption_is_in_the_template_of_the_catalogs():
    template = Path(__file__).parents[1] / "docs" / "i18n" / "blitnoi-builtins.pot"
    assert f'msgid "{_report.CAPTION}"' in template.read_text(encoding="utf-8")


# Configuration (FR-13).


@pytest.mark.parametrize(
    ("key", "default"),
    [
        ("blitnoi.export.browser", "chromium"),
        ("blitnoi.export.browserSandbox", True),
        ("blitnoi.export.maxRenders", 2),
        ("blitnoi.export.renderRemoteContent", False),
    ],
)
def test_the_options_are_the_server_s(key, default):
    assert bn.get_option(key) == default
    with pytest.raises(StreamlitAPIException) as info:
        bn.set_option(key, default)
    assert info.value.error_id == "config-option-not-scriptable"


# Errors without a browser.


def test_without_playwright_the_error_says_what_to_install(monkeypatch):
    real_import = __import__

    def no_playwright(name, *args, **kwargs):
        if name.startswith("playwright"):
            raise ModuleNotFoundError(name=name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", no_playwright)
    page = page_of(report=True)
    with pytest.raises(StreamlitAPIException) as info:
        _export.to_bytes(page, "pdf")
    assert info.value.error_id == "export-no-renderer"
    assert 'pip install "blitnoi[pdf]" && playwright install chromium' in str(
        info.value
    )


def blitnoi_export(*args, cwd, env=None):
    import os

    return subprocess.run(
        [sys.executable, "-m", "blitnoi", "export", *(str(arg) for arg in args)],
        capture_output=True,
        text=True,
        cwd=cwd,
        timeout=180,
        check=False,
        env={**os.environ, **(env or {})},
    )


def test_the_command_refuses_an_option_of_another_format(tmp_path):
    script = tmp_path / "report.py"
    script.write_text("import blitnoi as bn\nbn.write('hi')\n", encoding="utf-8")

    result = blitnoi_export(script, "-o", "report.zip", "--paper", "a4", cwd=tmp_path)
    assert result.returncode == 2
    assert "--paper applies to the pdf format only." in result.stderr
    assert not (tmp_path / "report.zip").exists()

    result = blitnoi_export(script, "-o", "r.png", "--layout", "print", cwd=tmp_path)
    assert result.returncode == 2
    assert "--layout must be one of 'report', 'screen'" in result.stderr


def test_the_command_exits_with_4_without_a_renderer(tmp_path):
    script = tmp_path / "report.py"
    script.write_text("import blitnoi as bn\nbn.write('hi')\n", encoding="utf-8")
    # A browser path that does not exist.
    result = blitnoi_export(
        script,
        "-o",
        "report.pdf",
        "--blitnoi.export.browser",
        str(tmp_path / "no-browser"),
        cwd=tmp_path,
    )
    assert result.returncode == 4, result.stderr
    assert "need a browser" in result.stderr
    assert not (tmp_path / "report.pdf").exists()


def test_the_render_errors_map_to_statuses():
    from blitnoi import cli

    assert cli._RENDER_STATUSES == {
        "export-render-timeout": 3,
        "export-no-renderer": 4,
        "export-renderer-failed": 4,
        "export-image-too-tall": 2,
        "export-no-xlsxwriter": 4,
    }


def test_in_app_pdf_options_are_checked():
    _config._set_option("blitnoi.export.inAppSnapshots", True, "config.toml")
    try:
        with pytest.raises(StreamlitAPIException) as info:
            bn.ext.export.snapshot(format="zip", paper="a4")
        assert info.value.error_id == "export-option-format"
        with pytest.raises(StreamlitAPIException) as info:
            bn.ext.export.snapshot(format="jpg")
        assert info.value.error_id == "export-invalid-format"
        assert "'pdf', 'png'" in str(info.value)
    finally:
        _config._reset()


def test_the_column_config_of_a_position():
    config = json.dumps({"_pos:1": {"label": "First"}})
    table = pa.table({"a": [1.5], "b": [2]})
    data, display = _report._columns(table, json.loads(config), [], False)
    assert read(data).column_names[:2] == ["First", "b"]
    assert display is not None


# Several pages in one PDF (FR-19 to FR-22).

MULTIPAGE = """\
import blitnoi as bn


def home():
    bn.title("HOME-TITLE")
    bn.write("HOME-CONTENT")


def sales():
    bn.title("SALES-TITLE")
    bn.sidebar.write("SALES-SIDEBAR")
    bn.session_state.visited = True


def costs():
    bn.title("COSTS-TITLE")
    bn.write(f"VISITED-{bn.session_state.get('visited', False)}")


page = bn.navigation(
    [bn.Page(home, title="Home"), bn.Page(sales, title="Sales"),
     bn.Page(costs, title="Costs")]
)
bn.sidebar.caption(f"SIDEBAR-{page.title}")
page.run()
"""


def combined_pages(names=("", "sales", "costs")):
    at = AppTest.from_string(MULTIPAGE).run()
    runs = _export.run_pages(at, list(names))
    return _export.combine(
        [_export.snapshot(messages, script_path=None) for messages in runs]
    )


def test_pages_go_one_below_the_other_in_blocks_of_their_own():
    from blitnoi.proto.ForwardMsg_pb2 import ForwardMsgList

    page = combined_pages()
    messages = ForwardMsgList.FromString(page.protos).messages
    blocks = [
        (list(m.metadata.delta_path), m.delta.add_block.id)
        for m in messages
        if m.HasField("delta")
        and m.delta.add_block.id.endswith(tuple(f"blitnoipage{n}" for n in (1, 2, 3)))
    ]
    assert blocks == [
        ([0, 0], "$$ID-page-blitnoipage1"),
        ([0, 1], "$$ID-page-blitnoipage2"),
        ([0, 2], "$$ID-page-blitnoipage3"),
    ]
    headings = {
        m.delta.new_element.heading.body: list(m.metadata.delta_path)
        for m in messages
        if m.HasField("delta") and m.delta.new_element.HasField("heading")
    }
    assert headings["HOME-TITLE"][:2] == [0, 0]
    assert headings["SALES-TITLE"][:2] == [0, 1]
    assert headings["COSTS-TITLE"][:2] == [0, 2]
    # One script: the frontend keeps every element.
    assert {m.metadata.active_script_hash for m in messages if m.HasField("delta")} == {
        m.new_session.page_script_hash for m in messages if m.HasField("new_session")
    }
    assert sum(m.HasField("new_session") for m in messages) == 1
    texts = [
        m.delta.new_element.markdown.body
        for m in messages
        if m.HasField("delta") and m.delta.new_element.HasField("markdown")
    ]
    # The sidebar is the first page's; the session state is shared.
    assert "SIDEBAR-Home" in texts
    assert "SIDEBAR-Sales" not in texts
    assert "SALES-SIDEBAR" not in texts
    assert "VISITED-True" in texts
    assert page.page_names == ["Home", "Sales", "Costs"]
    from blitnoi.proto.Navigation_pb2 import Navigation

    assert [m.navigation.position for m in messages if m.HasField("navigation")] == [
        Navigation.HIDDEN
    ]
    assert messages[-1].HasField("session_status_changed")


def test_one_page_is_the_page_itself():
    at = AppTest.from_string(MULTIPAGE).run()
    single = _export.snapshot(at._last_messages, script_path=None)
    assert _export.combine([single]) is single


def test_an_unknown_page_is_refused():
    at = AppTest.from_string(MULTIPAGE).run()
    with pytest.raises(StreamlitAPIException) as info:
        _export.run_pages(at, ["sales", "nope"])
    assert info.value.error_id == "export-unknown-page"
    assert str(info.value) == 'No page named "nope". Pages: "", "sales", "costs".'


def test_several_pages_go_in_a_pdf_only(tmp_path):
    at = AppTest.from_string(MULTIPAGE).run()
    with pytest.raises(StreamlitAPIException) as info:
        at.export(tmp_path / "all.zip", pages="all")
    assert info.value.error_id == "export-pages-format"
    assert (
        str(info.value)
        == "`pages` names several pages for the pdf format only, not zip."
    )


def test_the_cuts_name_their_page():
    script = MULTIPAGE.replace(
        'bn.title("COSTS-TITLE")',
        'bn.title("COSTS-TITLE")\n    bn.dataframe({"n": list(range(30))})',
    )
    at = AppTest.from_string(script).run()
    runs = _export.run_pages(at, ["", "costs"])
    page = _export.combine(
        [
            _export.snapshot(messages, script_path=None, report=True, max_rows=10)
            for messages in runs
        ]
    )
    assert page.cuts == [(1, 10, 30, "Costs")]


def test_the_command_checks_its_pages(tmp_path):
    script = tmp_path / "app.py"
    script.write_text(MULTIPAGE, encoding="utf-8")

    result = blitnoi_export(script, "-o", "a.zip", "--all-pages", cwd=tmp_path)
    assert result.returncode == 2
    assert (
        "--page names several pages for the pdf format only, not zip." in result.stderr
    )

    result = blitnoi_export(
        script, "-o", "a.pdf", "--all-pages", "--page", "sales", cwd=tmp_path
    )
    assert result.returncode == 2
    assert "--all-pages and --page cannot be used together." in result.stderr

    result = blitnoi_export(
        script, "-o", "a.pdf", "--page", "sales", "--page", "nope", cwd=tmp_path
    )
    assert result.returncode == 2
    assert 'No page named "nope".' in result.stderr

    # One page, in any format, as before.
    result = blitnoi_export(script, "-o", "s.zip", "--page", "sales", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert 'Exported page "Sales"' in result.stdout
