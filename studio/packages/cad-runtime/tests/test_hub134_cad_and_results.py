"""Deep unit tests for HUB-134 cad-runtime fixes (Items 1, 2, 3, 4)."""
from __future__ import annotations

import json
from pathlib import Path
import struct
from uuid import uuid4

import numpy as np
import pytest

from particraft_cad import preprocess, result_preview, service
from particraft_cad.errors import CadError
from particraft_cad.exchange import exchange


def _make_dual_phase_workspace(
    root: Path,
    *,
    phases: dict[str, dict[str, np.ndarray]],
    static_topo: dict[str, np.ndarray] | None = None,
    step: int = 0,
    time_s: float = 0.0,
) -> str:
    run_dir = root / "results" / "imported-hub134"
    snap_dir = run_dir / "snapshots" / f"step_{step:04d}"
    frames_dir = run_dir / "frames"
    snap_dir.mkdir(parents=True, exist_ok=True)
    frames_dir.mkdir(parents=True, exist_ok=True)

    if static_topo is not None:
        np.savez(run_dir / "static_topology.npz", **static_topo)

    declared: dict[str, str] = {}
    for phase_key, arrays in phases.items():
        fname = f"{phase_key}_state.npz"
        np.savez(snap_dir / fname, **arrays)
        declared[phase_key] = f"snapshots/step_{step:04d}/{fname}"

    frame_path = frames_dir / f"frame_{step:04d}.json"
    frame_path.write_text(
        json.dumps({"step": step, "time": time_s, "phases": declared}),
        encoding="utf-8",
    )
    return f"results/imported-hub134/frames/frame_{step:04d}.json"


def _unpack_phase_positions(meta: dict, payload: bytes, phase_key: str) -> np.ndarray:
    off, length = meta["phases"][phase_key]["binary_views"]["positions"]
    return np.frombuffer(payload, dtype="<f4", count=length, offset=off).reshape(-1, 3)


def _unpack_phase_scalar(meta: dict, payload: bytes, phase_key: str, field_key: str) -> np.ndarray:
    off, length = meta["phases"][phase_key]["binary_views"]["scalars"][field_key]
    return np.frombuffer(payload, dtype="<f4", count=length, offset=off)


# ---------------------------------------------------------------------------
# Item 1: UTM origin_offset_m alignment & near-origin bit-exact compatibility
# ---------------------------------------------------------------------------


def test_near_origin_frame_and_octree_grid_bit_exact_zero_offset(tmp_path: Path):
    coords = np.array([[0.125, 0.25, 0.5], [1.25, 2.5, 3.75]], dtype=np.float64)
    rel = _make_dual_phase_workspace(
        tmp_path,
        phases={"solid": {"coordinates": coords, "time_s": np.array(0.0), "step": np.array(0)}},
        static_topo={
            "grid_origin_m": np.array([0.0, 0.0, 0.0], dtype=np.float64),
            "grid_axes_x_m": np.array([0.0, 1.0, 2.0], dtype=np.float64),
            "grid_axes_y_m": np.array([0.0, 1.0, 3.0], dtype=np.float64),
            "grid_axes_z_m": np.array([0.0, 2.0, 4.0], dtype=np.float64),
        },
    )
    meta, payload = result_preview.load_result_frame_binary(tmp_path, rel)
    assert meta["origin_offset_m"] == [0.0, 0.0, 0.0]
    assert meta["phases"]["solid"]["origin_offset_m"] == [0.0, 0.0, 0.0]
    pos_f32 = _unpack_phase_positions(meta, payload, "solid")
    np.testing.assert_array_equal(pos_f32, coords.astype("<f4"))

    grid_meta, grid_payload = result_preview.load_result_octree_grid_binary(tmp_path, rel)
    assert grid_meta["origin_offset_m"] == [0.0, 0.0, 0.0]
    boxes = np.frombuffer(grid_payload, dtype="<f4").reshape(-1, 6)
    assert boxes.shape == (8, 6)
    assert boxes[:, :3].min() == 0.0


def test_utm_dual_phase_and_octree_grid_reconstruct_sub_millimeter_precision(tmp_path: Path):
    utm_base = np.array([520000.0, 3100000.0, 120.0], dtype=np.float64)
    solid_pts = utm_base + np.array([[0.1234, 0.5678, 0.9012], [2.3456, 4.7891, 1.2345]], dtype=np.float64)
    water_pts = utm_base + np.array([[0.2501, 0.7502, 0.3333], [1.1111, 2.2222, 0.4444]], dtype=np.float64)
    leaf_lo = utm_base + np.array([[0.0, 0.0, 0.0], [0.05, 0.0, 0.0]], dtype=np.float64)
    leaf_sz = np.array([[0.05, 0.05, 0.05], [0.05, 0.05, 0.05]], dtype=np.float64)

    rel = _make_dual_phase_workspace(
        tmp_path,
        phases={
            "solid": {
                "coordinates": solid_pts,
                "octree_leaf_lower_m": leaf_lo,
                "octree_leaf_size_m": leaf_sz,
                "octree_max_level": np.array(1, dtype=np.int32),
                "time_s": np.array(0.1),
                "step": np.array(1),
            },
            "water": {
                "coordinates": water_pts,
                "time_s": np.array(0.1),
                "step": np.array(1),
            },
        },
        static_topo={
            "grid_origin_m": np.array([520000.2, 3099999.8, 120.1], dtype=np.float64),
            "grid_axes_x_m": utm_base[0] + np.array([0.0, 1.0, 2.0, 3.0], dtype=np.float64),
            "grid_axes_y_m": utm_base[1] + np.array([0.0, 2.5, 5.0], dtype=np.float64),
            "grid_axes_z_m": utm_base[2] + np.array([0.0, 1.0, 2.0], dtype=np.float64),
        },
        step=1,
        time_s=0.1,
    )

    meta, payload = result_preview.load_result_frame_binary(tmp_path, rel)
    expected_off = [520000.0, 3100000.0, 120.0]
    assert meta["origin_offset_m"] == expected_off
    assert meta["phases"]["solid"]["origin_offset_m"] == expected_off
    assert meta["phases"]["water"]["origin_offset_m"] == expected_off

    off_arr = np.asarray(expected_off, dtype=np.float64)
    rec_solid = _unpack_phase_positions(meta, payload, "solid").astype(np.float64) + off_arr
    rec_water = _unpack_phase_positions(meta, payload, "water").astype(np.float64) + off_arr
    assert np.max(np.abs(rec_solid - solid_pts)) < 1e-4
    assert np.max(np.abs(rec_water - water_pts)) < 1e-4
    # World bounding_box keeps exact float64 world coordinates
    np.testing.assert_allclose(meta["phases"]["solid"]["bounding_box"][0], solid_pts.min(axis=0), atol=1e-12)

    # Octree grid binary boxes shifted in float64 before <f4 packing
    grid_meta, grid_payload = result_preview.load_result_octree_grid_binary(tmp_path, rel)
    assert grid_meta["origin_offset_m"] == expected_off
    boxes = np.frombuffer(grid_payload, dtype="<f4").reshape(-1, 6)
    rec_leaf_lo = boxes[:, :3].astype(np.float64) + off_arr
    assert np.max(np.abs(rec_leaf_lo - leaf_lo)) < 1e-4
    # Two leaves separated by 0.05m must stay strictly distinct in <f4
    assert np.linalg.norm(boxes[1, :3] - boxes[0, :3]) == pytest.approx(0.05, abs=1e-5)
    # JSON axes_m keeps exact float64 world coordinates
    np.testing.assert_allclose(grid_meta["axes_m"]["x"], utm_base[0] + np.array([0.0, 1.0, 2.0, 3.0]), atol=1e-12)


def test_utm_rigid_f32_reference_coordinates_zero_spurious_initial_displacement(tmp_path: Path):
    utm_pos = np.array([520000.123, 3100000.456, 120.789], dtype=np.float64)
    v_local = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], dtype=np.float64)
    tris = np.array([[0, 1, 2]], dtype=np.int32)
    init_pose = np.array([[*utm_pos, 1.0, 0.0, 0.0, 0.0]], dtype=np.float64)
    moved_pose = np.array([[*(utm_pos + np.array([0.005, -0.002, 0.001])), 1.0, 0.0, 0.0, 0.0]], dtype=np.float64)
    # Deliberately store low-precision float32 reference_coordinates (quantization error ~0.125-0.25m at 3.1e6m)
    ref_f32 = (v_local + utm_pos).astype(np.float32)

    # Case A: with rigid_initial_body_poses in static_topology -> exact float64 displacement on step 5
    rel_a = _make_dual_phase_workspace(
        tmp_path / "case_a",
        phases={
            "rigid": {
                "body_poses": moved_pose,
                "time_s": np.array(0.5),
                "step": np.array(5),
            }
        },
        static_topo={
            "rigid_vertices_local": v_local,
            "rigid_triangles": tris,
            "rigid_body_index": np.zeros(3, dtype=np.int32),
            "rigid_reference_coordinates": ref_f32,
            "rigid_initial_body_poses": init_pose,
            "grid_origin_m": np.array([520000.0, 3100000.0, 120.0], dtype=np.float64),
        },
        step=5,
        time_s=0.5,
    )
    meta_a, payload_a = result_preview.load_result_frame_binary(tmp_path / "case_a", rel_a)
    dx = _unpack_phase_scalar(meta_a, payload_a, "rigid", "displacement_x")
    dy = _unpack_phase_scalar(meta_a, payload_a, "rigid", "displacement_y")
    dz = _unpack_phase_scalar(meta_a, payload_a, "rigid", "displacement_z")
    np.testing.assert_allclose(dx, 0.005, atol=1e-5)
    np.testing.assert_allclose(dy, -0.002, atol=1e-5)
    np.testing.assert_allclose(dz, 0.001, atol=1e-5)

    # Case B: without initial_body_poses at step=0 / time=0 -> exact 0.0 displacement
    rel_b = _make_dual_phase_workspace(
        tmp_path / "case_b",
        phases={
            "rigid": {
                "body_poses": init_pose,
                "time_s": np.array(0.0),
                "step": np.array(0),
            }
        },
        static_topo={
            "rigid_vertices_local": v_local,
            "rigid_triangles": tris,
            "rigid_body_index": np.zeros(3, dtype=np.int32),
            "rigid_reference_coordinates": ref_f32,
        },
        step=0,
        time_s=0.0,
    )
    meta_b, payload_b = result_preview.load_result_frame_binary(tmp_path / "case_b", rel_b)
    dmag = _unpack_phase_scalar(meta_b, payload_b, "rigid", "displacement_magnitude")
    np.testing.assert_allclose(dmag, 0.0, atol=1e-7)


def test_preprocess_cad_assets_utm_origin_offset_and_near_origin_zero(tmp_path: Path):
    for label, base_m, expect_nonzero in (
        ("near", np.array([1.0, 2.0, 0.5], dtype=np.float64), False),
        ("utm", np.array([520000.0, 3100000.0, 120.0], dtype=np.float64), True),
    ):
        ws = tmp_path / label
        ws.mkdir()
        created = service.dispatch(
            ws,
            {
                "action": "create_plate",
                "operation_id": str(uuid4()),
                "width_mm": 40,
                "depth_mm": 30,
                "thickness_mm": 10,
                "hole_radius_mm": 3,
            },
        )
        assert created["ok"] is True
        doc_id = created["result"]["document"]["id"]
        folder = ws / "inputs" / "cad-assets-solid"
        folder.mkdir(parents=True)
        pts = base_m + np.array([[0.1234, 0.2345, 0.3456], [0.6789, 0.7891, 0.8912]], dtype=np.float64)
        np.savez(folder / "initial_particles.npz", positions=pts)
        receipt_path = folder / "receipt.json"
        receipt_path.write_text(
            json.dumps(
                {
                    "result": {
                        "representation": "particle_distribution_npz",
                        "role": "solid",
                        "asset_path": "inputs/cad-assets-solid/initial_particles.npz",
                        "source": {"document_id": doc_id, "revision": 1},
                        "world_bounds_m": [*pts.min(axis=0).tolist(), *pts.max(axis=0).tolist()],
                    }
                }
            ),
            encoding="utf-8",
        )
        req = {
            "document_id": doc_id,
            "expected_revision": 1,
            "manifest_path": "inputs/cad-assets-solid/receipt.json",
        }
        prev_meta = preprocess._preview(ws, {**req, "metadata_only": True})["preview"]
        layer_meta, layer_payload = preprocess.load_discretization_layer_binary(
            ws, {**req, "layer": "particles", "phase": "solid"}
        )
        assert prev_meta["origin_offset_m"] == layer_meta["origin_offset_m"]
        if not expect_nonzero:
            assert layer_meta["origin_offset_m"] == [0.0, 0.0, 0.0]
        else:
            assert layer_meta["origin_offset_m"] == [520000.0, 3100001.0, 121.0]
        raw_f32 = np.frombuffer(layer_payload, dtype="<f4").reshape(-1, 3)
        rec = raw_f32.astype(np.float64) + np.asarray(layer_meta["origin_offset_m"], dtype=np.float64)
        assert np.max(np.abs(rec - pts)) < 1e-4


def test_legacy_cad_assets_use_one_verified_origin_across_phases_and_layers(tmp_path):
    created = service.dispatch(tmp_path, dict(action="create_plate", operation_id=str(uuid4()), width_mm=40,
                                              depth_mm=30, thickness_mm=10, hole_radius_mm=3))
    identity = created["result"]["document"]["id"]
    origin = np.array([520000., 3100000., 120.])
    local = np.array([[0., 0.001, 0.], [0.3, 0.002, 0.2]])
    for phase, offset in (("solid", 0), ("fluid", 4)):
        folder = tmp_path / "inputs" / f"cad-assets-{phase}"
        folder.mkdir(parents=True)
        np.savez(folder / "initial_particles.npz", positions=local + offset, domain_origin_m=origin)
        receipt = dict(representation="particle_distribution_npz", role=phase,
                       source=dict(document_id=identity, revision=1))
        (folder / "receipt.json").write_text(json.dumps(dict(result=receipt)), encoding="utf-8")
    req = dict(document_id=identity, expected_revision=1, manifest_path="inputs/cad-assets-solid/receipt.json")
    meta = preprocess._preview(tmp_path, dict(req, metadata_only=True))["preview"]
    full = preprocess._preview(tmp_path, req)["preview"]
    assert meta["origin_offset_m"] == full["origin_offset_m"] == (origin + 2).tolist()
    assert meta["bounds_mm"] == full["bounds_mm"]
    for phase in ("solid", "fluid"):
        header, data = preprocess.load_discretization_layer_binary(tmp_path, dict(req, layer="particles", phase=phase))
        assert header["origin_offset_m"] == meta["origin_offset_m"]
        world = np.frombuffer(data, dtype="<f4").reshape(-1, 3) + origin + 2
        np.testing.assert_allclose(world, np.asarray(full["phases"][phase]["particles_mm"]) / 1000,
                                   atol=2e-7, rtol=0)
    np.savez(folder / "initial_particles.npz", positions=local, domain_origin_m=[1., np.nan, 0.])
    with pytest.raises(CadError, match="invalid"):
        preprocess._preview(tmp_path, dict(req, metadata_only=True))


def test_standalone_vtu_utm_offset_and_nonfinite_scalars(tmp_path: Path, monkeypatch):
    utm_base = np.array([520000.0, 3100000.0, 120.0], dtype=np.float64)
    pts = utm_base + np.array([[0.125, 0.25, 0.5], [1.125, 2.25, 1.5], [2.125, 3.25, 2.5]], dtype=np.float64)
    vtu_dir = tmp_path / "results" / "imported-vtu1"
    vtu_dir.mkdir(parents=True)
    vtu_path = vtu_dir / "solid_0001.vtu"
    pts_str = " ".join(f"{v:.12g}" for v in pts.ravel())
    vtu_path.write_text(
        f"""<?xml version="1.0"?>
<VTKFile type="UnstructuredGrid" version="0.1" byte_order="LittleEndian">
  <UnstructuredGrid>
    <Piece NumberOfPoints="3" NumberOfCells="0">
      <PointData Scalars="pressure">
        <DataArray type="Float64" Name="pressure" NumberOfComponents="1" format="ascii">300.0 nan 350.0</DataArray>
      </PointData>
      <CellData/>
      <Points>
        <DataArray type="Float64" NumberOfComponents="3" format="ascii">{pts_str}</DataArray>
      </Points>
      <Cells>
        <DataArray type="Int32" Name="connectivity" format="ascii"/>
        <DataArray type="Int32" Name="offsets" format="ascii"/>
        <DataArray type="UInt8" Name="types" format="ascii"/>
      </Cells>
    </Piece>
  </UnstructuredGrid>
</VTKFile>
""",
        encoding="utf-8",
    )

    # 1. Direct phase VTU parser (_read_phase_vtu_arrays) on real VTU XML
    vtu_meta, vtu_arrays, _, _ = result_preview._read_phase_vtu_arrays(vtu_path, "solid")
    assert vtu_meta["origin_offset_m"] == [520001.0, 3100002.0, 122.0]
    rec_phase = vtu_arrays["positions"].reshape(-1, 3).astype(np.float64) + np.asarray(vtu_meta["origin_offset_m"])
    assert np.max(np.abs(rec_phase - pts)) < 1e-4
    assert vtu_meta["ranges"]["pressure"] == [300.0, 350.0]
    assert np.isnan(vtu_arrays["scalars"]["pressure"][1])

    # 2. Standalone VTU binary (_vtu_frame_parts) & JSON (load_result_frame)
    pressure_arr = np.array([300.0, np.nan, 350.0], dtype=np.float64)

    def fake_meta(_src):
        return {
            "count": 3,
            "cell_count": 0,
            "point_arrays": {"pressure": {"components": 1, "component_names": []}},
            "cell_arrays": {},
        }

    def fake_read(_src):
        return pts.copy(), {"pressure": pressure_arr.copy()}

    monkeypatch.setattr(result_preview, "_reader", lambda: (fake_meta, fake_read, ValueError))
    rel = "results/imported-vtu1/solid_0001.vtu"
    meta, payload = result_preview.load_result_frame_binary(tmp_path, rel)
    assert meta["origin_offset_m"] == [520001.0, 3100002.0, 122.0]
    assert meta["phases"]["solid"]["origin_offset_m"] == meta["origin_offset_m"]
    pos_off, pos_len = meta["binary_views"]["positions"]
    pos_f32 = np.frombuffer(payload, dtype="<f4", count=pos_len, offset=pos_off).reshape(-1, 3)
    rec = pos_f32.astype(np.float64) + np.asarray(meta["origin_offset_m"], dtype=np.float64)
    assert np.max(np.abs(rec - pts)) < 1e-4

    p_key = next(iter(meta["ranges"]))
    assert meta["ranges"][p_key] == [300.0, 350.0]
    s_off, s_len = meta["binary_views"]["scalars"][p_key]
    p_vals = np.frombuffer(payload, dtype="<f4", count=s_len, offset=s_off)
    assert p_vals[0] == pytest.approx(300.0) and np.isnan(p_vals[1]) and p_vals[2] == pytest.approx(350.0)

    # Pure JSON load_result_frame also handles NaN without failing allow_nan=False
    json_frame = result_preview.load_result_frame(tmp_path, rel)
    assert json.dumps(json_frame, allow_nan=False)
    assert json_frame["ranges"][p_key] == [300.0, 350.0]
    assert json_frame["points"][1][p_key] is None


# ---------------------------------------------------------------------------
# Item 2: Multi-rigid preservation (no English regex deleting retaining_wall)
# ---------------------------------------------------------------------------


def test_rigid_particles_expose_only_motion(tmp_path: Path):
    xyz = np.arange(9, dtype=float).reshape(3, 3)
    rel = _make_dual_phase_workspace(tmp_path, phases={"rigid": {
        "coordinates": xyz, "v": xyz, "displacement": xyz, "stress": np.ones((3, 6)),
        "pressure": xyz[:, 0], "mass": xyz[:, 1], "contact_pressure": xyz[:, 2],
    }})
    meta, payload = result_preview.load_result_frame_binary(tmp_path, rel)
    rigid = meta["phases"]["rigid"]
    assert rigid["representation"] == "particles"
    motion = {f"{k}_{a}" for k in ("displacement", "velocity") for a in ("magnitude", "x", "y", "z")}
    assert {f["key"] for f in rigid["fields"]} == set(rigid["binary_views"]["scalars"]) == motion
    np.testing.assert_array_equal(_unpack_phase_scalar(meta, payload, "rigid", "velocity_y"), xyz[:, 1])


def test_multi_rigid_wall_and_pile_never_silently_filtered(tmp_path: Path):
    # 4 bodies with names that previously triggered enclosure_re (retaining_wall, sea_wall, wall)
    verts = np.array(
        [
            [0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0],  # body 0: pile
            [2.0, 0.0, 0.0], [3.0, 0.0, 0.0], [2.0, 1.0, 0.0],  # body 1: retaining_wall
            [4.0, 0.0, 0.0], [5.0, 0.0, 0.0], [4.0, 1.0, 0.0],  # body 2: sea_wall
            [6.0, 0.0, 0.0], [7.0, 0.0, 0.0], [6.0, 1.0, 0.0],  # body 3: wall
        ],
        dtype=np.float64,
    )
    tris = np.array([[0, 1, 2], [3, 4, 5], [6, 7, 8], [9, 10, 11]], dtype=np.int32)
    b_idx = np.array([0, 0, 0, 1, 1, 1, 2, 2, 2, 3, 3, 3], dtype=np.int32)
    b_names = np.array(["pile", "retaining_wall", "sea_wall", "wall"])
    traction = np.array([100.0, 250.0, 400.0, 550.0], dtype=np.float64)

    rel = _make_dual_phase_workspace(
        tmp_path,
        phases={
            "rigid": {
                "coordinates": verts,
                "triangles": tris,
                "body_index": b_idx,
                "body_names": b_names,
                "contact_normal_traction_pa": traction,
                "time_s": np.array(0.1),
                "step": np.array(1),
            }
        },
        step=1,
        time_s=0.1,
    )
    meta, payload = result_preview.load_result_frame_binary(
        tmp_path, rel, phase_fields={"rigid": "contact_normal_traction"}
    )
    rigid_meta = meta["phases"]["rigid"]
    assert rigid_meta["body_count"] == 4
    assert rigid_meta["total_points"] == 12
    assert rigid_meta["triangle_count"] == 4
    assert rigid_meta["fields"] == []
    assert rigid_meta["ranges"] == rigid_meta["binary_views"]["scalars"] == {}
    assert len(payload) == 12 * 16 + tris.size * 4


# ---------------------------------------------------------------------------
# Item 3: Non-finite scalar range preservation & NaN mask & JSON safety
# ---------------------------------------------------------------------------


def test_nonfinite_scalars_do_not_pollute_ranges_and_json_stays_strict(tmp_path: Path):
    coords = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [2.0, 0.0, 0.0], [3.0, 0.0, 0.0], [4.0, 0.0, 0.0]], dtype=np.float64)
    pressure_pos = np.array([300.0, np.nan, np.inf, -np.inf, 350.0], dtype=np.float64)
    mass_neg_test = np.array([-5e5, np.nan, -1e5, np.inf, -2e5], dtype=np.float64)
    all_nan_vol = np.array([np.nan, np.inf, -np.inf, np.nan, np.nan], dtype=np.float64)

    rel = _make_dual_phase_workspace(
        tmp_path,
        phases={
            "solid": {
                "coordinates": coords,
                "pressure": pressure_pos,
                "mass": mass_neg_test,
                "volume": all_nan_vol,
                "time_s": np.array(0.0),
                "step": np.array(0),
            }
        },
    )
    meta, payload = result_preview.load_result_frame_binary(
        tmp_path, rel, phase_fields={"solid": "pressure"}
    )
    assert meta["phases"]["solid"]["ranges"]["pressure"] == [300.0, 350.0]

    p_arr = _unpack_phase_scalar(meta, payload, "solid", "pressure")
    assert p_arr[0] == pytest.approx(300.0)
    assert np.isnan(p_arr[1]) and np.isnan(p_arr[2]) and np.isnan(p_arr[3])
    assert p_arr[4] == pytest.approx(350.0)

    meta_neg, payload_neg = result_preview.load_result_frame_binary(
        tmp_path, rel, phase_fields={"solid": "mass"}
    )
    assert meta_neg["phases"]["solid"]["ranges"]["mass"] == [-5e5, -1e5]
    m_arr = _unpack_phase_scalar(meta_neg, payload_neg, "solid", "mass")
    assert np.isnan(m_arr[1]) and np.isnan(m_arr[3])

    meta_nan, payload_nan = result_preview.load_result_frame_binary(
        tmp_path, rel, phase_fields={"solid": "volume"}
    )
    assert meta_nan["phases"]["solid"]["ranges"]["volume"] == [0.0, 0.0]
    v_arr = _unpack_phase_scalar(meta_nan, payload_nan, "solid", "volume")
    assert np.all(np.isnan(v_arr))

    # Pure JSON load_result_frame must strictly pass json.dumps(..., allow_nan=False)
    json_frame = result_preview.load_result_frame(tmp_path, rel, phase_fields={"solid": "pressure"})
    encoded = json.dumps(json_frame, allow_nan=False)
    assert encoded
    assert json_frame["phases"]["solid"]["ranges"]["pressure"] == [300.0, 350.0]
    assert json_frame["phases"]["solid"]["scalars"]["pressure"][1] is None
    assert json_frame["phases"]["solid"]["scalars"]["pressure"][2] is None

    json_all_nan = result_preview.load_result_frame(tmp_path, rel, phase_fields={"solid": "volume"})
    assert json.dumps(json_all_nan, allow_nan=False)
    assert json_all_nan["phases"]["solid"]["ranges"]["volume"] == [0.0, 0.0]
    assert all(v is None for v in json_all_nan["phases"]["solid"]["scalars"]["volume"])


# ---------------------------------------------------------------------------
# Item 4: External Chinese-space STL/OBJ copy-in + Model viewport document
# ---------------------------------------------------------------------------


def test_external_chinese_space_stl_and_obj_import_registers_viewport_document(tmp_path: Path):
    ws = tmp_path / "workspace"
    ws.mkdir()
    ext_dir = tmp_path / "外部 模型 资料"
    ext_dir.mkdir()

    # Create external closed tetrahedron STL & quad OBJ
    ext_obj = ext_dir / "块石 边坡.obj"
    ext_obj.write_text(
        "v 0 0 0\nv 1 0 0\nv 0 1 0\nv 0 0 1\nf 1 2 3\nf 1 2 4\nf 2 3 4\nf 3 1 4\n",
        encoding="utf-8",
    )
    res_obj = exchange(
        str(ws),
        {"action": "import_model", "source_path": str(ext_obj), "unit": "m", "operation_id": str(uuid4())},
    )
    assert res_obj["ok"] is True, res_obj
    out = res_obj["result"]
    assert out["watertight"] is True and out["is_closed"] is True
    assert out["vertex_count"] == 4 and out["triangle_count"] == 4
    assert "unified_case_snippet" in out
    assert out["source_path"].startswith("inputs/imported/")
    assert (ws / out["source_path"]).is_file()
    doc = out["document"]
    assert doc["model_type"] == "surface_mesh" and doc["unit"] == "mm"

    # workspace_state lists the document immediately
    state_reply = service.dispatch(ws, {"action": "workspace_state"})
    assert state_reply["ok"] is True
    doc_ids = [d["id"] for d in state_reply["result"]["documents"]]
    assert doc["id"] in doc_ids

    # get_document returns mm-unit display mesh
    doc_reply = service.dispatch(ws, {"action": "get_document", "document_id": doc["id"]})
    assert doc_reply["ok"] is True
    mesh = doc_reply["result"]["mesh"]
    assert len(mesh["vertices"]) == 4 and len(mesh["triangles"]) == 4
    assert len(mesh["face_ids"]) == 4
    assert np.max(np.asarray(mesh["vertices"])) == pytest.approx(1000.0)

    # Binary document_packet works cleanly too
    pkt_reply, pkt_bytes = service.document_packet(ws, {"action": "get_document", "document_id": doc["id"]})
    assert pkt_reply["ok"] is True
    assert "mesh_binary_views" in pkt_reply["result"]
    assert len(pkt_bytes) > 0

    # Same external filename with DIFFERENT content must disambiguate instead of clobbering
    ext_dir2 = tmp_path / "外部 模型 资料 2"
    ext_dir2.mkdir()
    ext_obj2 = ext_dir2 / "块石 边坡.obj"
    ext_obj2.write_text("v 0 0 0\nv 2 0 0\nv 0 2 0\nf 1 2 3\n", encoding="utf-8")
    res_obj2 = exchange(str(ws), {"action": "import_model", "source_path": str(ext_obj2), "unit": "m"})
    assert res_obj2["ok"] is True
    assert res_obj2["result"]["source_path"] != out["source_path"]

    # External binary STL with Chinese + spaces
    ext_stl = ext_dir / "块石 刚体.stl"
    ext_stl.write_bytes(bytes(80) + struct.pack("<I12fH", 1, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0))
    res_stl = exchange(str(ws), {"action": "import_model", "source_path": str(ext_stl), "unit": "m"})
    assert res_stl["ok"] is True
    assert res_stl["result"]["triangle_count"] == 1
    assert res_stl["result"]["document"]["model_type"] == "surface_mesh"


def test_import_model_rejects_traversal_reserved_empty_and_bad_ext(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "secret.stl"
    outside.write_text("solid t\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 1 0 0\nvertex 0 1 0\nendloop\nendfacet\nendsolid")

    # Relative traversal must remain blocked
    r1 = exchange(str(ws), {"action": "import_model", "source_path": "../secret.stl"})
    assert r1["ok"] is False and r1["error"]["code"] == "invalid_parameter"

    # External path containing '..' segment blocked
    r2 = exchange(str(ws), {"action": "import_model", "source_path": str(tmp_path / "sub" / ".." / "secret.stl")})
    assert r2["ok"] is False and r2["error"]["code"] == "invalid_parameter"

    # Nonexistent external file blocked
    r3 = exchange(str(ws), {"action": "import_model", "source_path": str(tmp_path / "missing.stl")})
    assert r3["ok"] is False and r3["error"]["code"] == "invalid_parameter"

    # Directory blocked
    r4 = exchange(str(ws), {"action": "import_model", "source_path": str(tmp_path)})
    assert r4["ok"] is False and r4["error"]["code"] in ("invalid_parameter", "unsupported_format")

    # Unsupported extension blocked
    bad_ext = tmp_path / "note.txt"
    bad_ext.write_text("hello")
    r5 = exchange(str(ws), {"action": "import_model", "source_path": str(bad_ext)})
    assert r5["ok"] is False and r5["error"]["code"] == "unsupported_format"

    # Empty external file blocked
    empty_stl = tmp_path / "empty.stl"
    empty_stl.write_bytes(b"")
    r6 = exchange(str(ws), {"action": "import_model", "source_path": str(empty_stl)})
    assert r6["ok"] is False and r6["error"]["code"] == "invalid_parameter"

    # Windows reserved name blocked
    r7 = exchange(str(ws), {"action": "import_model", "source_path": str(tmp_path / "CON.stl")})
    assert r7["ok"] is False and r7["error"]["code"] == "invalid_parameter"


def test_probe_a_surface_mesh_document_exposes_model_tree_compatible_features(tmp_path: Path):
    """P0-1: surface_mesh documents must always expose parameters.features for frontend model tree & icon resolution."""
    from particraft_cad.service import dispatch
    from particraft_cad.storage import locked_state, save_state

    ws = tmp_path / "ws_probe_a"
    ws.mkdir()
    stl_file = tmp_path / "impactor_hull.stl"
    stl_file.write_text(
        "solid hull\n"
        "  facet normal 0 0 1\n"
        "    outer loop\n"
        "      vertex 0 0 0\n"
        "      vertex 1 0 0\n"
        "      vertex 0 1 0\n"
        "    endloop\n"
        "  endfacet\n"
        "endsolid hull\n",
        encoding="utf-8",
    )
    imp = exchange(
        str(ws),
        {"action": "import_model", "source_path": str(stl_file), "name": "ImpactorHull", "role_tag": "hull_body"},
    )
    assert imp["ok"] is True
    doc_direct = imp["result"]["document"]
    doc_label = doc_direct["name"]
    expected_features = [{"id": "hull_body", "kind": "brep", "label": doc_label, "phase": "rigid"}]
    assert doc_direct["model_type"] == "surface_mesh"
    assert doc_direct["parameters"]["features"] == expected_features

    ws_state = dispatch(str(ws), {"action": "workspace_state"})
    assert ws_state["ok"] is True
    doc_ws = ws_state["result"]["documents"][0]
    assert doc_ws["model_type"] == "surface_mesh"
    assert doc_ws["parameters"]["features"] == expected_features

    got_doc = dispatch(str(ws), {"action": "get_document", "document_id": doc_direct["id"]})
    assert got_doc["ok"] is True
    assert got_doc["result"]["document"]["parameters"]["features"] == expected_features

    # Simulate legacy persisted workspace state missing "features" key on disk
    with locked_state(ws) as (state_path, state):
        for stored_doc in state["documents"].values():
            for rev_params in stored_doc.get("revisions", {}).values():
                rev_params.pop("features", None)
        save_state(state_path, state)

    ws_legacy = dispatch(str(ws), {"action": "workspace_state"})
    assert ws_legacy["ok"] is True
    assert ws_legacy["result"]["documents"][0]["parameters"]["features"] == expected_features
    got_legacy = dispatch(str(ws), {"action": "get_document", "document_id": doc_direct["id"]})
    assert got_legacy["ok"] is True
    assert got_legacy["result"]["document"]["parameters"]["features"] == expected_features


def test_probe_b_real_solver_rigid_displacement_reconstructs_from_step0_poses(tmp_path: Path):
    """P0-2: static_topology.npz without rigid_initial_body_poses must reconstruct float64 ref coords from step-000000/rigid_state.npz."""
    from particraft_cad.result_preview import load_result_frame_binary

    ws = tmp_path / "ws_probe_b"
    out_dir = ws / "results" / "imported-real-solver"
    snaps_dir = out_dir / "snapshots"
    step0_dir = snaps_dir / "step-000000"
    step5_dir = snaps_dir / "step-000005"
    step0_dir.mkdir(parents=True)
    step5_dir.mkdir(parents=True)

    v_local_f32 = np.array(
        [[0.0, 0.0, 0.0], [0.5, 0.0, 0.0], [0.0, 1.0, 0.0]],
        dtype="<f4",
    )
    tris = np.array([[0, 1, 2]], dtype="<i4")
    b_idx = np.zeros(3, dtype="<i4")

    # Large Y = 3,000,000.17 m -> float32 quantizes 3,000,000.17 to 3,000,000.25 (+0.08 m rounding error),
    # so true +0.015 m displacement becomes (3000000.185 - 3000000.25) = -0.065 m (8 cm sign-inverted error!)
    pose0 = np.array([[500_000.0, 3_000_000.17, 12.0, 1.0, 0.0, 0.0, 0.0]], dtype="<f8")
    true_disp_y = 0.015
    pose5 = np.array([[500_000.0, 3_000_000.17 + true_disp_y, 12.0, 1.0, 0.0, 0.0, 0.0]], dtype="<f8")

    world0_f64 = v_local_f32.astype(np.float64) + pose0[0, :3]
    quantized_ref_f32 = world0_f64.astype("<f4")
    naive_dy = (v_local_f32.astype(np.float64) + pose5[0, :3])[:, 1] - quantized_ref_f32.astype(np.float64)[:, 1]
    assert pytest.approx(float(naive_dy[0]), abs=1e-4) == -0.065

    # Real solver static_topology.npz: ONLY <f4 rigid_vertices_local & <f4 rigid_reference_coordinates (NO rigid_initial_body_poses!)
    np.savez(
        out_dir / "static_topology.npz",
        rigid_vertices_local=v_local_f32,
        rigid_reference_coordinates=quantized_ref_f32,
        rigid_triangles=tris,
        rigid_point_body_index=b_idx,
        rigid_body_names=np.array(["impactor"]),
    )
    np.savez(step0_dir / "rigid_state.npz", body_poses=pose0, step=np.int64(0), time_s=np.float64(0.0))
    np.savez(step5_dir / "rigid_state.npz", body_poses=pose5, step=np.int64(5), time_s=np.float64(0.05))

    frames_dir = out_dir / "frames"
    frames_dir.mkdir()
    (frames_dir / "000000.json").write_text(
        json.dumps({"step": 0, "time": 0.0, "phases": {"rigid": "snapshots/step-000000/rigid_state.npz"}}),
        encoding="utf-8",
    )
    (frames_dir / "000001.json").write_text(
        json.dumps({"step": 5, "time": 0.05, "phases": {"rigid": "snapshots/step-000005/rigid_state.npz"}}),
        encoding="utf-8",
    )

    meta5, payload5 = load_result_frame_binary(
        ws,
        "results/imported-real-solver/frames/000001.json",
        phase_fields={"rigid": "displacement_y"},
    )
    dy_vals = _unpack_phase_scalar(meta5, payload5, "rigid", "displacement_y")
    assert np.all(np.abs(dy_vals - true_disp_y) < 1e-6), f"Expected +0.015 m, got {dy_vals}"

    # Fallback test: rename step-000000 -> step-0002 (smallest step-* with internal time_s == 0.0)
    alt_dir = snaps_dir / "step-0002"
    step0_dir.rename(alt_dir)
    meta5_alt, payload5_alt = load_result_frame_binary(
        ws,
        "results/imported-real-solver/frames/000001.json",
        phase_fields={"rigid": "displacement_y"},
    )
    dy_alt = _unpack_phase_scalar(meta5_alt, payload5_alt, "rigid", "displacement_y")
    assert np.all(np.abs(dy_alt - true_disp_y) < 1e-6)


def test_probe_c_dual_phase_10km_threshold_unifies_phase_offsets_and_anchors_sequence(tmp_path: Path):
    """P0-3: Dual-phase straddling 10 km without grid_origin_m must never split solid/water offsets or drift across frames."""
    from particraft_cad.result_preview import load_result_frame_binary

    ws = tmp_path / "ws_probe_c"
    imp_dir = ws / "results" / "imported-wave"
    snaps_dir = imp_dir / "snapshots"
    frames_dir = imp_dir / "frames"
    snaps_dir.mkdir(parents=True)
    frames_dir.mkdir(parents=True)

    # Frame 0: solid in [9995, 9999] (<= 10 km), water in [9999, 10040] (> 10 km), touching at X = 9999.0 m
    solid_f0 = np.array([[9995.0, 1.0, 0.5], [9999.0, 1.0, 0.5]], dtype="<f8")
    water_f0 = np.array([[9999.0, 1.0, 0.5], [10040.0, 1.0, 0.5]], dtype="<f8")
    # Frame 1: wave advances to 10065 m (no grid_origin_m; sequence anchor must keep identical offset!)
    solid_f1 = np.array([[9995.0, 1.0, 0.5], [9999.0, 1.0, 0.5]], dtype="<f8")
    water_f1 = np.array([[9999.0, 1.0, 0.5], [10065.0, 1.0, 0.5]], dtype="<f8")
    # Frame 2: water recedes below 10 km ([9996, 9999.5]) — must still hold sequence offset without 10 km jump!
    solid_f2 = np.array([[9995.0, 1.0, 0.5], [9999.0, 1.0, 0.5]], dtype="<f8")
    water_f2 = np.array([[9996.0, 1.0, 0.5], [9999.5, 1.0, 0.5]], dtype="<f8")

    for idx, (s_pts, w_pts) in enumerate(((solid_f0, water_f0), (solid_f1, water_f1), (solid_f2, water_f2))):
        s_dir = snaps_dir / f"step-{idx:06d}"
        s_dir.mkdir()
        np.savez(s_dir / "solid_state.npz", coordinates=s_pts, velocity=np.zeros_like(s_pts), step=np.int64(idx), time_s=np.float64(idx * 0.1))
        np.savez(s_dir / "water_state.npz", coordinates=w_pts, velocity=np.zeros_like(w_pts), step=np.int64(idx), time_s=np.float64(idx * 0.1))
        (frames_dir / f"{idx:06d}.json").write_text(
            json.dumps(
                {
                    "step": idx,
                    "time": idx * 0.1,
                    "phases": {
                        "solid": f"snapshots/step-{idx:06d}/solid_state.npz",
                        "water": f"snapshots/step-{idx:06d}/water_state.npz",
                    },
                }
            ),
            encoding="utf-8",
        )

    # Load Frame 1 FIRST (out-of-order), then Frame 0, then Frame 2
    f1, p1 = load_result_frame_binary(ws, "results/imported-wave/frames/000001.json", include_grid=True)
    f0, p0 = load_result_frame_binary(ws, "results/imported-wave/frames/000000.json", include_grid=True)
    f2, p2 = load_result_frame_binary(ws, "results/imported-wave/frames/000002.json", include_grid=True)

    off0 = f0["origin_offset_m"]
    assert off0[0] != 0.0
    # 1) Exact intra-frame unity across all phases and inter-frame sequence stability
    for frame in (f0, f1, f2):
        assert frame["origin_offset_m"] == off0
        assert frame["phases"]["solid"]["origin_offset_m"] == off0
        assert frame["phases"]["water"]["origin_offset_m"] == off0

    # 2) Zero solid-water tearing at X = 9999.0 m contact interface in both Frame 0 and Frame 1
    for frame, payload in ((f0, p0), (f1, p1)):
        s_pos = _unpack_phase_positions(frame, payload, "solid").astype(np.float64)
        w_pos = _unpack_phase_positions(frame, payload, "water").astype(np.float64)
        assert abs(s_pos[1, 0] - w_pos[0, 0]) < 1e-6, f"Solid/water torn apart at X=9999: {s_pos[1, 0]} vs {w_pos[0, 0]}"
        assert abs((s_pos[1, 0] + off0[0]) - 9999.0) < 1e-4
        assert abs((w_pos[0, 0] + off0[0]) - 9999.0) < 1e-4

