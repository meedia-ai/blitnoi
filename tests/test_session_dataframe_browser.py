# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Lazy selections use authenticated immutable HTTP chunks in the session UI."""

import json
import os
import sys
import time
from pathlib import Path

import pyarrow as pa
import pytest
from server_utils import free_port, server

from blitnoi import _sessions
from blitnoi.proto.BackMsg_pb2 import DataframeChunkRequestPayload
from blitnoi.proto.ForwardMsg_pb2 import DataframeChunkResponsePayload

sync_api = pytest.importorskip("playwright.sync_api")
expect = sync_api.expect
sync_playwright = sync_api.sync_playwright

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = Path(
    os.environ.get("BLITNOI_TEST_SESSION_FRONTEND", ROOT / "frontend/build-session")
)


@pytest.mark.parametrize("nested", [False, True])
def test_visible_chunks_sort_and_replacement_use_revision_bound_http(tmp_path, nested):
    if not (FRONTEND / "index.html").is_file():
        pytest.skip("build the session frontend first")
    script = tmp_path / "app.py"
    script.write_text(
        """import blitnoi as st
import pandas as pd
from blitnoi import _lazy_dataframe as lazy
lazy.DEFAULT_PAGE_SIZE = 2
st.session_state.revision = st.session_state.get("revision", 0)
if st.button("Replace data"):
    st.session_state.revision += 1
data = pd.DataFrame({"n": range(st.session_state.revision * 10000,
    st.session_state.revision * 10000 + 3000)})
if NESTED:
    data["items"] = [[int(n), int(n) + 1] for n in data["n"]]
    data["record"] = [{"value": int(n)} for n in data["n"]]
st.dataframe(data, lazy=True, hide_index=True,
    column_config={"n": st.column_config.NumberColumn(width=200)}, height=500)
st.text(f"REV={st.session_state.revision}")
""".replace("NESTED", str(nested)),
        encoding="utf-8",
    )
    port = free_port()
    command = [
        sys.executable,
        "-c",
        (
            "from pathlib import Path; from blitnoi import cli; "
            f"cli._SESSION_FRONTEND_DIR = Path({str(FRONTEND)!r}); "
            f"cli.main(['run', {str(script)!r}, '--server.port', '{port}', "
            "'--server.headless', 'true', '--browser.gatherUsageStats', 'false'])"
        ),
    ]
    with server(command, port), sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context()
        page = context.new_page()
        errors, selections, chunks, sent = [], [], [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on(
            "websocket",
            # Playwright marks its handlers, which a builtin method cannot be.
            # pylint: disable-next=unnecessary-lambda
            lambda socket: socket.on("framesent", lambda data: sent.append(data)),  # noqa: PLW0108
        )

        def received(response):
            if "/_blitnoi/blob/" not in response.url:
                return
            if response.url.endswith("/dataframe"):
                selections.append(response)
            elif response.status == 200:
                chunks.append(response)

        page.on("response", received)
        page.goto(f"http://127.0.0.1:{port}/")
        expect(page.get_by_text("REV=0", exact=True)).to_be_visible(timeout=15000)
        expect(page.get_by_test_id("data-grid-canvas")).to_be_visible()
        deadline = time.monotonic() + 15
        while len(chunks) < 6 and time.monotonic() < deadline:
            page.wait_for_timeout(50)
        assert len(chunks) >= 6, [(r.status, r.url) for r in selections]
        assert all(response.status == 200 for response in selections)
        initial = selections[0].request
        payload = DataframeChunkRequestPayload.FromString(initial.post_data_buffer)
        assert payload.source_id
        for response in chunks:
            chunk = DataframeChunkResponsePayload.FromString(response.body())
            table = pa.ipc.open_stream(chunk.arrow_data.data).read_all()
            assert table["n"].to_pylist() == [chunk.offset, chunk.offset + 1]
            if nested:
                assert table["items"].to_pylist() == [
                    [n, n + 1] for n in range(chunk.offset, chunk.offset + 2)
                ]
                assert table["record"].to_pylist() == [
                    {"value": n} for n in range(chunk.offset, chunk.offset + 2)
                ]
        assert not any(
            payload.source_id.encode() in data
            for data in sent
            if isinstance(data, bytes)
        )

        # Clicking the column header requests a sorted chunk, without a rerun.
        before = len(selections)
        page.get_by_test_id("stDataFrame").click(position={"x": 100, "y": 18})

        def has_sorted_request():
            return any(
                DataframeChunkRequestPayload.FromString(
                    r.request.post_data_buffer
                ).HasField("sort")
                for r in selections[before:]
            )

        deadline = time.monotonic() + 10
        while not has_sorted_request() and time.monotonic() < deadline:
            page.wait_for_timeout(50)
        assert has_sorted_request()
        expect(page.get_by_text("REV=0", exact=True)).to_be_visible()

        # An old source binding cannot resolve rows after the app replaces it.
        headers = {
            k: v for k, v in initial.all_headers().items() if k.startswith("x-blitnoi-")
        }
        headers["content-type"] = "application/x-protobuf"
        page.get_by_role("button", name="Replace data", exact=True).click()
        expect(page.get_by_text("REV=1", exact=True)).to_be_visible()
        stale = context.request.post(
            initial.url, headers=headers, data=initial.post_data_buffer
        )
        assert stale.status == 409
        unauthorized = context.request.post(initial.url, data=initial.post_data_buffer)
        assert unauthorized.status == 404
        assert unauthorized.headers["cache-control"] == "no-store"
        assert not errors
        browser.close()


@pytest.mark.parametrize("changes", [True, False], ids=["replaced", "unchanged"])
def test_checkpoint_chunks_survive_process_restart_while_runtime_rebuilds(
    tmp_path, changes
):
    """Captured chunks serve while the runtime rebuilds. Rebuilt rows that
    differ retire the old selections; identical rows keep their source id and
    generation, so selections the checkpoint did not capture resolve again."""
    if not (FRONTEND / "index.html").is_file():
        pytest.skip("build the session frontend first")
    release, rebuilding = tmp_path / "release", tmp_path / "rebuilding"
    script = tmp_path / "durable_dataframe.py"
    script.write_text(
        f"""import blitnoi as st
import pandas as pd
from pathlib import Path
import time
from blitnoi import _lazy_dataframe as lazy
lazy.DEFAULT_PAGE_SIZE = 2
st.session_state.setdefault("resumes", 0)
@st.ext.sessions.on_resume
def recover():
    st.session_state.resumes += 1
    Path({str(rebuilding)!r}).touch()
    while not Path({str(release)!r}).exists():
        time.sleep(0.01)
base = st.session_state.resumes * 10000 if {changes!r} else 0
st.dataframe(pd.DataFrame({{"n": range(base, base + 3000)}}), lazy=True, height=500)
st.text(f"RESUMES={{st.session_state.resumes}}")
""",
        encoding="utf-8",
    )
    port = free_port()
    args = [
        "run",
        str(script),
        "--server.port",
        str(port),
        "--server.headless",
        "true",
        "--blitnoi.sessions.backend",
        "store",
        "--blitnoi.sessions.evictAfter",
        "0.1",
        "--blitnoi.sessions.disconnectedTtl",
        "120",
        "--blitnoi.sessions.namespace",
        "chunk-recovery",
    ]
    command = [
        sys.executable,
        "-c",
        f"from pathlib import Path; from blitnoi import cli; cli._SESSION_FRONTEND_DIR = Path({str(FRONTEND)!r}); cli.main({args!r})",
    ]
    store = tmp_path / "store"
    store.mkdir()
    env = {
        **os.environ,
        "STREAMLIT_BLITNOI_SESSIONS_STORE_URL": store.as_uri(),
        "STREAMLIT_BLITNOI_SESSIONS_SIGNING_KEY": "k" * 40,
    }
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context()
        page = context.new_page()
        replies = []
        page.on(
            # A provisional grid may cancel its request after headers arrive.
            # Recovery must compare a fully delivered chunk reference.
            "requestfinished",
            lambda r: (
                replies.append(r.response()) if r.url.endswith("/dataframe") else None
            ),
        )
        with server(command, port, env=env):
            page.goto(f"http://127.0.0.1:{port}/")
            expect(page.get_by_text("RESUMES=0", exact=True)).to_be_visible(
                timeout=15000
            )
            deadline = time.monotonic() + 10
            while not replies and time.monotonic() < deadline:
                page.wait_for_timeout(50)
            assert replies
            assert replies[0].status == 200
            old_reference = replies[0].json()
            old_selection = replies[0].request.post_data_buffer
            page.goto("about:blank")

            # A data object alone can be an orphan from an interrupted write.
            # Wait for the conditional head publication and ownership release.
            def released_checkpoint():
                for head in store.rglob("session-v1-head/*"):
                    envelope = head.read_bytes()
                    prefix = _sessions._HEADER
                    if len(envelope) < prefix.size:
                        continue
                    length = prefix.unpack_from(envelope)[-1]
                    metadata = json.loads(envelope[prefix.size : prefix.size + length])
                    if metadata.get("checkpoint") and metadata.get("owner") == "":
                        return True
                return False

            deadline = time.monotonic() + 10
            while not released_checkpoint() and time.monotonic() < deadline:
                time.sleep(0.05)
            assert released_checkpoint(), (
                "checkpoint head was not published and released"
            )
        replies.clear()
        with server(command, port, env=env):
            try:
                page.goto(f"http://127.0.0.1:{port}/")
                deadline = time.monotonic() + 15
                while (
                    not replies or not rebuilding.exists()
                ) and time.monotonic() < deadline:
                    page.wait_for_timeout(50)
                assert rebuilding.exists(), page.locator("body").inner_text()
                assert replies, page.locator("body").inner_text()
                request = replies[0].request
                headers = {
                    k: v
                    for k, v in request.all_headers().items()
                    if k.startswith("x-blitnoi-")
                }
                headers["content-type"] = "application/x-protobuf"
                response = context.request.post(
                    request.url, headers=headers, data=old_selection
                )
                assert response.status == 200
                reference = response.json()
                assert reference["hash"] == old_reference["hash"]
                assert reference["url"] != old_reference["url"]
                blob_url = f"http://127.0.0.1:{port}/" + reference["url"]
                chunk_response = context.request.get(blob_url, headers=headers)
                assert chunk_response.status == 200
                chunk = DataframeChunkResponsePayload.FromString(chunk_response.body())
                assert pa.ipc.open_stream(chunk.arrow_data.data).read_all()[
                    "n"
                ].to_pylist() == [chunk.offset, chunk.offset + 1]
                missing = DataframeChunkRequestPayload.FromString(old_selection)
                missing.offset = 2000
                assert (
                    context.request.post(
                        request.url, headers=headers, data=missing.SerializeToString()
                    ).status
                    == 503
                )
                assert context.request.get(blob_url).status == 404
            finally:
                release.touch()
            expect(page.get_by_text("RESUMES=1", exact=True)).to_be_visible(
                timeout=15000
            )
            replayed = context.request.post(
                request.url, headers=headers, data=old_selection
            )
            if changes:
                assert replayed.status == 409
                assert context.request.get(blob_url, headers=headers).status == 404
            else:
                # The same rows at the same place: the rebuilt source has the
                # old id and the kept node its generation, so the selection
                # the checkpoint missed now resolves against the rebuilt source.
                assert replayed.status == 200, replayed.text()
                assert replayed.json()["hash"] == old_reference["hash"]
                recovered = context.request.post(
                    request.url, headers=headers, data=missing.SerializeToString()
                )
                assert recovered.status == 200, recovered.text()
                chunk_response = context.request.get(
                    f"http://127.0.0.1:{port}/" + recovered.json()["url"],
                    headers=headers,
                )
                assert chunk_response.status == 200
                chunk = DataframeChunkResponsePayload.FromString(chunk_response.body())
                assert pa.ipc.open_stream(chunk.arrow_data.data).read_all()[
                    "n"
                ].to_pylist() == [2000, 2001]
        browser.close()
