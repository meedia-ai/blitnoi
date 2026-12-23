# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Multipage apps, in-process."""

from pathlib import Path

import pytest

from blitnoi import _navigation
from blitnoi._navigation import (
    _page_from_path,
    _sanitize_url_path,
    extract_leading_emoji,
    page_icon_and_name,
    page_sort_key,
)
from blitnoi._query_params import process_query_params
from blitnoi.errors import StreamlitAPIException


@pytest.mark.parametrize(
    ("name", "icon_and_name"),
    [
        ("1_🎈_plot.py", ("🎈", "plot")),
        ("02 My page.py", ("", "My_page")),
        ("page.py", ("", "page")),
        ("10.py", ("", "10")),
    ],
)
def test_pages_are_named_after_their_files(name, icon_and_name):
    assert page_icon_and_name(Path(name)) == icon_and_name


def test_pages_sort_by_number_then_name():
    names = ["b.py", "10_z.py", "2_y.py", "a.py"]

    assert sorted(names, key=lambda n: page_sort_key(Path(n))) == [
        "2_y.py",
        "10_z.py",
        "a.py",
        "b.py",
    ]


def test_titles_become_url_paths():
    assert _sanitize_url_path("  My Page: Stats?  ") == "my_page_stats"
    assert extract_leading_emoji("🎈 - rest") == ("🎈", "rest")


def test_page_link_query_strings_collect_repeated_keys():
    assert process_query_params([("a", "1"), ("a", ["2", 3]), ("b", "x")]) == (
        "a=1&a=2&a=3&b=x"
    )
    assert process_query_params({"k": ["v", "w"]}) == "k=v&k=w"


@pytest.mark.parametrize(
    ("path", "error_id"),
    [
        ("page\0.py", "page-path-contains-null-bytes"),
        (r"\\attacker\share\page.py", "page-network-path-not-supported"),
        ("//attacker/share/page.py", "page-network-path-not-supported"),
        (r"\\?\C:\app\page.py", "page-network-path-not-supported"),
        (r"\\.\device", "page-network-path-not-supported"),
    ],
)
def test_switch_page_and_page_link_refuse_unsafe_paths_before_resolving(
    monkeypatch, path, error_id
):
    """Streamlit 1.66 (#17301): st.switch_page and st.page_link check the
    path before anything resolves it, which on Windows could open an SMB
    connection; here, before even looking for the run."""
    monkeypatch.setattr(_navigation.os, "name", "nt")
    monkeypatch.setattr(_navigation.os.path, "realpath", pytest.fail, raising=True)
    with pytest.raises(StreamlitAPIException) as raised:
        _page_from_path(path, "/app")
    assert raised.value.error_id == error_id


def test_unsafe_page_paths_keep_local_and_posix_spellings():
    # A drive-absolute path, and on POSIX a double slash, stay allowed.
    _navigation._raise_if_unsafe_page_path(r"C:\app\page.py")
    if _navigation.os.name != "nt":
        _navigation._raise_if_unsafe_page_path("//app/page.py")
