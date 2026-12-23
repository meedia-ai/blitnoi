# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The object storage backend of the shared cache
(docs/specs/speci_issue_5849.md, step 5), against an S3 server in a
container of its own (tests/s3_server.py); the checks of its options need
none."""

import logging
import threading
import time
import uuid

import pytest
import s3_server
from s3_server import BUCKET, PASSWORD, USER
from test_storage_s3 import endpoint  # noqa: F401 (the server's fixture)

import blitnoi as bn
from blitnoi import _caching, _config
from blitnoi.errors import StreamlitAPIException
from blitnoi.ext import storage
from blitnoi.ext.cache_storage import (
    CacheStorageContext,
    CacheStorageKeyNotFoundError,
    ObjectStoreCacheStorageManager,
)

KEY = "o" * 32

needs_s3 = pytest.mark.skipif(not s3_server.available(), reason=s3_server.SKIP)


@pytest.fixture
def configure(monkeypatch):
    """Configures a replica, as a server starting: each call is another one."""
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", USER)
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", PASSWORD)

    def start(**options):
        for key, value in options.items():
            _config._set_option(key, value, "test")
        _caching.configure_storage()
        return _caching._shared_manager.shared if _caching._shared_manager else None

    yield start
    _config._reset()
    _caching.configure_storage()
    bn.cache_data.clear()


@pytest.fixture
def bucket(endpoint):  # noqa: F811 (the server's fixture)
    """A prefix of the test bucket of its own, and its objects."""

    class Bucket:
        prefix = f"cache-{uuid.uuid4().hex[:8]}"

        def url(self, path=""):
            return f"s3://{BUCKET}/{self.prefix}/{path}?endpoint={endpoint}"

        def entries(self, namespace="tests"):
            paths = [o.path for o in storage.list(self.url(f"blitnoi/{namespace}"))]
            return [
                p
                for p in paths
                if "/generations/" not in p and not p.endswith("/generation")
            ]

    return Bucket()


@pytest.fixture
def replica(bucket, configure):
    def start(**changes):
        options = {
            "blitnoi.cache.backend": "objectstore",
            "blitnoi.cache.objectStoreUrl": bucket.url(),
            "blitnoi.cache.namespace": "tests",
            "blitnoi.cache.signingKey": KEY,
            "blitnoi.cache.timeout": 5.0,
        }
        return configure(**{**options, **changes})

    return start


def counted(calls, **cache):
    def decorate(function):
        @bn.cache_data(**cache)
        def cached(*args):
            calls.append(args)
            return function(*args)

        return cached

    return decorate


@needs_s3
def test_replicas_share_entries_in_a_bucket(bucket, replica):
    calls = []
    replica()
    square = counted(calls)(lambda x: x * x)

    assert square(4) == 16
    replica()
    assert square(4) == 16

    assert calls == [(4,)]
    assert len(bucket.entries()) == 1


@needs_s3
def test_namespaces_keep_apps_apart(bucket, replica):
    calls = []
    replica()
    value = counted(calls)(lambda: 1)
    value()
    storage.write(bucket.url("other/foo"), b"x")
    replica(**{"blitnoi.cache.namespace": "n2"})
    value()
    assert len(calls) == 2

    bn.cache_data.clear()

    assert storage.read(bucket.url("other/foo")) == b"x"
    assert len(bucket.entries("tests")) == 1
    assert bucket.entries("n2") == []


@needs_s3
def test_clears_reach_every_replica(bucket, replica):
    calls = []
    replica()
    echo = counted(calls)(lambda x: x)
    echo(1)
    echo(2)
    replica()

    echo.clear(1)
    replica()
    echo(1)
    echo(2)
    assert calls == [(1,), (2,), (1,)]

    echo.clear()
    replica()
    echo(2)
    assert calls[-1] == (2,)


@needs_s3
def test_ttl_counts_from_the_write_and_expired_objects_go(bucket, replica):
    calls = []
    replica()
    value = counted(calls, ttl=2)(lambda: 1)
    value()
    time.sleep(1)
    replica()
    value()
    assert len(calls) == 1

    time.sleep(1.5)
    replica()
    value()

    assert len(calls) == 2
    # The expired object was deleted; the new value has its own.
    assert len(bucket.entries()) == 1


@needs_s3
def test_max_entries_keeps_the_most_recently_written(bucket, replica):
    calls = []
    echo = counted(calls, max_entries=2)(lambda x: x)
    for x in (1, 2, 3):
        replica()
        echo(x)

    assert len(bucket.entries()) == 2


@needs_s3
def test_values_computed_before_a_clear_are_never_read(replica):
    context = CacheStorageContext("fk", "mod.f")
    replica()
    first = _caching._shared_manager.create(context)
    replica()
    second = _caching._shared_manager.create(context)

    with pytest.raises(CacheStorageKeyNotFoundError):
        second.get_entry("k")
    first.clear()
    second.set("k", b"computed before the clear")

    with pytest.raises(CacheStorageKeyNotFoundError):
        first.get_entry("k")


@needs_s3
def test_concurrent_clears_lose_nothing(bucket, replica):
    context = CacheStorageContext("fk", "mod.f")
    storages = []
    for _ in range(2):
        shared = replica()
        storages.append((shared, _caching._shared_manager.create(context)))

    def clear(storage):
        for _ in range(15):
            storage.clear()

    threads = [threading.Thread(target=clear, args=(s,)) for _, s in storages]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    # A clear the store refuses is kept for once it is available again
    # (FR-17), and a burst of them can exhaust the connections of a server in
    # a container. What must hold, whatever the transport does, is that no
    # clear is dropped and that none of those the store took is lost to the
    # other replica's: the generation counts exactly them.
    taken = pending = 0
    for shared, _ in storages:
        requests, _ = shared.stats()
        taken += sum(
            count
            for operation, result, count in requests
            if operation == "clear" and result == "ok"
        )
        pending += len(shared._pending)
    assert taken + pending == 30
    generation = storage.read(bucket.url("blitnoi/tests/1/generations/fk"))
    assert generation == str(taken).encode()


@needs_s3
def test_clearing_the_namespace_counts_the_entries(bucket, replica):
    replica()
    counted([])(lambda x: x)(1)
    counted([])(lambda x: x)(2)

    assert _caching._shared_manager.shared.clear_namespace() == 2
    assert bucket.entries() == []


@needs_s3
def test_wrong_credentials_start_the_server_degraded(
    bucket,
    replica,
    monkeypatch,
    caplog,
    endpoint,  # noqa: F811
):
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "not-the-secret")
    # Another spelling of the endpoint, for a client of its own.
    other = endpoint.replace("127.0.0.1", "localhost")
    replica(
        **{
            "blitnoi.cache.objectStoreUrl": f"s3://{BUCKET}/{bucket.prefix}?endpoint={other}"
        }
    )

    assert counted([])(lambda: 1)() == 1

    assert "is unavailable at startup" in caplog.text
    assert "not-the-secret" not in caplog.text
    assert PASSWORD not in caplog.text


@pytest.mark.parametrize(
    ("url", "error_id"),
    [
        ("", "cache-object-store-url-missing"),
        ("ftp://bucket/cache", "cache-object-store-url-invalid"),
        ("gs://bucket/cache", "cache-object-store-url-invalid"),
        ("s3://bucket/cache?secret=x", "cache-object-store-url-invalid"),
    ],
)
def test_wrong_object_store_options_stop_the_server(configure, url, error_id):
    with pytest.raises(StreamlitAPIException) as info:
        configure(
            **{
                "blitnoi.cache.backend": "objectstore",
                "blitnoi.cache.objectStoreUrl": url,
                "blitnoi.cache.namespace": "tests",
                "blitnoi.cache.signingKey": KEY,
            }
        )

    assert info.value.error_id == error_id


def test_the_manager_shows_no_secret():
    manager = ObjectStoreCacheStorageManager(
        "s3://bucket/cache?endpoint=http://127.0.0.1:9000", "tests", signing_key=KEY
    )

    assert KEY not in repr(manager)
    assert manager.location.startswith("s3://bucket/cache")


def test_logs_are_quiet_in_memory_mode(caplog):
    caplog.set_level(logging.DEBUG, logger="blitnoi._shared_cache")
    _caching.configure_storage()

    assert caplog.text == ""


@needs_s3
def test_localized_clear_on_fresh_replica(replica, monkeypatch):
    from cache_cases import check_localized_clear

    check_localized_clear(replica, monkeypatch)
