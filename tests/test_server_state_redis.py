# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""bn.ext.server_state shared by replicas through Redis
(docs/specs/speci_issue_10067.md, step 3), against a Redis server in a
container of its own; the checks of its options need none."""

import asyncio
import contextlib
import pickle
import subprocess
import sys
import threading
import time

import pytest
from server_utils import free_port
from server_utils import server as _server
from test_redis_cache import PASSWORD, Redis, _docker_ready
from test_server_state import next_run, session, texts

import blitnoi as bn
from blitnoi import _blitnoi, _config, _server_state
from blitnoi._state import RunContext, SessionState, set_current
from blitnoi.errors import StreamlitAPIException

serve = (
    _server if hasattr(_server, "__wrapped__") else contextlib.contextmanager(_server)
)
KEY = "t" * 32
state = bn.ext.server_state


@pytest.fixture(scope="module")
def redis():
    if not _docker_ready():
        pytest.skip("needs docker and the redis:7-alpine image")
    server = Redis(
        "--requirepass", PASSWORD, cli_args=["-a", PASSWORD, "--no-auth-warning"]
    )
    yield server
    server.stop()


def options(redis, **changes):
    return {
        "blitnoi.serverstate.backend": "redis",
        "blitnoi.cache.redisUrl": f"redis://:{PASSWORD}@127.0.0.1:{redis.port}/0",
        "blitnoi.cache.namespace": "tests",
        "blitnoi.cache.signingKey": KEY,
        "blitnoi.cache.timeout": 1.0,
        **changes,
    }


@pytest.fixture
def calls(monkeypatch):
    recorded = []
    monkeypatch.setattr(
        _blitnoi, "rerun_sessions", lambda targets, interval: recorded.append(targets)
    )
    monkeypatch.setattr(
        _blitnoi,
        "rerun_all_sessions",
        lambda user, caller, interval: recorded.append(("all", user, caller)),
    )
    return recorded


@pytest.fixture
def replicas(redis, calls):
    """This process's state in Redis, and another replica's."""
    redis.cli("FLUSHALL")
    others = []

    def start(**changes):
        for key, value in options(redis, **changes).items():
            _config._set_option(key, value, "test")
        _server_state.configure()
        other = _server_state.ServerState()
        other._use(_server_state._redis_backend())
        others.append(other)
        # Both replicas follow the channel before anything changes.
        for replica in (state, other):
            assert replica._backend._subscribed.wait(10)
        return other

    yield start
    for other in others:
        other._use(None)
    state._reset()
    _config._reset()
    set_current(None)


def follow(session_id, key):
    context = RunContext(SessionState(), "hash", session_id=session_id)
    set_current(context)
    try:
        state.get(key)
    finally:
        set_current(None)
    _server_state.finish_run(context, None, complete=True)


def eventually(condition, seconds=5.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return condition()


def test_replicas_share_values(replicas):
    other = replicas()

    state["n"] = 1
    assert other["n"] == 1
    state["n"] = 2

    # The other replica read 1, and hears that it changed.
    assert eventually(lambda: other["n"] == 2)
    assert sorted(other) == ["n"]
    del state["n"]
    assert eventually(lambda: "n" not in other)


def test_changes_elsewhere_rerun_this_replica_s_followers(replicas, calls):
    other = replicas()
    follow("S", "n")

    other["n"] = 5

    # Once by the replica that wrote, once by this one's channel.
    assert eventually(lambda: calls.count([("S", None)]) == 2)


def test_a_value_expires_on_every_replica_without_its_writer(replicas, calls):
    """The replica that set a value with a ttl is gone: Redis deletes it,
    and a replica that had read it neither serves it nor keeps its pages
    on it."""
    other = replicas()
    # Long enough for the reads and the follower below to come first, even
    # on a loaded machine; short enough for `eventually`.
    state.set("k", "v", ttl=2.0)
    assert other["k"] == "v"
    follow("S", "k")
    state._backend.close()  # the writer stops, and its timer with it

    assert eventually(lambda: "k" not in other)
    with pytest.raises(KeyError):
        other["k"]
    assert "k" not in list(other)
    assert eventually(lambda: [("S", None)] in calls)


def test_a_read_past_the_deadline_tells_the_followers(replicas, calls):
    """The replica's timer late, as on a loaded machine: the read that finds
    the value past its deadline expires it, followers told, as the timer
    would have, rather than drop the timer with it."""
    other = replicas()
    heard = other._backend._clock
    state.set("k", "v", ttl=30)
    # The message of the change first: one that came after the read would
    # drop what the read keeps, the deadline with it.
    assert eventually(lambda: other._backend._clock > heard)
    assert other["k"] == "v"
    follow("S", "k")
    other._backend._deadlines["k"] = time.monotonic() - 1

    assert "k" in other  # Redis still has it: read again
    assert [("S", None)] in calls
    assert "k" in other._backend._expiries  # with a timer of its own


def test_request_rerun_reaches_every_replica(replicas, calls):
    replicas()

    bn.ext.request_rerun()

    assert eventually(lambda: len(calls) == 2)
    assert calls[0] == ("all", None, None)


def test_tampered_values_are_never_unpickled(replicas, redis, tmp_path, caplog):
    replicas()
    state["n"] = 1

    class Evil:
        def __reduce__(self):
            return (open, (str(tmp_path / "pwned"), "w"))

    fresh = _server_state.ServerState()
    fresh._use(_server_state._redis_backend())
    try:
        original = redis.cli("GET", "blitnoi:tests:state:n")[:-1]
        for forged in (original[:44] + pickle.dumps(Evil()), pickle.dumps(Evil())):
            redis.cli("SET", "blitnoi:tests:state:n", data=forged)
            fresh._backend._values.clear()
            assert "n" not in fresh
    finally:
        fresh._use(None)

    assert not (tmp_path / "pwned").exists()
    assert caplog.text.count("whose signature does not match") == 1


def test_values_must_be_picklable(replicas):
    replicas()

    with pytest.raises(StreamlitAPIException) as info:
        state["f"] = lambda: 1

    assert info.value.error_id == "server-state-unserializable"


def test_locks_exclude_the_other_replicas(replicas):
    other = replicas()
    held, done = threading.Event(), threading.Event()

    def hold():
        with state.lock("k"):
            held.set()
            done.wait(5)

    thread = threading.Thread(target=hold)
    thread.start()
    held.wait(5)
    try:
        with pytest.raises(StreamlitAPIException) as info, other.lock("k", timeout=0.3):
            pass
        assert info.value.error_id == "server-state-lock-timeout"
    finally:
        done.set()
        thread.join()
    with other.lock("k", timeout=2):
        pass


@contextlib.contextmanager
def deaf(replica):
    """The replica's channel late: it hears the changes once the block
    ends."""
    backend = replica._backend
    held = []
    receive = backend._receive
    backend._receive = held.append
    try:
        yield
    finally:
        backend._receive = receive
        for raw in held:
            receive(raw)


class _Proxy:
    def __init__(self, store, **overrides):
        self._store = store
        self.__dict__.update(overrides)

    def __getattr__(self, name):
        return getattr(self._store, name)


def test_a_lock_reads_the_last_holder_s_value(replicas):
    """The message of the last holder's change not yet heard: under the
    lock, the replica reads Redis, and no increment is lost."""
    other = replicas()
    state["n"] = 1
    assert other["n"] == 1

    with deaf(other):
        with state.lock("n"):
            state["n"] += 1
        with other.lock("n"):
            other["n"] += 1

    assert state["n"] == 3
    assert eventually(lambda: other["n"] == 3)


def test_assigning_what_the_replica_knew_is_not_lost(replicas):
    """The replica knows an older value, the one it assigns: Redis holds
    another, which the assignment replaces."""
    other = replicas()
    state["n"] = 1
    assert other["n"] == 1

    with deaf(other):
        state["n"] = 2
        other["n"] = 1

    assert eventually(lambda: state["n"] == 1)


def test_a_read_keeps_nothing_of_a_key_changed_while_it_asked(replicas):
    """A change heard while Redis answers the old value: the replica does
    not keep that value, and reads the new one next."""
    other = replicas()
    state["k"] = "old"
    backend = other._backend
    store = backend._store

    def get_expiring(key):
        found = store.get_expiring(key)
        backend._store = store  # once
        state["k"] = "new"
        assert eventually(lambda: "k" in backend._changed)
        return found

    backend._store = _Proxy(store, get_expiring=get_expiring)
    assert other["k"] == "old"

    assert "k" not in backend._values
    assert other["k"] == "new"


def test_assigning_the_same_value_drops_its_expiry(replicas):
    """As in the process: the value assigned again, without a ttl, stays."""
    other = replicas()
    state.set("k", 1, ttl=0.5)
    assert other["k"] == 1

    state["k"] = 1
    time.sleep(1.0)

    assert state["k"] == 1
    assert other["k"] == 1


def test_outages_keep_reads_and_refuse_writes(replicas, redis, caplog):
    replicas(**{"blitnoi.cache.timeout": 0.3})
    state["n"] = 1
    assert state["n"] == 1

    redis.pause()
    try:
        assert state["n"] == 1
        with pytest.raises(StreamlitAPIException) as info:
            state["n"] = 2
    finally:
        redis.unpause()

    assert info.value.error_id == "server-state-unavailable"
    assert caplog.text.count("Shared state at") >= 1
    assert PASSWORD not in caplog.text


def test_a_lost_channel_reruns_the_followers_once(replicas, redis, calls):
    replicas()
    follow("S", "n")

    subprocess.run(["docker", "restart", redis.name], check=True, capture_output=True)

    assert eventually(lambda: [("S", None)] in calls, seconds=20)


@pytest.mark.parametrize(
    ("changes", "error_id"),
    [
        ({"blitnoi.serverstate.backend": "disk"}, "server-state-backend-invalid"),
        ({"blitnoi.cache.redisUrl": ""}, "cache-redis-url-missing"),
        ({"blitnoi.cache.redisUrl": "http://x"}, "cache-redis-url-invalid"),
        ({"blitnoi.cache.namespace": ""}, "cache-namespace-missing"),
        ({"blitnoi.cache.signingKey": ""}, "cache-signing-key-missing"),
        ({"blitnoi.serverstate.lockTimeout": 0}, "cache-duration-invalid"),
    ],
)
def test_wrong_options_stop_the_server(changes, error_id):
    base = {
        "blitnoi.serverstate.backend": "redis",
        "blitnoi.cache.redisUrl": "redis://127.0.0.1:1/0",
        "blitnoi.cache.namespace": "tests",
        "blitnoi.cache.signingKey": KEY,
    }
    try:
        for key, value in {**base, **changes}.items():
            _config._set_option(key, value, "test")
        with pytest.raises(StreamlitAPIException) as info:
            _server_state.configure()
    finally:
        state._reset()
        _config._reset()

    assert info.value.error_id == error_id


# Two servers, one Redis (AC-9).

SCRIPT = """
import blitnoi as bn

state = bn.ext.server_state
params = bn.query_params
# Setting, not adding: a rerun of the writer, which request_rerun() asks
# for too, sets the same value, which reruns nobody.
if params.get("set"):
    state["n"] = int(params["set"])
if params.get("rerunall"):
    bn.ext.request_rerun()
if params.get("watch") == "yes":
    bn.write(f"n={state.get('n', 0)}")
else:
    bn.write("not watching")
"""


def test_two_servers_share_state_and_reruns(redis, tmp_path, monkeypatch):
    redis.cli("FLUSHALL")
    monkeypatch.setenv(
        "STREAMLIT_BLITNOI_CACHE_REDIS_URL",
        f"redis://:{PASSWORD}@127.0.0.1:{redis.port}/0",
    )
    monkeypatch.setenv("STREAMLIT_BLITNOI_CACHE_SIGNING_KEY", KEY)
    (tmp_path / ".streamlit").mkdir()
    (tmp_path / ".streamlit" / "config.toml").write_text(
        '[blitnoi.serverstate]\nbackend = "redis"\n[blitnoi.cache]\nnamespace = "two"\n',
        encoding="utf-8",
    )
    (tmp_path / "app.py").write_text(SCRIPT, encoding="utf-8")
    ports = [free_port(), free_port()]

    def command(port):
        return [
            sys.executable, "-m", "blitnoi", "run", str(tmp_path / "app.py"),
            "--server.port", str(port), "--server.headless", "true",
        ]  # fmt: skip

    async def scenario():
        follower, page = await session(ports[1], "watch=yes")
        assert texts(page) == ["n=0"]
        writer, _ = await session(ports[0], "set=1")
        page, _ = await next_run(follower)
        assert texts(page) == ["n=1"]
        caller, _ = await session(ports[0], "rerunall=1")
        page, _ = await next_run(follower)
        assert texts(page) == ["n=1"]
        for ws in (follower, writer, caller):
            await ws.close()

    with contextlib.ExitStack() as stack:
        for port in ports:
            stack.enter_context(serve(command(port), port))
        asyncio.run(scenario())
