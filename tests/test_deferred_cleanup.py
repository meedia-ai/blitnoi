# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""One session's rerun does not scan another's deferred downloads."""

from blitnoi import _media


def test_deferred_downloads_are_pruned_by_owner(monkeypatch):
    monkeypatch.setattr(_media, "_deferred", {})
    monkeypatch.setattr(_media, "_deferred_sessions", {})
    monkeypatch.setattr(_media._blitnoi, "add_media_reference", lambda *_: None)
    monkeypatch.setattr(_media._blitnoi, "session_of_caller", lambda: "first")
    first = _media.add_deferred(lambda: b"a", None, "0", None)
    monkeypatch.setattr(_media._blitnoi, "session_of_caller", lambda: "second")
    second = _media.add_deferred(lambda: b"b", None, "0", None)
    checked = []
    monkeypatch.setattr(
        _media._blitnoi, "media_file_shown", lambda key: checked.append(key) or False
    )
    _media.prune_deferred("first")
    assert checked == [first]
    assert first not in _media._deferred
    assert second in _media._deferred
    _media.forget_deferred("second")
    assert not _media._deferred
    assert not _media._deferred_sessions


def _download_app():
    import blitnoi as st

    off = st.checkbox("off")
    st.download_button(
        "Get", data=lambda: b"x", file_name="x.txt", disabled=off, key="dl"
    )


def test_a_disabled_download_button_leaves_no_function_to_call():
    """Streamlit 1.66 (#17288): a client may ask for a deferred file whatever
    the page shows, so a disabled button registers none, and the one an
    earlier run registered goes; enabled again, the button has one."""
    from blitnoi.testing.v1 import AppTest

    others = set(_media._deferred)
    at = AppTest.from_function(_download_app).run()
    [enabled] = set(_media._deferred) - others
    at.checkbox[0].check().run()
    assert set(_media._deferred) - others == set()
    at.checkbox[0].uncheck().run()
    assert len(set(_media._deferred) - others - {enabled}) == 1
