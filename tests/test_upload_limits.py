# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Uploads only under the IDs a session was given, within its quota
(blitnoi.uploads.maxSessionSize, maxSessionFiles and maxTotalSize)."""

import asyncio
import sys
import urllib.error
import urllib.request
from collections.abc import Callable

import pytest
import session_socket
import websockets as _websockets
from server_utils import free_port, multipart, server

from blitnoi import _config, _disk_files
from blitnoi.proto.BackMsg_pb2 import BackMsg
from blitnoi.proto.ForwardMsg_pb2 import ForwardMsg

websockets = session_socket.websockets_module(_websockets)

APP = "import blitnoi as bn\n\nbn.file_uploader('Files', accept_multiple_files=True)\n"
COMMAND = [sys.executable, "-m", "blitnoi", "run", "--server.headless", "true"]


def put(port: int, url: str, content: bytes) -> int:
    """The status of an upload, without the XSRF protection."""
    body, content_type = multipart([("file", "a.bin", content)])
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{url}", data=body, method="PUT"
    )
    request.add_header("Content-Type", content_type)
    try:
        with urllib.request.urlopen(request) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code


def while_connected(port: int, count: int, use: Callable[[str, list[str]], list]):
    """What `use` returns, given the session's ID and `count` upload URLs,
    while its browser is connected."""

    async def received(ws, kind: str) -> ForwardMsg:
        while True:
            message = ForwardMsg()
            message.ParseFromString(await asyncio.wait_for(ws.recv(), 30))
            if message.WhichOneof("type") == kind:
                return message

    async def flow() -> list:
        async with websockets.connect(
            f"ws://127.0.0.1:{port}/_stcore/stream",
            subprotocols=["streamlit"],
            origin=f"http://127.0.0.1:{port}",
        ) as ws:
            rerun = BackMsg()
            rerun.rerun_script.SetInParent()
            await ws.send(rerun.SerializeToString())
            message = await received(ws, "new_session")
            session_id = message.new_session.initialize.session_id
            request = BackMsg()
            request.file_urls_request.request_id = "urls"
            request.file_urls_request.session_id = session_id
            request.file_urls_request.file_names.extend(["name"] * count)
            await ws.send(request.SerializeToString())
            message = await received(ws, "file_urls_response")
            urls = [urls.upload_url for urls in message.file_urls_response.file_urls]
            return await asyncio.to_thread(use, session_id, urls)

    return asyncio.run(flow())


def run_server(tmp_path, *options: str):
    app = tmp_path / "app.py"
    app.write_text(APP, encoding="utf-8")
    port = free_port()
    arguments = [str(app), "--server.port", str(port)]
    arguments += ["--server.enableXsrfProtection", "false", *options]
    return port, server([*COMMAND, *arguments], port)


def test_a_session_takes_files_under_the_ids_it_was_given_alone(tmp_path):
    port, running = run_server(tmp_path, "--blitnoi.uploads.maxSessionFiles", "2")

    def use(session_id: str, urls: list[str]) -> list:
        first, second, third = urls
        return [
            # An ID the server never gave, in this very session.
            put(port, f"/_stcore/upload_file/{session_id}/chosen", b"hello"),
            put(port, first, b"hello"),
            put(port, second, b"hello"),
            # Two files at most.
            put(port, third, b"hello"),
            # Uploaded again, a file takes its own place.
            put(port, first, b"bye"),
        ]

    with running:
        assert while_connected(port, 3, use) == [403, 204, 204, 413, 204]


def test_the_size_quota_counts_the_body_of_each_upload(tmp_path):
    port, running = run_server(tmp_path, "--blitnoi.uploads.maxSessionSize", "1")
    megabyte = 1024 * 1024

    def use(_: str, urls: list[str]) -> list:
        first, second = urls
        # The bodies refused are small: sent whole before the answer comes.
        return [
            put(port, first, b"x" * (megabyte - 1000)),
            # The body's length counts, framing included.
            put(port, second, b"x" * 2000),
            put(port, second, b"x" * 100),
        ]

    with running:
        assert while_connected(port, 2, use) == [204, 413, 204]


def test_a_file_of_the_largest_size_passes_in_its_envelope(tmp_path):
    """server.maxUploadSize bounds the file, not the multipart body."""
    port, running = run_server(tmp_path, "--server.maxUploadSize", "1")
    megabyte = 1024 * 1024

    def use(_: str, urls: list[str]) -> list:
        first, second = urls
        return [
            put(port, first, b"x" * megabyte),
            put(port, second, b"x" * (megabyte + 1)),
        ]

    with running:
        assert while_connected(port, 2, use) == [204, 413]


@pytest.mark.parametrize("value", [-1, "many", True])
def test_a_quota_is_a_number_of_zero_or_more(value):
    _config._ensure_loaded()
    try:
        _config._set_option("blitnoi.uploads.maxSessionFiles", value, "test")
        with pytest.raises(ValueError, match="maxSessionFiles"):
            _disk_files.configure()
    finally:
        _config._reset()
