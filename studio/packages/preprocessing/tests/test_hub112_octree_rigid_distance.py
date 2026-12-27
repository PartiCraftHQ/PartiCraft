"""HUB-112 Task 1: Vectorized narrow-band rigid surface distance & <1.5s max_level=5 octree build."""
from __future__ import annotations

import time
import numpy as np
import pytest

from particraft_preprocessing import octree_preview


def _build_multipart_cutterhead_mesh(n_parts: int = 256) -> tuple[np.ndarray, np.ndarray]:
    """Build a closed watertight multi-part rigid mesh with n_parts * 128 triangles (32,768 for 256)."""
    nu, nv = 16, 5
    u = np.linspace(0.0, 2.0 * np.pi, nu, endpoint=False)
    v = np.linspace(0.0, np.pi, nv + 1)
    base_v = [[0.0, 0.0, 1.0]]
    for vi in range(1, nv):
        s, c = float(np.sin(v[vi])), float(np.cos(v[vi]))
        for ui in range(nu):
            base_v.append([s * float(np.cos(u[ui])), s * float(np.sin(u[ui])), c])
    base_v.append([0.0, 0.0, -1.0])
    base_v_arr = np.asarray(base_v, dtype=np.float64)

    base_t: list[list[int]] = []
    # Outward-pointing CCW winding so VTK normal-based signed distance is negative inside
    for ui in range(nu):
        u2 = (ui + 1) % nu
        base_t.append([0, 1 + ui, 1 + u2])
    for vi in range(nv - 2):
        r0 = 1 + vi * nu
        r1 = 1 + (vi + 1) * nu
        for ui in range(nu):
            u2 = (ui + 1) % nu
            base_t.append([r0 + ui, r1 + ui, r1 + u2])
            base_t.append([r0 + ui, r1 + u2, r0 + u2])
    last = len(base_v_arr) - 1
    r_last = 1 + (nv - 2) * nu
    for ui in range(nu):
        u2 = (ui + 1) % nu
        base_t.append([r_last + ui, last, r_last + u2])
    base_t_arr = np.asarray(base_t, dtype=np.int64)

    verts_list, tris_list = [], []
    v_off = 0
    for k in range(n_parts):
        ang = k * (2.0 * np.pi / 32.0)
        rad = 0.30 + 0.075 * (k // 32)
        cx = 0.03 * ((k % 3) - 1)
        center = np.array([cx, rad * np.cos(ang), rad * np.sin(ang)], dtype=np.float64)
        verts_list.append(base_v_arr * 0.022 + center)
        tris_list.append(base_t_arr + v_off)
        v_off += len(base_v_arr)
    return np.vstack(verts_list), np.vstack(tris_list)


def test_fast_surface_distance_exact_match_against_vtk() -> None:
    pytest.importorskip("vtkmodules.vtkFiltersCore")
    from vtkmodules.util.numpy_support import numpy_to_vtk, numpy_to_vtkIdTypeArray
    from vtkmodules.vtkCommonCore import vtkPoints
    from vtkmodules.vtkCommonDataModel import vtkCellArray, vtkPolyData
    from vtkmodules.vtkFiltersCore import vtkImplicitPolyDataDistance

    verts, tris = _build_multipart_cutterhead_mesh(n_parts=32)  # 4,096 tris, 32 disjoint closed sub-shells
    sd = octree_preview._surface_distance(verts, tris)
    assert sd.is_closed is True

    vp = vtkPoints()
    vp.SetData(numpy_to_vtk(np.ascontiguousarray(verts), deep=True))
    vc = vtkCellArray()
    vc.SetData(3, numpy_to_vtkIdTypeArray(tris.astype(np.int64).ravel(), deep=True))
    pm = vtkPolyData()
    pm.SetPoints(vp)
    pm.SetPolys(vc)
    vtk_d = vtkImplicitPolyDataDistance()
    vtk_d.SetInput(pm)

    rng = np.random.default_rng(2026)
    pts = rng.uniform(sd.lower - 0.12, sd.upper + 0.12, size=(600, 3))
    # Include points strictly inside the first closed shell
    inner_center = np.array([-0.03, 0.30, 0.0], dtype=np.float64)
    pts[:10] = inner_center + rng.uniform(-0.008, 0.008, size=(10, 3))
    thr = rng.uniform(0.005, 0.12, size=len(pts))
    thr[:10] = 0.001  # smaller than distance to shell surface -> tests interior negative sign!

    vtk_vals = np.fromiter(map(vtk_d.EvaluateFunction, pts), dtype=float, count=len(pts))
    vtk_mask = vtk_vals <= thr
    fast_mask = sd.within_distance(pts, thr)
    assert int(np.count_nonzero(vtk_mask != fast_mask)) == 0
    assert bool(np.all(fast_mask[:10]))
    # Scalar callable fallback also returns negative signed distance inside
    assert sd(inner_center) < 0.0


def test_32k_triangle_max_level5_contact_zones_under_1_5s() -> None:
    verts, tris = _build_multipart_cutterhead_mesh(n_parts=256)
    assert len(tris) == 32768

    grid = {
        "kind": "octree",
        "origin_m": [-2.6, -3.6, -3.8],
        "lengths_m": [5.2, 7.2, 7.6],
        "cells": [26, 36, 38],
        "max_level": 5,
        "adapt": {
            "mode": "explicit",
            "every_steps": 5,
            "contact_zones": [
                {
                    "rigids": ["cutterhead"],
                    "bands": [
                        {"level": 3, "distance_m": 0.08},
                        {"level": 4, "distance_m": 0.03},
                        {"level": 5, "distance_m": 0.012},
                    ],
                }
            ],
        },
    }
    params = {
        "grid": grid,
        "time": {"end_s": 1.0, "max_dt_s": 0.01},
        "rigids": [{"id": "cutterhead", "mesh": "asset:cutterhead", "motion": {"kind": "fixed"}}],
    }

    t0 = time.perf_counter()
    tree, _ = octree_preview.build_octree_from_unified_spec(grid, params, rigid_meshes={0: (verts, tris)})
    elapsed = time.perf_counter() - t0

    assert elapsed < 1.5, f"32k-tri max_level=5 octree build took {elapsed:.3f}s (budget < 1.5s)"
    assert int(tree.level.max()) == 5
    assert tree.nleaf > 26 * 36 * 38
    assert float(tree.cell_volume_m3.sum()) == pytest.approx(5.2 * 7.2 * 7.6, rel=1.0e-12)

    # Verify strict 26-neighbor 2:1 balance (idempotent re-balance adds 0 leaves)
    recheck = octree_preview.CpuOctreeForest(tree.axes_m, 5, keys=tree.key, levels=tree.level)
    recheck.balance()
    assert recheck.nleaf == tree.nleaf


def _unit_cube_stl_triangles() -> np.ndarray:
    """Return 12 outward-oriented triangles (shape (12, 3, 3)) of the [0, 1]^3 watertight cube."""
    corners = np.array(
        [
            [0.0, 0.0, 0.0],  # 0
            [1.0, 0.0, 0.0],  # 1
            [1.0, 1.0, 0.0],  # 2
            [0.0, 1.0, 0.0],  # 3
            [0.0, 0.0, 1.0],  # 4
            [1.0, 0.0, 1.0],  # 5
            [1.0, 1.0, 1.0],  # 6
            [0.0, 1.0, 1.0],  # 7
        ],
        dtype=np.float64,
    )
    faces = np.array(
        [
            # -Z (z=0), outward normal (0, 0, -1)
            [0, 3, 2],
            [0, 2, 1],
            # +Z (z=1), outward normal (0, 0, +1)
            [4, 5, 6],
            [4, 6, 7],
            # -Y (y=0), outward normal (0, -1, 0)
            [0, 1, 5],
            [0, 5, 4],
            # +Y (y=1), outward normal (0, +1, 0)
            [3, 7, 6],
            [3, 6, 2],
            # -X (x=0), outward normal (-1, 0, 0)
            [0, 4, 7],
            [0, 7, 3],
            # +X (x=1), outward normal (+1, 0, 0)
            [1, 2, 6],
            [1, 6, 5],
        ],
        dtype=np.int64,
    )
    return corners[faces]


@pytest.mark.parametrize("stl_mode", ["binary", "ascii"])
def test_unwelded_stl_closed_cube_matches_vtk_interior_sign(tmp_path, stl_mode: str) -> None:
    import struct

    pytest.importorskip("vtkmodules.vtkFiltersCore")
    from vtkmodules.util.numpy_support import numpy_to_vtk, numpy_to_vtkIdTypeArray
    from vtkmodules.vtkCommonCore import vtkPoints
    from vtkmodules.vtkCommonDataModel import vtkCellArray, vtkPolyData
    from vtkmodules.vtkFiltersCore import vtkImplicitPolyDataDistance

    tri_coords = _unit_cube_stl_triangles()
    stl_file = tmp_path / f"cube_{stl_mode}.stl"
    if stl_mode == "binary":
        buf = bytearray(80)
        buf += struct.pack("<I", len(tri_coords))
        for tri in tri_coords:
            n = np.cross(tri[1] - tri[0], tri[2] - tri[0])
            n /= np.linalg.norm(n)
            buf += struct.pack("<12fH", *n.astype(np.float32), *tri.reshape(-1).astype(np.float32), 0)
        stl_file.write_bytes(bytes(buf))
        raw = stl_file.read_bytes()
        count = struct.unpack("<I", raw[80:84])[0]
        rec_dt = np.dtype([("normal", "<f4", (3,)), ("verts", "<f4", (3, 3)), ("attr", "<u2")])
        soup_verts = np.frombuffer(raw, dtype=rec_dt, offset=84, count=count)["verts"].reshape(-1, 3).astype(np.float64)
    else:
        lines = ["solid cube"]
        for tri in tri_coords:
            n = np.cross(tri[1] - tri[0], tri[2] - tri[0])
            n /= np.linalg.norm(n)
            lines.append(f"  facet normal {n[0]:.8f} {n[1]:.8f} {n[2]:.8f}")
            lines.append("    outer loop")
            for v in tri:
                lines.append(f"      vertex {v[0]:.9f} {v[1]:.9f} {v[2]:.9f}")
            lines.append("    endloop")
            lines.append("  endfacet")
        lines.append("endsolid cube")
        stl_file.write_text("\n".join(lines), encoding="utf-8")
        parsed = [
            [float(tok) for tok in ln.strip().split()[1:4]]
            for ln in stl_file.read_text(encoding="utf-8").splitlines()
            if ln.strip().startswith("vertex ")
        ]
        soup_verts = np.asarray(parsed, dtype=np.float64)

    # Also append a zero-area degenerate sliver triangle whose 2 vertices coincide after welding
    deg_tri = np.array(
        [[0.0, 0.0, 0.0], [0.0, 0.0, 1.0e-11], [1.0, 0.0, 0.0]],
        dtype=np.float64,
    )
    unwelded_verts = np.vstack([soup_verts, deg_tri])
    unwelded_tris = np.arange(len(unwelded_verts), dtype=np.int32).reshape(-1, 3)

    sd = octree_preview._surface_distance(unwelded_verts, unwelded_tris)
    assert sd.is_closed is True

    # Build clean welded VTK reference for [0, 1]^3
    corners = np.array(
        [[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]],
        dtype=np.float64,
    )
    welded_faces = np.array(
        [[0, 3, 2], [0, 2, 1], [4, 5, 6], [4, 6, 7], [0, 1, 5], [0, 5, 4], [3, 7, 6], [3, 6, 2], [0, 4, 7], [0, 7, 3], [1, 2, 6], [1, 6, 5]],
        dtype=np.int64,
    )
    vp = vtkPoints()
    vp.SetData(numpy_to_vtk(np.ascontiguousarray(corners), deep=True))
    vc = vtkCellArray()
    vc.SetData(3, numpy_to_vtkIdTypeArray(welded_faces.ravel(), deep=True))
    pm = vtkPolyData()
    pm.SetPoints(vp)
    pm.SetPolys(vc)
    vtk_d = vtkImplicitPolyDataDistance()
    vtk_d.SetInput(pm)

    center = np.array([0.5, 0.5, 0.5], dtype=np.float64)
    assert sd(center) == pytest.approx(vtk_d.EvaluateFunction(center), abs=1.0e-7)
    assert sd(center) == pytest.approx(-0.5, abs=1.0e-7)
    assert bool(sd.within_distance(center.reshape(1, 3), np.array([0.01]))[0]) is True

    rng = np.random.default_rng(11201)
    pts = rng.uniform(-0.4, 1.4, size=(300, 3))
    pts[0] = center
    pts[1:15] = rng.uniform(0.15, 0.85, size=(14, 3))
    thr = rng.uniform(0.01, 0.25, size=len(pts))
    thr[:15] = 0.02

    vtk_vals = np.fromiter(map(vtk_d.EvaluateFunction, pts), dtype=float, count=len(pts))
    assert np.array_equal(sd.within_distance(pts, thr), vtk_vals <= thr)
    np.testing.assert_allclose(sd(pts[:25]), vtk_vals[:25], atol=1.0e-6)


def test_open_shell_and_double_sided_zero_thickness_shells_do_not_mark_plus_x_shadow() -> None:
    quad_v = np.array(
        [
            [0.0, 0.0, 0.0],
            [0.0, 1.0, 0.0],
            [0.0, 1.0, 1.0],
            [0.0, 0.0, 1.0],
        ],
        dtype=np.float64,
    )
    # 1) Open 5-face box (missing +X face x=1) as unwelded STL soup
    open_5faces_soup = _unit_cube_stl_triangles()[:10].reshape(-1, 3)
    open_5faces_tris = np.arange(len(open_5faces_soup), dtype=np.int32).reshape(-1, 3)
    sd_open = octree_preview._surface_distance(open_5faces_soup, open_5faces_tris)
    assert sd_open.is_closed is False

    # 2) Same-winding duplicated zero-thickness shell (undirected edges all count=2 or 4, directed unbalanced)
    same_wind_tris = np.array([[0, 1, 2], [0, 2, 3], [0, 1, 2], [0, 2, 3]], dtype=np.int32)
    sd_same = octree_preview._surface_distance(quad_v, same_wind_tris)
    assert sd_same.is_closed is False

    # 3) Opposite-winding back-to-back zero-thickness shell (every directed edge balanced, zero volume)
    opp_wind_tris = np.array([[0, 1, 2], [0, 2, 3], [0, 2, 1], [0, 3, 2]], dtype=np.int32)
    sd_opp = octree_preview._surface_distance(quad_v, opp_wind_tris)
    assert sd_opp.is_closed is False

    # 4) Cross-diagonal differently triangulated front/back coplanar zero-thickness shell (no duplicate triples, zero volume)
    cross_diag_tris = np.array([[0, 1, 2], [0, 2, 3], [0, 3, 1], [1, 3, 2]], dtype=np.int32)
    sd_cross = octree_preview._surface_distance(quad_v, cross_diag_tris)
    assert sd_cross.is_closed is False

    shadow_pts = np.array([[0.5, 0.5, 0.5], [1.5, 0.5, 0.5]], dtype=np.float64)
    small_thr = np.array([0.05, 0.05], dtype=np.float64)
    for sd in (sd_open, sd_same, sd_opp, sd_cross):
        assert not np.any(sd.within_distance(shadow_pts, small_thr))
        assert sd(np.array([0.5, 0.5, 0.5])) > 0.0
