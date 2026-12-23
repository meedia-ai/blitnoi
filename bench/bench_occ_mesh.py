# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The cost of the 3D viewer's mesh (docs/specs/occ_viewer.md, Q5): OCCT's
meshing, then the reading of the triangulation by sub-shape in Python, and by
pythonocc-core's `TopologyTesselator` when it has one (§7.2), against
`ShapeTesselator.Compute`, which meshes the same way and reads in C++ with no
mapping to the topology.

Needs pythonocc-core, in an environment where Blitnoï is installed too:

    python bench/bench_occ_mesh.py model.step [more.step ...] [--quality 1 0.25]

Each time is the minimum of `--repeat` runs (this machine's frequency
scaling makes the others noisy). Every run cleans the shape's triangulation
first, so that each meshes from scratch.
"""

from __future__ import annotations

import argparse
import cProfile
import pstats
import time
from pathlib import Path

from OCC.Core.BRepMesh import BRepMesh_IncrementalMesh
from OCC.Core.BRepTools import breptools
from OCC.Core.Tesselator import ShapeTesselator
from OCC.Extend.DataExchange import read_step_file
from OCC.Extend.TopologyUtils import TopologyExplorer

from blitnoi.ext._occ_viewer.mesh import (
    ANGULAR_DEFLECTION,
    default_deflection,
    has_export,
    mesh_export,
    mesh_shape,
)


def best(run, repeat: int) -> float:
    times = []
    for _ in range(repeat):
        start = time.perf_counter()
        run()
        times.append(time.perf_counter() - start)
    return min(times)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("models", nargs="+", type=Path)
    parser.add_argument("--quality", nargs="+", type=float, default=[1.0])
    parser.add_argument("--repeat", type=int, default=5)
    parser.add_argument(
        "--profile", action="store_true", help="profile the Python path once"
    )
    args = parser.parse_args()

    print(
        "| Model | Faces | Edges | Vertices | Quality | Triangles | MB "
        "| OCCT meshing | Python reading | Export reading | Bytes | Total "
        "| ShapeTesselator |"
    )
    print("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for path in args.models:
        shape = read_step_file(str(path))
        topology = TopologyExplorer(shape)
        counts = (
            topology.number_of_faces(),
            topology.number_of_edges(),
            topology.number_of_vertices(),
        )
        deflection = default_deflection(shape)
        for quality in args.quality:

            def occt_meshing(
                quality: float = quality, shape=shape, deflection=deflection
            ) -> None:
                breptools.Clean(shape)
                BRepMesh_IncrementalMesh(
                    shape,
                    deflection * quality,
                    False,
                    ANGULAR_DEFLECTION * quality,
                    True,
                )

            def python_path(
                quality: float = quality, shape=shape, deflection=deflection
            ) -> None:
                mesh_shape(shape, quality, deflection=deflection)

            def tesselator(quality: float = quality, shape=shape) -> None:
                ShapeTesselator(shape).Compute(
                    compute_edges=True, mesh_quality=quality, parallel=True
                )

            meshing = best(occt_meshing, args.repeat)
            total = best(python_path, args.repeat)
            mesh = mesh_shape(shape, quality, deflection=deflection)
            to_bytes = best(mesh.to_bytes, args.repeat)
            size = len(mesh.to_bytes()) / 1e6
            tesselated = best(tesselator, args.repeat)
            exported = "n/a"
            if has_export():
                export = best(
                    lambda quality=quality, shape=shape, deflection=deflection: (
                        mesh_export(shape, quality, deflection=deflection)
                    ),
                    args.repeat,
                )
                exported = f"{(export - meshing) * 1e3:.0f} ms"
            print(
                f"| {path.name} | {counts[0]:,} | {counts[1]:,} | {counts[2]:,} | {quality:g} "
                f"| {len(mesh.indices):,} | {size:.1f} "
                f"| {meshing * 1e3:.0f} ms | {(total - meshing) * 1e3:.0f} ms "
                f"| {exported} | {to_bytes * 1e3:.0f} ms | {(total + to_bytes) * 1e3:.0f} ms "
                f"| {tesselated * 1e3:.0f} ms |"
            )
            if args.profile:
                profile = cProfile.Profile()
                profile.runcall(python_path)
                pstats.Stats(profile).sort_stats("tottime").print_stats(12)


if __name__ == "__main__":
    main()
