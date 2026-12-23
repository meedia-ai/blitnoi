# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""The mesh of the 3D viewer of pythonocc shapes (docs/specs/occ_viewer.md,
§4.6 and Appendix C): face i, edge i and vertex i are the sub-shapes of index
i in `TopologyExplorer` order, and the mesh lies on them."""

import numpy as np
import pytest

pytest.importorskip("OCC.Core.BRepPrimAPI")

from OCC.Core.BRep import BRep_Builder, BRep_Tool
from OCC.Core.BRepBuilderAPI import (
    BRepBuilderAPI_MakeEdge,
    BRepBuilderAPI_MakeVertex,
)
from OCC.Core.BRepExtrema import BRepExtrema_DistShapeShape
from OCC.Core.BRepPrimAPI import (
    BRepPrimAPI_MakeBox,
    BRepPrimAPI_MakeCylinder,
    BRepPrimAPI_MakeSphere,
)
from OCC.Core.gp import gp_Ax1, gp_Ax2, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec
from OCC.Core.TopLoc import TopLoc_Location
from OCC.Core.TopoDS import TopoDS_Compound
from OCC.Extend.TopologyUtils import TopologyExplorer

from blitnoi.ext._occ_viewer.mesh import (
    MAGIC,
    default_deflection,
    from_bytes,
    has_export,
    mesh,
    mesh_export,
    mesh_shape,
)


def distance(point, shape):
    vertex = BRepBuilderAPI_MakeVertex(gp_Pnt(*(float(x) for x in point))).Vertex()
    return BRepExtrema_DistShapeShape(vertex, shape).Value()


def face_triangles(mesh, index):
    first, count = mesh.face_ranges[index]
    return mesh.indices[first : first + count]


def edge_points(mesh, index):
    first, count = mesh.edge_ranges[index]
    return mesh.edge_nodes[first : first + count]


def check_against_topology(shape, mesh, tolerance):
    """Every face's triangles lie on that face, every edge's points on that
    edge, and every vertex is that vertex."""
    topology = TopologyExplorer(shape)
    faces, edges, vertices = (
        list(topology.faces()),
        list(topology.edges()),
        list(topology.vertices()),
    )
    assert len(mesh.face_ranges) == len(faces)
    assert len(mesh.edge_ranges) == len(edges)
    assert len(mesh.vertices) == len(vertices)
    assert int(mesh.face_ranges[:, 1].sum()) == len(mesh.indices)
    # A node belongs to one face, which the viewer's picking relies on
    # (Appendix C).
    owners = np.full(len(mesh.positions), -1)
    for index in range(len(faces)):
        nodes = np.unique(face_triangles(mesh, index))
        assert (owners[nodes] == -1).all(), f"face {index} shares nodes"
        owners[nodes] = index
    for index, face in enumerate(faces):
        triangles = face_triangles(mesh, index)
        for node in np.unique(triangles)[:: max(1, len(np.unique(triangles)) // 8)]:
            assert distance(mesh.positions[node], face) < tolerance, f"face {index}"
    for index, edge in enumerate(edges):
        for point in edge_points(mesh, index)[::4]:
            assert distance(point, edge) < tolerance, f"edge {index}"
    for index, vertex in enumerate(vertices):
        expected = BRep_Tool.Pnt(vertex).Coord()
        assert np.allclose(mesh.vertices[index], expected, atol=1e-4), f"vertex {index}"


def test_a_box_has_its_faces_edges_and_vertices_in_explorer_order():
    box = BRepPrimAPI_MakeBox(10, 20, 30).Shape()
    mesh = mesh_shape(box)
    assert (len(mesh.face_ranges), len(mesh.edge_ranges), len(mesh.vertices)) == (
        6,
        12,
        8,
    )
    assert all(count == 2 for count in mesh.face_ranges[:, 1])
    check_against_topology(box, mesh, 1e-5)


def test_normals_and_winding_face_out_of_a_solid_whatever_the_face_orientation():
    box = BRepPrimAPI_MakeBox(10, 20, 30).Shape()
    mesh = mesh_shape(box)
    center = np.array([5, 10, 15])
    for index in range(6):
        triangles = face_triangles(mesh, index)
        a, b, c = (mesh.positions[triangles[:, k]] for k in range(3))
        outward = (a + b + c) / 3 - center
        winding = np.cross(b - a, c - a)
        assert np.all(np.sum(winding * outward, axis=1) > 0), f"winding of face {index}"
        normals = mesh.normals[np.unique(triangles)]
        nodes = mesh.positions[np.unique(triangles)] - center
        assert np.all(np.sum(normals * nodes, axis=1) > 0), f"normals of face {index}"


def test_a_sphere_keeps_its_degenerated_edges_with_no_points():
    sphere = BRepPrimAPI_MakeSphere(10).Shape()
    mesh = mesh_shape(sphere)
    topology = TopologyExplorer(sphere)
    for index, edge in enumerate(topology.edges()):
        if BRep_Tool.Degenerated(edge):
            assert mesh.edge_ranges[index, 1] == 0
        else:
            assert mesh.edge_ranges[index, 1] > 1
    radii = np.linalg.norm(mesh.positions, axis=1)
    assert np.allclose(radii, 10, atol=1e-4)
    normals = mesh.normals / np.linalg.norm(mesh.normals, axis=1, keepdims=True)
    assert np.allclose(normals, mesh.positions / radii[:, None], atol=1e-3)


def test_a_cylinder_lies_on_its_faces_and_edges():
    cylinder = BRepPrimAPI_MakeCylinder(5, 20).Shape()
    mesh = mesh_shape(cylinder)
    check_against_topology(cylinder, mesh, default_deflection(cylinder) * 1.01)


def test_free_edges_and_vertices_are_in_the_mesh_at_their_index():
    builder = BRep_Builder()
    compound = TopoDS_Compound()
    builder.MakeCompound(compound)
    builder.Add(compound, BRepPrimAPI_MakeBox(10, 10, 10).Shape())
    builder.Add(
        compound, BRepBuilderAPI_MakeEdge(gp_Pnt(20, 0, 0), gp_Pnt(30, 5, 0)).Edge()
    )
    builder.Add(compound, BRepBuilderAPI_MakeVertex(gp_Pnt(40, 0, 0)).Vertex())
    mesh = mesh_shape(compound)
    assert (len(mesh.face_ranges), len(mesh.edge_ranges), len(mesh.vertices)) == (
        6,
        13,
        11,
    )
    check_against_topology(compound, mesh, 1e-5)
    free = TopologyExplorer(compound).edges()
    index = next(
        i for i, edge in enumerate(free) if distance((25, 2.5, 0), edge) < 1e-6
    )
    assert mesh.edge_ranges[index, 1] >= 2


def test_a_moved_shape_is_meshed_where_it_is():
    trsf = gp_Trsf()
    trsf.SetTranslation(gp_Vec(100, 0, 0))
    box = BRepPrimAPI_MakeBox(10, 10, 10).Shape().Moved(TopLoc_Location(trsf))
    mesh = mesh_shape(box)
    assert mesh.positions[:, 0].min() == pytest.approx(100)
    assert mesh.edge_nodes[:, 0].min() == pytest.approx(100)
    check_against_topology(box, mesh, 1e-4)


def test_a_mirrored_box_still_faces_out():
    trsf = gp_Trsf()
    trsf.SetMirror(gp_Ax2(gp_Pnt(50, 0, 0), gp_Dir(1, 0, 0)))
    box = BRepPrimAPI_MakeBox(10, 20, 30).Shape().Moved(TopLoc_Location(trsf))
    mesh = mesh_shape(box)
    center = np.array([95, 10, 15])
    a, b, c = (mesh.positions[mesh.indices[:, k]] for k in range(3))
    outward = (a + b + c) / 3 - center
    assert np.all(np.sum(np.cross(b - a, c - a) * outward, axis=1) > 0)
    assert np.all(np.sum(mesh.normals * (mesh.positions - center), axis=1) > 0)
    check_against_topology(box, mesh, 1e-4)


def test_a_scaled_box_keeps_unit_normals():
    trsf = gp_Trsf()
    trsf.SetScale(gp_Pnt(0, 0, 0), 3)
    box = BRepPrimAPI_MakeBox(10, 20, 30).Shape().Moved(TopLoc_Location(trsf))
    mesh = mesh_shape(box)
    assert mesh.positions.max(axis=0) == pytest.approx([30, 60, 90])
    assert np.allclose(np.linalg.norm(mesh.normals, axis=1), 1, atol=1e-6)


def test_an_unmeshed_shape_keeps_every_face_with_an_empty_range():
    box = BRepPrimAPI_MakeBox(10, 10, 10).Shape()
    mesh = mesh_shape(box, deflection=0)
    assert len(mesh.face_ranges) == 6
    assert mesh.face_ranges[:, 1].sum() == 0
    assert len(mesh.indices) == 0
    assert len(mesh.vertices) == 8


def test_the_mesh_quality_scales_the_triangles():
    coarse = mesh_shape(BRepPrimAPI_MakeSphere(10).Shape(), 2.0)
    fine = mesh_shape(BRepPrimAPI_MakeSphere(10).Shape(), 0.25)
    assert len(fine.indices) > 4 * len(coarse.indices)
    with pytest.raises(ValueError, match="greater than 0"):
        mesh_shape(BRepPrimAPI_MakeSphere(10).Shape(), 0)


def test_the_bytes_round_trip_aligned_and_identical_from_one_meshing_to_the_next():
    cylinder = BRepPrimAPI_MakeCylinder(5, 20).Shape()
    data = mesh_shape(cylinder).to_bytes()
    assert data[:4] == MAGIC
    assert (8 + int.from_bytes(data[4:8], "little")) % 4 == 0
    mesh = from_bytes(data)
    assert mesh.to_bytes() == data
    assert mesh_shape(cylinder).to_bytes() == data
    assert mesh.positions.dtype == np.dtype("<f4")
    assert mesh.indices.max() < len(mesh.positions)


def differential_models():
    yield "box", BRepPrimAPI_MakeBox(10, 20, 30).Shape()
    yield "cylinder", BRepPrimAPI_MakeCylinder(5, 10).Shape()
    yield "sphere", BRepPrimAPI_MakeSphere(7).Shape()
    yield "reversed", BRepPrimAPI_MakeBox(3, 4, 5).Shape().Reversed()
    compound = TopoDS_Compound()
    builder = BRep_Builder()
    builder.MakeCompound(compound)
    builder.Add(compound, BRepPrimAPI_MakeBox(1, 1, 1).Shape())
    builder.Add(
        compound, BRepBuilderAPI_MakeEdge(gp_Pnt(5, 0, 0), gp_Pnt(6, 1, 2)).Edge()
    )
    builder.Add(compound, BRepBuilderAPI_MakeVertex(gp_Pnt(-1, -1, -1)).Vertex())
    yield "free edge and vertex", compound
    mirror = gp_Trsf()
    mirror.SetMirror(gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(1, 0, 0)))
    yield (
        "mirrored location",
        BRepPrimAPI_MakeCylinder(2, 3).Shape().Moved(TopLoc_Location(mirror)),
    )
    moved = gp_Trsf()
    moved.SetRotation(gp_Ax1(gp_Pnt(1, 2, 3), gp_Dir(1, 1, 0)), 0.7)
    moved.SetTranslationPart(gp_Vec(10, -3, 2))
    yield (
        "rotated location",
        BRepPrimAPI_MakeSphere(4).Shape().Moved(TopLoc_Location(moved)),
    )
    scale = gp_Trsf()
    scale.SetScale(gp_Pnt(0, 0, 0), 2.5)
    yield (
        "scaled location",
        BRepPrimAPI_MakeBox(1, 2, 3).Shape().Moved(TopLoc_Location(scale)),
    )
    yield "unmeshed", BRepPrimAPI_MakeBox(1, 2, 3).Shape()


def ulps(a, b):
    return int(
        np.abs(
            a.view(np.int32).astype(np.int64) - b.view(np.int32).astype(np.int64)
        ).max(initial=0)
    )


@pytest.mark.skipif(
    not has_export(), reason="this pythonocc-core has no TopologyTesselator"
)
@pytest.mark.parametrize(
    ("name", "shape"), list(differential_models()), ids=lambda v: str(v)[:24]
)
def test_the_export_and_the_python_path_give_the_same_mesh(name, shape):
    """AC-3: the same ranges and indices, positions to one float32 ulp, and
    normals to one ulp of 1. The default deflection reads the bounding box,
    which uses the triangulation when there is one: both get the same."""
    deflection = 0.0 if name == "unmeshed" else default_deflection(shape)
    python = mesh_shape(shape, deflection=deflection)
    export = mesh_export(shape, deflection=deflection)
    for field in ("indices", "face_ranges", "edge_ranges"):
        assert np.array_equal(getattr(export, field), getattr(python, field)), field
    for field in ("positions", "edge_nodes", "vertices"):
        assert getattr(export, field).shape == getattr(python, field).shape, field
        assert ulps(getattr(export, field), getattr(python, field)) <= 1, field
    assert export.normals.shape == python.normals.shape
    assert np.abs(export.normals - python.normals).max(initial=0) <= 2.0**-23
    check_against_topology(shape, export, 1e-3 if name != "unmeshed" else 1.0)


def test_mesh_takes_the_export_when_pythonocc_has_it(monkeypatch):
    from blitnoi.ext._occ_viewer import mesh as module

    calls = []
    monkeypatch.setattr(module, "mesh_export", lambda *a, **k: calls.append("export"))
    monkeypatch.setattr(module, "mesh_shape", lambda *a, **k: calls.append("python"))
    monkeypatch.setattr(module, "has_export", lambda: True)
    mesh(BRepPrimAPI_MakeBox(1, 1, 1).Shape())
    monkeypatch.setattr(module, "has_export", lambda: False)
    mesh(BRepPrimAPI_MakeBox(1, 1, 1).Shape())
    assert calls == ["export", "python"]
