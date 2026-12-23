# Copyright (c) 2026 meeDIA
# SPDX-License-Identifier: Apache-2.0
"""A design check that shows what it finds on the part itself (Blitnoï
extension, docs/specs/occ_viewer.md).

    conda install -c conda-forge pythonocc-core
    uv run blitnoi run examples/bn-ext/occ_viewer_check.py

The app looks for holes thinner than a drill the viewer chooses, and
highlights their faces: setting `st.session_state[key]` before the viewer
selects items by their id, a face's index in `TopologyExplorer` order. Only
faces can be picked: a click on one says what it is and whether it passes,
and the list under the viewer says which findings are highlighted.
"""

import pandas as pd
from OCC.Core.BRepAdaptor import BRepAdaptor_Surface
from OCC.Core.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCC.Core.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCC.Core.GeomAbs import GeomAbs_Cylinder, GeomAbs_Plane
from OCC.Core.gp import gp_Ax2, gp_Dir, gp_Pnt
from OCC.Extend.TopologyUtils import TopologyExplorer

import blitnoi as bn

bn.set_page_config(page_title="Check the holes")

# The holes of the part: x, y and diameter, in millimeters.
HOLES = [(-30, 10, 3.0), (-15, -8, 4.5), (0, 12, 6.0), (15, -6, 2.5), (30, 9, 8.0)]


@bn.cache_resource
def part():
    """A plate drilled with holes of five diameters, kept across reruns."""
    plate = BRepPrimAPI_MakeBox(gp_Pnt(-45, -20, 0), 90, 40, 10).Shape()
    for x, y, diameter in HOLES:
        drill = BRepPrimAPI_MakeCylinder(
            gp_Ax2(gp_Pnt(x, y, -1), gp_Dir(0, 0, 1)), diameter / 2, 12
        ).Shape()
        plate = BRepAlgoAPI_Cut(plate, drill).Shape()
    return plate


def describe(face) -> tuple[str, float | None]:
    """The type of a face's surface, and the diameter of a cylinder."""
    surface = BRepAdaptor_Surface(face)
    if surface.GetType() == GeomAbs_Cylinder:
        return "cylinder", 2 * surface.Cylinder().Radius()
    if surface.GetType() == GeomAbs_Plane:
        return "plane", None
    return "other", None


plate = part()
faces = list(TopologyExplorer(plate).faces())
holes = [
    (index, diameter)
    for index, face in enumerate(faces)
    for kind, diameter in (describe(face),)
    if kind == "cylinder"
]

bn.title("Check the holes")
smallest = bn.slider("Smallest drill (mm)", 2.0, 8.0, 4.0, step=0.5)
too_thin = [(index, diameter) for index, diameter in holes if diameter < smallest]
if bn.button("Highlight the holes that are too thin", type="primary"):
    # Before the viewer: the selection it shows in this run.
    bn.session_state.part = [
        {"shape": 0, "kind": "face", "index": i} for i, _ in too_thin
    ]

state = bn.ext.occ_viewer(
    "Plate",
    bn.ext.OccShape(plate, name="Plate", color=(0.7, 0.74, 0.8)),
    selectable="face",
    key="part",
    height=420,
)

if state.event and state.event.item:
    index = state.event.item.index
    kind, diameter = describe(faces[index])
    verdict = ""
    if diameter is not None:
        verdict = " — too thin" if diameter < smallest else " — passes"
    bn.info(
        f"Face {index}: {kind}"
        + (f", ⌀ {diameter:.1f} mm" if diameter is not None else "")
        + verdict
    )

bn.subheader(f"{len(too_thin)} of {len(holes)} holes thinner than {smallest:g} mm")
bn.dataframe(
    pd.DataFrame(
        [
            {
                "Face": index,
                "Diameter (mm)": round(diameter, 2),
                "Highlighted": any(item.index == index for item in state.faces()),
            }
            for index, diameter in too_thin
        ],
        columns=["Face", "Diameter (mm)", "Highlighted"],
    ),
    hide_index=True,
)
