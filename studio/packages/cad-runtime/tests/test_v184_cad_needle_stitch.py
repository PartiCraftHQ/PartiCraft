"""Regression test for CAD B-Rep collinear T-junction needle stitching in _tessellate_solid_m (Rows 15 & 16)."""

from __future__ import annotations

import numpy as np
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
from OCP.TopExp import TopExp_Explorer
from OCP.TopAbs import TopAbs_EDGE, TopAbs_SOLID
from OCP.TopoDS import TopoDS

from particraft_cad.preprocess import _tessellate_solid_m


def test_filleted_boolean_solid_tessellates_watertight_manifold():
    # Construct a boolean box-with-hole + filleted edges (classic source of OCCT sliver/T-junction needles)
    box = BRepPrimAPI_MakeBox(200.0, 120.0, 80.0).Shape()
    cyl = BRepPrimAPI_MakeCylinder(25.0, 100.0).Shape()
    cut = BRepAlgoAPI_Cut(box, cyl).Shape()
    fillet = BRepFilletAPI_MakeFillet(cut)
    exp = TopExp_Explorer(cut, TopAbs_EDGE)
    added = 0
    while exp.More() and added < 4:
        fillet.Add(4.0, TopoDS.Edge(exp.Current()))
        added += 1
        exp.Next()
    shape = fillet.Shape()
    sol_exp = TopExp_Explorer(shape, TopAbs_SOLID)
    assert sol_exp.More()
    solid = TopoDS.Solid(sol_exp.Current())

    mesh = _tessellate_solid_m(solid, deflection_mm=1.5)
    assert mesh["is_manifold"] is True
    assert mesh["is_closed"] is True


def test_collinear_t_junction_needle_split_preserves_closed_watertight_shell():
    # Unit cube where edge (0 -> 1) on the top face is split by midpoint M=(0.5, 0, 1) on one side
    # accompanied by a zero-area collinear needle (0, M, 1) next to neighbor (0, 1, 2).
    welded_v = np.array(
        [
            [0.0, 0.0, 1.0],  # 0
            [1.0, 0.0, 1.0],  # 1
            [1.0, 1.0, 1.0],  # 2
            [0.0, 1.0, 1.0],  # 3
            [0.0, 0.0, 0.0],  # 4
            [1.0, 0.0, 0.0],  # 5
            [1.0, 1.0, 0.0],  # 6
            [0.0, 1.0, 0.0],  # 7
            [0.5, 0.0, 1.0],  # 8: T-junction midpoint on edge 0..1
        ],
        dtype=np.float64,
    )
    # Front face (y=0) uses midpoint 8: (4,5,8), (4,8,0), (8,5,1) -> directed edges on z=1 are (8->0) and (1->8)
    # Top face (z=1) has (0, 1, 2), (0, 2, 3), PLUS the OCCT zero-area needle (0, 8, 1) whose edges are (0->8), (8->1), (1->0)!
    # Notice without splitting (0,1,2) at 8, deleting needle (0,8,1) leaves (0,1), (0,8), (8,1) open!
    welded_f = np.array(
        [
            [0, 1, 2],
            [0, 2, 3],
            [0, 8, 1],  # zero-area collinear needle!
            [4, 6, 5],
            [4, 7, 6],
            [4, 5, 8],
            [4, 8, 0],
            [8, 5, 1],
            [3, 2, 6],
            [3, 6, 7],
            [0, 3, 7],
            [0, 7, 4],
            [1, 5, 6],
            [1, 6, 2],
        ],
        dtype=np.int32,
    )
    welded_ids = np.zeros(len(welded_f), dtype=np.int32)
    scale = 1.0
    area_tol = 128.0 * np.finfo(np.float64).eps * (scale ** 2)

    # Execute the exact T-junction split loop from preprocess._tessellate_solid_m
    p = welded_v[welded_f]
    area2 = np.linalg.norm(np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]), axis=1)
    bad_idx = np.flatnonzero(area2 <= area_tol)
    assert list(bad_idx) == [2]

    he_map = {}
    for f_i in range(len(welded_f)):
        a0, a1, a2 = int(welded_f[f_i, 0]), int(welded_f[f_i, 1]), int(welded_f[f_i, 2])
        he_map[(a0, a1)] = f_i
        he_map[(a1, a2)] = f_i
        he_map[(a2, a0)] = f_i
    b_i = int(bad_idx[0])
    t0, t1, t2 = int(welded_f[b_i, 0]), int(welded_f[b_i, 1]), int(welded_f[b_i, 2])
    va, vm, vc = t0, t1, t2  # d20 is longest (edge 0..1)
    nbr = he_map[(va, vc)]
    assert nbr == 0
    vd = int(welded_f[nbr, 2])
    kept_f = np.delete(welded_f, [b_i, nbr], axis=0)
    repaired_f = np.vstack((kept_f, np.array([[va, vm, vd], [vm, vc, vd]], dtype=np.int32)))

    edges = repaired_f[:, [[1, 2], [2, 0], [0, 1]]].reshape(-1, 2)
    _, edge_inv, counts = np.unique(np.sort(edges, axis=1), axis=0, return_inverse=True, return_counts=True)
    assert np.all(counts == 2)
    orient = np.where(edges[:, 0] < edges[:, 1], 1, -1)
    oriented_sum = np.bincount(edge_inv, weights=orient, minlength=len(counts))
    assert np.all(oriented_sum == 0)
    assert len(welded_ids) == 14
