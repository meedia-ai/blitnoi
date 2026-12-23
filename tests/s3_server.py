# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""An S3 server for the tests, in a container of its own, with one bucket.

The server is MinIO, as Chainguard builds it from its sources: MinIO
withdrew its own images from Docker Hub in 2026. Nothing of the server's
own is used but its image and its options, OPTIONS: the bucket is made with
a signed request, as any S3 store takes it, and the server is ready when it
answers that request. Another server takes another IMAGE and OPTIONS; the
checkpoint tests need one that settles concurrent conditional writes
without asking to retry, which RustFS 1.0.7 does not always do.

The CI pulls IMAGE, which it reads from this file; without the image, the
tests skip.
"""

import contextlib
import hashlib
import hmac
import shutil
import subprocess
import time
import urllib.request
import uuid
from collections.abc import Generator
from datetime import UTC, datetime

IMAGE = "cgr.dev/chainguard/minio:latest"
# The variables of the root user and of its password, the arguments, the port.
OPTIONS = ("MINIO_ROOT_USER", "MINIO_ROOT_PASSWORD", ["server", "/tmp/data"], 9000)
USER, PASSWORD, BUCKET, REGION = (
    "blitnoi",
    "blitnoi-test-secret",
    "blitnoi-test",
    "us-east-1",
)
SKIP = f"needs docker and the {IMAGE} image"


def available() -> bool:
    if shutil.which("docker") is None:
        return False
    result = subprocess.run(
        ["docker", "image", "inspect", IMAGE], capture_output=True, check=False
    )
    return result.returncode == 0


def _create_bucket(endpoint: str) -> None:
    """PUT /bucket, signed with AWS Signature Version 4."""
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    day = stamp[:8]
    empty = hashlib.sha256(b"").hexdigest()
    headers = {
        "host": endpoint.removeprefix("http://"),
        "x-amz-content-sha256": empty,
        "x-amz-date": stamp,
    }
    names = ";".join(headers)
    signed = (f"{name}:{value}" for name, value in headers.items())
    request = "\n".join(["PUT", f"/{BUCKET}", "", *signed, "", names, empty])
    scope = f"{day}/{REGION}/s3/aws4_request"
    to_sign = "\n".join(
        ["AWS4-HMAC-SHA256", stamp, scope, hashlib.sha256(request.encode()).hexdigest()]
    )
    key = f"AWS4{PASSWORD}".encode()
    for part in scope.split("/"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    signature = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    del headers["host"]
    headers["Authorization"] = (
        f"AWS4-HMAC-SHA256 Credential={USER}/{scope}, "
        f"SignedHeaders={names}, Signature={signature}"
    )
    put = urllib.request.Request(
        f"{endpoint}/{BUCKET}", data=b"", method="PUT", headers=headers
    )
    urllib.request.urlopen(put, timeout=5).close()


@contextlib.contextmanager
def running() -> Generator[str]:
    """The endpoint of a server started for the caller, with BUCKET in it."""
    user, password, arguments, port = OPTIONS
    name = f"blitnoi-test-s3-{uuid.uuid4().hex[:8]}"
    subprocess.run(
        ["docker", "run", "-d", "--rm", "--name", name, "-p", f"127.0.0.1::{port}",
         "-e", f"{user}={USER}", "-e", f"{password}={PASSWORD}", IMAGE, *arguments],
        check=True, capture_output=True,
    )  # fmt: skip
    try:
        published = subprocess.run(
            ["docker", "port", name, f"{port}/tcp"],
            check=True, capture_output=True, text=True,
        ).stdout  # fmt: skip
        endpoint = f"http://127.0.0.1:{published.split(':')[-1].strip()}"
        deadline = time.monotonic() + 60
        while True:
            try:
                _create_bucket(endpoint)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.5)
        yield endpoint
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)
