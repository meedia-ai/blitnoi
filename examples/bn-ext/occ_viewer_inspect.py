# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""Inspecting an assembly in 3D, by clicking its faces, edges and vertices
(Blitnoï extension, docs/specs/occ_viewer.md).

    conda install -c conda-forge pythonocc-core
    uv run blitnoi run examples/bn-ext/occ_viewer_inspect.py

`bn.ext.occ_viewer` takes pythonocc shapes: one, a list of shapes and
`bn.ext.OccShape`, or the dict `read_step_file_with_names_colors` returns.
Each part shows in its color, and hovering an item names its part. A click
selects a face, an edge or a vertex, Shift + click adds one, Esc clears; the
app gets each item's id, `item.resolve()` turns it into the `TopoDS_Face`,
`TopoDS_Edge` or `TopoDS_Vertex`, and the select event gives the point
clicked and the face's normal there.

A STEP file can be uploaded; without one, the app builds a small assembly.
"""

import tempfile
from pathlib import Path

import pandas as pd
from OCC.Core.BRep import BRep_Tool
from OCC.Core.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCC.Core.BRepGProp import brepgprop
from OCC.Core.BRepPrimAPI import (
    BRepPrimAPI_MakeBox,
    BRepPrimAPI_MakeCylinder,
)
from OCC.Core.gp import gp_Ax2, gp_Dir, gp_Pnt
from OCC.Core.GProp import GProp_GProps
from OCC.Extend.DataExchange import read_step_file_with_names_colors

import blitnoi as bn

bn.set_page_config(page_title="Inspect an assembly", layout="wide")


@bn.cache_resource
def demo_assembly() -> list:
    """A bracket on a base plate, held by two pins: shapes kept across reruns,
    so that the viewer meshes them once."""
    plate = BRepPrimAPI_MakeBox(gp_Pnt(-40, -25, -8), 80, 50, 8).Shape()
    bracket = BRepPrimAPI_MakeBox(gp_Pnt(-20, -6, 0), 40, 12, 30).Shape()
    for x in (-12, 12):
        hole = BRepPrimAPI_MakeCylinder(
            gp_Ax2(gp_Pnt(x, 0, -10), gp_Dir(0, 0, 1)), 3, 50
        ).Shape()
        bracket = BRepAlgoAPI_Cut(bracket, hole).Shape()
        plate = BRepAlgoAPI_Cut(plate, hole).Shape()
    pins = [
        BRepPrimAPI_MakeCylinder(
            gp_Ax2(gp_Pnt(x, 0, -12), gp_Dir(0, 0, 1)), 2.9, 46
        ).Shape()
        for x in (-12, 12)
    ]
    return [
        bn.ext.OccShape(plate, name="Base plate", color=(0.55, 0.6, 0.68)),
        bn.ext.OccShape(bracket, name="Bracket", color="#d08a3c"),
        *(
            bn.ext.OccShape(pin, name=f"Pin {n}", color="#8a8f99")
            for n, pin in enumerate(pins, 1)
        ),
    ]


@bn.cache_resource
def uploaded_assembly(data: bytes) -> dict:
    """The parts of a STEP file, with their names and colors."""
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "model.step"
        path.write_bytes(data)
        return read_step_file_with_names_colors(str(path))


def measure(item) -> str:
    """What the item is, read from the sub-shape itself."""
    sub_shape = item.resolve()
    props = GProp_GProps()
    if item.kind == "face":
        brepgprop.SurfaceProperties(sub_shape, props)
        return f"area {props.Mass():.1f} mm²"
    if item.kind == "edge":
        brepgprop.LinearProperties(sub_shape, props)
        return f"length {props.Mass():.1f} mm"
    x, y, z = BRep_Tool.Pnt(sub_shape).Coord()
    return f"at ({x:.1f}, {y:.1f}, {z:.1f})"


bn.title("Inspect an assembly")
upload = bn.file_uploader("A STEP file", type=["step", "stp"])
shapes = uploaded_assembly(upload.getvalue()) if upload else demo_assembly()

view, details = bn.columns([3, 2])
with details:
    kinds = bn.segmented_control(
        "Pick",
        ["face", "edge", "vertex"],
        selection_mode="multi",
        default=["face", "edge"],
    )
    quality = bn.select_slider(
        "Mesh", options=[2.0, 1.0, 0.5], value=1.0, format_func=lambda q: f"× {q:g}"
    )
    shown = bn.pills(
        "Show",
        ["trihedron", "grid", "shadows"],
        selection_mode="multi",
        default=["trihedron", "grid", "shadows"],
    )
with view:
    selection = bn.ext.occ_viewer(
        "Assembly",
        shapes,
        selectable=kinds or ["face"],
        mesh_quality=quality,
        show_trihedron="trihedron" in shown,
        show_grid="grid" in shown,
        show_shadows="shadows" in shown,
        key="assembly",
        height=560,
        help="Click to select, Shift or Ctrl + click to add or remove, Esc to clear.",
    )

with details:
    event = selection.event
    if event and event.item:
        where = ", ".join(f"{c:.1f}" for c in event.point) if event.point else "?"
        normal = (
            f", normal ({', '.join(f'{c:.2f}' for c in event.normal)})"
            if event.normal
            else ""
        )
        bn.caption(
            f"{event.action}: {event.item.kind} {event.item.index} at ({where}){normal}"
        )
    bn.subheader(f"{len(selection.items)} selected")
    if selection.items:
        bn.dataframe(
            pd.DataFrame(
                [
                    {
                        "Part": item.name or f"shape {item.shape}",
                        "Kind": item.kind,
                        "Index": item.index,
                        "Measure": measure(item),
                    }
                    for item in selection.items
                ]
            ),
            hide_index=True,
        )
        faces = selection.faces()
        if len(faces) > 1:
            total = 0.0
            for face in faces:
                props = GProp_GProps()
                brepgprop.SurfaceProperties(face.resolve(), props)
                total += props.Mass()
            bn.metric("Area of the faces selected", f"{total:.1f} mm²")
