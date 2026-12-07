"""Local server helpers shared by parity and native feature tests."""

import asyncio
import contextlib
import socket
import subprocess
import time
import urllib.request

import pytest

from blitnoi.proto.ForwardMsg_pb2 import ForwardMsg


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextlib.contextmanager
def server(
    command: list[str],
    port: int,
    health_path: str = "/_stcore/health",
    scheme: str = "http",
    env: dict[str, str] | None = None,
):
    import ssl

    process = subprocess.Popen(
        command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, env=env
    )
    # Test certificates are self-signed.
    context = ssl._create_unverified_context() if scheme == "https" else None
    try:
        deadline = time.monotonic() + 60
        while True:
            try:
                with urllib.request.urlopen(
                    f"{scheme}://127.0.0.1:{port}{health_path}",
                    timeout=1,
                    context=context,
                ):
                    pass
                break
            except OSError:
                if process.poll() is not None or time.monotonic() > deadline:
                    pytest.fail(
                        f"{command[2]} did not start:\n{process.stderr.read().decode()}"
                    )
                time.sleep(0.2)
        yield process
    finally:
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=30)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            process.stderr.close()


async def receive_run(ws, forward_msg=ForwardMsg) -> list:
    """The page once the script has finished: (delta path, delta) pairs, in
    page order, for its elements and blocks; read with Blitnoï's classes, or
    with those `forward_msg` is one of, Streamlit's for the parity tests.

    As in the browser, a delta replaces the one already at its path
    (Streamlit sometimes sends a placeholder first, depending on when its
    queue is flushed), and only the deltas of the last run stay: a run can
    be interrupted, or end early for st.rerun().
    """
    deltas = {}
    while True:
        message = forward_msg()
        message.ParseFromString(await asyncio.wait_for(ws.recv(), timeout=30))
        kind = message.WhichOneof("type")
        if kind == "new_session":
            deltas = {}
        elif kind == "delta":
            deltas[tuple(message.metadata.delta_path)] = message.delta
        elif (
            kind == "script_finished"
            and message.script_finished != forward_msg.FINISHED_EARLY_FOR_RERUN
        ):
            return sorted(deltas.items())


def multipart(parts: list) -> tuple[bytes, str]:
    """A multipart/form-data body and its content type, from (name, filename,
    content) parts; a part without a filename is a plain field."""
    boundary = "blitnoi-test-boundary"
    body = b""
    for name, filename, content in parts:
        body += f"--{boundary}\r\n".encode()
        if filename is None:
            body += f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode()
        else:
            body += (
                f'Content-Disposition: form-data; name="{name}"; '
                f'filename="{filename}"\r\nContent-Type: text/plain\r\n\r\n'
            ).encode()
        body += content + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    return body, f"multipart/form-data; boundary={boundary}"
