"""Regression tests for HUB-057: rigid contact crease splitting, conservative projection, and watertight subdivision."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
from uuid import uuid4

import numpy as np

from particraft_cad.preprocess import preprocess
from particraft_cad.result_preview import load_result_frame, load_result_frame_binary
from particraft_cad.sdk import Scene, box


def _make_coarse_column_mesh() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Build a coarse 8-vertex, 12-triangle 0.1 x 0.1 x 0.5 m rectangular column (outward CCW)."""
    verts = np.array(
        [
            [0.0, 0.0, 0.0],  # 0
            [0.1, 0.0, 0.0],  # 1
            [0.1, 0.1, 0.0],  # 2
            [0.0, 0.1, 0.0],  # 3
            [0.0, 0.0, 0.5],  # 4
            [0.1, 0.0, 0.5],  # 5
            [0.1, 0.1, 0.5],  # 6
            [0.0, 0.1, 0.5],  # 7
        ],
        dtype=np.float64,
    )
    tris = np.array(
        [
            # face 0: -z bottom (normal 0,0,-1)
            [0, 2, 1],
            [0, 3, 2],
            # face 1: +z top (normal 0,0,+1)
            [4, 5, 6],
            [4, 6, 7],
            # face 2: -y front (normal 0,-1,0)
            [0, 1, 5],
            [0, 5, 4],
            # face 3: +y back (normal 0,+1,0)
            [3, 7, 6],
            [3, 6, 2],
            # face 4: -x left (normal -1,0,0)
            [0, 4, 7],
            [0, 7, 3],
            # face 5: +x right (normal +1,0,0)
            [1, 2, 6],
            [1, 6, 5],
        ],
        dtype=np.int32,
    )
    face_ids = np.array([0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5], dtype=np.int32)
    return verts, tris, face_ids


def _write_column_frame(
    workspace: Path,
    *,
    verts: np.ndarray,
    tris: np.ndarray,
    fn_cell: np.ndarray,
    ft_cell: np.ndarray | None = None,
    face_ids: np.ndarray | None = None,
    include_water: bool = True,
) -> str:
    imp = workspace / "results" / "imported-57575757-5757-4757-8757-575757575757"
    out_dir = imp / "output"
    step_dir = out_dir / "step_000010"
    frames_dir = imp / "frames"
    step_dir.mkdir(parents=True, exist_ok=True)
    frames_dir.mkdir(parents=True, exist_ok=True)

    topo_kwargs = {
        "rigid_vertices_local": verts.astype(np.float32),
        "rigid_triangles": tris.astype(np.int32),
        "rigid_point_body_index": np.zeros(len(verts), dtype=np.int32),
        "rigid_body_names": np.array(["rigid_column"]),
    }
    if face_ids is not None:
        topo_kwargs["rigid_face_ids"] = face_ids.astype(np.int32)
    np.savez(out_dir / "static_topology.npz", **topo_kwargs)

    rigid_kwargs = {
        "body_poses": np.array([[0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0]], dtype=np.float64),
        "body_twists": np.zeros((1, 6), dtype=np.float64),
        "contact_normal_force": fn_cell.astype(np.float32),
        "time": np.array(0.1, dtype=np.float32),
        "step": np.array(10, dtype=np.int32),
    }
    if ft_cell is not None:
        rigid_kwargs["contact_tangent_force"] = ft_cell.astype(np.float32)
    np.savez(step_dir / "rigid_state.npz", **rigid_kwargs)

    # The same surface tests rigid crease geometry and solid contact projection.
    solid = {k: v for k, v in rigid_kwargs.items() if k.startswith("contact_")}
    if face_ids is not None:
        solid["face_ids"] = face_ids
    np.savez(step_dir / "solid_state.npz", coordinates=topo_kwargs["rigid_vertices_local"], triangles=tris,
             body_index=topo_kwargs["rigid_point_body_index"], **solid)
    phases = {p: f"output/step_000010/{p}_state.npz" for p in ("rigid", "solid")}
    if include_water:
        np.savez(
            step_dir / "water_state.npz",
            coordinates=np.array([[0.05, -0.05, 0.05]], dtype=np.float32),
            velocity=np.array([[0.0, 1.0, 0.0]], dtype=np.float32),
            pressure=np.array([1000.0], dtype=np.float32),
            time=np.array(0.1, dtype=np.float32),
            step=np.array(10, dtype=np.int32),
        )
        phases["water"] = "output/step_000010/water_state.npz"

    rel = "results/imported-57575757-5757-4757-8757-575757575757/frames/000001.json"
    (frames_dir / "000001.json").write_text(
        json.dumps(
            {
                "schema": "particraft.unified-dual-phase-frame/1",
                "step": 10,
                "time": 0.1,
                "time_unit": "s",
                "phases": phases,
            }
        ),
        encoding="utf-8",
    )
    return rel


def test_rigid_column_export_watertight_adaptive_subdivision(tmp_path: Path) -> None:
    scene = Scene("细长刚性方柱", workspace=tmp_path)
    col_id = scene.add(box(100.0, 100.0, 500.0, origin=(0.0, 0.0, 0.0)), label="刚性柱", phase="rigid")
    pub = scene.publish(export_step=False)

    env = preprocess(
        str(tmp_path),
        {
            "action": "prepare_solver_assets",
            "operation_id": str(uuid4()),
            "document_id": pub["document"]["id"],
            "expected_revision": pub["document"]["revision"],
            "feature_ids": [col_id],
            "role": "rigid",
        },
    )
    assert env["ok"] is True, env
    res = env["result"]
    assert res["is_closed"] is True

    with np.load(tmp_path / res["asset_path"], allow_pickle=False) as data:
        verts = data["vertices"]
        tris = data["triangles"]
        fids = data["face_ids"]

    # Must subdivide the 12-triangle coarse box into fine isotropic surface mesh within triangle cap
    assert 1000 <= len(tris) <= 8000
    assert len(np.unique(tris)) == len(verts)

    # Max edge length controlled by bbox_diag / 32
    bbox_diag = float(np.linalg.norm([0.1, 0.1, 0.5]))
    h_max = bbox_diag / 32.0
    e01 = np.linalg.norm(verts[tris[:, 1]] - verts[tris[:, 0]], axis=1)
    e12 = np.linalg.norm(verts[tris[:, 2]] - verts[tris[:, 1]], axis=1)
    e20 = np.linalg.norm(verts[tris[:, 0]] - verts[tris[:, 2]], axis=1)
    max_edge = float(max(e01.max(), e12.max(), e20.max()))
    assert max_edge <= h_max * (1.0 + 1e-6)

    # Watertight closed 2-manifold & consistent outward orientation
    edges = tris[:, [[1, 2], [2, 0], [0, 1]]].reshape(-1, 2)
    _, edge_inv, counts = np.unique(np.sort(edges, axis=1), axis=0, return_inverse=True, return_counts=True)
    assert np.all(counts == 2)
    orient = np.where(edges[:, 0] < edges[:, 1], 1, -1)
    oriented_sum = np.bincount(edge_inv, weights=orient, minlength=len(counts))
    assert np.all(oriented_sum == 0)

    # Exact volume and face_group area preservation (0.1*0.1*0.5 = 0.005 m^3; total surface area = 0.22 m^2)
    tri_pts = verts[tris]
    signed_vol = float(np.einsum("ij,ij->i", tri_pts[:, 0], np.cross(tri_pts[:, 1], tri_pts[:, 2])).sum() / 6.0)
    assert abs(signed_vol - 0.005) < 1e-9

    meta = json.loads((tmp_path / res["meta_path"]).read_text("utf-8"))
    face_groups = meta["face_groups"]
    assert len(face_groups) == 6
    areas_sorted = sorted(fg["area_m2"] for fg in face_groups)
    np.testing.assert_allclose(areas_sorted, [0.01, 0.01, 0.05, 0.05, 0.05, 0.05], atol=1e-9)
    assert int(fids.max()) == 5


def test_crease_splitting_zero_cross_edge_bleed_and_conservative_force_on_coarse_box() -> None:
    verts, tris, face_ids = _make_coarse_column_mesh()

    # Load ONLY the front (-y) face (triangles 4 & 5, each area 0.025 m^2) with uniform 20 kPa compressive pressure:
    # outward normal = (0, -1, 0), so compressive force on rigid body = (0, +500 N, 0) per triangle, total +1000 N.
    fn_cell = np.zeros((len(tris), 3), dtype=np.float64)
    fn_cell[4] = [0.0, 500.0, 0.0]
    fn_cell[5] = [0.0, 500.0, 0.0]
    ft_cell = np.zeros((len(tris), 3), dtype=np.float64)
    ft_cell[4] = [100.0, 0.0, 0.0]
    ft_cell[5] = [100.0, 0.0, 0.0]

    for pass_face_ids in (face_ids, None):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            rel = _write_column_frame(
                workspace,
                verts=verts,
                tris=tris,
                fn_cell=fn_cell,
                ft_cell=ft_cell,
                face_ids=pass_face_ids,
                include_water=True,
            )
            frame = load_result_frame(workspace, rel)
            rigid = frame["phases"]["rigid"]
            solid = frame["phases"]["solid"]

            assert rigid["triangles"] == solid["triangles"]
            assert not any(f["key"].startswith("contact_") for f in rigid["fields"])
            assert rigid["label"] == "刚体"
            assert rigid["representation"] == "mesh"

            # Crease splitting decouples the 6 orthogonal faces: 6 faces * 4 vertices = 24 vertices
            assert rigid["total_points"] == 24
            assert rigid["triangle_count"] == 12

            # Field ordering: contact_normal_traction before contact_normal_force_magnitude and body_index
            field_keys = [f["key"] for f in solid["fields"]]
            assert field_keys.index("contact_normal_traction") < field_keys.index("contact_normal_force_magnitude")
            assert field_keys.index("contact_normal_traction") < field_keys.index("contact_tangent_force_magnitude")
            assert field_keys.index("contact_normal_traction") < field_keys.index("body_index")

            split_tris = np.asarray(rigid["triangles"], dtype=np.int64).reshape(-1, 3)
            pn = np.asarray(solid["scalars"]["contact_normal_traction"], dtype=np.float64)
            fn_x = np.asarray(solid["scalars"]["contact_normal_force_x"], dtype=np.float64)
            fn_y = np.asarray(solid["scalars"]["contact_normal_force_y"], dtype=np.float64)
            fn_z = np.asarray(solid["scalars"]["contact_normal_force_z"], dtype=np.float64)
            fn_mag = np.asarray(solid["scalars"]["contact_normal_force_magnitude"], dtype=np.float64)
            ft_x = np.asarray(solid["scalars"]["contact_tangent_force_x"], dtype=np.float64)
            ft_mag = np.asarray(solid["scalars"]["contact_tangent_force_magnitude"], dtype=np.float64)

            loaded_verts = np.unique(split_tris[[4, 5]].ravel())
            unloaded_verts = np.unique(split_tris[[0, 1, 2, 3, 6, 7, 8, 9, 10, 11]].ravel())
            # Zero vertex sharing between loaded front face and all 5 unloaded faces
            assert len(np.intersect1d(loaded_verts, unloaded_verts)) == 0

            # Unloaded orthogonal faces must be strictly 0.0 (zero cross-crease color bleed)
            np.testing.assert_allclose(pn[unloaded_verts], 0.0, atol=1e-7)
            np.testing.assert_allclose(fn_mag[unloaded_verts], 0.0, atol=1e-7)
            np.testing.assert_allclose(ft_mag[unloaded_verts], 0.0, atol=1e-7)

            # Loaded face must have exact uniform 20,000 Pa traction across all 4 corners (no diagonal distortion)
            np.testing.assert_allclose(pn[loaded_verts], 20000.0, rtol=1e-5)

            # Exact nodal force vector conservation: sum_v F_v == sum_T F_T
            np.testing.assert_allclose([fn_x.sum(), fn_y.sum(), fn_z.sum()], [0.0, 1000.0, 0.0], atol=1e-3)
            np.testing.assert_allclose(ft_x.sum(), 200.0, atol=1e-3)

            # Binary MPB1 path must match JSON path identically
            bin_meta, bin_payload = load_result_frame_binary(workspace, rel)
            b_rigid = bin_meta["phases"]["rigid"]
            assert b_rigid["total_points"] == 24
            tri_off, tri_len = b_rigid["binary_views"]["triangles"]
            b_tris = np.frombuffer(bin_payload, dtype="<u4", count=tri_len, offset=tri_off)
            np.testing.assert_array_equal(b_tris, np.asarray(rigid["triangles"], dtype=np.uint32))


def test_subdivided_column_partial_submersion_eliminates_full_height_diagonal_smear(tmp_path: Path) -> None:
    scene = Scene("半浸没刚性柱", workspace=tmp_path)
    col_id = scene.add(box(100.0, 100.0, 500.0, origin=(0.0, 0.0, 0.0)), label="刚性柱", phase="rigid")
    pub = scene.publish(export_step=False)
    env = preprocess(
        str(tmp_path),
        {
            "action": "prepare_solver_assets",
            "operation_id": str(uuid4()),
            "document_id": pub["document"]["id"],
            "expected_revision": pub["document"]["revision"],
            "feature_ids": [col_id],
            "role": "rigid",
        },
    )
    assert env["ok"] is True
    with np.load(tmp_path / env["result"]["asset_path"], allow_pickle=False) as data:
        verts = data["vertices"]
        tris = data["triangles"]
        fids = data["face_ids"]

    tri_pts = verts[tris]
    tri_cross = np.cross(tri_pts[:, 1] - tri_pts[:, 0], tri_pts[:, 2] - tri_pts[:, 0])
    tri_areas = 0.5 * np.linalg.norm(tri_cross, axis=1)
    tri_normals = tri_cross / np.maximum(2.0 * tri_areas[:, None], 1e-30)
    tri_centroids = tri_pts.mean(axis=1)

    # Load only lower submerged zone (z < 0.15 m) on the front (-y) face with 10 kPa
    is_front = tri_normals[:, 1] < -0.95
    is_submerged = is_front & (tri_centroids[:, 2] < 0.15)
    assert int(is_submerged.sum()) > 20
    fn_cell = np.zeros((len(tris), 3), dtype=np.float64)
    fn_cell[is_submerged] = -10000.0 * tri_areas[is_submerged, None] * tri_normals[is_submerged]

    rel = _write_column_frame(tmp_path, verts=verts, tris=tris, fn_cell=fn_cell, face_ids=fids, include_water=False)
    frame = load_result_frame(tmp_path, rel)
    rigid = frame["phases"]["rigid"]
    solid = frame["phases"]["solid"]
    assert rigid["triangles"] == solid["triangles"]
    pos = np.asarray(rigid["positions"], dtype=np.float64).reshape(-1, 3)
    split_tris = np.asarray(rigid["triangles"], dtype=np.int64).reshape(-1, 3)
    pn = np.asarray(solid["scalars"]["contact_normal_traction"], dtype=np.float64)
    fn_y = np.asarray(solid["scalars"]["contact_normal_force_y"], dtype=np.float64)

    # Every vertex on the adjacent 90-degree faces must remain strictly 0 Pa
    non_front_verts = np.unique(split_tris[~is_front].ravel())
    np.testing.assert_allclose(pn[non_front_verts], 0.0, atol=1e-6)

    # Front-face vertices well above the 0.15 m waterline (z > 0.20 m) must be strictly 0 Pa (no diagonal smear to 0.5 m)
    front_verts = np.unique(split_tris[is_front].ravel())
    upper_front = front_verts[pos[front_verts, 2] > 0.20]
    assert len(upper_front) > 50
    np.testing.assert_allclose(pn[upper_front], 0.0, atol=1e-6)

    # Lower submerged vertices (z < 0.10 m) on front face show accurate 10,000 Pa traction
    lower_front = front_verts[pos[front_verts, 2] < 0.10]
    assert len(lower_front) > 20
    np.testing.assert_allclose(pn[lower_front], 10000.0, rtol=1e-4)

    # Total force conservation
    np.testing.assert_allclose(fn_y.sum(), fn_cell[:, 1].sum(), rtol=1e-4)
