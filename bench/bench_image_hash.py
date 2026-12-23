# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Image-annotator identity hashing, excluding image conversion and transport.

Run with .venv/bin/python bench/bench_image_hash.py. Input construction is
excluded; times are medians of seven samples, peaks separate tracemalloc runs.
File reads are warm filesystem-cache reads, not disk throughput measurements.
"""

from __future__ import annotations

import gc
import statistics
import tempfile
import time
import tracemalloc
from pathlib import Path

import numpy as np
from PIL import Image

from blitnoi.ext.image_annotator import _image_hash


def measure(name, image):
    expected = _image_hash(image)
    samples = []
    for _ in range(7):
        started = time.perf_counter()
        result = _image_hash(image)
        samples.append(time.perf_counter() - started)
        assert result == expected
    gc.collect()
    tracemalloc.start()
    assert _image_hash(image) == expected
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    print(
        f"{name}: {statistics.median(samples) * 1000:.3f} ms; peak {peak / 2**20:.3f} MiB"
    )


def main():
    pixels = np.zeros((2160, 3840, 3), dtype=np.uint8)
    measure("4K NumPy", pixels)
    measure("4K NumPy reversed columns", pixels[:, ::-1])
    measure("4K PIL", Image.fromarray(pixels))
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "image.bmp"
        Image.fromarray(pixels).save(path)
        measure("4K BMP file", path)


if __name__ == "__main__":
    main()
