# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The examples of Blitnoï's extensions (examples/bn-ext): two per extension,
and each runs, as AppTest runs it, with what its extension gives the page."""

import io
import json
import shutil
import sqlite3
import tempfile
import threading
import time
import zipfile
from collections import Counter
from pathlib import Path

import pytest

import blitnoi as bn
from blitnoi import _blitnoi, _blitnoi_fields, _caching, _config, _manifest, _page_meta
from blitnoi.testing.v1 import AppTest
from blitnoi.testing.v1.util import patch_config_options

FOLDER = Path(__file__).resolve().parents[1] / "examples" / "bn-ext"
EXAMPLES = sorted(FOLDER.glob("*.py"))
FEATURES = (
    "margins",
    "sparsify",
    "uploads_on_disk",
    "export",
    "i18n",
    "forms",
    "annotator",
    "storage",
    "server_state",
    "async",
    "tasks",
    "cross_filter",
    "browser_storage",
    "grid",
    "sessions",
    "auth",
    # The round of small gains of 2026-09-26 (docs/specs/new_features.md, §10).
    "focus",
    "density",
    "hooks",
    "rtl",
    "cache",
    # Observability, of 2026-09-27 (docs/specs/speci_issue_9159.md).
    "observability",
    # The shared cache, of the first round (docs/specs/speci_issue_5849.md).
    "shared_cache",
    # The round of the forum review of 2026-10-01 (docs/specs/new_features.md,
    # §12): expired sessions, a run under way, the installed app.
    "expiry",
    "stale",
    "manifest",
    "meta",
    "tooltips",
    # The 3D viewer of pythonocc shapes (docs/specs/occ_viewer.md), which
    # needs pythonocc-core.
    "occ_viewer",
)


@pytest.fixture(autouse=True)
def fresh_server_state():
    """The shared-state examples keep their values in the process: no example
    and no test inherits what another left."""
    bn.ext.server_state._reset()
    yield
    bn.ext.server_state._reset()


@pytest.fixture
def empty_stores():
    """The storage examples write to directories of their own, which outlive
    a run, and read through st.cache_data: a test starts from an empty store
    and an empty cache."""
    for name in ("blitnoi-storage-reports", "blitnoi-storage-uploads"):
        shutil.rmtree(Path(tempfile.gettempdir()) / name, ignore_errors=True)
    bn.cache_data.clear()


@pytest.fixture
def options(monkeypatch):
    """Sets options as a server starting does, which a script cannot: the
    caches start empty, and everything is reset after the test."""
    monkeypatch.setattr(_caching, "_persist_dirs", {})
    _config._ensure_loaded()

    def set_options(values):
        for key, value in values.items():
            _config._set_option(key, value, _config._USER_DEFINED)

    yield set_options
    _config._reset()
    _caching.configure_storage()
    bn.cache_data.clear()


def run(name):
    return AppTest.from_file(str(FOLDER / name), default_timeout=60).run()


def messages(at):
    return [error.value for error in at.error]


def test_each_extension_has_two_examples():
    features = Counter(
        next(feature for feature in FEATURES if path.stem.startswith(feature))
        for path in EXAMPLES
    )

    # Two at least: an example that joins two extensions is a third.
    assert set(features) == set(FEATURES)
    assert min(features.values()) >= 2
    assert (FOLDER / "README.md").is_file()


def needs(path):
    """Skips an example whose extension needs a package Blitnoï does not
    install."""
    if path.stem.startswith("occ_viewer"):
        pytest.importorskip("OCC.Core.BRepPrimAPI")


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda path: path.name)
def test_the_example_runs(path):
    needs(path)
    at = AppTest.from_file(str(path), default_timeout=60).run()

    assert not at.exception, [exception.value for exception in at.exception]


def test_the_margins_follow_the_preset():
    at = run("margins_presets.py")
    assert at.page_config.margins["left"] == "16px"

    at.radio(key="preset").set_value("Roomy").run()

    assert at.page_config.margins["left"] == "6rem"


def test_the_dashboard_keeps_sixteen_pixels_on_each_side():
    at = run("margins_dashboard.py")

    assert at.page_config.margins == {"left": "16px", "right": "16px"}
    assert [metric.label for metric in at.metric] == ["North", "South", "East", "West"]


def test_the_labels_are_sparsified():
    assert run("sparsify_pivot_table.py").table[0].sparsify is True
    assert run("sparsify_dataframe.py").dataframe[0].sparsify == "index"


def test_the_report_exports_each_region(tmp_path):
    at = run("export_report.py")
    at.selectbox(key="region").select("South").run()

    page = at.export(tmp_path / "south.html")

    assert at.title[0].value == "South: sales in 2025"
    assert page.stat().st_size > 0


def test_the_downloads_wait_for_the_deployment_to_turn_them_on(options):
    at = run("export_download.py")
    assert at.info[0].value.startswith("Start the app with")
    assert all(button.proto.disabled for button in at.get("download_button"))

    options({"blitnoi.export.inAppSnapshots": True})
    _blitnoi.keep_pages(True)
    try:
        at = run("export_download.py")
        assert not at.info
        assert [
            (button.proto.label, button.proto.disabled)
            for button in at.get("download_button")
        ] == [
            ("Download as a zip file", False),
            ("Download as one HTML file", False),
            ("Download as PDF", False),
            ("Download the data", False),
        ]
        assert at.metric[0].value == "1,160 €"
        at.slider[0].set_value(100_000).run()
        assert at.metric[0].value == "580 €"
    finally:
        _blitnoi.keep_pages(False)


def test_each_upload_is_read_from_its_path(tmp_path):
    database = tmp_path / "shop.db"
    with sqlite3.connect(database) as connection:
        connection.execute("create table orders (id)")
        connection.execute("create table shops (id)")
    connection.close()
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as zipped:
        zipped.writestr("readme.txt", "hello")

    at = run("uploads_on_disk_path.py")
    assert at.info[0].value.startswith("Upload a file")
    at.file_uploader[0].set_value(
        [
            ("orders.csv", b"a,b\n1,2\n3,4\n", "text/csv"),
            ("docs.zip", archive.getvalue(), "application/zip"),
            ("shop.db", database.read_bytes(), "application/octet-stream"),
        ]
    ).run()

    assert not at.exception
    assert [expander.label for expander in at.expander] == [
        "orders.csv, 12 bytes",
        f"docs.zip, {len(archive.getvalue())} bytes",
        f"shop.db, {database.stat().st_size:,} bytes",
    ]
    csv_path = at.code[0].value.splitlines()[0]
    assert csv_path.endswith("orders.csv")
    assert Path(csv_path).is_file()
    assert len(at.dataframe[0].value) == 2
    assert at.dataframe[1].value["Name"].tolist() == ["readme.txt"]
    assert at.markdown[-1].value == "Tables: orders, shops"


def test_a_folder_keeps_its_structure_on_disk():
    from PIL import Image  # noqa: PLC0415

    image = io.BytesIO()
    Image.new("RGB", (4, 4), "red").save(image, format="PNG")

    at = run("uploads_on_disk_folder.py")
    assert at.info[0].value.startswith("Upload a folder")
    at.file_uploader[0].set_value(
        [
            ("trip/beach.png", image.getvalue(), "image/png"),
            ("trip/notes/day1.txt", b"sunny", "text/plain"),
        ]
    ).run()

    assert not at.exception
    assert at.metric[0].value == "2"
    assert at.dataframe[0].value["Path"].tolist() == [
        "beach.png",
        str(Path("notes", "day1.txt")),
    ]
    root = at.caption[0].value.removeprefix("On the server, under ")
    assert (Path(root) / "notes" / "day1.txt").is_file()
    assert at.image[0].proto.imgs[0].alt == "Uploaded photo trip/beach.png"
    assert at.get("download_button")[0].proto.label == "Download"


def test_the_dashboard_speaks_the_browser_s_language():
    at = AppTest.from_file(str(FOLDER / "i18n_catalogs.py"), default_timeout=60)
    at.context = {"locale": "fr-FR"}
    at.run()

    assert at.title[0].value == "Tableau de bord des ventes"
    assert "1 commande attend son expédition" in [m.value for m in at.markdown]
    assert at.selectbox(key="region").options[:2] == ["nord", "sud"]


def test_streamlit_s_own_texts_follow_the_language():
    with patch_config_options({"blitnoi.i18n.translateBuiltins": True}):
        at = AppTest.from_file(str(FOLDER / "i18n_formats.py"), default_timeout=60)
        at.context = {"locale": "de-CH"}
        at.run()

    assert at.title[0].value == "Formate"
    assert at.selectbox[1].proto.placeholder == "Wählen Sie eine Option"
    assert at.button[0].proto.label == "Senden"


def test_the_registration_is_refused_until_it_is_complete():
    at = run("forms_signup.py")
    at.button[0].click().run()

    # The browser checks the name, email and age (Streamlit's `required`).
    assert messages(at)[:2] == [
        "Pick at least one workshop.",
        "You must accept the code of conduct.",
    ]
    assert messages(at)[-1].startswith("This form was not submitted.")
    assert not at.success


def test_a_complete_registration_is_accepted_and_clears_the_form():
    at = run("forms_signup.py")
    at.text_input(key="name").set_value("Ada")
    at.text_input(key="email").set_value("ada@example.com")
    at.number_input(key="age").set_value(36)
    at.multiselect(key="workshops").set_value(["Arrow internals"])
    at.checkbox(key="terms").set_value(True)
    at.button[0].click().run()

    assert messages(at) == []
    assert at.success[0].value == "Ada is registered. See you there!"
    # The browser clears the form once the run ends (field 1004).
    blocks = [
        message.delta.add_block
        for message in at._last_messages
        if message.WhichOneof("type") == "delta"
        and message.delta.WhichOneof("type") == "add_block"
        and message.delta.add_block.WhichOneof("type") == "form"
    ]
    assert _blitnoi_fields.varint(blocks[-1], 1004)


def test_the_claim_s_rules_are_checked_before_those_across_its_fields():
    at = run("forms_expense.py")
    at.button[0].click().run()
    assert "Attach the receipt." in messages(at)
    assert "Choose a category." not in messages(at)  # a field of its own first

    # "Save draft" submits without checking anything.
    at.button[1].click().run()

    assert messages(at) == []
    assert at.info[0].value.startswith("Draft saved:")


def test_the_confidence_chooses_the_detections_shown():
    at = run("annotator_detections.py")
    assert at.dataframe[0].value.shape[0] == 3

    at.slider[0].set_value(0.3).run()

    assert at.dataframe[0].value.shape[0] == 4
    assert at.caption[0].value.startswith("4 annotations")


def test_a_corrected_detection_is_what_the_app_saves():
    at = run("annotator_detections.py")
    annotator = at.get("image_annotator")[0]
    corrected = [dict(shape) for shape in annotator.value.annotations]
    corrected[0].update(points=[[60, 210], [210, 290]], bbox=[60, 210, 150, 80])

    annotator.set_value(corrected).run()

    assert at.dataframe[0].value["Box"][0] == "60, 210, 150, 80"
    assert at.dataframe[0].value["Score"][0] == 0.94


def test_the_review_is_saved_with_the_form():
    at = run("annotator_review.py")
    annotator = at.get("image_annotator")[0]
    shapes = [dict(shape) for shape in annotator.value.annotations]
    assert [shape["type"] for shape in shapes] == ["box", "box", "point"]

    annotator.set_value(shapes[1:])
    at.button[0].click().run()

    assert not at.exception
    assert at.subheader[0].value == "Saved: frame of 10:41:02"
    read_only = at.get("image_annotator")[1]
    assert read_only.disabled
    assert len(read_only.value.annotations) == 2

    at.selectbox(key="frame").select("10:41:37").run()

    assert len(at.get("image_annotator")[0].value.annotations) == 3


def test_a_click_on_the_assembly_measures_what_it_picked():
    pytest.importorskip("OCC.Core.BRepPrimAPI")
    at = run("occ_viewer_inspect.py")
    viewer = at.get("occ_viewer")[0]
    assert [shape["name"] for shape in viewer.shapes] == [
        "Base plate",
        "Bracket",
        "Pin 1",
        "Pin 2",
    ]

    viewer.click({"shape": 1, "kind": "face", "index": 0}, point=[-20, 0, 15]).run()
    viewer = at.get("occ_viewer")[0]
    viewer.click({"shape": 0, "kind": "edge", "index": 0}, add=True).run()

    table = at.dataframe[0].value
    assert table["Part"].tolist() == ["Bracket", "Base plate"]
    assert table["Measure"][0].startswith("area ")
    assert table["Measure"][1] == "length 8.0 mm"
    assert at.caption[0].value.startswith("add: edge 0")


def test_the_check_highlights_the_holes_too_thin():
    pytest.importorskip("OCC.Core.BRepPrimAPI")
    at = run("occ_viewer_check.py")
    assert at.subheader[0].value == "2 of 5 holes thinner than 4 mm"

    at.button[0].click().run()

    highlighted = at.get("occ_viewer")[0].value.faces()
    assert len(highlighted) == 2
    assert at.dataframe[0].value["Highlighted"].tolist() == [True, True]

    at.get("occ_viewer")[0].click(highlighted[0]).run()

    assert at.info[0].value.endswith("too thin")


def test_the_report_goes_to_the_store_and_comes_back(empty_stores):
    at = run("storage_reports.py")
    assert at.info[0].value.startswith("No `sales/2024.csv` yet")

    at.button[0].click().run()  # publish

    listed = at.dataframe[-1].value
    assert "sales/2024.csv" in list(listed["Object"])
    assert at.get("vega_lite_chart")[0].proto.alt.startswith("Monthly sales of 2024")

    at.button[1].click().run()  # delete it

    assert at.info[0].value.startswith("No `sales/2024.csv` yet")


def test_an_upload_is_read_back_from_the_store(empty_stores):
    at = run("storage_uploads.py")
    at.file_uploader[0].set_value(
        [("sales.csv", b"region,total\nEU,3\nUS,5\n", "text/csv")]
    ).run()

    assert at.code[0].value.startswith("file://")
    assert at.dataframe[0].value.to_dict("records") == [
        {"region": "EU", "total": 3},
        {"region": "US", "total": 5},
    ]


def test_a_shift_taken_in_one_session_is_the_board_of_the_next():
    at = run("server_state_board.py")
    at.text_input(key="who").set_value("Ada")
    at.button[0].click().run()

    board = at.dataframe[0].value
    assert list(board[board["Shift"] == "Mon 08:00"]["Taken by"]) == ["Ada"]
    # Another session shows the same board, which it did not fill.
    assert (
        next(iter(run("server_state_board.py").dataframe[0].value["Taken by"])) == "Ada"
    )


def test_an_alert_reaches_the_sessions_and_is_lifted():
    at = run("server_state_alerts.py")
    at.text_input(key="text").set_value("Server room: 31 °C")
    at.button[0].click().run()

    assert messages(at) == ["Server room: 31 °C"]
    assert bn.ext.server_state["alert"] == "Server room: 31 °C"

    at.button[1].click().run()

    assert messages(at) == []
    assert at.success[0].value == "Nothing to report."


def test_the_dashboard_waits_once_for_everything_it_fetches():
    started = time.perf_counter()
    at = run("async_dashboard.py")
    elapsed = time.perf_counter() - started

    # Three panels, four metrics and a blocking audit, all in one run.
    assert [heading.value for heading in at.subheader] == ["Sales", "Stock", "Returns"]
    assert len(at.metric) == 4
    waited = sum((0.9, 0.6, 1.2, 0.4, 0.8, 0.5, 0.7))
    assert elapsed < 0.6 * waited
    assert not at.exception


def test_the_assistant_streams_its_answer_and_its_sources():
    at = AppTest.from_file(str(FOLDER / "async_chat.py"), default_timeout=60).run()
    at.slider(key="pace").set_value(0.0)
    at.slider(key="lookup").set_value(0.0).run()

    at.chat_input[0].set_value("the returns in the north").run()

    assert at.session_state.messages[0] == ("user", "the returns in the north")
    assert at.session_state.messages[1][1].startswith(
        "About *the returns in the north*"
    )
    assert at.caption[0].value.startswith("Sources: ")  # above the answer
    assert not at.exception

    at.button[0].click().run()  # "Clear the conversation", an async callback

    assert at.session_state.messages == []


def test_the_search_shows_the_rows_it_found_and_stops_on_demand():
    at = run("tasks_search.py")
    assert at.info[0].value.startswith("The first search")  # it is still running

    at.wait_for_tasks(timeout=60)

    rows = at.dataframe[0].value
    assert len(rows) == 20
    assert set(rows["Store"]) == {"North"}
    assert not at.exception

    # A new store supersedes the search, and the rows found stay meanwhile.
    at.selectbox(key="store").select("South").run()

    assert at.dataframe[0].value.equals(rows)  # `latest`, while the next runs
    at.wait_for_tasks(timeout=60)
    assert set(at.dataframe[0].value["Store"]) == {"South"}


def test_the_reports_land_one_by_one_and_a_failure_is_a_value():
    at = run("tasks_reports.py")
    at.wait_for_tasks(timeout=60)

    assert len(at.get("vega_lite_chart")) == 3
    assert messages(at) == ["the West warehouse did not answer"]
    assert at.caption[-1].value == "Tasks this session holds: 3 done, 1 failed"


def test_the_chart_above_follows_the_table_below():
    at = run("cross_filter_dashboard.py")
    assert at.caption[0].value == "120 rows"
    cities = set(at.dataframe[0].value["City"])

    at.session_state["orders"] = {"selection": {"rows": [0, 1, 2]}}
    at.run()

    # The table keeps every row, the chart above it has only the cities of
    # the three orders selected, and the metrics count those three.
    assert len(at.dataframe[0].value) == 120
    assert at.caption[0].value.startswith("3 of 120 rows · orders: 3 selected")
    assert at.metric[2].value == "3 of 120"
    assert len(cities) > 1

    at.button[0].click().run()  # Clear

    assert at.caption[0].value == "120 rows"
    assert at.metric[2].value == "120 of 120"


def test_the_drill_down_narrows_view_by_view_and_takes_a_click_back():
    """A browser resends what a chart holds with every message; AppTest has
    no browser, so each run is given the selections again."""
    region = {"selection": {"region": [{"Region": "North"}]}}
    channel = {
        "selection": {
            "points": [{"customdata": ["Online"], "x": "Online", "y": 1}],
            "box": [],
            "lasso": [],
        }
    }
    at = run("cross_filter_drilldown.py")
    assert at.caption[0].value == "400 rows"

    at.session_state["by_region"] = region
    at.run()
    assert at.caption[0].value == "98 of 400 rows · by_region: North"

    at.session_state["by_region"] = region
    at.session_state["by_channel"] = channel
    at.run()

    assert at.caption[0].value == (
        "25 of 400 rows · by_region: North · by_channel: Online"
    )

    at.session_state["by_region"] = region
    at.session_state["by_channel"] = channel
    at.slider(key="window").set_value((400.0, 900.0)).run()

    assert "window: 400 – 900" in at.caption[0].value

    at.session_state["by_region"] = {"selection": {"region": []}}  # taken back
    at.session_state["by_channel"] = channel
    at.run()

    assert at.caption[0].value == (
        "48 of 400 rows · by_channel: Online · window: 400 – 900"
    )
    assert not at.exception


def test_the_reports_say_what_the_cap_refuses():
    with patch_config_options({"blitnoi.tasks.maxPerSession": 2}):
        at = run("tasks_reports.py")

        assert len(at.warning) == 2
        assert "maxPerSession" in at.warning[0].value
        assert not at.exception


def test_the_settings_come_back_from_the_browser():
    at = AppTest.from_file(
        str(FOLDER / "browser_storage_preferences.py"), default_timeout=60
    )
    at.local_storage["settings"] = {"metric": "Orders", "window": 14, "smooth": False}
    at.run()

    assert at.radio[0].value == "Orders"
    assert at.slider[0].value == 14

    at.slider[0].set_value(3).run()

    assert at.local_storage["settings"]["window"] == 3
    # Each change counts at once, the second as the first.
    at.slider[0].set_value(5).run()

    assert at.slider[0].value == 5
    assert at.local_storage["settings"]["window"] == 5
    at.radio[0].set_value("Revenue").run()
    assert at.radio[0].value == "Revenue"
    assert at.slider[0].value == 5
    at.text_area[0].input("Call the supplier").run()
    (note,) = [o for o in at.local_storage.operations if o["key"] == "note"]
    assert note["value"] == "Call the supplier"
    assert note["expires"] is not None


def test_signing_in_sets_an_http_only_cookie_and_signing_out_removes_it():
    at = AppTest.from_file(
        str(FOLDER / "browser_storage_sign_in.py"), default_timeout=60
    )
    at.run()
    at.button[0].click().run()
    assert at.cookies["consent"] == "yes"

    at.text_input[0].input("Ada")
    at.checkbox[0].check()
    at.button[0].click().run()

    (cookie,) = [o for o in at.cookies.operations if o["key"] == "demo_session"]
    assert "HttpOnly" in cookie["header"]
    assert "SameSite=Strict" in cookie["header"]
    assert "Max-Age=2592000" in cookie["header"]
    assert at.success[0].value == "Welcome back, Ada."

    at.button[0].click().run()

    assert "demo_session" not in at.cookies
    assert not at.success


def test_the_dashboard_keeps_the_viewer_s_layout():
    at = AppTest.from_file(str(FOLDER / "grid_dashboard.py"), default_timeout=60)
    at.run()
    (grid,) = at.ext_grid
    assert not grid.draggable
    assert grid.item("kpi-revenue").metric[0].value == "1,446 k€"

    at.toggle(key="arrange").set_value(True).run()
    arranged = at.ext_grid[0].layout
    trend = next(tile for tile in arranged if tile["i"] == "trend")
    trend.update(x=4, w=8)
    next(tile for tile in arranged if tile["i"] == "regions").update(y=13)
    at.ext_grid[0].set_layout(arranged).run()

    assert at.ext_grid[0].layout == arranged
    assert at.local_storage["dashboard-layout"] == arranged
    at.toggle(key="arrange").set_value(False).run()
    assert at.ext_grid[0].layout == arranged

    at.button[0].click().run()
    assert "dashboard-layout" not in at.local_storage
    assert next(t for t in at.ext_grid[0].layout if t["i"] == "trend")["x"] == 0


def test_the_floor_plan_keeps_its_aisles_and_follows_the_viewer():
    at = run("grid_floorplan.py")
    layout = at.ext_grid[0].layout

    # The zones where the script puts them, aisles between them.
    assert [(t["i"], t["x"], t["y"]) for t in layout[:3]] == [
        ("Receiving", 0, 0),
        ("Cold storage", 4, 0),
        ("Bulk", 8, 0),
    ]
    assert len(at.progress) == 6

    at.toggle(key="redraw").set_value(True).run()
    moved = [dict(t) for t in at.ext_grid[0].layout]
    moved[4] = {**moved[4], "x": 8, "y": 6}
    at.ext_grid[0].set_layout(moved).run()
    assert at.ext_grid[0].layout[4] == {"i": "Packing", "x": 8, "y": 6, "w": 3, "h": 2}

    at.button[0].click().run()
    assert at.ext_grid[0].layout[4]["x"] == 4


def test_the_form_comes_back_on_its_step_with_what_was_typed():
    at = run("sessions_form.py")
    at.text_input(key="name").input("Ada Lovelace").run()
    at.button[1].click().run()
    at.text_input(key="title").input("Engines").run()
    at.multiselect(key="themes").select("Digital").run()

    at.resume()

    assert at.text_input(key="title").value == "Engines"
    assert at.multiselect(key="themes").value == ["Digital"]
    # The fields of the other steps kept their values too.
    at.button[0].click().run()
    assert at.text_input(key="name").value == "Ada Lovelace"
    assert not at.warning


def test_the_workspace_reopens_its_database_from_its_notes():
    at = run("sessions_workspace.py")
    at.text_area[0].input("Competitor X cut prices")
    at.button[0].click().run()
    at.selectbox[0].select("People")
    at.text_area[0].input("Hire a designer")
    at.button[0].click().run()
    assert len(at.dataframe[0].value) == 2

    at.resume()

    # The notes travelled; the connection did not, and on_resume opened it
    # again from them.
    assert len(at.dataframe[0].value) == 2
    assert at.caption[0].value == "Resumed from the store 1 times."
    at.multiselect(key="topics").select("People").run()
    assert list(at.dataframe[0].value["body"]) == ["Hire a designer"]
    # Without a store, "Save and leave" says so.
    at.button[1].click().run()
    assert "start the app with a store" in at.info[0].value


@pytest.fixture
def password_provider():
    """The examples of accounts read the option as a script does, with
    `bn.get_option`: it is set for real."""
    _config._ensure_loaded()
    _config._set_option("blitnoi.auth.providers", ["password"], _config._USER_DEFINED)
    yield
    _config._reset()


def signed_in(username, *, roles=(), **claims):
    """The `st.user` of a viewer signed in with a password, which
    `AppTest.user` seeds."""
    return {
        "is_logged_in": True,
        "provider": "password",
        "sub": username,
        "preferred_username": username,
        "name": None,
        "email": None,
        "roles": sorted(roles),
        **claims,
    }


def test_the_report_shows_each_role_its_sections(password_provider):
    at = AppTest.from_file(str(FOLDER / "auth_roles.py"), default_timeout=60)
    # An anonymous viewer is sent to sign in: the script stops there.
    at.user = {}
    at.run()
    assert not at.exception
    assert not at.subheader
    at.user = signed_in("carol", name="Carol")
    at.run()
    assert [header.value for header in at.subheader] == ["Sales"]
    assert at.sidebar.markdown[0].value == "Signed in as **Carol**"
    at.user = signed_in("alice", roles=["analyst"])
    at.run()
    assert [header.value for header in at.subheader] == ["Sales", "Margins"]
    at.users.create("root", roles=["admin"])
    at.user = signed_in("root", roles=["admin"])
    at.run()
    assert [header.value for header in at.subheader] == ["Sales", "Margins", "Accounts"]
    assert at.main.markdown[-1].value.startswith("1 account:")


def test_the_accounts_page_is_for_administrators(password_provider):
    at = AppTest.from_file(str(FOLDER / "auth_admin.py"), default_timeout=60)
    at.user = signed_in("alice", roles=["analyst"])
    at.run()
    assert messages(at) == ["Managing accounts is for administrators."]
    assert not at.tabs
    at.users.create("root", roles=["admin"])
    at.user = signed_in("root", roles=["admin"])
    at.run()
    assert not at.exception
    assert not at.error
    assert list(at.dataframe[0].value["Username"]) == ["root"]


def test_the_orders_desk_counts_its_orders():
    from blitnoi import _observability

    at = run("observability_metrics.py")
    at.button[0].click().run()
    at.button[0].click().run()
    assert at.success[0].value.startswith("1 × Lamp")
    families = {family[0]: family for family in _observability.app_metric_families()}
    ((labels, placed, *_),) = families["orders_placed"][4]
    assert labels == [("shop", "north")]
    assert placed == 2.0
    _, kind, _, _, ((_, _, _, total, count),) = families["order_value_euros"]
    assert kind == "histogram"
    assert (total, count) == (78.0, 2.0)


def test_the_traced_report_fails_on_purpose():
    at = run("observability_tracing.py")
    assert not at.exception
    at.checkbox[0].check().run()
    assert at.exception[0].value == "The report failed on purpose"


# The round of small gains of 2026-09-26 (docs/specs/new_features.md, §10).


def test_the_search_box_takes_the_cursor_again_once_cleared():
    at = run("focus_search.py")
    assert [(box.key, box.focus) for box in at.text_input] == [("query-0", True)]

    at.text_input[0].input("ssd").run()
    assert at.caption[0].value.startswith("3 of 45 products.")

    at.button[0].click().run()
    # A new key: the box appears again, empty, and takes the cursor again.
    ((box,),) = [at.text_input]
    assert (box.key, box.focus, box.value) == ("query-1", True, "")
    assert at.caption[0].value.startswith("45 of 45 products.")


def test_the_dialog_s_name_and_the_note_s_customer_take_the_cursor():
    at = run("focus_dialog.py")
    assert at.selectbox[0].focus is True

    # The customer's `required` is Streamlit's, which the browser checks;
    # the form's rule asks for the note.
    assert at.selectbox[0].proto.required is True
    at.button[1].click().run()
    assert messages(at)[:1] == ["Write the note first."]
    assert len(at.dataframe) == 1

    at.button[0].click().run()
    assert [(box.label, box.focus) for box in at.text_input] == [
        ("Name", True),
        ("City", False),
    ]


def test_the_dashboard_names_the_density_in_force(options):
    at = run("density_dashboard.py")
    assert at.caption[-1].value.startswith("Density: **comfortable**.")
    assert set(at.page_config.margins.values()) == {"16px"}
    assert len(at.metric) == 8

    options({"blitnoi.layout.density": "compact"})
    at = run("density_dashboard.py")
    assert at.caption[-1].value.startswith("Density: **compact**. Compact halves")


def test_the_console_has_each_container_compact_trims():
    at = run("density_console.py")

    assert len(at.expander) == 2
    assert len(at.tabs) == 3
    assert len(at.chat_message) == 4
    assert len(at.get("form")) == 1
    assert "gap_size: LARGE" in str(at.columns[0].proto.gap_config)


def started_and_ended(at):
    return [int(metric.value) for metric in at.metric]


def test_the_audit_counts_the_sessions_across_their_runs():
    # The trail is the process's, which other tests' sessions add to: the
    # counts are compared with those this session found.
    at = run("hooks_audit.py")
    started, _ = started_and_ended(at)
    assert started >= 1

    # A rerun keeps the trail; another session adds to it.
    at.button[0].click().run()
    assert started_and_ended(at)[0] == started
    other = run("hooks_audit.py")
    assert started_and_ended(other)[0] == started + 1
    assert other.dataframe[0].value["Event"].iloc[0] == "started"


def test_each_session_has_a_database_of_its_own():
    at = run("hooks_resources.py")
    at.text_input[0].input("first").run()
    notes, databases = (int(metric.value) for metric in at.metric)
    assert notes == 1
    assert databases >= 1

    other = run("hooks_resources.py")
    assert [int(metric.value) for metric in other.metric] == [0, databases + 1]
    assert at.table[0].value["Note"].tolist() == ["first"]
    assert other.table[0].value.empty


def test_every_tab_shows_the_sessions_connected():
    import gc  # noqa: PLC0415

    first = run("hooks_online.py")
    assert first.metric[0].value == "1"
    second = run("hooks_online.py")
    assert second.metric[0].value == "2"
    assert first.run().metric[0].value == "2"

    # The second session ends, as when the collector takes its test: on_end
    # counts it out.
    second = None
    gc.collect()
    deadline = time.monotonic() + 15
    while bn.ext.server_state["online"] != 1 and time.monotonic() < deadline:
        time.sleep(0.05)
    assert first.run().metric[0].value == "1"


def test_the_arabic_dashboard_is_written_from_right_to_left():
    with patch_config_options(
        {
            "blitnoi.i18n.defaultLocale": "ar",
            "blitnoi.i18n.setHtmlLang": True,
            "blitnoi.i18n.setHtmlDir": True,
        }
    ):
        at = run("rtl_arabic.py")

    assert at.title[0].value == "لوحة المبيعات"
    assert at.sidebar.caption[0].value == "اللغة: ar · الاتجاه: rtl"
    assert at.metric[0].value.endswith("ر.س.\u200f")


def test_the_page_flips_with_the_language():
    at = run("rtl_bilingual.py")
    assert at.title[0].value == "Fruit sales"
    assert "direction `ltr`" in at.caption[-1].value

    with patch_config_options({"blitnoi.i18n.queryParam": "lang"}):
        at = AppTest.from_file(str(FOLDER / "rtl_bilingual.py"), default_timeout=60)
        at.query_params = {"lang": "he"}
        at.run()

    assert at.title[0].value == "מכירות פירות"
    assert "direction `rtl`" in at.caption[-1].value
    assert at.get("html")[0].proto.body.startswith('<p dir="rtl"')


def test_the_cache_goes_to_the_folder_the_option_names(options, tmp_path):
    options({"blitnoi.cache.persistDir": str(tmp_path / "cache")})
    at = run("cache_persist_folder.py")
    assert at.metric[0].delta == "computed"
    assert at.table[0].value["File"].str.endswith(".memo").all()
    assert list((tmp_path / "cache").glob("*.memo"))

    at.button[0].click().run()
    # Cleared, then computed again: one entry, the seed shown.
    assert at.metric[0].delta == "computed"
    assert len(list((tmp_path / "cache").glob("*.memo"))) == 1


def test_the_datasets_go_to_the_user_s_folder(options, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))  # Windows
    options({"blitnoi.cache.persistDir": "~/.cache/blitnoi-demo"})
    at = run("cache_persist_home.py")

    folder = tmp_path / ".cache" / "blitnoi-demo"
    assert at.success[0].value.endswith(f"resolves to `{folder}`")
    assert len(list(folder.glob("*.memo"))) == 3
    assert not (tmp_path / ".streamlit").exists()


# The shared cache (docs/specs/speci_issue_5849.md).


@pytest.fixture
def folder_store(options, tmp_path, monkeypatch):
    """The examples' folder backend, in a folder of the test's own: each call
    starts another replica, as a server starting, on the same store."""
    monkeypatch.setenv("BLITNOI_EXAMPLE_CACHE_DIR", str(tmp_path / "store"))
    monkeypatch.syspath_prepend(str(FOLDER))

    def replica(namespace, **more):
        options(
            {
                "blitnoi.cache.backend": "custom",
                "blitnoi.cache.storageManager": "cache_backends.folder:factory",
                "blitnoi.cache.namespace": namespace,
                "blitnoi.cache.signingKey": "k" * 32,
                **more,
            }
        )
        _caching.configure_storage()
        return tmp_path / "store" / namespace

    return replica


def test_a_forecast_is_computed_once_for_every_replica(folder_store):
    store = folder_store("replicas-demo")
    at = run("shared_cache_replicas.py")
    assert at.metric[0].delta == "computed by this call"
    assert at.table[0].value["Function"].tolist() == ["forecast"]
    assert len(list(store.glob("*/*.entry"))) == 1

    # Another replica, and another session: read from the store.
    folder_store("replicas-demo")
    other = run("shared_cache_replicas.py")
    assert other.metric[0].delta == "computed earlier by this replica"
    assert other.metric[1].value == at.metric[1].value

    other.button[0].click().run()
    # Cleared in the store, then computed again by the rerun.
    assert other.metric[0].delta == "computed by this call"
    assert len(list(store.glob("*/*.entry"))) == 1


def test_only_the_global_caches_that_are_not_excluded_are_shared(folder_store):
    store = folder_store(
        "scopes-demo", **{"blitnoi.cache.exclude": ["*.draft_summary"]}
    )
    at = run("shared_cache_scopes.py")

    kept = dict(
        zip(at.table[0].value["Function"], at.table[0].value["Kept in"], strict=True)
    )
    assert kept == {
        "rates": "the store",
        "model": "this process",
        "basket": "this session",
        "draft_summary": "this process",
    }
    names = {
        (path.parent / "name").read_text(encoding="utf-8")
        for path in store.glob("*/*.entry")
    }
    assert {name.rpartition(".")[2] for name in names} == {"rates"}


def test_without_a_store_each_replica_keeps_its_own_cache():
    at = run("shared_cache_scopes.py")

    assert at.info[0].value.startswith("The local cache: nothing is shared.")
    assert set(at.table[0].value["Kept in"]) == {"this process", "this session"}


# The round of the forum review of 2026-10-01 (docs/specs/new_features.md, §12).


def test_the_quote_says_the_session_expired():
    at = AppTest.from_file(str(FOLDER / "expiry_quote.py"), default_timeout=60)
    assert not at.run().warning

    at = AppTest.from_file(str(FOLDER / "expiry_quote.py"), default_timeout=60)
    at.expire()

    assert at.warning[0].value.startswith("We kept your session for 30 seconds")
    at.run()
    assert not at.warning


def test_the_draft_is_offered_back_after_an_expiry_only():
    at = AppTest.from_file(str(FOLDER / "expiry_draft.py"), default_timeout=60)
    at.run()
    at.text_area[0].input("Forklift hit the rack in aisle 4.").run()
    assert at.local_storage["draft"] == "Forklift hit the rack in aisle 4."
    assert not at.button

    # A first visit in a browser that kept a draft restores nothing.
    fresh = AppTest.from_file(str(FOLDER / "expiry_draft.py"), default_timeout=60)
    fresh.local_storage["draft"] = "Forklift hit the rack in aisle 4."
    fresh.run()
    assert not fresh.button
    assert fresh.text_area[0].value == ""

    # The first run after an expiry offers it, and keeps it while it waits.
    expired = AppTest.from_file(str(FOLDER / "expiry_draft.py"), default_timeout=60)
    expired.local_storage["draft"] = "Forklift hit the rack in aisle 4."
    expired.expire()
    assert [button.label for button in expired.button] == ["Restore it", "Start over"]
    assert expired.local_storage["draft"] == "Forklift hit the rack in aisle 4."
    expired.button[0].click().run()

    assert not expired.button
    assert expired.text_area[0].value == "Forklift hit the rack in aisle 4."


def test_the_short_answer_ends_the_long_one(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda _: None)
    at = run("stale_chat.py")
    assistant = at.chat_message[1]
    assert len(assistant.children) == 5

    at.chat_input[0].set_value("short").run()

    assistant = at.chat_message[1]
    shown = [
        child.value for child in assistant.children.values() if child.type == "markdown"
    ]
    assert shown == ["The rollback is done.", "Errors are back to normal."]
    assert [child.type for child in assistant.children.values()][2:] == ["empty"] * 3


def test_each_step_ends_the_step_before(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda _: None)
    at = run("stale_wizard.py")
    body = at.main.children[2]
    assert len(body.children) == 5

    at.button[0].click().run()

    body = at.main.children[2]
    assert len(at.text_input) == 2
    assert [child.type for child in body.children.values()][2:] == ["empty"] * 3


def test_the_checklist_tells_how_to_install_it(options):
    at = run("manifest_inspection.py")
    assert at.info[0].value.startswith("Start the app with `--blitnoi.manifest.name`")

    options(
        {
            "blitnoi.manifest.name": "Site inspection",
            "blitnoi.manifest.shortName": "Inspect",
            "blitnoi.manifest.icon": "manifest_icon.png",
        }
    )
    at = run("manifest_inspection.py")
    assert not at.info
    assert at.caption[-1].value == "Installed as **Inspect**, opening standalone."
    head, files = _manifest.page_parts(FOLDER / "manifest_inspection.py")
    assert json.loads(files[0][1])["icons"][0]["sizes"] == "512x512"
    assert 'rel="apple-touch-icon"' in head


def test_the_wallboard_opens_full_screen_with_a_vector_icon(options):
    options(
        {
            "blitnoi.manifest.name": "Warehouse wallboard",
            "blitnoi.manifest.icon": "manifest_icon.svg",
            "blitnoi.manifest.display": "fullscreen",
        }
    )
    at = run("manifest_wallboard.py")

    assert len(at.metric) == 3
    manifest = json.loads(
        _manifest.page_parts(FOLDER / "manifest_wallboard.py")[1][0][1]
    )
    assert manifest["display"] == "fullscreen"
    assert manifest["icons"][0] == {
        "src": "app-icon.svg",
        "sizes": "any",
        "type": "image/svg+xml",
        "purpose": "any",
    }


def test_the_report_says_what_crawlers_read(options):
    at = run("meta_report.py")
    assert at.info[0].value.startswith("Start the app with the flags")

    options(
        {
            "blitnoi.meta.title": "Electricity prices in Europe",
            "blitnoi.meta.url": "https://reports.example.org/prices",
            "blitnoi.meta.image": "meta_preview.png",
        }
    )
    at = run("meta_report.py")
    assert not at.info
    head, files, title = _page_meta.page_parts(FOLDER / "meta_report.py")
    assert title == "Electricity prices in Europe"
    assert files[0][0] == "_blitnoi/preview.png"
    assert 'content="https://reports.example.org/prices/_blitnoi/preview.png"' in head


def test_the_internal_tool_asks_robots_to_keep_away(options):
    assert run("meta_internal.py").caption[-1].value.startswith("Robots: no")

    options({"blitnoi.meta.robots": "noindex, nofollow"})
    at = run("meta_internal.py")

    assert at.caption[-1].value == "Robots: noindex, nofollow."
    head, _, _ = _page_meta.page_parts(FOLDER / "meta_internal.py")
    assert 'name="robots" content="noindex, nofollow"' in head


def test_the_catalog_reads_its_tooltips_from_columns_it_hides():
    at = run("tooltips_catalog.py")

    columns = json.loads(at.dataframe[0].proto.columns)
    # After the range index: Product, Price, Stock, Description, Source.
    assert columns["Product"]["blitnoi_tooltip"] == 4
    assert columns["Price"]["blitnoi_tooltip"] == 5
    assert list(at.dataframe[0].proto.column_order) == ["Product", "Price", "Stock"]


def test_the_timeline_shows_the_exact_dates_on_hover():
    at = run("tooltips_timeline.py")

    columns = json.loads(at.dataframe[0].proto.columns)
    # After the Version index: Deployed, Exact, Comment, Author.
    assert columns["Deployed"]["blitnoi_tooltip"] == 2
    assert columns["Comment"]["blitnoi_tooltip"] == 4


def test_the_order_is_followed_three_ways():
    """The guide's example (docs/polling.md): a tab that advances the order,
    and the others that see it, by polling, by a task that waits for a
    change, and by the shared poller."""
    bn.cache_resource.clear()
    poll, task, shared = (
        "Polling every second (run_every)",
        "A background task that waits for a change",
        "One poller for every viewer (server_state)",
    )

    def tab(method):
        at = run("tasks_order_status.py")
        at.radio[0].set_value(method).run()
        return at

    polling, waiting = tab(poll), tab(task)
    assert polling.metric[0].value == waiting.metric[0].value == "Received"

    polling.button[0].click().run()
    assert polling.metric[0].value == "Packed"
    # The task sees the change within its first delay, and returns it.
    waiting.wait_for_tasks(timeout=10)
    waiting.run()
    assert waiting.metric[0].value == "Packed"
    assert int(waiting.metric[2].value) >= 2

    # The poller's thread writes the status while the page runs: on a
    # free-threaded interpreter the page may come first, show "…", and rerun
    # when the status lands, as a browser's would.
    following = tab(shared)
    deadline = time.monotonic() + 5
    while following.metric[0].value != "Packed":
        assert time.monotonic() < deadline, "the poller never wrote the status"
        time.sleep(0.1)
        following.run()
    try:
        polling.button[0].click().run()
        deadline = time.monotonic() + 5
        while bn.ext.server_state.get("order_status") != "Shipped":
            assert time.monotonic() < deadline, "the poller never saw the change"
            time.sleep(0.1)
        assert following.run().metric[0].value == "Shipped"
    finally:
        # The poller belongs to the process: clearing the resource stops it,
        # rather than leave it writing to the shared state of later tests.
        _poller_stops()


def _poller_stops():
    """Clears the resources, which stops the order poller, and waits for it."""
    bn.cache_resource.clear()
    deadline = time.monotonic() + 5
    while any(thread.name == "order-poller" for thread in threading.enumerate()):
        assert time.monotonic() < deadline, "the poller did not stop"
        time.sleep(0.05)


def test_the_shared_poller_outlives_a_failure(monkeypatch):
    """A shared store that fails once does not end the poller: it tries
    again, and the pages get the status."""
    bn.cache_resource.clear()
    state_class = type(bn.ext.server_state)
    real_set = state_class.set
    failed = []

    def flaky(self, key, value, ttl=None):
        if key == "order_status" and not failed:
            failed.append(value)
            raise ConnectionError("the shared store is down")
        return real_set(self, key, value, ttl)

    monkeypatch.setattr(state_class, "set", flaky)
    at = run("tasks_order_status.py")
    try:
        at.radio[0].set_value("One poller for every viewer (server_state)").run()
        deadline = time.monotonic() + 5
        while bn.ext.server_state.get("order_status") != "Received":
            assert time.monotonic() < deadline, "the poller died with the failure"
            time.sleep(0.1)
        assert failed == ["Received"]
    finally:
        _poller_stops()
