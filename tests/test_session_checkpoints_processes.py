"""Checkpoint ownership across actual processes and stores: abrupt death,
competing claimants, release during a claim, on the file store always and on
Redis and MinIO when Docker has their images (docs/specs/session_protocol.md,
S-21, S-25 and the acceptance criteria on two writers)."""

import os
import shutil
import subprocess
import sys
import time
import urllib.request
import uuid

import pytest
from server_utils import free_port

DRIVER = """
import json, os, sys, time, uuid
from blitnoi import _session_checkpoints as checkpoints
from blitnoi import _sessions

# Short leases, so a dead owner's lease expires within the test; both
# processes use the same values, as replicas of one deployment do.
checkpoints.LEASE_SECONDS = 3.0
checkpoints.LOCAL_LEASE_SECONDS = 2.0
url = os.environ["STORE_URL"]
if url.startswith("redis://"):
    store = _sessions._RedisStore(url, "blitnoi.sessions.storeUrl", "checkpoints", 5.0)
else:
    store = _sessions._ObjectStore(url, "blitnoi.sessions.storeUrl", "checkpoints")
_sessions._store = store
_sessions._settings = _sessions.Settings(backend="store", keys=(b"key" * 16,))
_sessions._fingerprint = "app-a"
VIEWER, TICKET, TAB, BUILD = {"sub": "alice"}, "a" * 64, "tab-a", "build-v1"
session = os.environ["SESSION"]
role = sys.argv[1]

def report(**fields):
    print(json.dumps(fields), flush=True)

if role == "owner":
    owner = checkpoints.create(session, VIEWER, TICKET, TAB, BUILD, 120)
    checkpoints.publish(owner, b"page at fence 1", 120)
    report(created=True, fence=owner.fence)
    # Hold the lease, renewing, until killed or told to release.
    while True:
        if os.path.exists(os.environ.get("RELEASE_FILE", "/nonexistent")):
            checkpoints.publish(owner, b"page at release", 120, release=True)
            report(released=True)
            try:
                checkpoints.publish(owner, b"after release", 120)
            except checkpoints.CheckpointError as error:
                report(after_release=str(error))
            break
        time.sleep(0.2)
        try:
            checkpoints.renew(owner, 120)
        except checkpoints.CheckpointError as error:
            report(renew_failed=str(error))
            break
elif role == "claimant":
    start_at = float(os.environ.get("START_AT", "0"))
    while time.time() < start_at:
        time.sleep(0.001)
    attempts = []
    deadline = time.time() + float(os.environ.get("CLAIM_FOR", "0"))
    while True:
        try:
            owner, payload = checkpoints.claim(session, VIEWER, TICKET, TAB, BUILD, 120)
            report(claimed=True, fence=owner.fence, payload=payload.decode(), attempts=attempts)
            # The new owner can publish; renewals keep working.
            checkpoints.renew(owner, 120)
            checkpoints.publish(owner, b"page at fence %d" % owner.fence, 120)
            report(published=True)
            break
        except checkpoints.CheckpointError as error:
            attempts.append(str(error))
            if time.time() >= deadline:
                report(claimed=False, attempts=attempts)
                break
            time.sleep(0.1)
"""


def _docker_image(image):
    if shutil.which("docker") is None:
        return False
    result = subprocess.run(
        ["docker", "image", "inspect", image], capture_output=True, check=False
    )
    return result.returncode == 0


@pytest.fixture(scope="module", params=["file", "redis", "s3"])
def store_url(request, tmp_path_factory):
    if request.param == "file":
        yield tmp_path_factory.mktemp("store").as_uri()
        return
    if request.param == "redis":
        if not _docker_image("redis:7-alpine"):
            pytest.skip("needs docker and the redis:7-alpine image")
        name = f"blitnoi-test-redis-{uuid.uuid4().hex[:8]}"
        port = free_port()
        subprocess.run(
            ["docker", "run", "-d", "--rm", "--name", name, "-p",
             f"127.0.0.1:{port}:6379", "redis:7-alpine"],
            check=True, capture_output=True,
        )  # fmt: skip
        try:
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                ping = subprocess.run(
                    ["docker", "exec", name, "redis-cli", "PING"],
                    capture_output=True,
                    check=False,
                )
                if ping.stdout.strip() == b"PONG":
                    break
                time.sleep(0.2)
            yield f"redis://127.0.0.1:{port}/0"
        finally:
            subprocess.run(
                ["docker", "rm", "-f", name], capture_output=True, check=False
            )
        return
    if not _docker_image("minio/minio:latest"):
        pytest.skip("needs docker and the minio/minio image")
    name = f"blitnoi-test-minio-{uuid.uuid4().hex[:8]}"
    user, password, bucket = "blitnoi", "blitnoi-test-secret", "blitnoi-test"
    subprocess.run(
        ["docker", "run", "-d", "--rm", "--name", name, "-p", "127.0.0.1::9000",
         "-e", f"MINIO_ROOT_USER={user}", "-e", f"MINIO_ROOT_PASSWORD={password}",
         "minio/minio:latest", "server", "/data"],
        check=True, capture_output=True,
    )  # fmt: skip
    try:
        port = (
            subprocess.run(
                ["docker", "port", name, "9000/tcp"],
                check=True,
                capture_output=True,
                text=True,
            )
            .stdout.split(":")[-1]
            .strip()
        )
        endpoint = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 60
        while True:
            try:
                urllib.request.urlopen(f"{endpoint}/minio/health/live", timeout=2)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.5)
        setup = (
            f"mc alias set local http://127.0.0.1:9000 {user} {password} >/dev/null"
            f" && mc mb local/{bucket} >/dev/null"
        )
        subprocess.run(
            ["docker", "exec", name, "sh", "-c", setup], check=True, capture_output=True
        )
        os.environ["AWS_ACCESS_KEY_ID"] = user
        os.environ["AWS_SECRET_ACCESS_KEY"] = password
        os.environ["AWS_REGION"] = "us-east-1"
        yield f"s3://{bucket}/checkpoints-{uuid.uuid4().hex[:6]}?endpoint={endpoint}"
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)


def _start(role, tmp_path, store_url, session, **env):
    driver = tmp_path / "driver.py"
    driver.write_text(DRIVER)
    return subprocess.Popen(
        [sys.executable, str(driver), role],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "STORE_URL": store_url, "SESSION": session, **env},
    )


def _reports(process, timeout=60):
    import json

    out, err = process.communicate(timeout=timeout)
    assert process.returncode == 0, err
    return [json.loads(line) for line in out.splitlines() if line.startswith("{")]


def _wait_for_line(process, timeout=30):
    import json

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        line = process.stdout.readline()
        if line.startswith("{"):
            return json.loads(line)
    process.kill()
    raise AssertionError(f"the owner did not report: {process.stderr.read()}")


def test_a_killed_owner_is_succeeded_only_after_its_lease(tmp_path, store_url):
    session = str(uuid.uuid4())
    owner = _start("owner", tmp_path, store_url, session)
    try:
        assert _wait_for_line(owner)["created"]
        # While the owner lives and renews, a claim is refused as busy.
        busy = _reports(_start("claimant", tmp_path, store_url, session, CLAIM_FOR="0"))
        assert busy[-1]["claimed"] is False
        assert busy[-1]["attempts"] == ["ownership_busy"]
        # Abrupt death: no release checkpoint, the head keeps the old lease.
        owner.kill()
        owner.wait(timeout=10)
        killed_at = time.time()
    finally:
        if owner.poll() is None:
            owner.kill()
    successor = _reports(
        _start("claimant", tmp_path, store_url, session, CLAIM_FOR="10"), 60
    )
    claimed = successor[0]
    assert claimed["claimed"] is True, successor
    assert claimed["fence"] == 2
    assert claimed["payload"] == "page at fence 1", "the last complete checkpoint"
    assert "ownership_busy" in claimed["attempts"], "refused until the lease expired"
    assert time.time() - killed_at >= 1.0
    assert successor[-1]["published"] is True


def test_competing_claimants_in_separate_processes_have_one_winner(tmp_path, store_url):
    session = str(uuid.uuid4())
    owner = _start("owner", tmp_path, store_url, session)
    try:
        assert _wait_for_line(owner)["created"]
        owner.kill()
        owner.wait(timeout=10)
    finally:
        if owner.poll() is None:
            owner.kill()
    time.sleep(3.5)  # past LEASE_SECONDS of the driver
    start_at = str(time.time() + 1.5)
    claimants = [
        _start(
            "claimant", tmp_path, store_url, session, START_AT=start_at, CLAIM_FOR="0"
        )
        for _ in range(4)
    ]
    results = [_reports(process)[0] for process in claimants]
    # One exchange wins. Its claimant may still refuse the session: when the
    # exchange outlasts LOCAL_LEASE_SECONDS, as an fsync can on a loaded
    # disk, `claim` raises ownership_expired, after the exchange only, rather
    # than run on a lease it no longer holds locally.
    late = [result for result in results if result["attempts"] == ["ownership_expired"]]
    winners = [result for result in results if result["claimed"]]
    assert len(winners) + len(late) == 1, results
    assert not winners or winners[0]["fence"] == 2
    losers = [
        result for result in results if not result["claimed"] and result not in late
    ]
    assert all(
        loser["attempts"] in (["ownership_conflict"], ["ownership_busy"])
        for loser in losers
    ), results


def test_a_release_hands_over_at_once_and_fences_the_releaser(tmp_path, store_url):
    session = str(uuid.uuid4())
    release = tmp_path / "release"
    owner = _start("owner", tmp_path, store_url, session, RELEASE_FILE=str(release))
    try:
        assert _wait_for_line(owner)["created"]
        claimant = _start("claimant", tmp_path, store_url, session, CLAIM_FOR="20")
        time.sleep(0.5)
        release.touch()
        owner_reports = _reports(owner, 30)
        claimed = _reports(claimant, 30)
    finally:
        if owner.poll() is None:
            owner.kill()
    assert owner_reports[-2]["released"] is True
    assert owner_reports[-1]["after_release"] == "ownership_expired"
    assert claimed[0]["claimed"] is True
    assert claimed[0]["payload"] == "page at release"
    assert claimed[0]["fence"] == 2
    assert claimed[-1]["published"] is True
