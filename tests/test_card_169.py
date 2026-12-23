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
# `lib/tests/streamlit/testing/element_tree_test.py` for Blitnoï.
"""Streamlit 1.69's `st.card`, button sizes and page timer, and its AppTest
nodes, ported from Streamlit's own tests (`card_test.py`,
`page_config_test.py`, `element_tree_test.py`). What the browser receives is
compared with Streamlit's in `test_streamlit_parity.py`."""

from __future__ import annotations

import math
from datetime import timedelta

import numpy as np
import pandas as pd
import pytest

import blitnoi as st
from blitnoi import _built_in_charts, _dataframe_util, _extra_elements, _media
from blitnoi._delta_generator import CardContainer
from blitnoi._page_config import _resolve_run_every
from blitnoi.errors import StreamlitAPIException, StreamlitValueError
from blitnoi.testing.v1 import AppTest


def test_card_exposes_header_fields() -> None:
    """``at.card`` exposes the card's own fields without shadowing queries."""

    def script() -> None:
        import blitnoi as st  # pylint: disable=reimported

        with st.card(
            "Revenue",
            icon=":material/payments:",
            caption="Last 12 months",
            help="Monthly recurring revenue",
            border=False,
            elevated=True,
            width=400,
            height="content",
            key="revenue",
        ):
            st.caption("Inside the card")
            st.text("body")

    at = AppTest.from_function(script).run()

    assert len(at.card) == 1
    card = at.card[0]
    assert card.key == "revenue"
    assert card.label == "Revenue"
    assert card.icon == ":material/payments:"
    assert card.caption_text == "Last 12 months"
    assert card.help_text == "Monthly recurring revenue"
    assert card.border is False
    assert card.elevated is True
    assert card.width == 400
    assert card.height == "content"
    # `caption` is still the collection of `st.caption` elements in the card.
    assert [c.value for c in card.caption] == ["Inside the card"]
    assert card.text[0].value == "body"
    assert at.card(key="revenue") == card
    assert list(at.get("card")) == list(at.card)


def test_card_header_extras() -> None:
    """``card.header_extras`` queries only the header slot."""

    def script() -> None:
        import blitnoi as st  # pylint: disable=reimported

        with st.card("Accounts", key="accounts") as card:
            card.header_extras.button("Refresh")
            st.text("body")

    at = AppTest.from_function(script).run()

    card = at.card[0]
    assert [b.label for b in card.header_extras.button] == ["Refresh"]
    assert len(card.header_extras.text) == 0
    assert card.text[0].value == "body"
    assert [b.label for b in card.button] == ["Refresh"]


def test_card_defaults_and_nesting() -> None:
    """Card defaults match the proto, and cards can be nested."""

    def script() -> None:
        import blitnoi as st  # pylint: disable=reimported

        with st.card("Outer", key="outer"):
            st.card("Inner", border=False, key="inner")

    at = AppTest.from_function(script).run()

    assert [c.label for c in at.card] == ["Outer", "Inner"]
    assert at.card[0].border is True
    assert at.card[0].elevated is False
    assert at.card[0].width == "stretch"
    assert at.card[0].height == "stretch"
    assert len(at.card[0].card) == 1
    assert at.card[0].card[0].key == "inner"


def test_container_excludes_card_internals() -> None:
    """The card's slot and body blocks must not appear in ``at.container``."""

    def script() -> None:
        import blitnoi as st  # pylint: disable=reimported

        with st.card("Panel", key="panel"):
            st.text("inside")
            with st.container(key="nested"):
                st.text("nested")

    at = AppTest.from_function(script).run()

    assert {node.key for node in at.container} == {"nested"}
    assert len(at.card) == 1
    assert [t.value for t in at.card[0].text] == ["inside", "nested"]


def test_a_cached_function_replays_a_card() -> None:
    def script() -> None:
        import blitnoi as st  # pylint: disable=reimported

        @st.cache_data
        def report() -> None:
            with st.card("Cached") as card:
                card.header_extras.badge("new")
                st.text("body")

        report()

    at = AppTest.from_function(script).run()
    for _ in range(2):
        assert not at.exception
        assert at.card[0].text[0].value == "body"
        assert len(at.card[0].header_extras.markdown) == 1
        at.run()


def test_a_card_outside_a_run_shows_nothing() -> None:
    card = st.card("Outside")
    assert isinstance(card, CardContainer)
    with card as entered:
        assert entered is card
        card.header_extras.button("x")


@pytest.mark.parametrize(
    ("value", "seconds"),
    [(1, 1.0), (2.5, 2.5), ("1m", 60.0), (timedelta(seconds=30), 30.0)],
)
def test_a_page_timer_is_in_seconds(value: object, seconds: float) -> None:
    assert _resolve_run_every(value) == seconds


@pytest.mark.parametrize("value", [0, 0.99, -5, "10ms", math.inf, math.nan])
def test_a_page_timer_is_at_least_a_second(value: object) -> None:
    with pytest.raises(StreamlitValueError, match="at least 1 second"):
        _resolve_run_every(value)


def test_the_unset_page_timer_reads_in_help() -> None:
    import inspect

    assert "run_every: float | timedelta | str | None = <unset>" in str(
        inspect.signature(st.set_page_config)
    ).replace("'", "")


@pytest.mark.parametrize("path", [r"\\server\share\f.vtt", "//server/share/f.vtt"])
def test_windows_network_paths_are_refused(
    path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Before any file access, which would make Windows contact the server.
    def contacted(*_: object, **__: object) -> None:
        raise AssertionError("contacted")

    class Windows:
        name = "nt"

        # Named as os.path. pylint: disable-next=invalid-name
        class path:  # noqa: N801
            isfile = staticmethod(contacted)

    monkeypatch.setattr(_media, "os", Windows)
    monkeypatch.setattr(_extra_elements, "os", Windows)
    monkeypatch.setattr("builtins.open", contacted)
    for action in (
        lambda: _media._refuse_network_path(path),
        lambda: _media._subtitle_bytes(path),
        lambda: _extra_elements._local_file_source(path, ""),
    ):
        with pytest.raises(StreamlitAPIException, match="Network paths"):
            action()
    assert not _extra_elements._is_file(path)


@pytest.mark.parametrize(
    "make",
    [
        lambda: pd.Series([1, 2, 3], dtype="Int64"),
        lambda: pd.Series([1.0, 2.0, 3.0], index=["a", "b", "c"]),
        lambda: np.array([1, 2, 3]),
        lambda: pd.array([1, 2, 3], dtype="Int64"),
    ],
)
def test_a_copy_shares_nothing_with_its_source(make: object) -> None:
    data = make()  # type: ignore[operator]
    copy = _dataframe_util.to_pandas(data, ensure_copy=True)
    copy.iloc[0, 0] = 9
    copy.index.name = "renamed"
    assert data[0 if not isinstance(data, pd.Series) else data.index[0]] == 1
    if isinstance(data, pd.Series):
        assert data.index.name is None


def test_a_chart_leaves_the_name_of_its_data_s_index() -> None:
    index = pd.Index([1, 2, 3])
    frame = pd.DataFrame({"a": pd.Series([1, 2, 3], index=index)}, index=index)
    _built_in_charts._maybe_reset_index_in_place(frame, None, ["a"])
    assert index.name is None


def test_a_dialog_opens_from_a_callback_inside_a_fragment() -> None:
    def script() -> None:
        import blitnoi as st  # pylint: disable=reimported

        @st.dialog("Rename")
        def rename(index: int) -> None:
            st.text(f"task {index}")

        @st.fragment
        def tasks() -> None:
            st.button("Rename", key="rename", on_click=rename, args=(1,))

        tasks()

    at = AppTest.from_function(script).run()
    at.button(key="rename").click().run()
    assert not at.exception
    assert "task 1" in [text.value for text in at.text]
