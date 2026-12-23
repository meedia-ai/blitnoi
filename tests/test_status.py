# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Status elements, run in-process."""

import pytest

import blitnoi as bn
from blitnoi import _blitnoi
from blitnoi.errors import StreamlitValueError, StreamlitValueOutOfRangeError


@pytest.fixture
def statuses(monkeypatch):
    """The fields of each status block built."""
    built = []
    build = _blitnoi.status_block
    monkeypatch.setattr(
        _blitnoi,
        "status_block",
        lambda **fields: (built.append(fields), build(**fields))[1],
    )
    return built


def test_progress_takes_percents_or_fractions():
    bn.progress(0.5)
    bn.progress(100)
    with pytest.raises(StreamlitValueOutOfRangeError):
        bn.progress(-1)


def test_status_states_show_their_icons(statuses):
    status = bn.status("Working")

    assert statuses[0]["icon"] == "spinner"
    assert statuses[0]["state"] == 1
    assert statuses[0]["expanded"] is False
    with pytest.raises(StreamlitValueError):
        bn.status("x", state="done")
    # Outside a run, the status has no place to update.
    assert not hasattr(status, "update") or status._fields is None
