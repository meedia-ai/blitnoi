# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The data of an app page as an Excel workbook, a Blitnoï extension
(docs/specs/speci_issue_12325.md, AC-1 to AC-9)."""

import datetime
import os
import subprocess
import sys

import pytest

from blitnoi import _blitnoi, _config, _export, _workbook
from blitnoi.errors import StreamlitAPIException
from blitnoi.testing.v1 import AppTest

openpyxl = pytest.importorskip("openpyxl")
pytest.importorskip("xlsxwriter")

SCRIPT = """\
import datetime
import pandas as pd
import blitnoi as bn

bn.set_page_config(page_title="KPI")
bn.title("Weekly report")
bn.metric("Revenue", "1.2 M€", "+4 %")
bn.metric("Orders", "8,431")
bn.subheader("Orders")
bn.dataframe(
    pd.DataFrame({
        "week": range(1, 4),
        "secret": ["x"] * 3,
        "amount": [1234.5, 99.9, -5.0],
        "share": [0.1, 0.25, 0.65],
        "day": pd.date_range("2026-01-01", periods=3, tz="Europe/Paris"),
        "note": ["=1+1", "0123", None],
        "done": [True, False, True],
    }),
    column_order=["week", "amount", "share", "day", "note", "done"],
    hide_index=True,
    column_config={
        "secret": None,
        "amount": bn.column_config.NumberColumn("Amount", format="euro"),
        "share": bn.column_config.NumberColumn(format="percent"),
        "week": "Week",
    },
)
first, second = bn.tabs(["A", "B"])
with second:
    bn.header("Lookup")
    bn.table(pd.DataFrame({"x": [1, 2]}, index=pd.Index(["r1", "r2"], name="row")))
"""


def workbook(data):
    import io

    return openpyxl.load_workbook(io.BytesIO(data))


def export(tmp_path, script=SCRIPT, name="report.xlsx", **options):
    at = AppTest.from_string(script).run()
    return at.export(tmp_path / name, **options)


def rows(sheet):
    return [list(row) for row in sheet.iter_rows(values_only=True)]


def test_a_workbook_holds_the_page_s_tables(tmp_path):
    book = openpyxl.load_workbook(export(tmp_path))

    assert book.sheetnames == ["Contents", "Orders", "Lookup"]
    orders = book["Orders"]
    assert rows(orders)[0] == ["Week", "Amount", "share", "day", "note", "done"]
    assert rows(orders)[1] == [
        1,
        1234.5,
        0.1,
        datetime.datetime(2026, 1, 1),
        "=1+1",
        True,
    ]
    assert orders["B2"].number_format == '"€"#,##0.00'
    assert orders["C2"].number_format == "0.00%"
    # Midnights only: dates.
    assert orders["D2"].number_format == "yyyy-mm-dd"
    assert orders["E2"].data_type == "s"
    assert orders["E3"].value == "0123"
    assert orders["E4"].value is None
    assert orders.freeze_panes == "A2"
    assert orders.auto_filter.ref == "A1:F4"
    assert rows(book["Lookup"]) == [["row", "x"], ["r1", 1], ["r2", 2]]


def test_the_contents_sheet_lists_the_sheets_and_the_metrics(tmp_path):
    book = openpyxl.load_workbook(export(tmp_path))

    contents = book["Contents"]
    table = rows(contents)
    assert table[0][0] == "Weekly report"
    assert table[2] == ["Sheet", "Element", "Rows", "Columns", "Note"]
    assert table[3][:4] == ["Orders", "dataframe", 3, 6]
    assert table[4][:4] == ["Lookup", "table", 2, 2]
    assert contents["A4"].hyperlink.location == "'Orders'!A1"
    assert ["Metric", "Value", "Delta"] in [row[:3] for row in table]
    assert ["Revenue", "1.2 M€", "+4 %"] in [row[:3] for row in table]
    assert ["Orders", "8,431", None] in [row[:3] for row in table]


def test_the_same_page_gives_the_same_bytes(tmp_path):
    first = export(tmp_path, name="a.xlsx").read_bytes()
    second = export(tmp_path, name="b.xlsx").read_bytes()
    assert first == second


def test_a_lazy_dataframe_gives_all_its_rows(tmp_path):
    script = (
        "import pandas as pd\nimport blitnoi as bn\n"
        "bn.dataframe(pd.DataFrame({'n': range(50_000)}), lazy=True, hide_index=True)\n"
    )
    book = openpyxl.load_workbook(export(tmp_path, script), read_only=True)
    sheet = book["Table 1"]
    assert sheet.max_row == 50_001
    assert [row[0] for row in sheet.iter_rows(min_row=50_001, values_only=True)] == [
        49_999
    ]


def test_a_data_editor_is_named_as_such(tmp_path):
    script = (
        "import pandas as pd\nimport blitnoi as bn\n"
        "bn.data_editor(pd.DataFrame({'x': [1, 2]}))\n"
    )
    book = openpyxl.load_workbook(export(tmp_path, script))
    assert rows(book["Contents"])[3][:2] == ["Table 1", "data editor"]


def test_sheet_names():
    taken = {"contents"}
    long = "Sales / region: north and south, 2026 edition"
    first = _workbook.sheet_name(long, 1, taken)
    assert len(first) <= 31
    assert "/" not in first
    assert ":" not in first
    assert _workbook.sheet_name(long, 2, taken) == first[:27].rstrip() + " (2)"
    assert _workbook.sheet_name(None, 3, taken) == "Table 3"
    assert _workbook.sheet_name("Contents", 4, taken) == "Contents (2)"
    assert _workbook.sheet_name("History", 5, taken) == "History (2)"
    assert _workbook.plain("**Sales** of [the year](https://x) :material/star:") == (
        "Sales of the year"
    )


@pytest.mark.parametrize(
    ("config", "format"),
    [
        ({}, None),
        ({"step": 0.01}, "0.00"),
        ({"step": 1}, "0"),
        ({"format": "localized"}, "#,##0.00"),
        ({"format": "percent"}, "0.00%"),
        ({"format": "percent", "step": 0.001}, "0.0%"),
        ({"format": "dollar"}, '"$"#,##0.00'),
        ({"format": "yen"}, '"¥"#,##0'),
        ({"format": "accounting"}, "#,##0.00;(#,##0.00)"),
        ({"format": "scientific"}, "0.00E+00"),
        ({"format": "%.2f kg"}, '0.00" kg"'),
        ({"format": "$%d"}, '"$"0'),
        ({"format": "%.1f%%"}, '0.0"%"'),
        ({"format": "%e"}, None),
        ({"format": "compact"}, None),
    ],
)
def test_number_formats(config, format):
    assert _workbook.number_format(config) == format


def test_a_page_without_tables(tmp_path, capsys):
    path = export(tmp_path, "import blitnoi as bn\nbn.title('Nothing')\n")

    book = openpyxl.load_workbook(path)
    assert book.sheetnames == ["Contents"]
    assert rows(book["Contents"])[2][0] == "This page has no table."
    assert "the workbook holds its Contents sheet only" in capsys.readouterr().err


def test_values_that_excel_cannot_hold_as_they_are(tmp_path, capsys):
    script = (
        "import pandas as pd\nimport blitnoi as bn\n"
        "bn.table(pd.DataFrame({'v': [float('inf'), 2**60, 'x' * 40_000]}, dtype=object))\n"
    )
    book = openpyxl.load_workbook(export(tmp_path, script))
    values = [row[-1] for row in rows(book["Table 1"])[1:]]
    assert values[0] == "inf"
    assert values[1] == str(2**60)
    assert len(values[2]) == _workbook.MAX_TEXT
    assert "1 text was cut to Excel's 32,767 characters." in capsys.readouterr().err


def test_the_sidebar_can_be_left_out(tmp_path):
    script = (
        "import pandas as pd\nimport blitnoi as bn\n"
        "bn.sidebar.dataframe(pd.DataFrame({'s': [1]}))\n"
        "bn.dataframe(pd.DataFrame({'m': [1]}))\n"
    )
    assert len(openpyxl.load_workbook(export(tmp_path, script)).sheetnames) == 3
    book = openpyxl.load_workbook(export(tmp_path, script, "n.xlsx", sidebar=False))
    assert book.sheetnames == ["Contents", "Table 1"]
    assert rows(book["Table 1"])[0][-1] == "m"


def test_render_options_do_not_apply(tmp_path):
    with pytest.raises(StreamlitAPIException) as info:
        export(tmp_path, paper="a4")
    assert info.value.error_id == "export-option-format"


def test_the_format_follows_the_path():
    assert _export.format_of("report.xlsx", None) == "xlsx"
    assert _export._CONTENT_TYPES["xlsx"] == _workbook.MIME


def test_without_xlsxwriter_the_error_says_what_to_install(monkeypatch, tmp_path):
    real_import = __import__

    def no_writer(name, *args, **kwargs):
        if name == "xlsxwriter":
            raise ModuleNotFoundError(name=name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", no_writer)
    with pytest.raises(StreamlitAPIException) as info:
        export(tmp_path)
    assert info.value.error_id == "export-no-xlsxwriter"
    assert 'pip install "blitnoi[xlsx]"' in str(info.value)


def blitnoi_export(*args, cwd, env=None):
    return subprocess.run(
        [sys.executable, "-m", "blitnoi", "export", *(str(arg) for arg in args)],
        capture_output=True,
        text=True,
        cwd=cwd,
        timeout=120,
        check=False,
        env={**os.environ, **(env or {})},
    )


def test_the_command_writes_a_workbook(tmp_path):
    script = tmp_path / "report.py"
    script.write_text(SCRIPT, encoding="utf-8")

    result = blitnoi_export(script, "-o", "report.xlsx", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith(
        'Exported page "report" of report.py to report.xlsx (3 sheets, '
    )
    assert "needs access to" not in result.stderr
    assert openpyxl.load_workbook(tmp_path / "report.xlsx").sheetnames[0] == "Contents"

    result = blitnoi_export(script, "-o", "r.xlsx", "--paper", "a4", cwd=tmp_path)
    assert result.returncode == 2
    assert "--paper applies to the pdf format only." in result.stderr


def test_the_command_exits_with_4_without_xlsxwriter(tmp_path):
    script = tmp_path / "report.py"
    script.write_text("import blitnoi as bn\nbn.write('hi')\n", encoding="utf-8")
    blocker = tmp_path / "blocker"
    blocker.mkdir()
    # A module that stands in for XlsxWriter and is not there.
    (blocker / "xlsxwriter.py").write_text(
        "raise ModuleNotFoundError(name='xlsxwriter')\n", encoding="utf-8"
    )
    result = blitnoi_export(
        script,
        "-o",
        "report.xlsx",
        cwd=tmp_path,
        env={"PYTHONPATH": str(blocker)},
    )
    assert result.returncode == 4, result.stderr
    assert 'pip install "blitnoi[xlsx]"' in result.stderr
    assert not (tmp_path / "report.xlsx").exists()


def test_a_viewer_downloads_the_tables_of_their_page():
    _config._set_option("blitnoi.export.inAppSnapshots", True, "config.toml")
    _blitnoi.keep_pages(True)
    try:
        at = AppTest.from_string(
            "import pandas as pd\nimport blitnoi as bn\n"
            "region = bn.selectbox('Region', ['EU', 'US'])\n"
            "bn.dataframe(pd.DataFrame({'region': [region]}))\n"
            "def keep():\n"
            "    bn.session_state.book = bn.ext.export.snapshot(format='xlsx')\n"
            "bn.button('Keep', on_click=keep)\n"
        ).run()
        at.selectbox[0].select("US").run()
        at.button[0].click().run()
        book = workbook(at.session_state.book)
        assert rows(book["Table 1"])[1][-1] == "US"
    finally:
        _blitnoi.keep_pages(False)
        _config._reset()


def test_times_of_day_and_localized_integers(tmp_path):
    script = (
        "import pandas as pd\nimport blitnoi as bn\n"
        "bn.dataframe(pd.DataFrame({\n"
        "    'at': pd.to_datetime(['2026-01-01 08:30', None]),\n"
        "    'count': [1234, 5],\n"
        "    'amount': [1234.5, 5.0],\n"
        "}), hide_index=True, column_config={\n"
        "    'count': bn.column_config.NumberColumn(format='localized'),\n"
        "    'amount': bn.column_config.NumberColumn(format='localized'),\n"
        "})\n"
    )
    sheet = openpyxl.load_workbook(export(tmp_path, script))["Table 1"]
    assert sheet["A2"].value == datetime.datetime(2026, 1, 1, 8, 30)
    assert sheet["A2"].number_format == "yyyy-mm-dd hh:mm:ss"
    assert sheet["A3"].value is None
    assert sheet["B2"].number_format == "#,##0"
    assert sheet["C2"].number_format == "#,##0.00"


def test_skipped_blank_columns_keep_headers_filter_and_positions(tmp_path):
    sheet = openpyxl.load_workbook(
        export(
            tmp_path,
            """
import blitnoi as bn
import pandas as pd
bn.dataframe(pd.DataFrame({
    'blank': [float('nan')] * 3, 'label': ['first', None, 'last'],
    'blank2': [float('nan')] * 3, 'amount': [float('nan'), 0.5, -float('inf')],
}), hide_index=True)
""",
        )
    )["Table 1"]
    assert rows(sheet) == [
        ["blank", "label", "blank2", "amount"],
        [None, "first", None, None],
        [None, None, None, 0.5],
        [None, "last", None, "-inf"],
    ]
    assert sheet.auto_filter.ref == "A1:D4"


def test_late_nonmidnight_value_controls_date_format_across_blocks(tmp_path):
    book = openpyxl.load_workbook(
        export(
            tmp_path,
            """
import blitnoi as bn
import pandas as pd
midnight = pd.Timestamp("2026-05-03", tz="Europe/Paris")
bn.table(pd.DataFrame({
    "t": [midnight, pd.NaT] * 1100 + [midnight + pd.Timedelta(hours=21)],
}))
""",
        )
    )
    sheet = book["Table 1"]
    assert sheet["A2"].number_format == "yyyy-mm-dd hh:mm:ss"
    assert sheet["A2"].value == datetime.datetime(2026, 5, 3)
    assert sheet["A3"].value is None
    assert sheet["A2202"].value == datetime.datetime(2026, 5, 3, 21)


def test_sheet_limits_include_the_index_and_only_exported_dates(tmp_path, monkeypatch):
    monkeypatch.setattr(_workbook, "EXCEL_ROWS", 2)
    monkeypatch.setattr(_workbook, "EXCEL_COLUMNS", 3)
    sheet = openpyxl.load_workbook(
        export(
            tmp_path,
            """
import blitnoi as bn
import pandas as pd
index = pd.MultiIndex.from_tuples([('a', 3), ('a', 4), ('b', 5)], names=['group','id'])
bn.table(pd.DataFrame({
    'at': [pd.Timestamp('2020-01-01'), pd.Timestamp('2020-01-02'), pd.Timestamp('2020-01-03 17:00')],
    'extra': [1,2,3],
},index=index))
""",
        )
    )["Table 1"]
    assert rows(sheet) == [
        ["group", "id", "at"],
        ["a", 3, datetime.datetime(2020, 1, 1)],
        ["a", 4, datetime.datetime(2020, 1, 2)],
    ]
    assert sheet["C2"].number_format == "yyyy-mm-dd"
    assert sheet.auto_filter.ref == "A1:C3"


def test_workbook_skips_page_assets(tmp_path, monkeypatch):
    def unexpected_assets(*_):
        pytest.fail("Workbook export tried to collect page assets")

    monkeypatch.setattr(_export, "_files", unexpected_assets)
    sheet = openpyxl.load_workbook(
        export(
            tmp_path,
            """
import blitnoi as bn
bn.markdown("[Recording](/app/static/recording.mp4)")
bn.table({"value": [42]})
""",
        )
    )["Table 1"]
    assert rows(sheet)[-1][-1] == 42


def test_local_workbook_failure_preserves_existing_destination(tmp_path, monkeypatch):
    destination = tmp_path / "report.xlsx"
    destination.write_bytes(b"previous workbook")

    def fail(page, target):
        target.write_bytes(b"incomplete")
        raise OSError("interrupted")

    monkeypatch.setattr(_workbook, "write_to", fail)
    with pytest.raises(OSError, match="interrupted"):
        _export.write(_export.Snapshot(b""), destination, "xlsx")
    assert destination.read_bytes() == b"previous workbook"
    assert list(tmp_path.iterdir()) == [destination]
