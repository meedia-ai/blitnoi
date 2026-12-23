# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The local runtime must preserve content and serving metadata at every URL."""

import os
import subprocess
import sys


def test_browser_media_identity_and_deferred_results(tmp_path):
    driver = tmp_path / "driver.py"
    driver.write_text(
        """
from pathlib import Path
from blitnoi import _blitnoi, _browser, _browser_native as native, _media

session = _browser.Session("app.py", lambda _: None)
run = native.Run(lambda _: None, session.id, "main", None)
native.begin_run(run)
emitted = []
native.media_sink = lambda *entry: emitted.append(entry)

# These payloads have the same sampled ID; their full identities differ.
original = bytes(3_000_000)
changed = bytearray(original)
changed[500_000] = 1
changed = bytes(changed)
assert _media._calculate_file_id(original, "video/mp4", None) == _media._calculate_file_id(changed, "video/mp4", None)
variants = [
    (original, "video/mp4", None),
    (changed, "video/mp4", None),
    (original, "video/mp4", "movie.mp4"),
    (original, "video/mp4", "other.mp4"),
    (original, "video/mp4", ""),
    (original, "application/octet-stream", None),
]
ids = [native.add_media_file("sampled", data, mime, "[0]", name) for data, mime, name in variants]
assert len(set(ids)) == len(variants)
assert [native.media[key] for key in ids] == variants
assert [entry[1:] for entry in emitted] == variants
for entry, key in zip(emitted, ids):
    assert entry[0].startswith(f"/media/{session.id}/" + key)
for key, (data, mime, name) in zip(ids, variants):
    assert native.add_media_file("sampled", data, mime, "[1]", name) == key
    assert key == _blitnoi.media_content_id(data, mime, name)

# Recreated stores and reversed registration order cannot change the IDs.
native._clear_media()
for key, (data, mime, name) in reversed(list(zip(ids, variants))):
    assert native.add_media_file("another sample", data, mime, "[0]", name) == key

# The callable runs outside a script run, as in the actual worker. Default and
# explicit filenames resolve to the same serving metadata and therefore ID.
immediate = _media.add_download(b"report", "text/plain", "[2]", None)
explicit = _media.add_download(b"report", "text/plain", "[3]", "streamlit_download.txt")
deferred = _media.add_deferred(lambda: b"report", "text/plain", "[4]", None)
native.end_run()
result = _media.execute_deferred(deferred)
assert result == immediate
assert any(entry[0] == result for entry in emitted)
assert result == explicit
assert native.add_media_file("outside", b"", "text/plain", "[0]") is None

native.begin_run(run)
path = Path(__file__).with_suffix(".media")
path.write_bytes(b"report")
disk_id = native.add_media_path("path-id", str(path), "text/plain", "[5]", "streamlit_download.txt")
path.unlink()
assert native.media[disk_id] == (b"report", "text/plain", "streamlit_download.txt")
assert disk_id == _blitnoi.media_content_id(b"report", "text/plain", "streamlit_download.txt")
native.end_run()

# Explicit public serving uses a distinguishable scope without changing the ID.
public = _browser.Session("app.py", lambda _: None, media_cache_policy="public")
assert native.media_file_url(disk_id, ".txt") == f"/media/public-{public.id}/{disk_id}.txt"
private = _browser.Session("app.py", lambda _: None)
assert native.media_file_url(disk_id, ".txt") == f"/media/{private.id}/{disk_id}.txt"
""",
        encoding="utf-8",
    )
    result = subprocess.run(
        [sys.executable, str(driver)],
        env={**os.environ, "BLITNOI_BROWSER": "1"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_local_media_budget_preserves_retained_bodies_and_releases_on_new_session(
    tmp_path,
):
    driver = tmp_path / "budget.py"
    driver.write_text(
        """
from pathlib import Path
from blitnoi import _browser, _browser_native as native
from blitnoi.errors import StreamlitAPIException

emitted, resets = [], []
native.media_sink = lambda *entry: emitted.append(entry)
native.media_reset_sink = lambda: resets.append(True)
session = _browser.Session("app.py", lambda _: None, media_max_bytes=8192)
run = native.Run(lambda _: None, session.id, "main", None)
native.begin_run(run)
key = native.add_media_file("sample", b"one", "text/plain", "[0]")
holder = native.retain_media_file(key)
old_url = emitted[-1][0]
assert native.add_media_file("other", b"one", "text/plain", "[1]") == key
assert len(emitted) == 1
assert native.add_media_reference("deferred", "[2]")
assert native.add_media_reference("deferred", "[2]")
assert native._media_bytes == 8192

def refused(callback):
    try:
        callback()
    except StreamlitAPIException as error:
        assert "local_media_budget_exhausted" in str(error)
    else:
        raise AssertionError("expected media admission failure")

refused(lambda: native.add_media_file("extra", b"two", "text/plain", "[3]"))
refused(lambda: native.add_media_reference("another", "[3]"))
assert native.media[key][0] == b"one"
assert native._media_bytes == 8192
native.end_run()
refused(lambda: native.add_unreferenced_media_file("deferred-result", b"two", "text/plain"))

# A new runtime scope drops automatic owners; a user cache can retain its
# own value and replay it, re-entering the new session's admission budget.
other = _browser.Session("app.py", lambda _: None, media_max_bytes=8192)
assert not native.media and not native.referenced and native._media_bytes == 0
assert len(resets) == 2
native.begin_run(native.Run(lambda _: None, other.id, "main", None))
assert holder.register("[0]") == key
assert emitted[-1][0] != old_url
assert native._media_bytes == 4096

def broken(*args):
    raise RuntimeError("publication failed")
native.media_sink = broken
try:
    native.add_media_file("new", b"two", "text/plain", "[1]")
except RuntimeError:
    pass
else:
    raise AssertionError("expected sink failure")
assert native._media_bytes == 4096 and len(native.media) == 1
native.media_sink = lambda *entry: emitted.append(entry)
native.add_media_file("new", b"two", "text/plain", "[1]")
assert native._media_bytes == 8192
path = Path(__file__).with_suffix(".data")
path.write_bytes(bytes(8193))
refused(lambda: native.add_media_path("path", str(path), "text/plain", "[2]"))
native.end_run()
""",
        encoding="utf-8",
    )
    result = subprocess.run(
        [sys.executable, str(driver)],
        env={**os.environ, "BLITNOI_BROWSER": "1"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_local_media_follow_the_places_that_show_them(tmp_path):
    """A session's media go when no place of the page shows them any more,
    from both stores, releasing their charge; a download made on request
    survives one cleanup."""
    driver = tmp_path / "driver.py"
    driver.write_text(
        """
from blitnoi import _browser, _browser_native as native, _media

session = _browser.Session("app.py", lambda _: None, media_max_bytes=65536)
removed = []
native.media_remove_sink = removed.append
run = native.Run(lambda _: None, session.id, "main", None)

def whole_run(places):
    native.clear_media_refs()
    native.begin_run(run)
    ids = [native.add_media_file("k%d" % i, data, "image/png", place, None)
           for i, (place, data) in enumerate(places)]
    native.end_run()
    native.remove_orphaned_media()
    return ids

first, second = whole_run([("[0]", b"first image"), ("[1]", b"second image")])
assert set(native.media) == {first, second}
charged = native._media_bytes
# The second run shows the first image only: the second goes, with its charge.
assert whole_run([("[0]", b"first image")]) == [first]
assert set(native.media) == {first}
assert native._media_bytes == charged - 4096
assert removed == [native.media_file_url(second, ".png")]
assert not native.media_file_shown(second)

# A download produced on request outlives the cleanup that follows it, then goes.
native.begin_run(run)
deferred = _media.add_deferred(lambda: b"report", "text/plain", "[2]", None)
native.end_run()
native.remove_orphaned_media()
result = _media.execute_deferred(deferred)
made = result.rsplit("/", 1)[1].split(".")[0]
assert made in native.media and native.media_file_shown(made)
whole_run([("[0]", b"first image")])
assert made in native.media, "one cleanup of grace"
assert deferred not in native.referenced, "the button's reference went with its place"
whole_run([("[0]", b"first image")])
assert made not in native.media
assert removed[-1].endswith(made + ".txt")
assert native._media_bytes == charged - 4096

# A new session clears everything the previous one held.
_browser.Session("app.py", lambda _: None)
assert native.media == {} and native.media_refs == {} and native._media_bytes == 0
""",
        encoding="utf-8",
    )
    result = subprocess.run(
        [sys.executable, str(driver)],
        env={**os.environ, "BLITNOI_BROWSER": "1"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
