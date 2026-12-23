# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The built-in Redis backend of the shared cache
(docs/specs/speci_issue_5849.md, step 3), against Redis servers in
containers of their own; the checks of its options need none."""

import datetime
import logging
import pickle
import shutil
import subprocess
import time
import uuid

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from server_utils import free_port

import blitnoi as bn
from blitnoi import _blitnoi, _caching, _config
from blitnoi.errors import StreamlitAPIException
from blitnoi.ext.cache_storage import (
    CacheStorageContext,
    CacheStorageKeyNotFoundError,
    RedisCacheStorageManager,
)

IMAGE = "redis:7-alpine"
PASSWORD = "blitnoi-redis-test-secret"
KEY = "s" * 32


def _docker_ready():
    if shutil.which("docker") is None:
        return False
    inspect = subprocess.run(
        ["docker", "image", "inspect", IMAGE], capture_output=True, check=False
    )
    return inspect.returncode == 0


needs_redis = pytest.mark.skipif(
    not _docker_ready(), reason=f"needs docker and the {IMAGE} image"
)


class Redis:
    """A Redis server in a container of its own."""

    def __init__(self, *args, tls_dir=None, cli_args=()):
        self.name = f"blitnoi-test-redis-{uuid.uuid4().hex[:8]}"
        self.port = free_port()
        self.cli_args = list(cli_args)
        command = ["docker", "run", "-d", "--rm", "--name", self.name]
        command += ["-p", f"127.0.0.1:{self.port}:6379"]
        if tls_dir is not None:
            command += ["-v", f"{tls_dir}:/tls:ro"]
        subprocess.run(
            [*command, IMAGE, "redis-server", *args], check=True, capture_output=True
        )
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            ping = subprocess.run(
                ["docker", "exec", self.name, "redis-cli", *self.cli_args, "PING"],
                capture_output=True,
                check=False,
            )
            if ping.stdout.strip() == b"PONG":
                return
            time.sleep(0.2)
        self.stop()
        raise RuntimeError("Redis did not start")

    def cli(self, *args, data=None):
        command = ["docker", "exec", "-i", self.name, "redis-cli", *self.cli_args]
        if data is not None:
            command.append("-x")
        result = subprocess.run(
            [*command, *args], input=data, capture_output=True, check=True
        )
        return result.stdout

    def entries(self, namespace="tests"):
        keys = (
            self.cli("--scan", "--pattern", f"blitnoi:{namespace}:*").decode().split()
        )
        return [
            key for key in keys if not key.endswith((":gen", ":index", ":functions"))
        ]

    def pause(self):
        subprocess.run(["docker", "pause", self.name], check=True, capture_output=True)

    def unpause(self):
        subprocess.run(
            ["docker", "unpause", self.name], check=True, capture_output=True
        )

    def stop(self):
        subprocess.run(
            ["docker", "rm", "-f", self.name], capture_output=True, check=False
        )


@pytest.fixture(scope="module")
def redis():
    if not _docker_ready():
        pytest.skip(f"needs docker and the {IMAGE} image")
    server = Redis(
        "--requirepass", PASSWORD, cli_args=["-a", PASSWORD, "--no-auth-warning"]
    )
    yield server
    server.stop()


def url_of(redis, password=PASSWORD):
    return f"redis://:{password}@127.0.0.1:{redis.port}/0"


@pytest.fixture
def configure():
    """Configures a replica, as a server starting: each call is another one."""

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
def replica(redis, configure):
    redis.cli("FLUSHALL")

    def start(**changes):
        options = {
            "blitnoi.cache.backend": "redis",
            "blitnoi.cache.redisUrl": url_of(redis),
            "blitnoi.cache.namespace": "tests",
            "blitnoi.cache.signingKey": KEY,
            "blitnoi.cache.timeout": 1.0,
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


def test_replicas_share_entries(redis, replica):
    calls = []
    replica()
    square = counted(calls)(lambda x: x * x)

    assert square(3) == 9
    replica()
    assert square(3) == 9

    assert calls == [(3,)]
    assert len(redis.entries()) == 1


def test_namespaces_keep_apps_apart(redis, replica):
    calls = []
    replica()
    value = counted(calls)(lambda: 1)
    value()
    redis.cli("SET", "other:foo", "x")
    replica(**{"blitnoi.cache.namespace": "n2"})
    value()
    assert len(calls) == 2

    bn.cache_data.clear()

    assert redis.cli("GET", "other:foo").strip() == b"x"
    assert len(redis.entries("tests")) == 1
    assert redis.entries("n2") == []


def test_ttl_counts_on_the_server(replica):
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


def test_max_entries_keeps_the_most_recently_used(redis, replica):
    calls = []
    replica()
    echo = counted(calls, max_entries=2)(lambda x: x)
    echo(1)
    replica()
    echo(2)
    replica()
    echo(3)

    assert len(redis.entries()) == 2
    echo(3)
    echo(2)
    assert len(calls) == 3
    echo(1)
    assert len(calls) == 4


def test_the_entry_just_written_is_never_the_one_evicted(replica):
    calls = []
    replica()
    echo = counted(calls, max_entries=1)(lambda x: x)

    # Writes in a row, which may share a millisecond: each entry stays until
    # the next one is written, and is read back at once.
    for x in range(10):
        echo(x)
        echo(x)

    assert calls == [(x,) for x in range(10)]


def test_clears_reach_every_replica(replica):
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


def test_outages_never_reach_the_page(redis, replica, caplog):
    caplog.set_level(logging.INFO, logger="blitnoi._shared_cache")
    calls = []
    replica(**{"blitnoi.cache.retryInterval": 1.0, "blitnoi.cache.timeout": 0.3})
    echo = counted(calls)(lambda x: x)
    echo(2)

    redis.pause()
    try:
        started = time.monotonic()
        assert echo(1) == 1
        # One timeout, and the function's run.
        assert time.monotonic() - started < 0.3 + 0.3
        for _ in range(4):
            assert echo(1) == 1
        echo.clear()
    finally:
        redis.unpause()

    assert (
        caplog.text.count("is unavailable (TimeoutError: timed out after 0.3 s)") == 1
    )
    time.sleep(1.1)
    assert echo(3) == 3
    assert "is available again" in caplog.text
    # The clear made during the outage reached Redis on recovery.
    assert len(redis.entries()) == 1
    assert PASSWORD not in caplog.text


class Evil:
    def __init__(self, path):
        self.path = path

    def __reduce__(self):
        return (open, (self.path, "w"))


def test_tampered_entries_are_never_unpickled(redis, replica, tmp_path, caplog):
    calls = []
    replica()
    value = counted(calls)(lambda: 1)
    value()
    [key] = redis.entries()
    marker = tmp_path / "pwned"
    evil = pickle.dumps(Evil(str(marker)))
    original = redis.cli("GET", key)[:-1]

    for forged in (original[:44] + evil, evil):
        redis.cli("SET", key, data=forged)
        _caching._data_caches.forget_all()
        assert value() == 1

    assert not marker.exists()
    assert len(calls) == 3
    assert caplog.text.count("whose signature does not match") == 1


def test_a_wrong_password_starts_the_server_degraded(redis, replica, caplog):
    calls = []
    replica(**{"blitnoi.cache.redisUrl": url_of(redis, "not-the-password")})
    value = counted(calls)(lambda: 1)

    assert value() == 1

    assert "is unavailable at startup" in caplog.text
    assert "not-the-password" not in caplog.text
    assert PASSWORD not in caplog.text


def test_the_app_parameter_takes_a_redis_manager(redis, configure):
    redis.cli("FLUSHALL")
    manager = RedisCacheStorageManager(url_of(redis), "appns", signing_key=KEY)

    _caching.configure_storage(manager)
    counted([])(lambda: 1)()

    assert len(redis.entries("appns")) == 1
    assert PASSWORD not in repr(manager)


# TLS.


def test_one_reader_alone_claims_a_session_entry(redis):
    # The claim of a stored session, which two replicas
    # that read the same entry cannot both win (docs/specs/speci_issue_6602.md).
    store = _blitnoi.RedisStateStore(url_of(redis), "blitnoi:claims", 1.0)
    store.set("session:a", b"one", 60_000, "")
    assert not store.claim("session:a", b"other")
    assert store.claim("session:a", b"one")
    assert not store.claim("session:a", b"one")
    assert store.get("session:a") is None


def _certificate(subject, issuer, key, issuer_key, *, ca, host=None):
    now = datetime.datetime.now(datetime.UTC)
    builder = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, subject)]))
        .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, issuer)]))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
    )
    if ca:
        builder = builder.add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
    else:
        builder = builder.add_extension(
            x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False
        ).add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
        )
    return builder.sign(issuer_key, hashes.SHA256())


def _write(path, certificate=None, key=None):
    if certificate is not None:
        path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    else:
        path.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.TraditionalOpenSSL,
                serialization.NoEncryption(),
            )
        )
    path.chmod(0o644)


@pytest.fixture(scope="module")
def tls_redis(tmp_path_factory):
    if not _docker_ready():
        pytest.skip(f"needs docker and the {IMAGE} image")
    folder = tmp_path_factory.mktemp("tls")
    folder.chmod(0o755)
    ca_key, other_key, server_key = (
        ec.generate_private_key(ec.SECP256R1()) for _ in range(3)
    )
    ca = _certificate("Blitnoï test CA", "Blitnoï test CA", ca_key, ca_key, ca=True)
    other = _certificate("Another CA", "Another CA", other_key, other_key, ca=True)
    server = _certificate(
        "localhost", "Blitnoï test CA", server_key, ca_key, ca=False, host="localhost"
    )
    _write(folder / "ca.pem", ca)
    _write(folder / "other.pem", other)
    _write(folder / "server.pem", server)
    _write(folder / "server.key", key=server_key)
    redis = Redis(
        "--port",
        "0",
        "--tls-port",
        "6379",
        "--tls-cert-file",
        "/tls/server.pem",
        "--tls-key-file",
        "/tls/server.key",
        "--tls-ca-cert-file",
        "/tls/ca.pem",
        "--tls-auth-clients",
        "no",
        tls_dir=folder,
        cli_args=[
            "--tls",
            "--cacert",
            "/tls/ca.pem",
            "--sni",
            "localhost",
            "-h",
            "localhost",
        ],
    )
    yield redis, folder
    redis.stop()


def tls_options(redis, host, ca):
    return {
        "blitnoi.cache.backend": "redis",
        "blitnoi.cache.redisUrl": f"rediss://{host}:{redis.port}/0",
        "blitnoi.cache.redisCaFile": str(ca),
        "blitnoi.cache.namespace": "tls",
        "blitnoi.cache.signingKey": KEY,
        "blitnoi.cache.timeout": 1.0,
    }


def test_tls_with_the_right_authority(tls_redis, configure, caplog):
    redis, folder = tls_redis
    calls = []
    configure(**tls_options(redis, "localhost", folder / "ca.pem"))
    value = counted(calls)(lambda: 1)
    value()
    configure(**tls_options(redis, "localhost", folder / "ca.pem"))
    value()

    assert calls == [()]
    assert "unavailable" not in caplog.text


@pytest.mark.parametrize(
    ("host", "authority"), [("localhost", "other.pem"), ("127.0.0.1", "ca.pem")]
)
def test_tls_refuses_other_authorities_and_hosts(
    tls_redis, configure, caplog, host, authority
):
    redis, folder = tls_redis
    configure(**tls_options(redis, host, folder / authority))

    assert counted([])(lambda: 1)() == 1

    assert "is unavailable at startup" in caplog.text
    assert "certificate" in caplog.text.lower()


# The options, which need no server.


@pytest.mark.parametrize(
    ("options", "error_id"),
    [
        ({"blitnoi.cache.redisUrl": ""}, "cache-redis-url-missing"),
        (
            {"blitnoi.cache.redisUrl": "http://cache.internal"},
            "cache-redis-url-invalid",
        ),
        (
            {"blitnoi.cache.redisUrl": "rediss://cache.internal/#insecure"},
            "cache-redis-url-invalid",
        ),
        (
            {"blitnoi.cache.redisCaFile": "/no/such/ca.pem"},
            "cache-redis-ca-file-invalid",
        ),
        ({"blitnoi.cache.timeout": 0}, "cache-duration-invalid"),
        ({"blitnoi.cache.backend": "objectstore"}, "cache-object-store-url-missing"),
    ],
)
def test_wrong_redis_options_stop_the_server(configure, options, error_id):
    base = {
        "blitnoi.cache.backend": "redis",
        "blitnoi.cache.redisUrl": "redis://127.0.0.1:1/0",
        "blitnoi.cache.namespace": "tests",
        "blitnoi.cache.signingKey": KEY,
    }
    with pytest.raises(StreamlitAPIException) as info:
        configure(**{**base, **options})

    assert info.value.error_id == error_id
    assert "127.0.0.1:1" not in str(info.value) or error_id != "cache-redis-url-invalid"


def test_passwords_in_the_clear_are_warned_about(caplog):
    RedisCacheStorageManager(
        "redis://:hunter2@cache.example.com:6379/0", "tests", signing_key=KEY
    )

    assert "sends a password to cache.example.com:6379 without TLS" in caplog.text
    assert "hunter2" not in caplog.text


def test_the_redis_url_cannot_be_a_flag():
    with pytest.raises(SystemExit):
        _config.options_from_command_line(["--blitnoi.cache.redisUrl=redis://x"])


def test_clearing_the_namespace_counts_the_entries(redis, replica):
    replica()
    counted([])(lambda x: x)(1)
    counted([])(lambda x: x)(2)

    assert _caching._shared_manager.shared.clear_namespace() == 2
    assert redis.entries() == []


def test_localized_clear_on_fresh_replica(replica, monkeypatch):
    from cache_cases import check_localized_clear

    check_localized_clear(replica, monkeypatch)
