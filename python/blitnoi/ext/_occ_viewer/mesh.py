# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The mesh of a pythonocc shape that keeps its topology
(docs/specs/occ_viewer.md, §4.6 and Appendix C).

Face i, edge i and vertex i of the mesh are the sub-shapes of index i in
`TopExp::MapShapes` order, which is `TopologyExplorer`'s: a face with no
triangles keeps its place with an empty range, and a free edge, which no
face bounds, is in the mesh too. The viewer finds what was clicked from a
triangle or a segment by a search in the ranges, with no object per face.

`mesh()` takes pythonocc-core's own export, `TopologyTesselator` (§7.2), when
the release has it, and the Python path, `mesh_shape()`, otherwise. Both mesh
as `ShapeTesselator` does and read the same triangulation by the same rules:
they give the same arrays (AC-3). The Python path reads each face's
triangulation into NumPy in one call per array, so that the loop in Python is
per face and per edge, not per node.

The module imports pythonocc: it is imported on the viewer's first call only
(C-3). pythonocc's `MapNodeArray()` and its siblings return a handle that owns the
array `Array1()` refers to: the handle is kept in a variable while the array
is read, or the read is from freed memory.
"""

from __future__ import annotations

import json
import struct
from dataclasses import dataclass

import numpy as np
from OCC.Core.Bnd import Bnd_Box
from OCC.Core.BRep import BRep_Tool
from OCC.Core.BRepAdaptor import BRepAdaptor_Curve
from OCC.Core.BRepBndLib import brepbndlib
from OCC.Core.BRepLib import BRepLib_ToolTriangulatedShape
from OCC.Core.BRepMesh import BRepMesh_IncrementalMesh
from OCC.Core.BRepTools import breptools
from OCC.Core.GCPnts import GCPnts_QuasiUniformDeflection
from OCC.Core.Poly import Poly_Triangulation
from OCC.Core.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_REVERSED, TopAbs_VERTEX
from OCC.Core.TopExp import topexp
from OCC.Core.TopLoc import TopLoc_Location
from OCC.Core.TopoDS import TopoDS_Edge, TopoDS_Shape, topods
from OCC.Core.TopTools import (
    TopTools_IndexedDataMapOfShapeListOfShape,
    TopTools_IndexedMapOfShape,
)

MAGIC = b"OCV1"
# The share of the bounding box's largest side that the deflection is by
# default, as in `ShapeTesselator::ComputeDefaultDeviation`.
DEFAULT_DEFLECTION_RATIO = 2e-2
# The angular deflection at a mesh quality of 1, as `ShapeTesselator` gives.
ANGULAR_DEFLECTION = 0.5


@dataclass(frozen=True)
class Mesh:
    """A shape's triangles, edges and vertices, indexed by sub-shape."""

    positions: np.ndarray  # float32 (N, 3)
    normals: np.ndarray  # float32 (N, 3)
    indices: np.ndarray  # uint32 (T, 3)
    face_ranges: np.ndarray  # uint32 (F, 2): first triangle, count
    edge_nodes: np.ndarray  # float32 (M, 3)
    edge_ranges: np.ndarray  # uint32 (E, 2): first node, count
    vertices: np.ndarray  # float32 (V, 3)

    def bbox(self) -> list[float]:
        """The box around every point of the mesh, or zeros when it has
        none."""
        points = [
            array
            for array in (self.positions, self.edge_nodes, self.vertices)
            if len(array)
        ]
        if not points:
            return [0.0] * 6
        stacked = np.concatenate(points)
        return [float(value) for value in (*stacked.min(axis=0), *stacked.max(axis=0))]

    def to_bytes(self) -> bytes:
        """The format of Appendix C: a magic, a JSON header, then the arrays,
        little-endian and aligned to 4 bytes."""
        header = json.dumps(
            {
                "bbox": self.bbox(),
                "edge_nodes": len(self.edge_nodes),
                "edges": len(self.edge_ranges),
                "faces": len(self.face_ranges),
                "nodes": len(self.positions),
                "triangles": len(self.indices),
                "vertices": len(self.vertices),
            },
            separators=(",", ":"),
            sort_keys=True,
        ).encode()
        header += b" " * (-(len(MAGIC) + 4 + len(header)) % 4)
        parts = [MAGIC, struct.pack("<I", len(header)), header]
        parts.extend(
            np.ascontiguousarray(array, dtype=array.dtype.newbyteorder("<")).tobytes()
            for array in (
                self.positions,
                self.normals,
                self.indices,
                self.face_ranges,
                self.edge_nodes,
                self.edge_ranges,
                self.vertices,
            )
        )
        return b"".join(parts)


def from_bytes(data: bytes) -> Mesh:
    """Reads back what `Mesh.to_bytes` wrote."""
    if data[:4] != MAGIC:
        raise ValueError("not a mesh of the 3D viewer")
    (length,) = struct.unpack_from("<I", data, 4)
    header = json.loads(data[8 : 8 + length])
    offset = 8 + length

    def take(dtype: str, rows: int, columns: int) -> np.ndarray:
        nonlocal offset
        array = np.frombuffer(data, dtype=dtype, count=rows * columns, offset=offset)
        offset += array.nbytes
        return array.reshape(rows, columns)

    return Mesh(
        positions=take("<f4", header["nodes"], 3),
        normals=take("<f4", header["nodes"], 3),
        indices=take("<u4", header["triangles"], 3),
        face_ranges=take("<u4", header["faces"], 2),
        edge_nodes=take("<f4", header["edge_nodes"], 3),
        edge_ranges=take("<u4", header["edges"], 2),
        vertices=take("<f4", header["vertices"], 3),
    )


def default_deflection(shape: TopoDS_Shape) -> float:
    """2% of the largest side of the shape's bounding box, or 0 for an
    empty shape, as `ShapeTesselator` takes."""
    box = Bnd_Box()
    brepbndlib.Add(shape, box)
    if box.IsVoid():
        return 0.0
    xmin, ymin, zmin, xmax, ymax, zmax = box.Get()
    size: float = max(xmax - xmin, ymax - ymin, zmax - zmin)
    return size * DEFAULT_DEFLECTION_RATIO


def _array(handle: object) -> np.ndarray:
    """The NumPy copy of a pythonocc array handle's values; the caller keeps
    the handle alive for the call."""
    values: np.ndarray = handle.Array1().to_numpy_array()  # type: ignore[attr-defined]  # ty: ignore[missing-attribute]
    return values


@dataclass(frozen=True)
class _Transform:
    """Where a location puts points and normals."""

    linear: np.ndarray  # 3×3, with the scale
    translation: np.ndarray
    # The rotation alone, for normals: `gp_Trsf` scales uniformly, so the
    # linear part divided by the scale's magnitude keeps them unit vectors.
    rotation: np.ndarray
    # A mirror turns triangles inside out: their winding is swapped back.
    mirrored: bool

    def place(self, points: np.ndarray) -> np.ndarray:
        placed: np.ndarray = points @ self.linear.T + self.translation
        return placed


class _Transforms:
    """The transforms of the locations met so far. The faces of one part
    share its location, and an assembly's parts are many: each is read from
    OCCT once. `TopLoc_Location` is not hashable in Python, so its
    `HashCode` picks a bucket, and `IsEqual` the location in it."""

    def __init__(self) -> None:
        self._seen: dict[int, list[tuple[TopLoc_Location, _Transform]]] = {}

    def get(self, location: TopLoc_Location) -> _Transform | None:
        """The transform of `location`, or None for the identity."""
        if location.IsIdentity():
            return None
        bucket = self._seen.setdefault(location.HashCode(), [])
        for known, transform in bucket:
            if known.IsEqual(location):
                return transform
        trsf = location.Transformation()
        matrix = np.array(
            [[trsf.Value(row, column) for column in range(1, 5)] for row in range(1, 4)]
        )
        transform = _Transform(
            linear=matrix[:, :3],
            translation=matrix[:, 3],
            rotation=matrix[:, :3] / abs(trsf.ScaleFactor()),
            mirrored=trsf.IsNegative(),
        )
        bucket.append((location, transform))
        return transform


def has_export() -> bool:
    """Whether this pythonocc-core exports the mesh itself (§7.2)."""
    from OCC.Core import Tesselator  # noqa: PLC0415

    return hasattr(Tesselator, "TopologyTesselator")


def mesh(
    shape: TopoDS_Shape,
    mesh_quality: float = 1.0,
    *,
    deflection: float | None = None,
    parallel: bool = True,
) -> Mesh:
    """The mesh of `shape`, from pythonocc-core's export when it has one,
    else from the Python path."""
    if has_export():
        return mesh_export(
            shape, mesh_quality, deflection=deflection, parallel=parallel
        )
    return mesh_shape(shape, mesh_quality, deflection=deflection, parallel=parallel)


def mesh_export(
    shape: TopoDS_Shape,
    mesh_quality: float = 1.0,
    *,
    deflection: float | None = None,
    parallel: bool = True,
) -> Mesh:
    """The mesh of `shape` from `TopologyTesselator`, which releases the GIL
    while it meshes."""
    from OCC.Core.Tesselator import TopologyTesselator  # noqa: PLC0415

    if mesh_quality <= 0:
        raise ValueError("the mesh quality must be greater than 0")
    tesselator = TopologyTesselator(shape)
    if deflection is not None:
        tesselator.SetDeviation(deflection)
    tesselator.Compute(mesh_quality=mesh_quality, parallel=parallel)
    return Mesh(
        positions=tesselator.Positions(),
        normals=tesselator.Normals(),
        indices=tesselator.TriangleIndices(),
        face_ranges=tesselator.FaceRanges(),
        edge_nodes=tesselator.EdgePositions(),
        edge_ranges=tesselator.EdgeRanges(),
        vertices=tesselator.VertexPositions(),
    )


def mesh_shape(
    shape: TopoDS_Shape,
    mesh_quality: float = 1.0,
    *,
    deflection: float | None = None,
    parallel: bool = True,
) -> Mesh:
    """Meshes `shape` as `ShapeTesselator.Compute` does, and returns the mesh
    indexed by sub-shape.

    The triangulation is stored on the shape, as OCCT's meshing always does:
    a shape meshed twice with the same parameters is not meshed again by a
    later call to `ShapeTesselator`.
    """
    if mesh_quality <= 0:
        raise ValueError("the mesh quality must be greater than 0")
    if deflection is None:
        deflection = default_deflection(shape)
    linear = deflection * mesh_quality
    if linear > 0:
        breptools.Clean(shape)
        BRepMesh_IncrementalMesh(
            shape, linear, False, ANGULAR_DEFLECTION * mesh_quality, parallel
        )

    faces = TopTools_IndexedMapOfShape()
    topexp.MapShapes(shape, TopAbs_FACE, faces)
    positions: list[np.ndarray] = []
    normals: list[np.ndarray] = []
    indices: list[np.ndarray] = []
    face_ranges: list[tuple[int, int]] = []
    # Each meshed face's nodes in place, its triangulation and its location,
    # by face index, for the edges on it.
    placed: dict[int, tuple[np.ndarray, Poly_Triangulation, TopLoc_Location]] = {}
    transforms = _Transforms()
    nodes_so_far = triangles_so_far = 0
    for index in range(1, faces.Extent() + 1):
        face = topods.Face(faces.FindKey(index))
        location = TopLoc_Location()
        triangulation = BRep_Tool.Triangulation(face, location)
        if triangulation is None or triangulation.NbTriangles() == 0:
            face_ranges.append((triangles_so_far, 0))
            continue
        if not triangulation.HasNormals():
            BRepLib_ToolTriangulatedShape.ComputeNormals(face, triangulation)
        node_handle = triangulation.MapNodeArray()
        normal_handle = triangulation.MapNormalArray()
        triangle_handle = triangulation.MapTriangleArray()
        transform = transforms.get(location)
        nodes = _array(node_handle)
        face_normals = _array(normal_handle).reshape(-1, 3).astype(np.float64)
        triangles = _array(triangle_handle) - 1
        inside_out = False
        if transform is not None:
            nodes = transform.place(nodes)
            face_normals = face_normals @ transform.rotation.T  # noqa: PLR6104 (ndarray has no in-place @)
            inside_out = transform.mirrored
        if face.Orientation() == TopAbs_REVERSED:
            face_normals = -face_normals
            inside_out = not inside_out
        if inside_out:
            triangles = triangles[:, [0, 2, 1]]
        placed[index] = (nodes, triangulation, location)
        positions.append(nodes)
        normals.append(face_normals)
        indices.append(triangles + nodes_so_far)
        face_ranges.append((triangles_so_far, len(triangles)))
        nodes_so_far += len(nodes)
        triangles_so_far += len(triangles)

    edges = TopTools_IndexedMapOfShape()
    topexp.MapShapes(shape, TopAbs_EDGE, edges)
    edge_faces = TopTools_IndexedDataMapOfShapeListOfShape()
    topexp.MapShapesAndAncestors(shape, TopAbs_EDGE, TopAbs_FACE, edge_faces)
    edge_nodes: list[np.ndarray] = []
    edge_ranges: list[tuple[int, int]] = []
    edge_nodes_so_far = 0
    for index in range(1, edges.Extent() + 1):
        edge = topods.Edge(edges.FindKey(index))
        points = _edge_points(edge, edge_faces, faces, placed, transforms, linear)
        edge_ranges.append((edge_nodes_so_far, len(points)))
        if len(points):
            edge_nodes.append(points)
            edge_nodes_so_far += len(points)

    vertices = TopTools_IndexedMapOfShape()
    topexp.MapShapes(shape, TopAbs_VERTEX, vertices)
    vertex_points = np.array(
        [
            BRep_Tool.Pnt(topods.Vertex(vertices.FindKey(index))).Coord()
            for index in range(1, vertices.Extent() + 1)
        ],
        dtype=np.float64,
    ).reshape(-1, 3)

    def stack(arrays: list[np.ndarray], columns: int, dtype: type) -> np.ndarray:
        if not arrays:
            return np.zeros((0, columns), dtype=dtype)
        return np.concatenate(arrays).astype(dtype, copy=False)

    return Mesh(
        positions=stack(positions, 3, np.float32),
        normals=stack(normals, 3, np.float32),
        indices=stack(indices, 3, np.uint32),
        face_ranges=np.array(face_ranges, dtype=np.uint32).reshape(-1, 2),
        edge_nodes=stack(edge_nodes, 3, np.float32),
        edge_ranges=np.array(edge_ranges, dtype=np.uint32).reshape(-1, 2),
        vertices=vertex_points.astype(np.float32),
    )


def _edge_points(
    edge: TopoDS_Edge,
    edge_faces: TopTools_IndexedDataMapOfShapeListOfShape,
    faces: TopTools_IndexedMapOfShape,
    placed: dict[int, tuple[np.ndarray, Poly_Triangulation, TopLoc_Location]],
    transforms: _Transforms,
    deflection: float,
) -> np.ndarray:
    """An edge's polyline: its 3D polygon, else its polygon on the first
    meshed face it bounds, else its curve discretized with the faces'
    deflection. A degenerated edge, such as a sphere's pole, has no points."""
    if BRep_Tool.Degenerated(edge):
        return np.zeros((0, 3))
    location = TopLoc_Location()
    polygon = BRep_Tool.Polygon3D(edge, location)
    if polygon is not None:
        handle = polygon.Nodes()
        points = handle.to_numpy_array()
        transform = transforms.get(location)
        return points if transform is None else transform.place(points)
    if edge_faces.Contains(edge):
        for face in edge_faces.FindFromKey(edge):
            meshed = placed.get(faces.FindIndex(face))
            if meshed is None:
                continue
            nodes, triangulation, location = meshed
            on_triangulation = BRep_Tool.PolygonOnTriangulation(
                edge, triangulation, location
            )
            if on_triangulation is None:
                continue
            handle = on_triangulation.Nodes()
            edge_nodes: np.ndarray = nodes[handle.to_numpy_array() - 1]
            return edge_nodes
    if deflection <= 0:
        return np.zeros((0, 3))
    sampler = GCPnts_QuasiUniformDeflection(BRepAdaptor_Curve(edge), deflection)
    if not sampler.IsDone():
        return np.zeros((0, 3))
    return np.array(
        [sampler.Value(index).Coord() for index in range(1, sampler.NbPoints() + 1)]
    )
