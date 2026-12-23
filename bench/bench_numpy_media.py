# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""In-process st.audio and st.image encoding time and peak traced allocations.

Run PYTHONPATH=python python bench/bench_numpy_media.py on both revisions.
Intercept registration to check the payload and exclude storage and transport.
"""

import gc
import hashlib
import statistics
import time
import tracemalloc
from unittest.mock import patch

import numpy as np

import blitnoi as bn
from blitnoi import _media


def measure(name, command, data, **options):
    payload = b""

    def capture(encoded, mimetype, coordinates):
        nonlocal payload
        payload = encoded
        return ""

    with patch.object(_media, "add_media", capture):
        command(data, **options)
        expected = hashlib.sha256(payload).hexdigest()
        samples = []
        for _ in range(7):
            payload = b""
            start = time.perf_counter()
            command(data, **options)
            samples.append(time.perf_counter() - start)
            assert hashlib.sha256(payload).hexdigest() == expected
        payload = b""
        gc.collect()
        tracemalloc.start()
        try:
            command(data, **options)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
    assert hashlib.sha256(payload).hexdigest() == expected
    print(
        f"{name}: {statistics.median(samples) * 1000:.3f} ms, {peak / 2**20:.3f} MiB, {expected[:16]}",
        flush=True,
    )


def main():
    rate = 48_000
    rng = np.random.default_rng(683)
    measure(
        "10 ms mono float64",
        bn.audio,
        rng.standard_normal(rate // 100),
        sample_rate=rate,
    )
    measure(
        "1 min mono int16",
        bn.audio,
        rng.integers(-32768, 32768, rate * 60, dtype=np.int16),
        sample_rate=rate,
    )
    stereo = rng.standard_normal((2, rate * 60), dtype=np.float32)
    measure("1 min stereo float32", bn.audio, stereo, sample_rate=rate)
    measure(
        "30 sec stereo float32, strided", bn.audio, stereo[:, ::2], sample_rate=rate
    )
    pixels = rng.integers(0, 256, (1080, 1920, 4), dtype=np.uint8)
    measure("1080p RGBA to 640px PNG", bn.image, pixels, width=640)
    measure(
        "1080p BGR to 640px JPEG", bn.image, pixels[:, :, :3], width=640, channels="BGR"
    )


if __name__ == "__main__":
    main()
