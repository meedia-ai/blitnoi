# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Files served from where they are: stored objects and uploads on disk,
read by ranges as the browser asks (docs/specs/speci_issue_10827.md, FR-9
to FR-11)."""

import asyncio
import sys
import urllib.request
import zipfile

import session_socket
import websockets as _websockets
from server_utils import free_port, receive_run, server

from blitnoi import _blitnoi, _media
from blitnoi.ext import storage
from blitnoi.proto.BackMsg_pb2 import BackMsg
from blitnoi.testing.v1 import AppTest

websockets = session_socket.websockets_module(_websockets)

CLIP = bytes(range(256)) * 4

APP = """
import blitnoi as bn
from blitnoi.ext import storage
from blitnoi.ext.typing import DiskUploadedFile

_ = storage.write("memory://served/reports/q3.csv", "region,total\\nEU,3\\n")
_ = storage.write("memory://served/clip.bin", bytes(range(256)) * 4)
bn.download_button("Report", storage.file("memory://served/reports/q3.csv"))
bn.video(storage.file("memory://served/clip.bin"), format="video/mp4")
take = DiskUploadedFile("f1", "take.wav", "audio/wav", {size}, {path!r}, "d1")
bn.audio(take, format="audio/wav")
"""


def fetch(port: int, url: str, byte_range: str | None = None):
    request = urllib.request.Request(f"http://127.0.0.1:{port}{url}")
    if byte_range:
        request.add_header("Range", byte_range)
    with urllib.request.urlopen(request, timeout=10) as response:
        return response.status, response.headers, response.read()


def test_objects_and_files_on_disk_are_served_by_ranges(tmp_path):
    take = tmp_path / "take.wav"
    take.write_bytes(b"RIFF" + bytes(range(200)) * 5)
    app = tmp_path / "app.py"
    app.write_text(
        APP.format(size=take.stat().st_size, path=str(take)), encoding="utf-8"
    )
    port = free_port()

    async def elements() -> list:
        url = f"ws://127.0.0.1:{port}/_stcore/stream"
        origin = f"http://127.0.0.1:{port}"
        async with websockets.connect(
            url, subprotocols=["streamlit"], origin=origin
        ) as ws:
            rerun = BackMsg()
            rerun.rerun_script.SetInParent()
            await ws.send(rerun.SerializeToString())
            return [delta.new_element for _, delta in await receive_run(ws)]

    command = [sys.executable, "-m", "blitnoi", "run", "--server.headless", "true"]
    with server([*command, str(app), "--server.port", str(port)], port):
        download, video, audio = asyncio.run(elements())

        status, headers, body = fetch(port, download.download_button.url)
        assert (status, body) == (200, b"region,total\nEU,3\n")
        assert headers["Content-Disposition"] == 'attachment; filename="q3.csv"'
        assert headers["Content-Type"] == "text/csv; charset=utf-8"

        status, headers, body = fetch(port, video.video.url, "bytes=10-19")
        assert (status, body) == (206, CLIP[10:20])
        assert headers["Content-Range"] == "bytes 10-19/1024"

        status, _, body = fetch(port, audio.audio.url)
        assert (status, body) == (200, take.read_bytes())
        status, _, body = fetch(port, audio.audio.url, "bytes=-4")
        assert (status, body) == (206, take.read_bytes()[-4:])


def test_download_buttons_take_stored_objects():
    storage.write("memory://apptest-downloads/r.csv", "a\n1\n")
    at = AppTest.from_string(
        "import blitnoi as bn\n"
        "from blitnoi.ext import storage\n"
        "bn.download_button('Get', storage.file('memory://apptest-downloads/r.csv'))\n"
    ).run()
    assert not at.exception


def test_snapshots_hold_stored_media(tmp_path):
    storage.write("memory://snapshot-media/clip.bin", b"frames")
    at = AppTest.from_string(
        "import blitnoi as bn\n"
        "from blitnoi.ext import storage\n"
        "bn.video(storage.file('memory://snapshot-media/clip.bin'), format='video/mp4')\n"
    ).run()
    assert not at.exception
    output = tmp_path / "snapshot.zip"
    at.export(str(output))
    with zipfile.ZipFile(output) as archive:
        media = [archive.read(n) for n in archive.namelist() if "/media/" in f"/{n}"]
    assert b"frames" in media


def test_deferred_downloads_may_give_stored_objects():
    storage.write("memory://deferred-downloads/d.txt", "later")
    file_id = _media.add_deferred(
        lambda: storage.file("memory://deferred-downloads/d.txt"), None, "[0]", None
    )
    url = _media.execute_deferred(file_id)
    assert url.startswith("/media/")
    assert url.endswith(".txt")
    content, mimetype = _blitnoi.media_file(url.rsplit("/", 1)[1].split(".", 1)[0])
    assert (content, mimetype) == (b"later", "text/plain")


def test_the_ids_of_stored_objects_are_keyed_with_a_secret(monkeypatch):
    storage.write("memory://keyed/clip.bin", b"frames")
    source = storage.file("memory://keyed/clip.bin")
    first = _media._source_file_id(source, "video/mp4", None)
    assert first == _media._source_file_id(source, "video/mp4", None)
    # Who knows the object's URL alone does not know its media file's.
    monkeypatch.setattr(_media, "_SOURCE_ID_KEY", b"another key")
    assert _media._source_file_id(source, "video/mp4", None) != first
