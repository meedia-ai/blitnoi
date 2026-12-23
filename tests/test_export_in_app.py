# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""In-app snapshots, a Blitnoï extension (docs/specs/speci_issue_611.md):
bn.ext.export.snapshot() gives the page a viewer sees, when the deployment
enables it."""

import io
import zipfile

import pytest
from test_export import rendered  # noqa: F401 (fixture)

import blitnoi as bn
from blitnoi import _blitnoi, _config
from blitnoi.errors import StreamlitAPIException
from blitnoi.proto.ForwardMsg_pb2 import ForwardMsgList
from blitnoi.testing.v1 import AppTest

SCRIPT = """\
import blitnoi as bn

region = bn.selectbox("Region", ["EU", "US"])
bn.write(f"Region: {region}")


def keep():
    bn.session_state.snapshot = bn.ext.export.snapshot()


bn.button("Keep", on_click=keep)
"""


@pytest.fixture
def enabled():
    _config._set_option("blitnoi.export.inAppSnapshots", True, "config.toml")
    _blitnoi.keep_pages(True)
    yield
    _blitnoi.keep_pages(False)
    _config._reset()


def texts_in(snapshot, renders):
    """The texts of the page the snapshot's Snapshot was rendered from."""
    protos, output = renders[-1]
    with zipfile.ZipFile(io.BytesIO(snapshot)) as archive:
        assert archive.read("data/protos.pb") == output
        assert "index.html" in archive.namelist()
    messages = ForwardMsgList.FromString(protos).messages
    return [
        m.delta.new_element.markdown.body
        for m in messages
        if m.HasField("delta") and m.delta.new_element.HasField("markdown")
    ]


def test_a_callback_gets_the_page_as_it_was(enabled, rendered):  # noqa: F811 (fixture)
    at = AppTest.from_string(SCRIPT).run()
    at.selectbox[0].select("US").run()

    at.button[0].click().run()

    assert "Region: US" in texts_in(at.session_state.snapshot, rendered)


def test_the_script_cannot_snapshot_its_own_page(enabled):
    at = AppTest.from_string(
        "import blitnoi as bn\nbn.text('page')\nbn.ext.export.snapshot()\n"
    ).run()

    assert "cannot be called while the script runs" in at.exception[0].value


def test_snapshots_are_off_by_default():
    at = AppTest.from_string(SCRIPT).run()
    at.button[0].click().run()

    assert at.exception[0].value.startswith("In-app snapshots are disabled.")


def test_a_snapshot_needs_a_session(enabled):
    with pytest.raises(StreamlitAPIException) as info:
        bn.ext.export.snapshot()

    assert info.value.error_id == "export-no-session"


@pytest.mark.parametrize(
    ("format", "error_id"),
    [("site", "export-invalid-format"), ("docx", "export-invalid-format")],
)
def test_formats_are_checked(format, error_id):
    with pytest.raises(StreamlitAPIException) as info:
        bn.ext.export.snapshot(format=format)

    assert info.value.error_id == error_id


def test_the_option_is_read_but_not_set_by_scripts():
    assert bn.get_option("blitnoi.export.inAppSnapshots") is False
    with pytest.raises(StreamlitAPIException) as info:
        bn.set_option("blitnoi.export.inAppSnapshots", True)

    assert info.value.error_id == "config-option-not-scriptable"


def test_apps_run_without_protobuf():
    # protobuf comes with the `testing` extra only; `blitnoi.ext` loads with
    # every app, as st.image and st.download_button check for bn.ext.storage's
    # sources, so only a snapshot may need it.
    import subprocess
    import sys

    code = """\
import importlib.abc
import sys


class NoGoogle(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name.split(".")[0] == "google":
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)


sys.meta_path.insert(0, NoGoogle())
import blitnoi as bn
from blitnoi import _config, _media
from blitnoi.errors import StreamlitAPIException

assert _media.is_media_source(b"bytes") is False
_config._set_option("blitnoi.export.inAppSnapshots", True, "config.toml")
try:
    bn.ext.export.snapshot()
except StreamlitAPIException as error:
    assert error.error_id == "export-no-protobuf", error.error_id
else:
    raise AssertionError("snapshot() ran without protobuf")
"""
    subprocess.run([sys.executable, "-c", code], check=True, timeout=120)
