"""HUB-087 J3-Host-1 tests: mesh/rigid on-demand column pruning & byte-exact equivalence."""
from __future__ import annotations

import json
from pathlib import Path
import struct
import time

import numpy as np
import pytest

from particraft_cad import result_preview as reader
from particraft_cad.errors import CadError


def _cube_mesh() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    verts = np.array(
        [
            [0.0, 0.0, 0.0],
            [0.2, 0.0, 0.0],
            [0.2, 0.2, 0.0],
            [0.0, 0.2, 0.0],
            [0.0, 0.0, 0.4],
            [0.2, 0.0, 0.4],
            [0.2, 0.2, 0.4],
            [0.0, 0.2, 0.4],
        ],
        dtype=np.float64,
    )
    tris = np.array(
        [
            [0, 2, 1], [0, 3, 2],
            [4, 5, 6], [4, 6, 7],
            [0, 1, 5], [0, 5, 4],
            [3, 7, 6], [3, 6, 2],
            [0, 4, 7], [0, 7, 3],
            [1, 2, 6], [1, 6, 5],
        ],
        dtype=np.int32,
    )
    face_ids = np.array([0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5], dtype=np.int32)
    return verts, tris, face_ids


def _write_rigid_contact_frame(root: Path, *, with_sibling_contact: bool = True) -> tuple[str, Path, Path]:
    folder = root / "results" / "imported-j3-rigid"
    out_dir = folder / "output"
    step_dir = out_dir / "snapshots" / "step-000005"
    frames_dir = folder / "frames"
    step_dir.mkdir(parents=True, exist_ok=True)
    frames_dir.mkdir(parents=True, exist_ok=True)

    verts, tris, face_ids = _cube_mesh()
    rng = np.random.default_rng(8701)
    n_verts = len(verts)
    n_tris = len(tris)

    np.savez_compressed(
        out_dir / "static_topology.npz",
        rigid_vertices_local=verts,
        rigid_reference_coordinates=verts - np.array([0.0, 0.0, 0.05]),
        rigid_triangles=tris,
        rigid_point_body_index=np.zeros(n_verts, dtype=np.int32),
        rigid_face_ids=face_ids,
        rigid_body_names=np.array(["rigid_pile"]),
    )

    rigid_path = step_dir / "rigid_state.npz"
    contact_path = step_dir / "contact_state.npz"

    # 30 deg rotation around Z + translation
    ang = np.radians(30.0)
    pose = np.array([[0.15, -0.05, 0.25, np.cos(ang / 2.0), 0.0, 0.0, np.sin(ang / 2.0)]], dtype=np.float64)
    twists = np.array([[0.2, -0.1, -0.5, 0.0, 0.0, 1.2]], dtype=np.float64)
    fn_cell = rng.normal(scale=120.0, size=(n_tris, 3)).astype(np.float64)
    ft_cell = rng.normal(scale=45.0, size=(n_tris, 3)).astype(np.float64)
    pn_pa = rng.uniform(0.0, 5.0e4, size=(n_tris,)).astype(np.float64)
    tt_pa = rng.normal(scale=1.5e4, size=(n_tris, 3)).astype(np.float64)

    rigid_kwargs = dict(
        body_poses=pose,
        body_twists=twists,
        step=np.array(5, dtype=np.int32),
        time_s=np.array(0.25, dtype=np.float64),
    )
    if with_sibling_contact:
        np.savez_compressed(
            contact_path,
            contact_normal_traction_pa=pn_pa,
            contact_tangent_traction_pa=tt_pa,
            contact_normal_force=fn_cell,
            contact_tangent_force=ft_cell,
        )
    else:
        rigid_kwargs.update(
            contact_normal_traction_pa=pn_pa,
            contact_tangent_traction_pa=tt_pa,
            contact_normal_force=fn_cell,
            contact_tangent_force=ft_cell,
        )
    np.savez_compressed(rigid_path, **rigid_kwargs)

    rel = "results/imported-j3-rigid/frames/000001.json"
    (frames_dir / "000001.json").write_text(
        json.dumps({
            "schema": "particraft.unified-dual-phase-frame/1",
            "step": 5,
            "time": 0.25,
            "time_unit": "s",
            "phases": {"rigid": "output/snapshots/step-000005/rigid_state.npz"},
        }),
        encoding="utf-8",
    )
    return rel, rigid_path, contact_path


def _extract_view(payload: bytes, view: list[int], dtype: str) -> np.ndarray:
    off, length = view
    return np.frombuffer(payload, dtype=dtype, count=length, offset=off)


@pytest.mark.parametrize("sibling", [True, False])
def test_rigid_position_only_and_single_field_prune_io_and_match_full_bytes(tmp_path: Path, monkeypatch, sibling):
    rel, rigid_path, _ = _write_rigid_contact_frame(tmp_path, with_sibling_contact=sibling)

    # 1. Default packet and independent full-catalog reference
    full_meta, full_raw = reader.load_result_frame_binary(tmp_path, rel)
    full_rigid = full_meta["phases"]["rigid"]
    field_keys = [f["key"] for f in full_rigid["fields"]]
    assert set(field_keys) == set(full_rigid["ranges"]) == set(full_rigid["binary_views"]["scalars"]) == {
        f"{name}_{axis}" for name in ("velocity", "displacement") for axis in ("magnitude", "x", "y", "z")
    }
    _, (sources, needed, _) = reader._phase_plan(rigid_path, "rigid", None)
    reference, arrays, _, _ = reader._read_phase_npz_arrays(
        rigid_path, "rigid", (sources, needed | set(sources.values()), sources)
    )

    # Track every NPZ file opened and every column decompressed
    opened_files: list[str] = []
    read_cols: list[tuple[str, str]] = []
    orig_load = np.load
    orig_getitem = np.lib.npyio.NpzFile.__getitem__

    def tracked_load(file, *args, **kwargs):
        opened_files.append(Path(file).name)
        return orig_load(file, *args, **kwargs)

    def tracked_getitem(self, key):
        fname = Path(getattr(self.zip, "filename", "unknown")).name
        read_cols.append((fname, key))
        return orig_getitem(self, key)

    monkeypatch.setattr(np, "load", tracked_load)
    monkeypatch.setattr(np.lib.npyio.NpzFile, "__getitem__", tracked_getitem)

    # 2. Pure-geometry / uniformColor mode: requested == "position"
    opened_files.clear()
    read_cols.clear()
    pos_meta, pos_raw = reader.load_result_frame_binary(tmp_path, rel, phase_fields={"rigid": "position"})
    pos_rigid = pos_meta["phases"]["rigid"]

    assert "contact_state.npz" not in opened_files
    assert all(col != "body_twists" for _, col in read_cols)
    assert all(not col.startswith("contact_") for _, col in read_cols)
    assert pos_rigid["binary_views"]["scalars"] == {}
    assert pos_rigid["ranges"] == {}
    assert pos_rigid["fields"] == full_rigid["fields"]
    assert pos_rigid["total_points"] == full_rigid["total_points"]
    assert pos_rigid["triangle_count"] == full_rigid["triangle_count"]
    assert pos_rigid["bounding_box"] == full_rigid["bounding_box"]
    assert _extract_view(pos_raw, pos_rigid["binary_views"]["positions"], "<f4").tobytes() == _extract_view(
        full_raw, full_rigid["binary_views"]["positions"], "<f4"
    ).tobytes()
    assert _extract_view(pos_raw, pos_rigid["binary_views"]["particle_ids"], "<u4").tobytes() == _extract_view(
        full_raw, full_rigid["binary_views"]["particle_ids"], "<u4"
    ).tobytes()
    assert _extract_view(pos_raw, pos_rigid["binary_views"]["triangles"], "<u4").tobytes() == _extract_view(
        full_raw, full_rigid["binary_views"]["triangles"], "<u4"
    ).tobytes()

    # 3. Single-field mode for EVERY field in the rigid catalog
    for key in field_keys:
        opened_files.clear()
        read_cols.clear()
        part_meta, part_raw = reader.load_result_frame_binary(tmp_path, rel, phase_fields={"rigid": key})
        part_rigid = part_meta["phases"]["rigid"]

        assert part_rigid["fields"] == full_rigid["fields"]
        assert part_rigid["ranges"] == {key: reference["ranges"][key]}
        assert list(part_rigid["binary_views"]["scalars"].keys()) == [key]
        assert _extract_view(part_raw, part_rigid["binary_views"]["positions"], "<f4").tobytes() == _extract_view(
            full_raw, full_rigid["binary_views"]["positions"], "<f4"
        ).tobytes()
        assert _extract_view(part_raw, part_rigid["binary_views"]["triangles"], "<u4").tobytes() == _extract_view(
            full_raw, full_rigid["binary_views"]["triangles"], "<u4"
        ).tobytes()
        assert _extract_view(part_raw, part_rigid["binary_views"]["scalars"][key], "<f4").tobytes() == arrays["scalars"][key].tobytes()

        assert "contact_state.npz" not in opened_files
        assert all(not col.startswith("contact_") for _, col in read_cols)
        assert any(col == "body_twists" for _, col in read_cols) == key.startswith("velocity_")


def test_direct_coordinate_mesh_float32_preserves_float64_crease_and_contact_equivalence(tmp_path: Path, monkeypatch):
    """Direct float32 coordinates + triangles mesh must match unplanned full read byte-for-byte."""
    folder = tmp_path / "results" / "imported-j3-mesh"
    step_dir = folder / "output" / "step_000001"
    frames_dir = folder / "frames"
    step_dir.mkdir(parents=True, exist_ok=True)
    frames_dir.mkdir(parents=True, exist_ok=True)

    verts, tris, face_ids = _cube_mesh()
    rng = np.random.default_rng(8702)
    mesh_path = step_dir / "solid_state.npz"
    np.savez_compressed(
        mesh_path,
        coordinates=verts.astype(np.float32),
        triangles=tris,
        face_ids=face_ids,
        velocity=rng.normal(size=(len(verts), 3)).astype(np.float64),
        stress=rng.normal(scale=1e5, size=(len(verts), 6)).astype(np.float64),
        contact_normal_force=rng.normal(scale=50.0, size=(len(tris), 3)).astype(np.float64),
        contact_tangent_force=rng.normal(scale=20.0, size=(len(tris), 3)).astype(np.float64),
        mass=rng.uniform(0.1, 1.0, size=(len(verts),)).astype(np.float64),
        step=np.array(1, dtype=np.int32),
        time_s=np.array(0.05, dtype=np.float64),
    )
    rel = "results/imported-j3-mesh/frames/000001.json"
    (frames_dir / "000001.json").write_text(
        json.dumps({"step": 1, "time": 0.05, "phases": {"solid": "output/step_000001/solid_state.npz"}}),
        encoding="utf-8",
    )

    # Compare against explicitly unplanned (_read_phase_npz_arrays with plan=None) reference
    unplanned_meta, unplanned_arrays, _, _ = reader._read_phase_npz_arrays(mesh_path, "solid", plan=None)
    full_meta, full_raw = reader.load_result_frame_binary(tmp_path, rel)
    full_solid = full_meta["phases"]["solid"]
    assert full_solid["fields"] == unplanned_meta["fields"]
    assert _extract_view(full_raw, full_solid["binary_views"]["positions"], "<f4").tobytes() == unplanned_arrays["positions"].tobytes()
    assert _extract_view(full_raw, full_solid["binary_views"]["triangles"], "<u4").tobytes() == unplanned_arrays["triangles"].tobytes()

    reads: list[str] = []
    orig_getitem = np.lib.npyio.NpzFile.__getitem__
    monkeypatch.setattr(np.lib.npyio.NpzFile, "__getitem__", lambda self, k: (reads.append(k), orig_getitem(self, k))[1])

    # Single contact traction computed from contact_normal_force fallback skips velocity/stress/tangent_force/mass
    reads.clear()
    part_meta, part_raw = reader.load_result_frame_binary(tmp_path, rel, phase_fields={"solid": "contact_normal_traction"})
    assert "contact_normal_force" in reads
    assert "stress" not in reads and "velocity" not in reads and "contact_tangent_force" not in reads and "mass" not in reads
    part_solid = part_meta["phases"]["solid"]
    assert part_solid["fields"] == unplanned_meta["fields"]
    assert _extract_view(part_raw, part_solid["binary_views"]["scalars"]["contact_normal_traction"], "<f4").tobytes() == (
        unplanned_arrays["scalars"]["contact_normal_traction"].tobytes()
    )

    # Position-only skips ALL scalar & contact columns
    reads.clear()
    pos_meta, _ = reader.load_result_frame_binary(tmp_path, rel, phase_fields={"solid": "position"})
    assert "stress" not in reads and "velocity" not in reads and "contact_normal_force" not in reads and "contact_tangent_force" not in reads
    assert pos_meta["phases"]["solid"]["binary_views"]["scalars"] == {}


def test_published_rigid_rejects_contact_and_unknown_fields(tmp_path: Path):
    _, rigid_path, _ = _write_rigid_contact_frame(tmp_path, with_sibling_contact=True)
    published = ["position", "velocity", "displacement", "contact_normal_traction"]

    _, plan_pos = reader._phase_plan(rigid_path, "rigid", "position", published=published)
    assert plan_pos is not None
    assert plan_pos[2] == {}

    for key in ("contact_normal_traction", "nonexistent_scalar"):
        with pytest.raises(CadError) as exc_info:
            reader._phase_plan(rigid_path, "rigid", key, published=published)
        assert exc_info.value.code == "field_unavailable"


def _write_raw_appended_vtu(path: Path, positions: np.ndarray, scalars_map: dict[str, np.ndarray]) -> None:
    """Write a valid UInt64 raw-appended VTU snapshot with Points and PointData arrays."""
    pts_f64 = np.ascontiguousarray(positions, dtype="<f8")
    appended = bytearray(b"_")
    pts_off = 0
    pts_bytes = pts_f64.tobytes()
    appended += struct.pack("<Q", len(pts_bytes)) + pts_bytes

    pd_tags: list[str] = []
    for name, arr in scalars_map.items():
        a_f64 = np.ascontiguousarray(arr, dtype="<f8")
        ncomp = 1 if a_f64.ndim == 1 else int(a_f64.shape[1])
        off = len(appended) - 1
        raw_b = a_f64.tobytes()
        appended += struct.pack("<Q", len(raw_b)) + raw_b
        pd_tags.append(
            f'<DataArray type="Float64" Name="{name}" NumberOfComponents="{ncomp}" format="appended" offset="{off}"/>'
        )

    xml_head = (
        '<?xml version="1.0"?>'
        '<VTKFile type="UnstructuredGrid" version="1.0" byte_order="LittleEndian" header_type="UInt64">'
        '<UnstructuredGrid>'
        f'<Piece NumberOfPoints="{len(pts_f64)}" NumberOfCells="0">'
        f'<PointData>{"".join(pd_tags)}</PointData>'
        '<Points>'
        f'<DataArray type="Float64" Name="Points" NumberOfComponents="3" format="appended" offset="{pts_off}"/>'
        '</Points>'
        '<Cells>'
        '<DataArray type="Int64" Name="connectivity" format="ascii"/>'
        '<DataArray type="Int64" Name="offsets" format="ascii"/>'
        '<DataArray type="UInt8" Name="types" format="ascii"/>'
        '</Cells>'
        '</Piece>'
        '</UnstructuredGrid>'
        '<AppendedData encoding="raw">'
    ).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(xml_head + bytes(appended) + b"</AppendedData></VTKFile>")


def test_vtu_standalone_and_dual_phase_position_fast_path_packs_zero_scalars(tmp_path: Path, monkeypatch):
    """[SR-P1-5] Both standalone .vtu and dual-phase .vtu snapshots must pack 0 scalar columns on requested == 'position'."""
    n_pts = 500
    rng = np.random.default_rng(8715)
    pts = rng.uniform(-1.0, 1.0, size=(n_pts, 3)).astype(np.float64)
    pressure = rng.normal(scale=1e4, size=(n_pts,)).astype(np.float64)
    vel = rng.normal(size=(n_pts, 3)).astype(np.float64)

    # --- Part A: Standalone .vtu via _vtu_frame_parts ---
    standalone_vtu = tmp_path / "results" / "imported-33333333-3333-4333-8333-333333333333" / "frame0.vtu"
    standalone_rel = "results/imported-33333333-3333-4333-8333-333333333333/frame0.vtu"
    _write_raw_appended_vtu(standalone_vtu, pts, {"pressure": pressure, "velocity": vel})

    class _FakeErr(Exception):
        pass

    read_points_calls: list[str] = []

    def fake_meta(_src):
        return {
            "count": n_pts,
            "cell_count": 0,
            "point_arrays": {
                "pressure": {"components": 1, "component_names": []},
                "velocity": {"components": 3, "component_names": ["X", "Y", "Z"]},
            },
            "cell_arrays": {},
        }

    def fake_read(_src):
        read_points_calls.append("called")
        return pts, {"pressure": pressure, "velocity": vel}

    # Mark fake_read as mpm_integration.vtu_reader so _vtu_frame_parts takes the real _read_vtu_points_only fast-path!
    fake_read.__module__ = "mpm_integration.vtu_reader"
    monkeypatch.setattr(reader, "_reader", lambda: (fake_meta, fake_read, _FakeErr))

    decoded_arrays: list[str] = []
    orig_decode = reader._decode_vtu_data_array

    def tracked_decode(elem, *args, **kwargs):
        decoded_arrays.append(elem.attrib.get("Name", ""))
        return orig_decode(elem, *args, **kwargs)

    monkeypatch.setattr(reader, "_decode_vtu_data_array", tracked_decode)

    vtu_meta, vtu_raw = reader.load_result_frame_binary(
        tmp_path, standalone_rel, phase_fields={"solid": "position"}
    )
    assert read_points_calls == []  # Did not invoke full VTK PointData reader!
    assert decoded_arrays == ["Points"]  # Decoded ONLY Points, 0 PointData arrays!
    assert vtu_meta["binary_views"]["scalars"] == {}
    assert vtu_meta["phases"]["solid"]["binary_views"]["scalars"] == {}
    assert vtu_meta["ranges"] == {}
    assert len(vtu_meta["fields"]) == 4  # pressure + velocity [X/Y/Z] catalog preserved from header!
    assert len(vtu_raw) == n_pts * 16  # 12 bytes <f4 positions + 4 bytes <u4 particle_ids, 0 scalar bytes!

    # Tight budget fitting 0 scalar columns (but too small for 1 scalar column) MUST succeed for 'position'
    meta_bytes_len = len(
        json.dumps({"ok": True, "result": {"result_frame": vtu_meta}}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )
    tight_budget = 12 + meta_bytes_len + n_pts * 16 + 64
    assert tight_budget < 12 + meta_bytes_len + n_pts * 20
    tight_meta, tight_raw = reader.load_result_frame_binary(
        tmp_path, standalone_rel, phase_fields={"solid": "position"}, max_packet_bytes=tight_budget
    )
    assert tight_meta["binary_views"]["scalars"] == {} and len(tight_raw) == n_pts * 16

    rigid_rel = standalone_rel.replace("frame0.vtu", "rigid_state.vtu")
    _write_raw_appended_vtu(tmp_path / rigid_rel, pts, {"pressure": pressure, "velocity": vel})
    rigid_meta, raw = reader.load_result_frame_binary(tmp_path, rigid_rel)
    assert rigid_meta["fields"] == reader.load_result_frame(tmp_path, rigid_rel)["fields"]
    assert [f["label"] for f in rigid_meta["fields"]] == ["velocity [X]", "velocity [Y]", "velocity [Z]"]
    assert len(raw) == n_pts * (16 + 3 * 4)

    # --- Part B: Dual-phase .vtu snapshot via _frame_parts & _read_phase_vtu_arrays ---
    dual_folder = tmp_path / "results" / "imported-vtu-dual"
    dual_vtu = dual_folder / "output" / "step-000001" / "solid_state.vtu"
    _write_raw_appended_vtu(dual_vtu, pts, {"pressure": pressure, "velocity": vel})
    dual_frame_rel = "results/imported-vtu-dual/frames/000001.json"
    (dual_folder / "frames").mkdir(parents=True, exist_ok=True)
    (dual_folder / "frames" / "000001.json").write_text(
        json.dumps({"step": 1, "time": 0.02, "phases": {"solid": "output/step-000001/solid_state.vtu"}}),
        encoding="utf-8",
    )

    full_dual_meta, _ = reader.load_result_frame_binary(tmp_path, dual_frame_rel)
    decoded_arrays.clear()
    dual_pos_meta, dual_pos_raw = reader.load_result_frame_binary(
        tmp_path, dual_frame_rel, phase_fields={"solid": "position"}
    )
    assert decoded_arrays == ["Points"]  # Zero scalar DataArrays decoded!
    solid_pos_phase = dual_pos_meta["phases"]["solid"]
    assert solid_pos_phase["binary_views"]["scalars"] == {}
    assert solid_pos_phase["ranges"] == {}
    assert solid_pos_phase["fields"] == full_dual_meta["phases"]["solid"]["fields"]
    assert len(dual_pos_raw) == n_pts * 16


def test_vtu_default_catalog_and_explicit_derived_values(tmp_path):
    path = tmp_path / "solid_state.vtu"
    xyz = np.arange(9, dtype=float).reshape(3, 3)
    stress = np.arange(18, dtype=float).reshape(3, 6)
    _write_raw_appended_vtu(path, xyz, {"stress": stress, "volume": xyz[:, 1], "mass": xyz[:, 2],
                                        "velocity_m_per_s": xyz, "displacement_m": xyz})
    h, arrays, _, _ = reader._read_phase_vtu_arrays(path, "solid")
    assert not {"mass", "volume", "stress_mean"}.intersection(arrays["scalars"])
    assert "stress_zz" in arrays["scalars"]
    for key, expected in (("mass", xyz[:, 2]), ("volume", xyz[:, 1]), ("stress_mean", stress[:, :3].mean(axis=1))):
        single, data, _, _ = reader._read_phase_vtu_arrays(path, "solid", requested=key)
        assert single["fields"] == h["fields"]
        assert list(data["scalars"]) == [key]
        np.testing.assert_allclose(data["scalars"][key], expected)
    meta, rigid, _, _ = reader._read_phase_vtu_arrays(path, "rigid")
    assert {f["key"] for f in meta["fields"]} == set(rigid["scalars"]) == {
        f"{k}_{axis}" for k in ("velocity", "displacement") for axis in ("magnitude", "x", "y", "z")
    }
