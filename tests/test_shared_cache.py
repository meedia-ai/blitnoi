# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A shared store for st.cache_data (docs/specs/speci_issue_5849.md, step 2):
custom backends, the signed envelope, failures and the configuration."""

import logging
import os
import pickle
import subprocess
import sys
import time

import pytest

import blitnoi as bn
from blitnoi import _caching, _config, _runner
from blitnoi.errors import StreamlitAPIException
from blitnoi.testing.v1 import AppTest

KEY = "k" * 32
# The store the "replicas" of these tests share.
STORE: dict = {}


class CacheStorageKeyNotFoundError(Exception):
    """As Streamlit's own: another module's exception of that name."""


class DictStorage:
    def __init__(self, manager, context):
        self.manager, self.prefix = manager, context.function_key

    def _check(self):
        if self.manager.fail:
            raise ConnectionError("store down")

    def get(self, key):
        self._check()
        try:
            return STORE[f"{self.prefix}:{key}"]
        except KeyError:
            raise CacheStorageKeyNotFoundError(key) from None

    def has(self, key):
        self._check()
        return f"{self.prefix}:{key}" in STORE

    def set(self, key, value):
        self._check()
        STORE[f"{self.prefix}:{key}"] = value

    def delete(self, key):
        self._check()
        STORE.pop(f"{self.prefix}:{key}", None)

    def clear(self):
        self._check()
        for key in [k for k in STORE if k.startswith(f"{self.prefix}:")]:
            del STORE[key]

    def close(self):
        pass


class DictManager:
    """A manager written against Streamlit's interface, with no clear_all."""

    def __init__(self):
        self.fail = False

    def create(self, context):
        return DictStorage(self, context)

    def check_context(self, context):
        pass


def factory():
    return DictManager()


def not_a_manager():
    return object()


# A lambda, which pickle cannot find by its name.
UNPICKLABLE = lambda: 1  # noqa: E731


OPTIONS = {
    "blitnoi.cache.backend": "custom",
    "blitnoi.cache.storageManager": "test_shared_cache:factory",
    "blitnoi.cache.namespace": "tests",
    "blitnoi.cache.signingKey": KEY,
}


@pytest.fixture
def replica():
    """Configures a replica, as a server starting: each call is another one,
    with the same store."""
    STORE.clear()

    def start(**changes):
        for key, value in {**OPTIONS, **changes}.items():
            _config._set_option(key, value, "test")
        _caching.configure_storage()
        return _caching._shared_manager.shared

    yield start
    _config._reset()
    _caching.configure_storage()
    bn.cache_data.clear()
    STORE.clear()


def test_entries_are_shared_signed_and_namespaced(replica):
    calls = []
    replica()

    @bn.cache_data
    def square(x):
        calls.append(x)
        return x * x

    assert square(4) == 16
    replica()
    assert square(4) == 16
    assert calls == [4]
    # pylint: disable-next=unbalanced-dict-unpacking
    [(key, value)] = STORE.items()
    assert key.startswith("blitnoi:tests:1:")
    assert value[:4] == b"bnc\x01"
    assert value[4:36] != bytes(32)


def test_namespaces_keep_apps_apart(replica):
    calls = []
    replica()

    @bn.cache_data
    def value():
        calls.append(1)
        return 1

    value()
    STORE["other:foo"] = b"x"
    replica(**{"blitnoi.cache.namespace": "n2"})
    value()
    assert len(calls) == 2

    bn.cache_data.clear()

    assert "other:foo" in STORE
    assert any(key.startswith("blitnoi:tests:") for key in STORE)
    assert not any(key.startswith("blitnoi:n2:") for key in STORE)


class Evil:
    def __init__(self, path):
        self.path = path

    def __reduce__(self):
        return (open, (self.path, "w"))


def test_tampered_entries_are_never_unpickled(replica, tmp_path, caplog):
    calls = []
    replica()

    @bn.cache_data
    def value():
        calls.append(1)
        return 1

    value()
    # pylint: disable-next=unbalanced-dict-unpacking
    [key] = STORE
    marker = tmp_path / "pwned"
    evil = pickle.dumps(Evil(str(marker)))
    for forged in (STORE[key][:44] + evil, evil):
        STORE[key] = forged
        _caching._data_caches.forget_all()
        assert value() == 1

    assert not marker.exists()
    assert len(calls) == 3
    assert caplog.text.count("whose signature does not match") == 1


def test_unsigned_entries_when_allowed(replica):
    calls = []
    replica(
        **{"blitnoi.cache.signingKey": "", "blitnoi.cache.allowUnsignedEntries": True}
    )

    @bn.cache_data
    def value():
        calls.append(1)
        return 1

    value()
    replica(
        **{"blitnoi.cache.signingKey": "", "blitnoi.cache.allowUnsignedEntries": True}
    )
    value()

    assert calls == [1]
    # pylint: disable-next=unbalanced-dict-unpacking
    [entry] = STORE.values()
    assert entry[4:36] == bytes(32)


def test_failures_never_reach_the_app(replica, caplog):
    caplog.set_level(logging.INFO, logger="blitnoi._shared_cache")
    calls = []
    shared = replica(**{"blitnoi.cache.retryInterval": 0.2})

    @bn.cache_data
    def echo(x):
        calls.append(x)
        return x

    echo(2)
    assert len(STORE) == 1
    shared.manager.fail = True
    for _ in range(4):
        assert echo(1) == 1
    echo.clear()
    assert caplog.text.count("is unavailable (ConnectionError: store down)") == 1
    assert "cleared in it once it is available again" in caplog.text

    shared.manager.fail = False
    time.sleep(0.25)
    assert echo(3) == 3

    assert "is available again" in caplog.text
    assert len(STORE) == 1


def test_a_clear_missed_in_a_short_outage_is_applied_before_the_next_read(replica):
    """One failure is not enough to bypass the store, and the next write
    succeeds: the clear it missed is applied before the store is read
    again, rather than never."""
    calls = []
    shared = replica()

    @bn.cache_data
    def echo(x):
        calls.append(x)
        return x

    echo(2)
    shared.manager.fail = True
    echo.clear()
    shared.manager.fail = False
    echo(3)
    echo(2)

    assert calls == [2, 3, 2]
    assert not shared._pending


def test_unserializable_values_still_raise(replica):
    replica()

    @bn.cache_data
    def bad():
        return UNPICKLABLE

    with pytest.raises(_caching.UnserializableReturnValueError):
        bad()


def test_entries_expire_by_their_write_time(replica, monkeypatch):
    calls = []
    replica()

    @bn.cache_data(ttl=10)
    def value():
        calls.append(1)
        return 1

    value()
    replica()
    later = time.time() + 11
    monkeypatch.setattr(time, "time", lambda: later)
    value()

    assert len(calls) == 2


def test_excluded_functions_stay_local(replica):
    replica(**{"blitnoi.cache.exclude": ["*.kept_local"]})

    @bn.cache_data
    def kept_local():
        return 1

    kept_local()

    assert not STORE


@pytest.mark.parametrize(
    ("options", "error_id"),
    [
        ({"blitnoi.cache.backend": "disk"}, "cache-backend-invalid"),
        ({"blitnoi.cache.backend": "objectstore"}, "cache-object-store-url-missing"),
        ({"blitnoi.cache.storageManager": ""}, "cache-storage-manager-missing"),
        (
            {"blitnoi.cache.storageManager": "no_such_module:factory"},
            "cache-storage-manager-import-failed",
        ),
        (
            {"blitnoi.cache.storageManager": "test_shared_cache:not_a_manager"},
            "cache-storage-manager-invalid",
        ),
        ({"blitnoi.cache.namespace": ""}, "cache-namespace-missing"),
        ({"blitnoi.cache.namespace": "a/b"}, "cache-namespace-invalid"),
        ({"blitnoi.cache.signingKey": ""}, "cache-signing-key-missing"),
        ({"blitnoi.cache.signingKey": "short"}, "cache-signing-key-too-short"),
        ({"blitnoi.cache.retryInterval": 0}, "cache-duration-invalid"),
        ({"blitnoi.cache.localTtl": -1}, "cache-duration-invalid"),
    ],
)
def test_wrong_configurations_stop_the_server(replica, options, error_id):
    with pytest.raises(StreamlitAPIException) as info:
        replica(**options)

    assert info.value.error_id == error_id


def test_the_local_cache_checks_nothing(replica):
    _config._set_option("blitnoi.cache.namespace", "a/b", "test")

    _caching.configure_storage()

    assert _caching._shared_manager is None


def test_the_app_parameter(replica):
    for key in ("blitnoi.cache.namespace", "blitnoi.cache.signingKey"):
        _config._set_option(key, OPTIONS[key], "test")

    _caching.configure_storage(DictManager())

    assert _caching._shared_manager is not None
    with pytest.raises(StreamlitAPIException) as info:
        _caching.configure_storage(object())
    assert info.value.error_id == "cache-storage-manager-invalid"


SCRIPT = """
import blitnoi as bn

@bn.cache_data
def value():
    return 1

bn.write(value())
"""


def test_app_test_keeps_a_local_cache(replica, tmp_path, monkeypatch):
    (tmp_path / ".streamlit").mkdir()
    (tmp_path / ".streamlit" / "config.toml").write_text(
        '[blitnoi.cache]\nbackend = "custom"\n', encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    _config.load(None, {})

    at = AppTest.from_string(SCRIPT).run()

    assert not at.exception
    assert _caching._shared_manager is None


def test_app_test_uses_the_store_the_test_chooses(replica):
    for key, value in OPTIONS.items():
        _config._set_option(key, value, "test")

    at = AppTest.from_string(SCRIPT).run()

    assert not at.exception
    assert any(key.startswith("blitnoi:tests:") for key in STORE)


def test_blitnoi_run_stops_on_a_wrong_configuration(tmp_path):
    script = tmp_path / "app.py"
    script.write_text("import blitnoi as bn\n", encoding="utf-8")
    (tmp_path / ".streamlit").mkdir()
    (tmp_path / ".streamlit" / "config.toml").write_text(
        '[blitnoi.cache]\nbackend = "custom"\n', encoding="utf-8"
    )

    result = subprocess.run(
        [sys.executable, "-m", "blitnoi", "run", str(script), "--server.headless=true"],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        timeout=60,
        check=False,
    )

    assert result.returncode == 1
    assert "blitnoi.cache.storageManager is not set" in result.stderr


def test_local_copies_spare_the_store(replica, monkeypatch):
    calls = []
    replica(**{"blitnoi.cache.localTtl": 5.0})

    @bn.cache_data
    def value():
        calls.append(1)
        return 1

    value()
    # Cleared on another replica: missed while the copy lasts.
    STORE.clear()
    assert value() == 1
    assert len(calls) == 1
    later = time.monotonic() + 6
    monkeypatch.setattr(time, "monotonic", lambda: later)
    value()

    assert len(calls) == 2


def test_expired_copies_go_without_a_read_of_their_key(replica, monkeypatch):
    shared = replica(**{"blitnoi.cache.localTtl": 5.0})

    @bn.cache_data
    def value(n):
        return "x" * 1000 + str(n)

    for n in range(40):
        value(n)
    (storage,) = [s for s in shared.storages if s._copies]
    assert len(storage._copies) == 40
    later = time.monotonic() + 6
    monkeypatch.setattr(time, "monotonic", lambda: later)
    value(40)

    assert len(storage._copies) == 1


def _memory_of(name):
    data, _ = _caching.memory_stats()
    return [size for _, cache, size in data if cache.endswith(name)]


def test_memory_counts_the_copies(replica):
    replica(**{"blitnoi.cache.localTtl": 5.0})

    @bn.cache_data
    def copied():
        return "x" * 100

    copied()

    assert len(_memory_of(".copied")) == 1


def test_without_copies_memory_counts_nothing(replica):
    replica()

    @bn.cache_data
    def uncopied():
        return "x" * 100

    uncopied()

    assert _memory_of(".uncopied") == []


def test_requests_are_counted(replica):
    replica()

    @bn.cache_data
    def value():
        return 1

    value()
    value()
    # pylint: disable-next=unbalanced-dict-unpacking
    [key] = STORE
    STORE[key] = STORE[key][:44] + pickle.dumps(2)
    _caching._data_caches.forget_all()
    value()

    requests, degraded = _runner.storage_stats()
    counts = {(operation, result): count for operation, result, count in requests}
    assert counts["get", "hit"] == 1
    # A miss reads again under its lock, as in Streamlit: two requests.
    assert counts["get", "rejected"] == 2
    assert counts["set", "ok"] == 2
    assert degraded is False


def test_no_storage_stats_without_a_shared_cache():
    assert _runner.storage_stats() is None


def blitnoi_cli(*args, cwd):
    return subprocess.run(
        [sys.executable, "-m", "blitnoi", *args],
        capture_output=True,
        text=True,
        cwd=cwd,
        env={**os.environ, "HOME": str(cwd), "USERPROFILE": str(cwd)},
        timeout=60,
        check=False,
    )


def test_cache_clear_does_what_streamlit_does(tmp_path):
    cache = tmp_path / ".streamlit" / "cache"
    cache.mkdir(parents=True)
    (cache / ("a" * 32 + "-" + "b" * 32 + ".memo")).touch()

    result = blitnoi_cli("cache", "clear", cwd=tmp_path)

    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")
    assert not list(cache.iterdir())


MANAGER = """
from blitnoi.ext.cache_storage import CacheStorageManager


class Manager(CacheStorageManager):
    def create(self, context):
        raise NotImplementedError

    def clear_all(self):
        open("cleared", "w").close()
        return 3


def factory():
    return Manager()
"""


def test_cache_clear_clears_the_shared_namespace(tmp_path):
    (tmp_path / "cli_cache.py").write_text(MANAGER, encoding="utf-8")
    (tmp_path / "app.py").write_text("import blitnoi as bn\n", encoding="utf-8")
    (tmp_path / ".streamlit").mkdir()
    (tmp_path / ".streamlit" / "config.toml").write_text(
        '[blitnoi.cache]\nbackend = "custom"\nstorageManager = "cli_cache:factory"\n'
        f'namespace = "tests"\nsigningKey = "{KEY}"\n',
        encoding="utf-8",
    )

    result = blitnoi_cli("cache", "clear", "app.py", cwd=tmp_path)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == (
        'Removed 3 entries of namespace "tests" from the shared cache at '
        'blitnoi.cache.storageManager "cli_cache:factory".'
    )
    assert (tmp_path / "cleared").exists()
    assert KEY not in result.stdout + result.stderr


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0,
    reason="needs POSIX permissions that bind the user",
)
def test_cache_clear_still_clears_the_namespace_when_the_folder_fails(tmp_path):
    (tmp_path / "cli_cache.py").write_text(MANAGER, encoding="utf-8")
    (tmp_path / "app.py").write_text("import blitnoi as bn\n", encoding="utf-8")
    cache = tmp_path / ".streamlit" / "cache"
    cache.mkdir(parents=True)
    memo = cache / ("a" * 32 + "-" + "b" * 32 + ".memo")
    memo.touch()
    (tmp_path / ".streamlit" / "config.toml").write_text(
        '[blitnoi.cache]\nbackend = "custom"\nstorageManager = "cli_cache:factory"\n'
        f'namespace = "tests"\nsigningKey = "{KEY}"\n',
        encoding="utf-8",
    )
    cache.chmod(0o500)
    try:
        result = blitnoi_cli("cache", "clear", "app.py", cwd=tmp_path)
    finally:
        cache.chmod(0o700)

    assert result.returncode == 1
    assert "Error clearing the persistent cache" in result.stderr
    assert (tmp_path / "cleared").exists()
    assert "Removed 3 entries" in result.stdout
    assert memo.exists()


def test_a_local_folder_that_fails_does_not_keep_the_namespace(replica, monkeypatch):
    calls = []
    replica()

    @bn.cache_data
    def square(x):
        calls.append(x)
        return x * x

    assert square(4) == 16
    # A fresh replica, where only the namespace clear reaches the entry.
    replica()

    def deny(*args, **kwargs):
        raise PermissionError("denied")

    # A manager that clears its namespace, which DictManager cannot.
    monkeypatch.setattr(
        DictManager, "clear_all", lambda self: STORE.clear(), raising=False
    )
    with monkeypatch.context() as changes:
        changes.setattr(_caching, "_clear_disk_entries", deny)
        with pytest.raises(PermissionError, match="denied"):
            bn.cache_data.clear()
    assert not STORE
    replica()
    assert square(4) == 16
    assert calls == [4, 4]


def test_cache_clear_stops_on_a_wrong_configuration(tmp_path):
    (tmp_path / ".streamlit").mkdir()
    (tmp_path / ".streamlit" / "config.toml").write_text(
        '[blitnoi.cache]\nbackend = "custom"\n', encoding="utf-8"
    )

    result = blitnoi_cli("cache", "clear", cwd=tmp_path)

    assert result.returncode == 1
    assert "blitnoi.cache.storageManager is not set" in result.stderr


def test_localized_clear_on_fresh_replica(replica, monkeypatch):
    from cache_cases import check_localized_clear

    check_localized_clear(replica, monkeypatch)
