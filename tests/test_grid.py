# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A grid layout, fixed and rearrangeable: `bn.ext.grid`, a Blitnoï extension
(docs/specs/speci_issue_11101.md). Where the tiles go, the layout as a
value, the widget of an arrangeable grid, and the errors. The browser's
side is in test_grid_browser.py."""

import importlib
import json
import zipfile

import pytest

import blitnoi as bn
from blitnoi import _export
from blitnoi.errors import StreamlitAPIException
from blitnoi.testing.v1 import AppTest
from blitnoi.testing.v1.util import patch_config_options

grid_module = importlib.import_module("blitnoi.ext.grid")

HEADER = "import blitnoi as bn\nfrom blitnoi.errors import StreamlitAPIException\n"


def run(body: str) -> AppTest:
    return AppTest.from_string(HEADER + body).run()


def layout(*tiles):
    return [dict(zip("ixywh", tile, strict=True)) for tile in tiles]


DASHBOARD = """
grid = bn.ext.grid(columns=12, row_height=80, key="dash", draggable=True,
                   resizable=True, on_change=lambda: bn.session_state.update(
                       changes=bn.session_state.get("changes", 0) + 1))
with grid.item("sales", x=0, y=0, w=8, h=4):
    bn.text("sales tile")
with grid.item("orders", x=8, y=0, w=4, h=4):
    bn.text("orders tile")
with grid.item("kpi", x=0, y=4, w=12, h=2):
    bn.text("kpi tile")
bn.text(repr(grid.layout))
"""
SCRIPT_LAYOUT = layout(
    ("sales", 0, 0, 8, 4), ("orders", 8, 0, 4, 4), ("kpi", 0, 4, 12, 2)
)
ARRANGED = layout(("sales", 4, 0, 8, 4), ("orders", 0, 0, 4, 4), ("kpi", 0, 4, 12, 2))


# -- Placement --------------------------------------------------------------


def test_tiles_go_where_the_script_puts_them():
    at = run(
        """
grid = bn.ext.grid(columns=12, row_height=80)
with grid.item("sales", x=0, y=0, w=8, h=4):
    bn.line_chart({"a": [1, 2]})
with grid.item("orders", x=8, y=0, w=4, h=4):
    bn.dataframe({"x": [1]})
with grid.item("kpi", x=0, y=4, w=12, h=2):
    bn.metric("Revenue", 3)
bn.text(repr(grid.layout))
"""
    )

    assert not at.exception
    assert at.text[0].value == repr(SCRIPT_LAYOUT)
    (shown,) = at.ext_grid
    assert shown.layout == SCRIPT_LAYOUT
    assert (shown.columns, shown.row_height, shown.breakpoint) == (12, 80, 640)
    assert not shown.draggable
    assert not shown.resizable
    assert len(shown.item("orders").dataframe) == 1
    assert shown.item("kpi").metric[0].value == "3"


def test_a_tile_is_an_ordinary_container():
    at = run(
        """
grid = bn.ext.grid(columns=2)
with grid.item("form"):
    with bn.form("f"):
        name = bn.text_input("Name", key="name")
        bn.form_submit_button("Send")
    bn.text(f"hello {name}")
with grid.item("nested"):
    inner = bn.ext.grid(columns=3)
    with inner.item("deep", w=3):
        a, b = bn.columns(2)
        a.text("left")
"""
    )

    assert not at.exception
    at.text_input(key="name").input("Ada")
    at.button[0].click().run()
    assert "hello Ada" in [t.value for t in at.text]
    outer, inner = at.ext_grid
    assert [tile._grid_tile["i"] for tile in outer.items] == ["form", "nested"]
    assert inner.layout == layout(("deep", 0, 0, 3, 1))


def test_a_tile_keeps_what_its_elements_do():
    """AC-4: a selection, a fragment's own reruns and a lazy dataframe work
    in a tile as they do outside a grid."""
    at = run(
        """
runs = bn.session_state.setdefault("runs", {"page": 0, "fragment": 0})
runs["page"] += 1
grid = bn.ext.grid(columns=2)
with grid.item("table"):
    event = bn.dataframe({"x": [1, 2, 3]}, on_select="rerun", key="table")
    bn.text(f"selected {list(event.selection.rows)}")
with grid.item("fragment"):
    @bn.fragment
    def counter():
        runs["fragment"] += 1
        bn.button("Count", key="count")
        bn.text(f"runs {runs['page']} {runs['fragment']}")
    counter()
with grid.item("lazy", w=2):
    bn.dataframe({"n": list(range(2000))}, lazy=True)
"""
    )
    assert not at.exception

    at.button(key="count").click().run()
    # Since Streamlit 1.68 (#17997), AppTest reruns only the fragment, as
    # the browser does, inside a grid or not.
    assert "runs 1 2" in [t.value for t in at.text]
    assert "selected []" in [t.value for t in at.text]
    assert at.ext_grid[0].item("fragment").button[0].key == "count"
    assert len(at.ext_grid[0].item("lazy").dataframe) == 1


def test_tiles_without_coordinates_follow_one_another():
    at = run(
        """
grid = bn.ext.grid(columns=4, row_height="auto")
for n in range(10):
    with grid.item(f"card{n}"):
        bn.text(str(n))
"""
    )

    assert at.ext_grid[0].layout == [
        {"i": f"card{n}", "x": n % 4, "y": n // 4, "w": 1, "h": 1} for n in range(10)
    ]


def test_free_places_skip_what_is_taken():
    at = run(
        """
grid = bn.ext.grid(columns=4)
grid.item("wide", x=1, y=0, w=3, h=2)
grid.item("a")
grid.item("b", w=2)
grid.item("column", x=3)
grid.item("row", y=5)
grid.item("c")
"""
    )

    assert at.ext_grid[0].layout == layout(
        ("wide", 1, 0, 3, 2),
        ("a", 0, 1, 1, 1),
        ("b", 0, 2, 2, 1),
        ("column", 3, 2, 1, 1),
        ("row", 0, 5, 1, 1),
        ("c", 1, 5, 1, 1),
    )


def test_the_layout_places_the_tiles_it_names():
    at = run(
        """
grid = bn.ext.grid(columns=12, layout=[
    {"i": "orders", "x": 0, "y": 0, "w": 4, "h": 4},
    {"i": "sales", "x": 4, "y": 0, "w": 8, "h": 4, "moved": False},
    {"i": "gone", "x": 0, "y": 9, "w": 1, "h": 1},
])
grid.item("sales", x=0, y=0, w=8, h=4)
grid.item("new", x=4, y=0, w=2, h=1)
grid.item("orders", x=8, y=0, w=4, h=4)
"""
    )

    assert not at.exception
    # "new" would cover the cells the layout keeps for "sales": it goes to
    # the first free place after it.
    assert at.ext_grid[0].layout == layout(
        ("sales", 4, 0, 8, 4), ("new", 0, 4, 2, 1), ("orders", 0, 0, 4, 4)
    )


def test_the_options_give_the_defaults():
    with patch_config_options(
        {
            "blitnoi.layout.gridColumns": 6,
            "blitnoi.layout.gridRowHeight": 40,
            "blitnoi.layout.gridBreakpoint": 0,
        }
    ):
        at = run("grid = bn.ext.grid()\ngrid.item('a', w=6)\n")

    shown = at.ext_grid[0]
    assert (shown.columns, shown.row_height, shown.breakpoint) == (6, 40, 0)
    assert shown.layout == layout(("a", 0, 0, 6, 1))


def test_the_styles_are_no_elements_of_the_app():
    at = run(
        """
grid = bn.ext.grid(key="g", draggable=True)
with grid.item("a"):
    bn.text("a")
"""
    )

    assert len(at.get("html")) == 0
    assert len(at.text) == 1
    assert at.ext_grid[0].key == "g"
    assert at.ext_grid[0].item("a").text[0].value == "a"


def test_an_app_without_a_grid_has_nothing_of_one():
    """AC-1: no style, no component, no key of a grid."""
    at = run("with bn.container(key='c'):\n    bn.text('x')\n")

    assert at.ext_grid == []
    assert not any("bngrid" in (block.key or "") for block in at.container)


def test_the_css_places_each_tile_from_the_breakpoint_up():
    grid_css = grid_module._grid_css(
        "bngrid_g", columns=12, row_height=80, breakpoint=640, handles=False
    )
    tile_css = grid_module._tile_css(
        "bngrid_g__1", {"x": 8, "y": 0, "w": 4, "h": 4}, 640
    )

    assert "@media (min-width:640px){" in grid_css
    assert "grid-template-columns:repeat(12,minmax(0,1fr))" in grid_css
    assert "grid-auto-rows:80px" in grid_css
    assert "bn-grid-handle" not in grid_css
    assert tile_css == (
        "@media (min-width:640px){.stVerticalBlock.st-key-bngrid_g__1"
        "{grid-area:1/9/span 4/span 4}}"
    )
    assert "@media" not in grid_module._tile_css(
        "t", {"x": 0, "y": 0, "w": 1, "h": 1}, 0
    )


def test_keys_become_distinct_classes():
    part = grid_module._class_part

    assert part("a b") != part("a-b")
    assert part("dash").startswith("dash-")
    assert set(part("un été à Paris")) <= set(
        "abcdefghijklmnopqrstuvwxyz0123456789-ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    )


def test_grids_without_a_key_are_told_apart():
    at = run("a = bn.ext.grid()\na.item('x')\nb = bn.ext.grid()\nb.item('x')\n")

    assert not at.exception
    keys = [block._block_id.rsplit("-", 1)[-1] for block in at.ext_grid]
    assert len(set(keys)) == 2


# -- Errors (FR-9) ----------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "error_id", "message"),
    [
        (
            "g = bn.ext.grid()\ng.item('a', x=0, y=0, w=2)\ng.item('b', x=1, y=0)",
            "grid-layout-overlap",
            'The grid items "a" and "b" overlap at (1, 0).',
        ),
        (
            "g = bn.ext.grid(columns=12)\ng.item('a', x=8, w=6)",
            "grid-layout-out-of-bounds",
            'The grid item "a" spans to column 14, past columns=12.',
        ),
        (
            "g = bn.ext.grid(columns=4)\ng.item('a', w=5)",
            "grid-layout-out-of-bounds",
            'The grid item "a" spans to column 5, past columns=4.',
        ),
        (
            "g = bn.ext.grid()\ng.item('a')\ng.item('a')",
            "grid-item-duplicate",
            'The grid already has an item named "a".',
        ),
        (
            "bn.ext.grid(draggable=True)",
            "grid-key-required",
            "bn.ext.grid(draggable=True) needs a key, so the arrangement can be read back.",
        ),
        (
            "bn.ext.grid(resizable=True)",
            "grid-key-required",
            "bn.ext.grid(resizable=True) needs a key, so the arrangement can be read back.",
        ),
        (
            "bn.ext.grid(layout=[{'i': 'a', 'x': 0}])",
            "grid-layout-invalid",
            'A grid layout is a list of {"i", "x", "y", "w", "h"}; item 0 is {\'i\': \'a\', \'x\': 0}.',
        ),
        (
            "bn.ext.grid(columns=25)",
            "grid-columns-invalid",
            "columns must be between 1 and 24, not 25.",
        ),
        (
            "bn.ext.grid(row_height='auto', resizable=True, key='k')",
            "grid-row-height-invalid",
            'row_height="auto" cannot be resized; give a number of pixels.',
        ),
        (
            "g = bn.ext.grid()\ng.item('a', w=0)",
            "grid-layout-invalid",
            (
                'The grid item "a" needs whole numbers, x and y from 0 and w and h '
                "from 1; got w=0."
            ),
        ),
    ],
)
def test_each_error_says_what_is_wrong(body, error_id, message):
    """AC-10: each row of FR-9, with its message and its error_id."""
    at = run(
        "try:\n"
        + "".join(f"    {line}\n" for line in body.splitlines())
        + "except StreamlitAPIException as error:\n"
        "    bn.text(error.error_id)\n"
        "    bn.text(str(error))\n"
    )

    assert not at.exception
    assert [t.value for t in at.text] == [error_id, message]


def test_an_error_leaves_nothing_of_the_tile():
    """AC-10: the check comes before anything reaches the browser."""
    at = run(
        "g = bn.ext.grid()\ng.item('a', x=0, y=0, w=2)\n"
        "try:\n    g.item('b', x=1, y=0)\nexcept StreamlitAPIException:\n    pass\n"
    )

    assert [tile._grid_tile["i"] for tile in at.ext_grid[0].items] == ["a"]


def test_the_layout_helper_checks_a_stored_layout():
    assert bn.ext.grid_layout(
        [{"i": "a", "x": 0, "y": 0, "w": 2, "h": 1, "moved": True}], columns=2
    ) == layout(("a", 0, 0, 2, 1))
    for bad, error_id in (
        ("text", "grid-layout-invalid"),
        ([{"i": "a", "x": -1, "y": 0, "w": 1, "h": 1}], "grid-layout-invalid"),
        ([{"i": "a", "x": 0, "y": 0, "w": True, "h": 1}], "grid-layout-invalid"),
        (layout(("a", 0, 0, 1, 1), ("a", 1, 0, 1, 1)), "grid-item-duplicate"),
        (layout(("a", 0, 0, 2, 2), ("b", 1, 1, 1, 1)), "grid-layout-overlap"),
        (layout(("a", 1, 0, 2, 1)), "grid-layout-out-of-bounds"),
    ):
        with pytest.raises(StreamlitAPIException) as raised:
            bn.ext.grid_layout(bad, columns=2)
        assert raised.value.error_id == error_id, bad


def test_items_come_from_the_run_that_drew_the_grid():
    at = run(
        """
grid = bn.ext.grid()
@bn.fragment
def later():
    try:
        grid.item("a")
    except StreamlitAPIException as error:
        bn.text(error.error_id)
later()
"""
    )

    assert not at.exception
    assert at.text[0].value == "grid-item-other-run"


# -- The arrangement (FR-5) -------------------------------------------------


def test_an_arrangement_comes_back_as_the_layout():
    """AC-5: the layout in session state after the viewer's change, and
    on_change called once."""
    at = run(DASHBOARD)
    assert at.session_state["dash"] == SCRIPT_LAYOUT

    at.ext_grid[0].set_layout(ARRANGED).run()

    assert not at.exception
    assert at.ext_grid[0].layout == ARRANGED
    assert at.session_state["dash"] == ARRANGED
    assert at.text[-1].value == repr(ARRANGED)
    assert at.session_state["changes"] == 1

    at.run()
    assert at.ext_grid[0].layout == ARRANGED
    assert at.session_state["changes"] == 1


def test_a_stored_layout_comes_back():
    """AC-6: the layout the viewer left, given back as `layout=`,
    reproduces the arrangement."""
    at = run(
        DASHBOARD.replace(
            'key="dash", draggable=True,\n                   resizable=True, ',
            f"layout={ARRANGED!r}, ",
        )
    )

    assert at.ext_grid[0].layout == ARRANGED


def test_the_session_state_restores_a_layout():
    at = run(
        f"""
if bn.button("Restore"):
    bn.session_state.dash = {ARRANGED!r}
"""
        + DASHBOARD
    )
    at.ext_grid[0].set_layout(
        layout(("sales", 0, 2, 8, 4), ("orders", 8, 0, 4, 2), ("kpi", 0, 6, 12, 2))
    ).run()
    stale = at.ext_grid[0]._widget_id
    at.button[0].click().run()

    assert at.ext_grid[0].layout == ARRANGED
    assert at.session_state["dash"] == ARRANGED
    # The component takes a new ID at once: the arrangement the browser
    # held for the old one is left behind.
    assert at.ext_grid[0]._widget_id != stale
    at.run()
    assert at.ext_grid[0].layout == ARRANGED
    assert at.session_state["changes"] == 1


def test_a_layout_set_in_session_state_is_checked():
    at = run("bn.session_state.dash = [{'i': 'a'}]\n" + DASHBOARD)

    assert at.exception
    assert "A grid layout is a list of" in at.exception[0].value


def test_reset_puts_the_tiles_back_in_the_same_run():
    at = run(
        DASHBOARD
        + """
if bn.session_state.get("reset"):
    grid.reset()
    bn.text("after " + repr(bn.session_state["dash"]))
"""
    )
    at.ext_grid[0].set_layout(ARRANGED).run()
    at.session_state["reset"] = True
    at.run()

    assert at.ext_grid[0].layout == SCRIPT_LAYOUT
    assert at.text[-1].value == "after " + repr(SCRIPT_LAYOUT)


def test_reset_from_a_callback_puts_the_tiles_back_in_the_next_run():
    at = run(DASHBOARD + 'bn.button("Reset", on_click=grid.reset)\n')
    at.ext_grid[0].set_layout(ARRANGED).run()
    assert at.ext_grid[0].layout == ARRANGED

    at.button[0].click()
    # The browser sends the arrangement it holds, as it does on every run.
    at.ext_grid[0].set_layout(ARRANGED)
    at.run()

    assert at.ext_grid[0].layout == SCRIPT_LAYOUT
    assert at.session_state["dash"] == SCRIPT_LAYOUT
    assert at.session_state["changes"] == 1


def test_an_arrangement_that_does_not_fit_is_left_out():
    at = run(DASHBOARD)
    at.ext_grid[0].set_layout(
        layout(("sales", 0, 0, 8, 4), ("orders", 4, 0, 8, 4), ("kpi", 0, 4, 12, 2))
    ).run()

    assert not at.exception
    assert at.ext_grid[0].layout == SCRIPT_LAYOUT


def test_a_new_tile_finds_a_place_in_an_arrangement():
    """A tile the arrangement does not name keeps clear of the cells the
    arrangement gives the others, even those drawn after it."""
    at = run(
        DASHBOARD.replace(
            'with grid.item("kpi"',
            'grid.item("extra", x=0, y=0, w=2)\nwith grid.item("kpi"',
        )
    )
    at.ext_grid[0].set_layout(ARRANGED).run()

    assert (
        at.ext_grid[0].layout
        == ARRANGED[:2] + layout(("extra", 0, 6, 2, 1)) + ARRANGED[2:]
    )


def test_a_static_tile_keeps_the_script_s_place():
    at = run(DASHBOARD.replace("w=12, h=2)", "w=12, h=2, static=True)"))
    at.ext_grid[0].set_layout(
        layout(("sales", 4, 0, 8, 4), ("orders", 0, 0, 4, 4), ("kpi", 0, 7, 12, 2))
    ).run()

    assert at.ext_grid[0].layout[2] == {"i": "kpi", "x": 0, "y": 4, "w": 12, "h": 2}


def test_a_fixed_grid_cannot_be_arranged():
    at = run("g = bn.ext.grid()\ng.item('a')\n")

    with pytest.raises(Exception, match="neither draggable nor resizable"):
        at.ext_grid[0].set_layout([])


def test_the_widget_id_is_the_one_registered():
    """The component's ID at the next revision, computed without
    registering, is the one the next run registers."""
    at = run(DASHBOARD + 'bn.button("Reset", on_click=grid.reset)\n')
    before = at.ext_grid[0]._widget_id
    at.ext_grid[0].set_layout(ARRANGED).run()
    assert at.ext_grid[0]._widget_id == before
    at.button[0].click().run()

    assert at.ext_grid[0]._widget_id != before
    # The ID the reset computed is the one the run registered: an
    # arrangement sent to it counts.
    at.ext_grid[0].set_layout(ARRANGED).run()
    assert at.ext_grid[0].layout == ARRANGED


# -- Export (FR-10) ---------------------------------------------------------


def test_a_snapshot_keeps_the_layout_and_no_handles(tmp_path, capsys):
    """AC-11."""
    at = run(DASHBOARD)
    at.ext_grid[0].set_layout(ARRANGED).run()
    site = at.export(tmp_path / "page.zip")

    assert _export.COMPONENT_WARNING not in capsys.readouterr().err
    with zipfile.ZipFile(site) as archive:
        protos = archive.read(
            next(n for n in archive.namelist() if n.endswith("protos.pb"))
        )
    assert b"blitnoi.grid" not in protos
    carried = json.dumps(
        {"i": "orders", "x": 0, "y": 0, "w": 4, "h": 4, "static": False},
        separators=(",", ":"),
    ).replace('"', "&quot;")
    assert carried.encode() in protos


def test_layout_validation_does_not_expand_tile_area():
    huge = 10**9
    stored = layout(("a", 0, 0, huge, huge), ("b", huge, 0, huge, huge))
    assert bn.ext.grid_layout(stored) == stored
    stored[1]["x"] -= 1
    with pytest.raises(StreamlitAPIException, match="overlap"):
        bn.ext.grid_layout(stored)


def test_auto_placement_jumps_over_tall_tiles_and_reservations():
    at = run(
        """
g = bn.ext.grid(columns=2, layout=[
    {"i": "reserved", "x": 0, "y": 0, "w": 2, "h": 10**9}])
g.item("new", w=2)
g.item("reserved")
g.item("next", x=0, h=2)
"""
    )
    assert not at.exception
    assert at.ext_grid[0].layout == layout(
        ("new", 0, 10**9, 2, 1),
        ("reserved", 0, 0, 2, 10**9),
        ("next", 0, 10**9 + 1, 1, 2),
    )


def test_auto_placement_keeps_the_first_free_cell():
    """Compare interval jumps against exhaustive placement on small grids."""
    import random

    rng = random.Random(11101)
    for _ in range(100):
        g = grid_module.Grid(
            None,
            "test",
            key=None,
            columns=6,
            row_height=80,
            breakpoint=0,
            base=None,
            arrangement=None,
            revision=0,
            component=None,
            component_dg=None,
        )
        taken = set()
        cursor = (0, 0)
        for index in range(30):
            w, h = rng.randint(1, 6), rng.randint(1, 8)
            x = rng.choice([None, rng.randint(0, 6 - w)])
            y = rng.choice([None, rng.randint(0, 20)]) if x is None else None
            request = {"i": str(index), "x": x, "y": y, "w": w, "h": h, "static": False}
            cx, cy = cursor if y is None else (0, y)
            while True:
                found = None
                for tx in [x] if x is not None else range(cx, 7 - w):
                    cells = {
                        (xx, yy) for xx in range(tx, tx + w) for yy in range(cy, cy + h)
                    }
                    if not cells & taken:
                        found = tx, cy
                        taken.update(cells)
                        break
                if found is not None:
                    break
                cx, cy = 0, cy + 1
            actual = g._place(request)
            assert (actual["x"], actual["y"]) == found
            cursor = (found[0] + w, found[1])


def test_layout_validation_matches_exhaustive_overlap_check():
    import random

    rng = random.Random(11101)
    for _ in range(200):
        stored = [
            {
                "i": str(i),
                "x": rng.randrange(10),
                "y": rng.randrange(10),
                "w": rng.randint(1, 4),
                "h": rng.randint(1, 4),
            }
            for i in range(8)
        ]
        cells = [
            (x, y)
            for t in stored
            for x in range(t["x"], t["x"] + t["w"])
            for y in range(t["y"], t["y"] + t["h"])
        ]
        if len(cells) != len(set(cells)):
            with pytest.raises(StreamlitAPIException, match="overlap"):
                bn.ext.grid_layout(stored)
        else:
            assert bn.ext.grid_layout(stored) == stored
