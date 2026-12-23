# Copyright (c) Streamlit Inc. (2018-2022) Snowflake Inc. (2022-2026)
# Copyright (c) 2026 meeDIA
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# Parts adapted from Streamlit's
# `lib/tests/streamlit/commands/execution_control_test.py` for Blitnoï.
"""Streamlit 1.68's query-parameter changes: `st.query_params.from_dict` keeps
the parameters bound to widgets and restores them on any error (#18164), and
`st.switch_page` keeps the bound parameters (#17982). After Streamlit's
`query_params_test.py` and `execution_control_test.py`."""

from __future__ import annotations

import pytest

from blitnoi._query_params import QueryParams
from blitnoi.errors import StreamlitAPIException
from blitnoi.testing.v1 import AppTest


@pytest.fixture
def params() -> QueryParams:
    """A bound and an unbound parameter, as Streamlit's
    `DirectManipulationProtectionTest` sets them up."""
    query_params = QueryParams()
    query_params._query_params = {"bound_key": "value", "unbound_key": "other"}
    query_params.bind_widget("bound_key", "widget_id", "string_value", "hash")
    return query_params


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch, params: QueryParams) -> list[str]:
    """The query strings sent to the browser."""
    from urllib import parse

    messages: list[str] = []
    monkeypatch.setattr(
        params,
        "_send_query_param_msg",
        lambda: messages.append(parse.urlencode(params._query_params, doseq=True)),
    )
    return messages


def test_from_dict_restores_params_on_non_streamlit_error(
    params: QueryParams, sent: list[str]
) -> None:
    old_value = params._query_params.copy()
    with pytest.raises(TypeError):
        params.from_dict(12345)
    assert params._query_params == old_value
    assert sent == []


def test_replace_unbound_keeps_bound_and_embed_params(
    params: QueryParams, sent: list[str]
) -> None:
    params._query_params["embed"] = "true"
    params.replace_unbound({"new_key": "value"})
    assert params._query_params == {
        "bound_key": "value",
        "embed": "true",
        "new_key": "value",
    }
    assert sent == ["bound_key=value&embed=true&new_key=value"]


def test_replace_unbound_without_params_clears_unbound_params(
    params: QueryParams, sent: list[str]
) -> None:
    params.replace_unbound()
    assert params._query_params == {"bound_key": "value"}
    assert sent == ["bound_key=value"]


def test_replace_unbound_raises_for_bound_key_and_keeps_params(
    params: QueryParams, sent: list[str]
) -> None:
    with pytest.raises(StreamlitAPIException, match="bound to a widget"):
        params.replace_unbound({"bound_key": "new", "new_key": "x"})
    assert params._query_params == {"bound_key": "value", "unbound_key": "other"}
    assert sent == []


def test_from_dict_keeps_bound_params_and_replaces_unbound(
    params: QueryParams, sent: list[str]
) -> None:
    params.from_dict({"new_key": "x"})
    assert params._query_params == {"bound_key": "value", "new_key": "x"}
    assert sent == ["bound_key=value&new_key=x"]


def test_from_dict_raises_for_bound_key_and_keeps_params(
    params: QueryParams, sent: list[str]
) -> None:
    with pytest.raises(StreamlitAPIException, match="bound to a widget"):
        params.from_dict({"bound_key": "new", "new_key": "x"})
    assert params._query_params == {"bound_key": "value", "unbound_key": "other"}
    assert sent == []


def test_replace_unbound_restores_params_on_non_streamlit_error(
    params: QueryParams, sent: list[str]
) -> None:
    with pytest.raises(TypeError):
        params.replace_unbound(12345)
    assert params._query_params == {"bound_key": "value", "unbound_key": "other"}
    assert sent == []


def test_widget_ids_bound_in_filters_by_script_hash() -> None:
    params = QueryParams()
    for widget_id, script_hash in (
        ("main_widget", "main_hash"),
        ("page_widget", "page_hash"),
    ):
        params.bind_widget(widget_id, widget_id, "string_value", script_hash)

    assert params.widget_ids_bound_in("main_hash") == {"main_widget"}
    assert params.widget_ids_bound_in("unknown") == frozenset()


# st.switch_page (#17982).


@pytest.mark.parametrize(
    ("switch_query_params", "expected_query_params"),
    [
        (None, {}),
        ({"ref": "home"}, {"ref": "home"}),
    ],
)
def test_st_switch_page_drops_query_param_bound_on_source_page(
    switch_query_params: dict[str, str] | None,
    expected_query_params: dict[str, str],
) -> None:
    """st.switch_page works while the URL holds a bound widget value. The
    widget only renders on the page being left, so the target page drops its
    param along with the unbound ones."""

    def script() -> None:
        import blitnoi as st

        def go() -> None:
            st.switch_page(other_page, query_params=st.session_state.switch_params)

        def home() -> None:
            st.segmented_control(
                "Product", ["A", "B"], default="A", key="product", bind="query-params"
            )
            st.button("Go", on_click=go)

        def other() -> None:
            st.text(f"query params: {st.query_params.to_dict()}")

        home_page = st.Page(home, title="Home", default=True)
        other_page = st.Page(other, title="Other")
        st.navigation([home_page, other_page]).run()

    at = AppTest.from_function(script)
    at.query_params["product"] = "B"
    at.query_params["utm"] = "x"
    at.session_state.switch_params = switch_query_params
    at.run()
    at.button[0].click().run()

    assert not at.exception
    assert [text.value for text in at.text] == [
        f"query params: {expected_query_params}"
    ]


def test_st_switch_page_keeps_query_param_bound_in_main_script() -> None:
    """st.switch_page keeps the param of a widget bound in the main script."""

    def script() -> None:
        import blitnoi as st

        def go() -> None:
            st.switch_page(other_page)

        st.sidebar.segmented_control(
            "Product", ["A", "B"], default="A", key="product", bind="query-params"
        )

        def home() -> None:
            st.button("Go", on_click=go)

        def other() -> None:
            st.text(f"query params: {st.query_params.to_dict()}")

        home_page = st.Page(home, title="Home", default=True)
        other_page = st.Page(other, title="Other")
        st.navigation([home_page, other_page]).run()

    at = AppTest.from_function(script)
    at.query_params["product"] = "B"
    at.query_params["utm"] = "x"
    at.run()
    at.button[0].click().run()

    assert not at.exception
    assert [text.value for text in at.text] == ["query params: {'product': 'B'}"]
    assert at.session_state.product == "B"


def test_st_switch_page_to_current_page_keeps_bound_query_param() -> None:
    """st.switch_page to the current page clears unbound params only."""

    def script() -> None:
        import blitnoi as st

        def go() -> None:
            st.switch_page(home_page)

        def home() -> None:
            st.segmented_control(
                "Product", ["A", "B"], default="A", key="product", bind="query-params"
            )
            st.button("Go", on_click=go)
            st.text(f"query params: {st.query_params.to_dict()}")

        home_page = st.Page(home, title="Home", default=True)
        st.navigation([home_page, st.Page(lambda: None, title="Other")]).run()

    at = AppTest.from_function(script)
    at.query_params["product"] = "B"
    at.query_params["utm"] = "x"
    at.run()
    at.button[0].click().run()

    assert not at.exception
    assert [text.value for text in at.text] == ["query params: {'product': 'B'}"]
    assert at.session_state.product == "B"
