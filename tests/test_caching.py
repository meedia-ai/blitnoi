# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""st.cache_data and st.cache_resource, run in-process."""

import asyncio
import gc
import pickle
import threading
import time
import warnings
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest

import blitnoi as bn
from blitnoi import _blitnoi
from blitnoi._caching import (
    CachedFunctionReturnedAwaitableError,
    CacheReplayClosureError,
    UnhashableParamError,
    UnserializableReturnValueError,
)
from blitnoi._state import RunContext, SessionState, set_current


@pytest.fixture(autouse=True)
def empty_caches():
    bn.cache_data.clear()
    bn.cache_resource.clear()
    yield
    bn.cache_data.clear()
    bn.cache_resource.clear()


@contextmanager
def script_run(session_id="session"):
    """One run of a script, as the runner does it."""
    state = SessionState()
    context = RunContext(state, "page", session_id=session_id)
    set_current(context)
    try:
        state.on_script_will_rerun([])
        yield context
    finally:
        set_current(None)


def test_cache_data_computes_once_and_returns_copies():
    calls = []

    @bn.cache_data
    def load(n):
        calls.append(n)
        return [n]

    first, second = load(1), load(1)

    assert calls == [1]
    assert first == second == [1]
    assert first is not second
    load(2)
    assert calls == [1, 2]


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ((b"a", b"bbytes:c"), (b"abytes:b", b"c")),
        (("a", "bstr:c"), ("astr:b", "c")),
        (([b"a", b"bbytes:c"],), ([b"abytes:b", b"c"],)),
    ],
)
def test_arguments_that_share_their_bytes_have_their_own_keys(first, second):
    calls = []

    @bn.cache_data
    def join(*parts):
        calls.append(parts)
        return repr(parts)

    assert join(*first) == repr(first)
    assert join(*second) == repr(second)
    assert len(calls) == 2


def test_cache_resource_returns_the_same_object():
    @bn.cache_resource
    def connect():
        return object()

    assert connect() is connect()


def test_arguments_with_a_leading_underscore_are_not_hashed():
    calls = []

    @bn.cache_data
    def double(x, _connection):
        calls.append(x)
        return x * 2

    assert double(2, object()) == double(2, object()) == 4
    assert calls == [2]


def test_clear_forgets_one_call_or_all():
    calls = []

    @bn.cache_data
    def load(n):
        calls.append(n)
        return n

    load(1)
    load(2)
    load.clear(1)
    load(1)
    load(2)
    assert calls == [1, 2, 1]
    load.clear()
    load(2)
    assert calls == [1, 2, 1, 2]


@pytest.mark.parametrize("cache_api", [bn.cache_data, bn.cache_resource])
def test_clear_forgets_one_call_in_every_locale(cache_api, monkeypatch):
    # A function that reads the locale keys its entries by it: clearing a
    # call drops its entry in each locale, not only in the current one.
    from blitnoi import _caching, _i18n

    monkeypatch.setattr(_caching, "_LOCALE_DEPENDENT", set())
    monkeypatch.setattr(_caching, "_LOCALES_KEYED", {})
    source = ["old"]

    @cache_api(show_spinner=False)
    def load(key):
        bn.ext.i18n.gettext("Value")
        return source[0]

    def in_locale(locale):
        token = _i18n.pinned.set(_i18n.Resolution(locale, (locale,)))
        try:
            return load("key")
        finally:
            _i18n.pinned.reset(token)

    assert [in_locale("fr"), in_locale("de")] == ["old", "old"]
    source[0] = "new"
    load.clear("key")
    assert [in_locale("fr"), in_locale("de")] == ["new", "new"]


@pytest.mark.parametrize("cache_api", [bn.cache_data, bn.cache_resource])
@pytest.mark.parametrize("clear_scope", ["key", "function", "all"])
@pytest.mark.parametrize("localized", [False, True])
@pytest.mark.parametrize("publish_new_first", [False, True])
def test_clear_during_computation_cannot_restore_an_old_value(
    cache_api, clear_scope, localized, publish_new_first, monkeypatch
):
    from blitnoi import _caching

    monkeypatch.setattr(_caching, "_LOCALE_DEPENDENT", set())
    started, finish = threading.Event(), threading.Event()
    source = ["old"]

    @cache_api(show_spinner=False)
    def load(key):
        value = source[0]
        if value == "old":
            started.set()
            assert finish.wait(5)
        if localized:
            bn.ext.i18n.gettext("Value")
        return value

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(load, "key")
        try:
            assert started.wait(5)
            source[0] = "new"
            if clear_scope == "key":
                load.clear("key")
            elif clear_scope == "function":
                load.clear()
            else:
                cache_api.clear()
            if publish_new_first:
                # The old computation must not overwrite this newer result.
                assert load("key") == "new"
        finally:
            finish.set()
        assert pending.result(timeout=5) == "old"
    assert load("key") == "new"


@pytest.mark.parametrize("trigger", ["clear", "write", "metrics"])
def test_expired_resources_are_all_released_when_one_cleanup_raises(
    monkeypatch, caplog, trigger
):
    from blitnoi import _caching

    now = [0.0]
    monkeypatch.setattr(_caching, "_TIMER", lambda: now[0])
    released = []

    def release(value):
        released.append(value)
        if value == "first":
            raise OSError("cleanup failed")

    @bn.cache_resource(ttl=1, on_release=release, show_spinner=False)
    def resource(key):
        return key

    resource("first")
    resource("second")
    now[0] = 2.0
    if trigger == "clear":
        resource.clear()
    elif trigger == "write":
        assert resource("third") == "third"
    else:
        for cache in _caching._resource_caches.all():
            cache.entry_count()
    assert released == ["first", "second"]
    assert "cleanup failed" in caplog.text
    resource.clear()
    assert released == (
        ["first", "second", "third"] if trigger == "write" else ["first", "second"]
    )


def test_entries_expire_and_are_bounded():
    calls = []

    @bn.cache_data(ttl=0.05, max_entries=1)
    def load(n):
        calls.append(n)
        return n

    load(1)
    load(2)
    load(1)
    assert calls == [1, 2, 1]  # Only one entry is kept.
    time.sleep(0.1)
    load(1)
    assert calls == [1, 2, 1, 1]  # It expired.


def test_resources_are_validated_and_released():
    released = []

    @bn.cache_resource(validate=lambda value: value["ok"], on_release=released.append)
    def connect():
        return {"ok": True}

    first = connect()
    first["ok"] = False
    second = connect()
    assert second is not first
    connect.clear()
    assert released == [second]


def test_hash_funcs_decide_how_arguments_are_hashed():
    calls = []

    class Point:
        def __init__(self, x):
            self.x = x

    @bn.cache_data(hash_funcs={Point: lambda point: point.x})
    def norm(point):
        calls.append(point.x)
        return point.x

    norm(Point(1))
    norm(Point(1))
    assert calls == [1]


def test_unhashable_arguments_and_values_raise_streamlits_errors():
    @bn.cache_data
    def identity(value):
        return value

    with pytest.raises(UnhashableParamError):
        identity(threading.Lock())

    @bn.cache_data
    def lock():
        return threading.Lock()

    with pytest.raises(UnserializableReturnValueError):
        lock()


def test_session_scoped_caches_belong_to_their_session():
    calls = []

    @bn.cache_data(scope="session")
    def load():
        calls.append(1)
        return 1

    with script_run("a"):
        load()
        load()
    with script_run("b"):
        load()
    assert calls == [1, 1]


def test_elements_a_cached_function_shows_are_shown_again(monkeypatch):
    sent = []
    enqueue = _blitnoi.enqueue
    monkeypatch.setattr(
        _blitnoi,
        "enqueue",
        lambda delta, path, *rest: (sent.append(path), enqueue(delta, path, *rest)),
    )

    @bn.cache_data(show_spinner=False)
    def load():
        bn.text("loading")
        with bn.expander("details"):
            bn.text("inside")
        return 1

    with script_run():
        load()
        load()

    # The text, the expander and its text, then the same again after them.
    assert sent == [[0, 0], [0, 1], [0, 1, 0], [0, 2], [0, 3], [0, 3, 0]]


def test_deltas_survive_pickling():
    delta = _blitnoi.text(
        "hello", help="", wrap=True, width="content", text_alignment="left"
    )

    copy = pickle.loads(pickle.dumps(delta))

    _blitnoi.enqueue(copy, [0, 0])  # Outside a run, this only checks the delta.


@pytest.mark.parametrize("nested", [False, True])
def test_cached_media_rebinds_urls_and_keeps_captured_file_bytes(
    monkeypatch, tmp_path, nested
):
    from blitnoi.proto.Delta_pb2 import Delta

    path = tmp_path / "audio.wav"
    path.write_bytes(b"original audio")
    registrations, emitted, calls = [], [], []

    def register(_sample, data, *_args):
        registrations.append(bytes(data))
        return f"file-{len(registrations)}"

    enqueue = _blitnoi.enqueue

    def capture(delta, *args):
        emitted.append(Delta.FromString(delta.__reduce__()[1][0]))
        return enqueue(delta, *args)

    monkeypatch.setattr(_blitnoi, "add_media_file", register)
    monkeypatch.setattr(_blitnoi, "enqueue", capture)

    @bn.cache_data(show_spinner=False)
    def inner():
        calls.append(1)
        bn.audio(str(path), format="audio/wav")

    @bn.cache_data(show_spinner=False)
    def outer():
        inner()

    with script_run("a"):
        inner()
        path.write_bytes(b"changed audio")
        (outer if nested else inner)()
    path.unlink()
    with script_run("b"):
        (outer if nested else inner)()
    assert calls == [1]
    assert registrations == [b"original audio"] * 3
    assert [delta.new_element.audio.url for delta in emitted] == [
        f"/media/file-{n}.wav" for n in range(1, 4)
    ]


@pytest.mark.parametrize("name", [None, "", "résumé.txt"])
def test_cached_media_pickle_keeps_bytes_and_serving_metadata(name):
    captured = _blitnoi.CachedMedia(b"immutable bytes", "text/plain", name)
    restored = pickle.loads(pickle.dumps(captured))
    assert restored.__reduce__()[1] == (b"immutable bytes", "text/plain", name)


@pytest.mark.parametrize("kind", ["imgs", "audio", "video", "download_button"])
def test_native_media_rebinding_only_changes_registered_urls(kind):
    from blitnoi.proto.Delta_pb2 import Delta

    message = Delta()
    element = getattr(message.new_element, kind)
    if kind == "imgs":
        element.imgs.add(url="/media/old", caption="/media/old")
        element.imgs.add(url="https://example.com/image")
    else:
        element.url = "/media/old"
        if kind == "video":
            element.subtitles.add(url="/media/captions", label="Captions")
    original = _blitnoi.delta_from_bytes(message.SerializeToString())
    copy = original.copy()
    copy.remap_media_urls(
        {"/media/old": "/media/new", "/media/captions": "/media/new-captions"}
    )
    rebound = getattr(Delta.FromString(copy.__reduce__()[1][0]).new_element, kind)
    if kind == "imgs":
        assert rebound.imgs[0].url == "/media/new"
        assert rebound.imgs[0].caption == "/media/old"
        assert rebound.imgs[1].url == "https://example.com/image"
    else:
        assert rebound.url == "/media/new"
        if kind == "video":
            assert rebound.subtitles[0].url == "/media/new-captions"
            assert rebound.subtitles[0].label == "Captions"
    assert Delta.FromString(original.__reduce__()[1][0]) == message


def test_widgets_in_cached_functions_warn(monkeypatch):
    shown = []
    build = _blitnoi.exception
    monkeypatch.setattr(
        _blitnoi,
        "exception",
        lambda type_name, message, stack, **fields: (
            shown.append((type_name, fields["is_warning"])),
            build(type_name, message, stack, **fields),
        )[1],
    )

    @bn.cache_data(show_spinner=False)
    def load():
        bn.button("Inside")
        return 1

    with script_run():
        load()

    assert shown == [("CachedWidgetWarning", True)]


@pytest.mark.parametrize("decorator", [bn.cache_data, bn.cache_resource])
def test_an_awaitable_returned_by_a_synchronous_function_is_refused(decorator):
    """As in Streamlit 1.66: the coroutine is closed, nothing is cached, and
    the message is Streamlit's."""
    calls = []
    coroutines = []

    async def fetch():
        return 1

    def load():
        calls.append(1)
        coroutines.append(fetch())
        return coroutines[-1]

    cached = decorator(show_spinner=False)(load)

    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        with pytest.raises(CachedFunctionReturnedAwaitableError) as raised:
            cached()
        with pytest.raises(CachedFunctionReturnedAwaitableError):
            cached()
        assert all(coroutine.cr_frame is None for coroutine in coroutines)
        coroutines.clear()
        gc.collect()

    assert calls == [1, 1]
    cache_errors = pytest.importorskip("streamlit.runtime.caching.cache_errors")
    from streamlit.runtime.caching.cache_type import CacheType

    cache_type = CacheType.DATA if decorator is bn.cache_data else CacheType.RESOURCE
    closed = fetch()
    closed.close()
    expected = cache_errors.CachedFunctionReturnedAwaitableError(
        cache_type, load, closed
    )
    assert str(raised.value) == str(expected)


def test_a_started_coroutine_or_another_awaitable_is_left_alone():
    class Pending:
        def __await__(self):
            yield

    async def fetch():
        await asyncio.sleep(0)

    started = fetch()
    started.send(None)

    @bn.cache_resource(show_spinner=False)
    def load(_value):
        return _value

    try:
        for value in (started, Pending()):
            with pytest.raises(CachedFunctionReturnedAwaitableError):
                load(value)
        assert asyncio.iscoroutine(started)
        assert started.cr_frame is not None  # Not closed.
    finally:
        started.close()


def test_the_replay_closure_error_names_that_layout_block():
    def load():
        pass

    message = str(CacheReplayClosureError("cache_data", load))

    assert "* Move the creation of that layout block inside `load()`." in message
    assert "$THING" not in message


class _Stopped(Exception):
    pass


@pytest.mark.parametrize("cache_api", [bn.cache_data, bn.cache_resource])
@pytest.mark.parametrize("nested", [False, True])
def test_a_replaced_run_stops_waiting_for_another_runs_computation(
    cache_api, monkeypatch, nested
):
    """Streamlit 1.66 (#17340): a run that waits for another run's
    computation of the same key stops when a newer run replaces it, instead
    of holding its thread until the computation ends. Not inside a cached
    function: there it waits, as before."""
    from blitnoi import _caching

    stop = threading.Event()

    class Native:
        @staticmethod
        def yield_point():
            if stop.is_set():
                raise _Stopped

    monkeypatch.setattr(_caching, "_blitnoi", Native)
    started, finish = threading.Event(), threading.Event()

    @cache_api(show_spinner=False)
    def load():
        started.set()
        assert finish.wait(5)
        return "value"

    @cache_api(show_spinner=False)
    def outer():
        return load()

    with ThreadPoolExecutor(max_workers=2) as pool:
        computing = pool.submit(load)
        try:
            assert started.wait(5)
            waiting = pool.submit(outer if nested else load)
            time.sleep(0.15)
            stop.set()
            if nested:
                time.sleep(0.25)
                assert not waiting.done()
            else:
                with pytest.raises(_Stopped):
                    waiting.result(timeout=1)
        finally:
            finish.set()
        assert computing.result(timeout=5) == "value"
        if nested:
            assert waiting.result(timeout=5) == "value"


# Streamlit 1.68.


def _stack_depth():
    import sys

    depth = 0
    frame = sys._getframe(1)
    while frame is not None:
        depth += 1
        frame = frame.f_back
    return depth


@pytest.mark.parametrize("decorator", [bn.cache_data, bn.cache_resource])
def test_cached_call_frame_count_on_miss(decorator):
    """A cached call adds a fixed, small number of frames between the caller
    and the function, which bounds how deep a memoized recursive function
    can go (#18161)."""
    depths = []

    @decorator
    def recurse(n):
        depths.append(_stack_depth())
        if n > 0:
            recurse(n - 1)

    recurse(1)

    assert depths[1] - depths[0] <= 4


def _pil_hash(image):
    from blitnoi._caching import _CacheFuncHasher

    return _CacheFuncHasher("cache_data", None).to_bytes(image)


@pytest.mark.parametrize(
    ("mode", "size"),
    [
        pytest.param("P", (10, 10), id="P"),
        pytest.param("PA", (10, 10), id="PA"),
        # Reaches _NP_SIZE_LARGE, so the pixel bytes are sampled.
        pytest.param("P", (1_000_000, 1), id="P-large"),
    ],
)
def test_pil_images_with_different_palettes_hash_differently(mode, size):
    """Palette images that differ only in a palette color hash differently
    (#14622, #17921)."""
    from PIL import Image

    from blitnoi._caching import _NP_SIZE_LARGE

    assert size[0] * size[1] >= _NP_SIZE_LARGE or size == (10, 10)

    def make_image(palette):
        image = Image.new(mode, size, 0)
        image.putpalette(palette)
        return image

    # Change only the color at index 0, which every pixel uses.
    palette = [0] * 768
    im1 = make_image(palette)
    im2 = make_image([255, *palette[1:]])

    assert im1.tobytes() == im2.tobytes()
    assert _pil_hash(im1) != _pil_hash(im2)
    assert _pil_hash(im1) == _pil_hash(make_image(palette))


@pytest.mark.parametrize("mode", ["P", "PA"])
def test_pil_images_with_different_palette_alpha_hash_differently(mode):
    """Palette images whose palettes differ only in alpha hash differently."""
    from PIL import Image

    def make_image(alpha):
        image = Image.new(mode, (10, 10), 0)
        image.putpalette([0, 0, 0, alpha] * 256, "RGBA")
        return image

    im1 = make_image(255)
    im2 = make_image(0)

    assert im1.tobytes() == im2.tobytes()
    assert im1.getpalette() == im2.getpalette()
    assert _pil_hash(im1) != _pil_hash(im2)


def test_pil_images_with_equal_pixel_bytes_hash_differently():
    """PIL images with equal pixel bytes but a different size or mode hash
    differently."""
    from PIL import Image

    pairs = [
        (
            Image.frombytes("RGB", (2, 1), bytes(range(6))),
            Image.frombytes("RGB", (1, 2), bytes(range(6))),
        ),
        (
            Image.frombytes("RGBA", (1, 1), bytes(range(4))),
            Image.frombytes("CMYK", (1, 1), bytes(range(4))),
        ),
    ]
    for im1, im2 in pairs:
        assert im1.tobytes() == im2.tobytes()
        assert _pil_hash(im1) != _pil_hash(im2)


def test_large_pil_images_are_sampled():
    from PIL import Image

    im4 = Image.new("RGB", (1000, 1000), (100, 20, 60))
    im5 = Image.new("RGB", (1000, 1000), (100, 20, 60))
    im6 = Image.new("RGB", (1000, 1000), (101, 21, 61))
    assert _pil_hash(im4) == _pil_hash(im5)
    assert _pil_hash(im4) != _pil_hash(im6)
