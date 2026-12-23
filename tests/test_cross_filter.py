# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""bn.ext.cross_filter (docs/specs/speci_issue_12395.md): views over one
frame that filter each other, the selections each element gives, the report,
lazy sources, fragments and the errors of FR-10."""

import sys

import pandas as pd
import pyarrow as pa
import pytest

import blitnoi.ext  # noqa: F401 (imported for the module below)
from blitnoi.errors import StreamlitAPIException
from blitnoi.testing.v1 import AppTest

# `bn.ext.cross_filter` is the function; the module behind it is where the
# parts each test reaches for live.
module = sys.modules["blitnoi.ext.cross_filter"]

SALES = """
import pandas as pd
import blitnoi as bn

sales = pd.DataFrame(
    {
        "region": ["North", "North", "South", "South", "East"],
        "order": [1, 2, 3, 4, 5],
        "amount": [10.0, 20.0, 30.0, 40.0, 50.0],
        "day": pd.to_datetime(
            ["2026-01-01", "2026-02-01", "2026-03-01", "2026-04-01", "2026-05-01"]
        ),
    }
)
"""


def orders(at, index=0):
    """The orders of the frame the `index`th dataframe was given."""
    return list(at.dataframe[index].value["order"])


def run(body, **kwargs):
    return AppTest.from_string(SALES + body, **kwargs).run()


# -- The rule: every view but its own (AC-2, AC-3) --------------------------

CHART_THEN_TABLE = """
cf = bn.ext.cross_filter(sales, key="sales")
cf.view("by_region", column="region")
cf.view("orders", column="order")

bn.dataframe(cf.data("by_region"), on_select="rerun", key="by_region")
bn.dataframe(cf.data("orders"), on_select="rerun", key="orders")
bn.text(str(list(cf.filtered["order"])))
"""


def test_a_view_is_filtered_by_the_others_and_never_by_itself():
    at = run(CHART_THEN_TABLE)
    assert orders(at, 0) == [1, 2, 3, 4, 5]

    at.session_state["orders"] = {"selection": {"rows": [0, 1], "columns": []}}
    at.run()

    assert orders(at, 0) == [1, 2]  # the view above, filtered by the one below
    assert orders(at, 1) == [1, 2, 3, 4, 5]  # its own selection filters it not
    assert at.text[0].value == "[1, 2]"  # cf.filtered: every filter
    assert not at.exception


def test_the_selection_of_a_view_below_reaches_the_view_above_in_one_run():
    at = run(CHART_THEN_TABLE)
    at.session_state["orders"] = {"selection": {"rows": [4], "columns": []}}

    at.run()  # one run, no placeholder, no second rerun

    assert orders(at, 0) == [5]


THREE_VIEWS = """
cf = bn.ext.cross_filter(sales, key="sales")
cf.views({"region": "region", "orders": "order", "amounts": {"column": "amount"}})

bn.dataframe(cf.data("region"), on_select="rerun", key="region")
bn.dataframe(cf.data("orders"), on_select="rerun", key="orders")
bn.dataframe(cf.data("amounts"), on_select="rerun", key="amounts")
bn.text(str(list(cf.filtered["order"])))
"""


def test_selections_compose_and_clearing_one_leaves_the_others():
    at = run(THREE_VIEWS)
    at.session_state["region"] = {"selection": {"rows": [0, 1, 2, 3]}}  # not East
    at.run()
    at.session_state["orders"] = {"selection": {"rows": [1, 2, 3]}}  # not order 1
    at.run()
    at.session_state["amounts"] = {"selection": {"rows": [0, 1]}}  # 20 and 30
    at.run()

    assert at.text[0].value == "[2, 3]"

    at.session_state["orders"] = {"selection": {"rows": []}}
    at.run()

    assert at.text[0].value == "[2, 3]"  # region and amounts still hold


# -- Where each selection comes from (AC-5) ---------------------------------


def test_a_vega_point_selection_filters_by_the_column_it_carries():
    at = run(
        """
cf = bn.ext.cross_filter(sales, key="sales")
cf.view("chart", column="region")
bn.dataframe(cf.filtered, key="table")  # every filter, its own included
bn.text(str(cf.selections))
"""
    )
    at.session_state["chart"] = {"selection": {"pick": [{"region": "South"}]}}
    at.run()

    assert orders(at) == [3, 4]
    assert "'values': ('South',)" in at.text[0].value


def test_a_vega_interval_brushes_a_range_over_the_columns_it_names():
    at = run(
        """
cf = bn.ext.cross_filter(sales, key="sales")
cf.view("brush", columns={"x": "day", "y": "amount"}, mode="range")
bn.dataframe(cf.filtered, key="table")  # every filter, its own included
"""
    )
    at.session_state["brush"] = {
        "selection": {
            "window": {
                "x": ["2026-01-15", "2026-04-15"],
                "y": [15.0, 45.0],
            }
        }
    }
    at.run()

    assert orders(at) == [2, 3, 4]


def test_a_vega_brush_holds_categories_and_an_interval_at_once():
    """What a brush over a bar chart gives: the nominal axis as the values it
    covers, the quantitative one as its ends (Streamlit's own e2e payload)."""
    at = run(
        """
cf = bn.ext.cross_filter(sales, key="sales")
cf.view("brush", columns={"region": "region", "amount": "amount"})
bn.dataframe(cf.filtered, key="table")  # every filter, its own included
bn.text(str(cf.selections))
"""
    )
    at.session_state["brush"] = {
        "selection": {"param_1": {"region": ["North", "South"], "amount": [15.0, 45.0]}}
    }
    at.run()

    assert orders(at) == [2, 3, 4]
    assert "'values': ('North', 'South')" in at.text[0].value
    assert "'range': (15.0, 45.0)" in at.text[0].value


def test_a_plotly_point_selection_reads_customdata_then_the_axes():
    at = run(
        """
cf = bn.ext.cross_filter(sales, key="sales")
cf.view("plot", column="region")
bn.dataframe(cf.filtered, key="table")  # every filter, its own included
"""
    )
    at.session_state["plot"] = {
        "selection": {
            "points": [{"customdata": ["North"], "x": 0, "y": 30}],
            "point_indices": [0],
            "box": [],
            "lasso": [],
        }
    }
    at.run()

    assert orders(at) == [1, 2]


def test_a_plotly_box_is_an_interval_per_axis():
    at = run(
        """
cf = bn.ext.cross_filter(sales, key="sales")
cf.view("plot", columns={"x": "order", "y": "amount"}, mode="range")
bn.dataframe(cf.filtered, key="table")  # every filter, its own included
"""
    )
    at.session_state["plot"] = {
        "selection": {"points": [], "box": [{"x": [2, 4], "y": [15.0, 45.0]}]}
    }
    at.run()

    assert orders(at) == [2, 3, 4]


def test_a_deck_gl_selection_reads_the_objects_it_picked():
    at = run(
        """
cf = bn.ext.cross_filter(sales, key="sales")
cf.view("map", column="region")
bn.dataframe(cf.filtered, key="table")  # every filter, its own included
"""
    )
    at.session_state["map"] = {
        "selection": {
            "indices": {"stores": [0]},
            "objects": {"stores": [{"region": "East", "amount": 50.0}]},
        }
    }
    at.run()

    assert orders(at) == [5]


def test_a_transform_maps_a_shape_blitnoi_does_not_know():
    at = run(
        """
cf = bn.ext.cross_filter(sales, key="sales")
cf.view(
    "odd",
    column="order",
    transform=lambda selection: [
        order for order in selection["orders"] if order % 2
    ],
)
bn.dataframe(cf.filtered, key="table")  # every filter, its own included
bn.text(str(cf.selections))
"""
    )
    at.session_state["odd"] = {"orders": [1, 2, 3, 4]}
    at.run()

    assert orders(at) == [1, 3]


def test_a_transform_may_return_the_filter_itself():
    at = run(
        """
cf = bn.ext.cross_filter(sales, key="sales")
cf.view("big", transform=lambda _: lambda frame: frame[frame["amount"] > 25])
bn.dataframe(cf.filtered, key="table")  # every filter, its own included
bn.text(str(cf.selections))
"""
    )
    at.session_state["big"] = {"selection": {"pick": [{"region": "South"}]}}
    at.run()

    assert orders(at) == [3, 4, 5]
    assert "'filter': 'transform'" in at.text[0].value


# -- Widgets (AC-6) ---------------------------------------------------------


def test_a_widget_filters_every_view_and_is_filtered_by_none():
    at = run(
        """
cf = bn.ext.cross_filter(sales, key="sales")
cf.view("orders", column="order")
window = bn.slider("Amount", 10.0, 50.0, (10.0, 50.0), key="window")
cf.widget("window", window, column="amount", mode="range")

bn.dataframe(cf.data("orders"), on_select="rerun", key="orders")
bn.text(str(list(cf.filtered["order"])))
"""
    )
    assert orders(at) == [1, 2, 3, 4, 5]

    at.slider(key="window").set_value((20.0, 40.0)).run()

    assert orders(at) == [2, 3, 4]  # the widget filters the view
    assert at.text[0].value == "[2, 3, 4]"


def test_a_widget_read_after_the_frames_went_out_filters_from_the_next_run():
    body = """
cf = bn.ext.cross_filter(sales, key="sales")
cf.view("orders", column="order")
bn.dataframe(cf.data("orders"), key="orders")
region = bn.selectbox("Region", ["All", "North", "South"], key="region")
cf.widget("region", None if region == "All" else region, column="region")
"""
    at = run(body)
    at.selectbox(key="region").select("South").run()

    assert orders(at) == [1, 2, 3, 4, 5]  # drawn before the widget was read

    at.run()

    assert orders(at) == [3, 4]  # and filtered by it from the next run on


# -- The report (AC-7) ------------------------------------------------------

REPORT = """
cf = bn.ext.cross_filter(sales, key="sales")
cf.view("region", column="region")
cf.view("orders", column="order")
bn.dataframe(cf.data("region"), on_select="rerun", key="region")
bn.dataframe(cf.data("orders"), on_select="rerun", key="orders")
cf.report()
"""


def test_the_report_states_what_is_filtered_and_clears_it():
    at = run(REPORT)
    assert at.caption[0].value == "5 rows"
    assert at.button[0].disabled

    at.session_state["region"] = {"selection": {"rows": [0, 1, 2, 3]}}
    at.session_state["orders"] = {"selection": {"rows": [1, 2]}}
    at.run()

    assert (
        at.caption[0].value == "2 of 5 rows · region: 4 selected · orders: 2 selected"
    )

    at.button[0].click().run()

    assert at.caption[0].value == "5 rows"
    assert at.session_state["region"] == {"selection": {"rows": []}}
    assert not at.exception


def test_clearing_a_chart_whose_browser_still_holds_the_selection():
    """Streamlit refuses a value set on a chart from the server, so a cleared
    chart is one the cross-filter stops reading until its selection
    changes."""
    at = run(
        """
cf = bn.ext.cross_filter(sales, key="sales")
cf.view("chart", column="region")
bn.dataframe(cf.filtered, key="table")
cf.report()
"""
    )
    at.session_state["chart"] = {"selection": {"pick": [{"region": "South"}]}}
    at.run()
    assert orders(at) == [3, 4]

    at.button[0].click().run()

    assert orders(at) == [1, 2, 3, 4, 5]
    assert at.caption[0].value == "5 rows"
    assert at.session_state["chart"]["selection"]["pick"]  # the chart holds it

    at.session_state["chart"] = {"selection": {"pick": [{"region": "East"}]}}
    at.run()

    assert orders(at) == [5]  # and filtering resumes at the next selection


def test_the_report_text_can_be_had_alone():
    at = run(REPORT.replace("cf.report()", "bn.text(cf.report(clear=False))"))

    assert at.text[0].value == "5 rows"
    assert not at.button


# -- Types, and what stays lazy (AC-8) --------------------------------------


def test_the_frame_keeps_the_type_it_came_in_as():
    frame = pd.DataFrame({"region": ["North", "South"], "order": [1, 2]})
    table = pa.table({"region": ["North", "South"], "order": [1, 2]})

    for source, kind in ((frame, pd.DataFrame), (table, pa.Table)):
        cf = module.CrossFilter(source, "k")
        cf.view("v", column="region")
        cf._widgets["w"] = (module._Filter("values", "region", values=("North",)),)

        assert isinstance(cf.data("v"), kind)
        assert len(cf.data("v")) == 1


def test_nothing_is_copied_when_nothing_is_selected():
    frame = pd.DataFrame({"region": ["North"], "order": [1]})
    cf = module.CrossFilter(frame, "k")
    cf.view("v", column="region")

    assert cf.data("v") is frame
    assert cf.filtered is frame


def test_a_view_costs_one_mask_per_filter_and_the_selections_are_read_once():
    """AC-11: what a hand-written dashboard would write, and no more."""
    frame = pd.DataFrame({"region": ["North", "South"] * 50, "order": list(range(100))})
    cf = module.CrossFilter(frame, "k")
    cf.views({"a": "region", "b": "order", "c": "order"})
    masks = []
    cf._source._mask_values = lambda one: (  # noqa: SLF001
        masks.append(one.view) or frame[one.column].isin(list(one.values)).to_numpy()
    )
    cf._mapped = {
        name: (module._Filter("values", column, values=values, view=name),)
        for name, column, values in (
            ("a", "region", ("North",)),
            ("b", "order", (1, 3)),
            ("c", "order", (1, 3, 5)),
        )
    }

    for name in ("a", "b", "c"):
        cf.data(name)

    assert masks == ["b", "c", "a", "c", "a", "b"]  # every view but its own
    assert len(cf.selections) == 3  # mapped once, and read from there


def test_a_lazy_source_gains_predicates_and_materializes_nothing():
    polars = pytest.importorskip("polars")
    frame = polars.LazyFrame(
        {"region": ["North", "North", "South"], "order": [1, 2, 3]}
    )
    cf = module.CrossFilter(frame, "k")
    cf.view("orders", column="region")
    cf._widgets["w"] = (module._Filter("values", "region", values=("South",)),)

    filtered = cf.data("orders")

    assert isinstance(filtered, polars.LazyFrame)
    assert "FILTER" in filtered.explain()
    assert filtered.collect()["order"].to_list() == [3]
    assert cf.report(clear=False) == "w: South"  # no count, and no scan


def test_a_polars_frame_is_filtered_as_polars():
    polars = pytest.importorskip("polars")
    frame = polars.DataFrame(
        {"region": ["North", "North", "South"], "order": [1, 2, 3]}
    )
    cf = module.CrossFilter(frame, "k")
    cf.view("orders", column="order", mode="range")
    cf.view("region", column="region")
    cf._mapped = {
        "orders": (module._Filter("range", "order", bounds=(2, 3)),),
        "region": (module._Filter("values", "region", values=("North",)),),
    }

    assert cf.data("orders")["order"].to_list() == [1, 2]
    assert cf.data("region")["order"].to_list() == [2, 3]
    assert isinstance(cf.filtered, polars.DataFrame)
    assert cf.filtered["order"].to_list() == [2]


class _Relation:
    """A DuckDB relation, as far as a cross-filter uses one."""

    def __init__(self):
        self.columns = ["region", "order"]
        self.where = []

    def filter(self, expression):
        self.where.append(expression)
        return self


def test_a_duckdb_relation_gains_a_where_clause():
    relation = _Relation()
    source = module._DuckDBSource(relation)

    source.apply(
        [
            module._Filter("values", "region", values=("North", "O'Hara")),
            module._Filter("range", "order", bounds=(2, 5)),
        ]
    )

    assert relation.where == [
        "\"region\" IN ('North', 'O''Hara')",
        '"order" >= 2 AND "order" <= 5',
    ]


def test_a_source_whose_language_blitnoi_does_not_write_says_so():
    class Elsewhere:
        def fetchall(self):  # a PEP 249 cursor, as far as Streamlit tells
            return []

        def fetchmany(self, size):
            return []

        description = ()

    source = module._source_for(Elsewhere())
    unfiltered = source.apply([])

    assert isinstance(unfiltered, Elsewhere)
    with pytest.raises(StreamlitAPIException) as error:
        source.apply([module._Filter("values", "region", values=("North",), view="v")])

    assert error.value.error_id == "cross-filter-not-pushable"


def test_a_row_selection_is_refused_on_a_lazy_source():
    polars = pytest.importorskip("polars")
    cf = module.CrossFilter(polars.LazyFrame({"order": [1, 2]}), "k")
    cf.view("orders", column="order")

    with pytest.raises(StreamlitAPIException) as error:
        cf._from_dataframe(cf._views["orders"], {"rows": [0]}, module._Memory())

    assert error.value.error_id == "cross-filter-not-pushable"


# -- Fragments (AC-9) -------------------------------------------------------


def test_views_of_one_fragment_agree_within_its_own_reruns():
    at = run(
        """
cf = bn.ext.cross_filter(sales, key="sales")
cf.view("region", column="region")
cf.view("orders", column="order")

@bn.fragment
def panel():
    bn.dataframe(cf.data("region"), on_select="rerun", key="region")
    bn.dataframe(cf.data("orders"), on_select="rerun", key="orders")

panel()
"""
    )
    at.session_state["orders"] = {"selection": {"rows": [2]}}
    at.run()

    assert orders(at, 0) == [3]
    assert not at.exception


def test_a_view_of_another_fragment_asks_for_a_run_of_the_page():
    at = run(
        """
cf = bn.ext.cross_filter(sales, key="sales")
cf.view("region", column="region", scope="app")
cf.view("orders", column="order")

@bn.fragment
def chart():
    bn.dataframe(cf.data("region"), on_select="rerun", key="region")

@bn.fragment
def table():
    bn.dataframe(cf.data("orders"), on_select="rerun", key="orders")

chart()
table()
bn.text(str(list(cf.filtered["order"])))
"""
    )
    at.session_state["region"] = {"selection": {"rows": [0, 1]}}
    at.run()

    assert at.text[0].value == "[1, 2]"
    assert not at.exception


# -- The errors of FR-10 (AC-10) --------------------------------------------


@pytest.mark.parametrize(
    ("body", "message"),
    [
        (
            """
cf = bn.ext.cross_filter(sales, key="sales")
cf.view("orders", column="order")
cf.data("orders")
cf.view("late", column="region")
""",
            (
                "All cross-filter views must be declared before the first "
                "cf.data() call of a run."
            ),
        ),
        (
            """
cf = bn.ext.cross_filter(sales, key="sales")
cf.data("nowhere")
""",
            '"nowhere" is not a cross-filter view.',
        ),
        (
            """
cf = bn.ext.cross_filter(sales, key="sales")
cf.view("orders", column="nothing")
""",
            'Column "nothing" is not in the cross-filter\'s data.',
        ),
        (
            """
cf = bn.ext.cross_filter(sales, key="sales")
cf.view("orders", column="order")
cf.view("orders", column="region")
""",
            'The cross-filter already has a view named "orders".',
        ),
    ],
)
def test_the_page_shows_what_the_script_got_wrong(body, message):
    at = run(body)

    assert at.exception, "the script was expected to fail"
    assert message in at.exception[0].value


def test_each_error_carries_its_own_id():
    frame = pd.DataFrame({"region": ["North"], "order": [1], "amount": [1.0]})

    def failing(action):
        with pytest.raises(StreamlitAPIException) as raised:
            action()
        return raised.value.error_id

    cf = module.CrossFilter(frame, "k")
    assert failing(lambda: cf.view("v", column="nothing")) == (
        "cross-filter-unknown-column"
    )
    cf.view("v", column="region")
    assert failing(lambda: cf.view("v", column="order")) == (
        "cross-filter-duplicate-view"
    )
    assert failing(lambda: cf.view("w", column="order", mode="wrong")) == (
        "cross-filter-mode-invalid"
    )
    assert failing(lambda: cf.view("w", column="order", scope="wrong")) == (
        "cross-filter-scope-invalid"
    )
    assert failing(lambda: cf.data("elsewhere")) == "cross-filter-unknown-view"

    cf.data("v")  # the frames are out: no view may be declared any more

    assert failing(lambda: cf.view("w", column="region")) == "cross-filter-late-view"


def test_a_range_needs_an_ordered_column():
    cf = module.CrossFilter(
        pd.DataFrame({"region": ["North", "South"], "order": [1, 2]}), "k"
    )
    cf.view("brush", column="region", mode="range")
    cf._mapped = {"brush": (module._Filter("range", "region", bounds=("A", "Z")),)}

    with pytest.raises(StreamlitAPIException) as error:
        cf.data()

    assert error.value.error_id == "cross-filter-mode-invalid"
    assert 'mode="range" needs an ordered column' in str(error.value)


def test_a_selection_blitnoi_cannot_map_says_so():
    cf = module.CrossFilter(pd.DataFrame({"region": ["North"]}), "k")
    cf.view("chart", column="region")

    with pytest.raises(StreamlitAPIException) as error:
        cf._from_element(
            cf._views["chart"], {"selection": {"pick": [{"x": 1}]}}, module._Memory()
        )

    assert error.value.error_id == "cross-filter-unmappable"
    assert "Pass transform= to map it yourself." in str(error.value)


# -- Query parameters, and staying out of the way (AC-1) --------------------


def test_the_filters_travel_as_query_parameters():
    at = run(
        """
cf = bn.ext.cross_filter(sales, key="sales")
cf.view("region", column="region")
bn.dataframe(cf.data("region"), on_select="rerun", key="region")
bn.text(str(cf.to_query_params()))
"""
    )
    at.session_state["region"] = {"selection": {"rows": [2, 3]}}
    at.run()

    assert at.text[0].value == (
        '{\'sales.region\': \'[{"column":"region","values":["South","South"]}]\'}'
    )

    at = run(
        """
cf = bn.ext.cross_filter(sales, key="sales")
cf.view("region", column="region")
cf.from_query_params({"sales.region": '[{"column": "region", "values": ["East"]}]'})
bn.dataframe(cf.data("region"), on_select="rerun", key="region")
bn.text(str(list(cf.filtered["order"])))
"""
    )

    assert at.text[0].value == "[5]"


def test_a_cross_filter_adds_nothing_to_the_session_state_an_app_reads():
    at = run(CHART_THEN_TABLE)

    assert set(at.session_state) == {"by_region", "orders"}
    assert not at.exception


def test_the_same_key_gives_the_same_object_in_one_run():
    at = run(
        """
first = bn.ext.cross_filter(sales, key="sales")
first.view("orders", column="order")
second = bn.ext.cross_filter(sales, key="sales")
bn.text(str(first is second))
bn.text(str(list(second._views)))
"""
    )

    assert [text.value for text in at.text] == ["True", "['orders']"]


def test_a_call_with_no_key_is_named_by_its_call_site():
    at = run(
        """
cf = bn.ext.cross_filter(sales)
cf.view("orders", column="order")
bn.text(cf.key)
"""
    )

    first = at.text[0].value
    at.run()

    assert first.rsplit(":", 1)[1].isdigit()  # the file and the line
    assert at.text[0].value == first  # the same across the reruns
    assert not at.exception
