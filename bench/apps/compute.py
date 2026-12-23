# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A CPU-bound app: most of each run is spent in Python, not in the framework."""

import streamlit as st

st.title("Prime numbers")

LIMIT = 2_000_000
sieve = bytearray([1]) * (LIMIT + 1)
sieve[0:2] = b"\x00\x00"
for n in range(2, int(LIMIT**0.5) + 1):
    if sieve[n]:
        sieve[n * n :: n] = bytes(len(range(n * n, LIMIT + 1, n)))

st.write("Primes below", LIMIT, ":", sum(sieve))
st.caption("bench:done")
