# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Cost of the lazy dataframe content revision and of a sorted chunk.

Run with: .venv/bin/python bench/bench_lazy_revision.py [--output FILE]
The revision scan hashes every buffer of the table (docs/specs/
session_protocol.md, S-30); the HTTP resolver runs it before and after each
chunk. Sorting measures Arrow allocations with its allocator and Python
allocations with tracemalloc, apart from timing.
"""

from __future__ import annotations

import argparse
import json
import platform
import statistics
import time
import tracemalloc
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa

from blitnoi._lazy_dataframe import InMemoryDataframeSource, SortSpec


def table(rows: int, kind: str, rng: np.random.Generator) -> pa.Table:
    if kind == "numeric-8":
        frame = pd.DataFrame({f"c{i}": rng.random(rows) for i in range(8)})
    elif kind == "mixed-8":
        frame = pd.DataFrame(
            {
                **{f"n{i}": rng.integers(0, 1_000_000, rows) for i in range(4)},
                **{
                    f"s{i}": rng.choice(["alpha", "beta", "gamma", "delta"], rows)
                    for i in range(2)
                },
                "text": [f"row {i} of the table" for i in range(rows)],
                "when": pd.date_range("2026-01-01", periods=rows, freq="s"),
            }
        )
    elif kind == "nested":
        values = rng.integers(0, 1000, rows)
        return pa.table(
            {
                "n": values,
                "items": pa.array([[int(v), int(v) + 1] for v in values]),
                "record": pa.array([{"value": int(v)} for v in values]),
                "label": pa.array([str(v % 97) for v in values]).dictionary_encode(),
            }
        )
    else:
        raise ValueError(kind)
    return pa.Table.from_pandas(frame)


def timed(function, repeat: int) -> dict[str, float]:
    samples = []
    for _ in range(repeat):
        start = time.perf_counter()
        function()
        samples.append((time.perf_counter() - start) * 1000)
    return {
        "median_ms": round(statistics.median(samples), 3),
        "max_ms": round(max(samples), 3),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output")
    parser.add_argument("--repeat", type=int, default=5)
    args = parser.parse_args()
    rng = np.random.default_rng(42)
    results = []
    for kind in ("numeric-8", "mixed-8", "nested"):
        for rows in (10_000, 100_000, 1_000_000):
            if kind == "nested" and rows > 100_000:
                continue
            data = table(rows, kind, rng)
            source = InMemoryDataframeSource(data)
            revision = timed(source.revision, args.repeat)
            sort = SortSpec(data.column_names[0], descending=True)
            verified = source.revision()
            before = pa.total_allocated_bytes()
            tracemalloc.start()
            source._sorted_cache = None
            start = time.perf_counter()
            # The revision-bound sorting path of the HTTP resolver.
            source.load_rows_at(verified, 0, 1000, sort)
            first_sort_ms = (time.perf_counter() - start) * 1000
            _, python_peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            arrow_bytes = pa.total_allocated_bytes() - before
            cached = timed(
                lambda source=source, sort=sort, verified=verified: source.load_rows_at(
                    verified, 5000, 1000, sort
                ),
                args.repeat,
            )
            verified = source.revision()
            at_revision = timed(
                lambda source=source, sort=sort, verified=verified: source.load_rows_at(
                    verified, 5000, 1000, sort
                ),
                args.repeat,
            )
            chunk = timed(
                lambda source=source: source.load_rows(5000, 1000), args.repeat
            )
            results.append(
                {
                    "kind": kind,
                    "rows": rows,
                    "table_bytes": data.nbytes,
                    "revision": revision,
                    "first_sort_ms": round(first_sort_ms, 3),
                    "sort_arrow_bytes": arrow_bytes,
                    "sort_python_peak_bytes": python_peak,
                    "sorted_chunk": cached,
                    "sorted_chunk_at_verified_revision": at_revision,
                    "chunk": chunk,
                }
            )
            print(
                f"{kind:>10} {rows:>9} rows {data.nbytes / 1e6:8.1f} MB: "
                f"revision {revision['median_ms']:8.2f} ms, first sort "
                f"{first_sort_ms:8.2f} ms (+{arrow_bytes / 1e6:.1f} MB Arrow), "
                f"sorted chunk {cached['median_ms']:.3f} ms "
                f"({at_revision['median_ms']:.3f} ms verified), chunk {chunk['median_ms']:.3f} ms"
            )
    report = {
        "python": platform.python_version(),
        "pyarrow": pa.__version__,
        "machine": platform.machine(),
        "results": results,
    }
    if args.output:
        with Path(args.output).open("w", encoding="utf-8") as output:
            json.dump(report, output, indent=1)


if __name__ == "__main__":
    main()
