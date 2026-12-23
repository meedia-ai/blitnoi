# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Spinners in a `with st.skeleton()` block (Streamlit 1.68): they label the
skeleton instead of adding a second loading indicator, and a cached
function's default spinner is hidden there."""

import pytest

from blitnoi.testing.v1 import AppTest

SCRIPT = """
import blitnoi as bn


@bn.cache_data
def plain(x):
    return x


@bn.cache_data(show_spinner="Loading the slot...")
def labelled(x):
    return x


with bn.spinner("outside"):
    pass
with bn.skeleton():
    with bn.spinner("inside"):
        pass
    plain(1)
    labelled(2)
    with bn.container():
        with bn.spinner("nested"):
            pass
with bn.spinner("after"):
    pass
plain(3)
"""


@pytest.fixture
def spinners(monkeypatch):
    from blitnoi import _blitnoi

    shown = []
    spinner = _blitnoi.spinner

    def record(text, **fields):
        shown.append((text, fields.get("in_skeleton_slot", False)))
        return spinner(text, **fields)

    monkeypatch.setattr(_blitnoi, "spinner", record)
    return shown


def test_spinners_in_a_skeleton_s_slot_label_it(spinners):
    at = AppTest.from_string(SCRIPT).run()

    assert not at.exception
    assert spinners == [
        ("outside", False),
        ("inside", True),
        # The default spinner of a cached function is hidden in the slot.
        ("Loading the slot...", True),
        ("nested", True),
        ("after", False),
        ("Running `plain(...)`.", False),
    ]


def test_a_skeleton_that_raises_leaves_the_slot(spinners):
    at = AppTest.from_string(
        "import blitnoi as bn\n"
        "try:\n"
        "    with bn.skeleton():\n"
        "        raise ValueError('failed')\n"
        "except ValueError:\n"
        "    pass\n"
        "with bn.spinner('after'):\n"
        "    pass\n"
    ).run()

    assert not at.exception
    assert spinners == [("after", False)]


@pytest.fixture
def skeletons_sent(monkeypatch):
    """Whether each skeleton element `bn.skeleton()` made went to the
    browser from the script's thread, in the order they were made."""
    from blitnoi import _blitnoi, _skeleton_slot

    made = []
    sent = []
    skeleton = _blitnoi.skeleton
    enqueue = _blitnoi.enqueue

    def record_skeleton(**fields):
        delta = skeleton(**fields)
        made.append(delta)
        return delta

    def record_enqueue(delta, *args, **kwargs):
        sent.extend(index for index, made_one in enumerate(made) if delta is made_one)
        return enqueue(delta, *args, **kwargs)

    monkeypatch.setattr(_blitnoi, "skeleton", record_skeleton)
    monkeypatch.setattr(_blitnoi, "enqueue", record_enqueue)
    # No skeleton goes from the timer while the test runs.
    monkeypatch.setattr(_skeleton_slot, "HOLD_SECONDS", 60)
    return lambda: [index in sent for index in range(len(made))]


def test_a_skeleton_replaced_at_its_place_is_never_sent(skeletons_sent):
    at = AppTest.from_string(
        "import blitnoi as bn\n"
        "with bn.skeleton(height=80):\n"
        "    bn.write('in the slot')\n"
        "slot = bn.skeleton()\n"
        "slot.write('replaced')\n"
    ).run()

    assert not at.exception
    # The loading block of `with` and the placeholder's element replace
    # them: in the server's tree, an element in a loading block's place
    # would drop the content it keeps.
    assert skeletons_sent() == [False, False]
    assert [m.value for m in at.markdown] == ["in the slot", "replaced"]


def test_a_skeleton_goes_before_output_elsewhere_and_at_the_run_s_end(
    skeletons_sent,
):
    at = AppTest.from_string(
        "import blitnoi as bn\n"
        "slot = bn.skeleton()\n"
        "bn.write('below')\n"
        "slot.write('later')\n"
        "bn.skeleton()\n"
    ).run()

    assert not at.exception
    assert skeletons_sent() == [True, True]
    assert [m.value for m in at.markdown] == ["later", "below"]
