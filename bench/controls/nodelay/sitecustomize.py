# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Turns TCP_NODELAY on for the connections an asyncio server accepts.

asyncio does so by itself only on sockets that name TCP as their protocol
(`sock.proto == IPPROTO_TCP`). Streamlit binds its listening socket itself,
as `socket.socket(family, SOCK_STREAM)`, whose protocol is 0, and so are
those of the connections it accepts: they keep Nagle's algorithm. A second
small write then waits for the acknowledgement of the first, which a client
that has just sent a request delays by 40 ms on Linux: every HTTP answer
(headers, then body) and every run whose messages leave in two flushes.

A server that has this directory on its PYTHONPATH runs as Streamlit would
with that one line changed. The benchmarks serve it as `streamlit-nodelay`
(bench/common.py), next to Streamlit as it ships, to tell what that defect
costs from what the rest of the framework does.
"""

import socket
from asyncio import base_events


def _set_nodelay(sock: socket.socket) -> None:
    if sock.family in {socket.AF_INET, socket.AF_INET6} and (
        sock.type == socket.SOCK_STREAM
    ):
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)


base_events._set_nodelay = _set_nodelay  # type: ignore[attr-defined]
