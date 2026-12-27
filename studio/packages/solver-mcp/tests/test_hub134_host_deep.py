"""Deep unit tests for HUB-134 solver-mcp and plotting fixes (Items 1, 4, 5, 7)."""
from __future__ import annotations

import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from PIL import Image
import pytest

import particraft_plot as pp
from particraft_cad import service as cad_service
from tianix_solver_mcp import (
    input_preview,
    integration_tools as tools,
    native_results,
    precision_cad,
    result_analytics,
    unified_results,
)


# ---------------------------------------------------------------------------
# Item 1: result_analytics.py UTM rigid <f4 reference_coordinates fix
# ---------------------------------------------------------------------------


def test_result_analytics_utm_rigid_f32_reference_coords_no_spurious_displacement(tmp_path: Path):
    utm_pos = np.array([520000.123, 3100000.456, 120.789], dtype=np.float64)
    v_local = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], dtype=np.float64)
    tris = np.array([[0, 1, 2]], dtype=np.int32)
    init_pose = np.array([[*utm_pos, 1.0, 0.0, 0.0, 0.0]], dtype=np.float64)
    moved_pose = np.array([[*(utm_pos + np.array([0.005, 0.0, 0.0])), 1.0, 0.0, 0.0, 0.0]], dtype=np.float64)
    ref_f32 = (v_local + utm_pos).astype(np.float32)

    # Case 1: static_topology carries rigid_initial_body_poses -> exact 0.005 m displacement
    snap1 = tmp_path / "rigid_step5.npz"
    np.savez(snap1, body_poses=moved_pose, step=np.array(5), time_s=np.array(0.5))
    static_topo = {
        "rigid_vertices_local": v_local,
        "rigid_triangles": tris,
        "rigid_body_index": np.zeros(3, dtype=np.int32),
        "rigid_reference_coordinates": ref_f32,
        "rigid_initial_body_poses": init_pose,
    }
    raw_positions = result_analytics._apply_rigid_pose(v_local, np.zeros(3, dtype=np.int64), {"body_poses": moved_pose})
    with np.load(snap1, allow_pickle=False) as data:
        vals, vecs, _, _, _ = result_analytics._extract_field_from_npz(
            data, static_topo, {}, "rigid_surface", "displacement", "magnitude",
            raw_positions, None, 3, tris, step_val=5, time_val=0.5,
        )
    np.testing.assert_allclose(vals, 0.005, atol=1e-9)
    np.testing.assert_allclose(vecs[:, 0], 0.005, atol=1e-9)

    # Case 2: no initial pose, step == 0 -> exact 0.0 displacement (not ~0.25m float32 error)
    snap0 = tmp_path / "rigid_step0.npz"
    np.savez(snap0, body_poses=init_pose, step=np.array(0), time_s=np.array(0.0))
    topo_no_init = {k: v for k, v in static_topo.items() if k != "rigid_initial_body_poses"}
    raw_pos0 = result_analytics._apply_rigid_pose(v_local, np.zeros(3, dtype=np.int64), {"body_poses": init_pose})
    with np.load(snap0, allow_pickle=False) as data:
        vals0, _, _, _, _ = result_analytics._extract_field_from_npz(
            data, topo_no_init, {}, "rigid_surface", "displacement", "magnitude",
            raw_pos0, None, 3, tris, step_val=0, time_val=0.0,
        )
    np.testing.assert_allclose(vals0, 0.0, atol=1e-12)


# ---------------------------------------------------------------------------
# Item 4: precision_cad import_model live step + external Chinese path
# ---------------------------------------------------------------------------


def test_precision_cad_import_external_obj_sets_live_step_and_viewport_doc(tmp_path: Path, monkeypatch):
    ws = tmp_path / "proj"
    ws.mkdir()
    ext_dir = tmp_path / "桌面 模型"
    ext_dir.mkdir()
    ext_obj = ext_dir / "地形 网格.obj"
    ext_obj.write_text("v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n", encoding="utf-8")

    def fake_register(root, name, args):
        assert name == "register_solver_asset" and (root / args["path"]).is_file()
        return {"document_asset": {"role": args["role"], "artifact_id": "surf-1"}}

    monkeypatch.setattr(tools, "invoke", fake_register)
    result = precision_cad.invoke(
        ws,
        "import_precision_cad_geometry",
        {"source_path": str(ext_obj), "unit": "m", "role_tag": "slope_surface"},
    )
    assert result["ok"] is True
    assert result["document_asset"]["role"] == "slope_surface"
    assert result["document"]["model_type"] == "surface_mesh"
    assert result["triangle_count"] == 1 and result["vertex_count"] == 3
    assert result["watertight"] is False

    live = cad_service.read_live_status(ws)
    assert live is not None
    assert live["document_id"] == result["document"]["id"]
    assert any(step["label"] == "导入外部三维几何" for step in live["steps"])


# ---------------------------------------------------------------------------
# Item 5: input_preview.py .obj rigid mesh parsing (quads + transforms + octree)
# ---------------------------------------------------------------------------


def test_input_preview_obj_rigid_mesh_quads_and_closed_exclusion(tmp_path: Path):
    # Unit cube in OBJ using quad faces (6 quads -> 12 triangles via fan triangulation)
    cube_obj = tmp_path / "block.obj"
    cube_obj.write_text(
        "\n".join(
            [
                "v 0 0 0",
                "v 1 0 0",
                "v 1 1 0",
                "v 0 1 0",
                "v 0 0 1",
                "v 1 0 1",
                "v 1 1 1",
                "v 0 1 1",
                "f 1 4 3 2",
                "f 5 6 7 8",
                "f 1 2 6 5",
                "f 2 3 7 6",
                "f 3 4 8 7",
                "f 4 1 5 8",
            ]
        ),
        encoding="utf-8",
    )
    params = {
        "grid": {
            "kind": "octree",
            "cells": [4, 4, 4],
            "lengths_m": [1.0, 1.0, 1.0],
            "max_level": 1,
            "adapt": {
                "mode": "explicit",
                "every_steps": 5,
                "contact_zones": [
                    {
                        "rigids": ["cube_obj"],
                        "near_media_only": False,
                        "bands": [{"level": 1, "distance_m": 0.15}],
                    }
                ],
            },
        },
        "fluid": {"initial": {"kind": "box", "npp_cell": 1, "bounds_m": [0.0, 0.0, 0.0, 1.0, 1.0, 1.0]}},
        "rigids": [
            {
                "id": "cube_obj",
                "mesh": "block.obj",
                "mesh_scale": 0.5,
                "initial_pose": {"translation_m": [0.25, 0.25, 0.25], "quaternion_wxyz": [1.0, 0.0, 0.0, 0.0]},
                "surface_mode": "closed",
            }
        ],
    }
    manifest_path, manifest = input_preview._unified_preview(tmp_path, params, "valid", "")
    assert len(manifest.get("rigids") or []) == 1
    assert manifest["rigids"][0]["triangle_count"] == 12
    # Octree refinement around the OBJ rigid mesh must produce more than 4*4*4 = 64 leaves
    assert manifest["grid"]["leaf_count"] > 64
    verts = np.load(manifest_path.parent / manifest["rigids"][0]["vertices"])
    np.testing.assert_allclose(verts.min(axis=0), [0.25, 0.25, 0.25], atol=1e-6)
    np.testing.assert_allclose(verts.max(axis=0), [0.75, 0.75, 0.75], atol=1e-6)
    # Closed cube occupying [0.25, 0.75]^3 excludes interior fluid particles
    pts = np.load(manifest_path.parent / "positions.npy")
    inside = np.all((pts > 0.25 + 1e-6) & (pts < 0.75 - 1e-6), axis=1)
    assert not np.any(inside)


# ---------------------------------------------------------------------------
# Item 7a: unified_results._snapshot zero full-array decompression probe
# ---------------------------------------------------------------------------


def test_unified_results_snapshot_reads_headers_without_decompressing_arrays(tmp_path: Path, monkeypatch):
    snap = tmp_path / "solid_state.npz"
    n = 256
    np.savez_compressed(
        snap,
        coordinates=np.zeros((n, 3), dtype=np.float64),
        velocity=np.ones((n, 3), dtype=np.float32),
        stress=np.zeros((n, 6), dtype=np.float64),
        pressure=np.full(n, 100.0, dtype=np.float32),
        mass=np.ones(n, dtype=np.float64),
        time_s=np.array(1.25, dtype=np.float64),
    )

    accessed_keys: list[str] = []
    real_load = np.load

    class _CountingNpz:
        def __init__(self, inner):
            self._inner = inner
            self.files = inner.files
            self.zip = inner.zip

        def __getitem__(self, key):
            accessed_keys.append(key)
            return self._inner[key]

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return self._inner.__exit__(*exc)

    monkeypatch.setattr(unified_results.np, "load", lambda *a, **kw: _CountingNpz(real_load(*a, **kw)))
    t_val, fields = unified_results._snapshot(snap, "solid")
    assert t_val == pytest.approx(1.25)
    # Only the scalar time_s may be decompressed; ZERO particle arrays!
    assert accessed_keys == ["time_s"]
    field_map = {f["id"]: f for f in fields}
    assert set(field_map) >= {"position", "velocity", "stress", "pressure", "mass"}
    assert field_map["velocity"]["data_type"] == "float32"
    assert field_map["pressure"]["data_type"] == "float32"
    assert field_map["position"]["data_type"] == "float64"
    assert field_map["stress"]["components"] == ["xx", "yy", "zz", "xy", "xz", "yz"]


# ---------------------------------------------------------------------------
# Item 7b: save_gif & save_gif_animation bounded streaming for generators
# ---------------------------------------------------------------------------


def test_particraft_plot_save_gif_streams_figures_with_bounded_memory_and_order(tmp_path: Path):
    plt.close("all")
    peak_open_figs = 0

    def fig_stream(total: int):
        nonlocal peak_open_figs
        for i in range(total):
            fig = plt.figure(figsize=(1.0, 1.0), dpi=32)
            # Encode monotonic color channel in facecolor so frame order can be verified
            fig.patch.set_facecolor((i / max(total - 1, 1), 0.2, 0.5))
            peak_open_figs = max(peak_open_figs, len(plt.get_fignums()))
            yield fig

    out = pp.save_gif(fig_stream(60), tmp_path / "stream.gif", max_frames=10, dpi=32)
    assert out.is_file()
    # At most 1 figure alive at a time (closed immediately after encoding each frame)
    assert peak_open_figs <= 1
    assert len(plt.get_fignums()) == 0

    with Image.open(out) as im:
        assert im.n_frames == 10
        reds = []
        for idx in range(im.n_frames):
            im.seek(idx)
            r, _g, _b = im.convert("RGB").getpixel((0, 0))
            reds.append(r)
        assert reds[0] <= 5 and reds[-1] >= 250
        assert reds == sorted(reds)

    # Also test generator with explicit frame_times (known count)
    peak_open_figs = 0
    times = [i * 0.1 for i in range(40)]
    out2 = pp.save_gif(fig_stream(40), tmp_path / "stream_times.gif", frame_times=times, max_frames=8, dpi=32)
    assert peak_open_figs <= 1
    assert len(plt.get_fignums()) == 0
    with Image.open(out2) as im2:
        assert im2.n_frames == 8


def test_native_results_save_gif_animation_streams_generator_and_keeps_list_parity(tmp_path: Path):
    def arr_gen(n: int):
        for i in range(n):
            yield np.full((16, 16, 3), fill_value=int(round(i * 255 / max(n - 1, 1))), dtype=np.uint8)

    # Unknown-length generator
    rec = native_results.save_gif_animation(arr_gen(150), tmp_path / "gen.gif", speed=1.0, max_frames=15)
    assert rec["source_frame_count"] == 150
    assert rec["encoded_frame_count"] == 15
    assert rec["selected_indices"][0] == 0 and rec["selected_indices"][-1] == 149
    assert rec["selected_indices"] == sorted(set(rec["selected_indices"]))
    with Image.open(rec["path"]) as im:
        assert im.n_frames == 15
        vals = []
        for k in range(im.n_frames):
            im.seek(k)
            vals.append(im.convert("RGB").getpixel((0, 0))[0])
        assert vals[0] == 0 and vals[-1] == 255 and vals == sorted(vals)

    # List input preserves 100% deterministic uniform step sampling
    frames_list = list(arr_gen(41))
    rec_list = native_results.save_gif_animation(frames_list, tmp_path / "list.gif", speed=1.0, max_frames=9)
    assert rec_list["selected_indices"] == [0, 5, 10, 15, 20, 25, 30, 35, 40]
    assert rec_list["durations_ms"][:-1] == [900] * 8


def test_probe_b_result_analytics_reconstructs_large_coord_rigid_disp_from_step0_snapshot(tmp_path: Path):
    """P0-2: result_analytics must reconstruct <f8 reference coords from step-000000/rigid_state.npz when static_topology lacks initial poses."""
    from tianix_solver_mcp import result_analytics as ra

    case_dir = tmp_path / "real_solver_case"
    out_dir = case_dir / "output"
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

    pose0 = np.array([[500_000.0, 3_000_000.17, 12.0, 1.0, 0.0, 0.0, 0.0]], dtype="<f8")
    true_dy = 0.015
    pose5 = np.array([[500_000.0, 3_000_000.17 + true_dy, 12.0, 1.0, 0.0, 0.0, 0.0]], dtype="<f8")
    quantized_ref_f32 = (v_local_f32.astype(np.float64) + pose0[0, :3]).astype("<f4")

    # Static topology WITHOUT rigid_initial_body_poses (exact real solver layout)
    np.savez(
        out_dir / "static_topology.npz",
        rigid_vertices_local=v_local_f32,
        rigid_reference_coordinates=quantized_ref_f32,
        rigid_triangles=tris,
        rigid_point_body_index=b_idx,
        rigid_body_names=np.array(["hull"]),
    )
    np.savez(step0_dir / "rigid_state.npz", body_poses=pose0, step=np.int64(0), time_s=np.float64(0.0))
    np.savez(step5_dir / "rigid_state.npz", body_poses=pose5, step=np.int64(5), time_s=np.float64(0.05))

    class _LocalClient:
        def local_artifact(self, ref: dict) -> Path:
            return case_dir / ref["path"]

    client = _LocalClient()
    manifest = {
        "datasets": [
            {
                "id": "rigid_surface",
                "phase": "rigid_surface",
                "samples": [
                    {
                        "coordinates": {"step": 0, "time": 0.0},
                        "representations": [{"format_id": "mpm.native.npz", "artifact": {"path": "output/snapshots/step-000000/rigid_state.npz"}}],
                    },
                    {
                        "coordinates": {"step": 5, "time": 0.05},
                        "representations": [{"format_id": "mpm.native.npz", "artifact": {"path": "output/snapshots/step-000005/rigid_state.npz"}}],
                    },
                ],
            }
        ],
    }
    dataset = manifest["datasets"][0]
    topo_cache: dict = {}

    frame5 = ra._load_frame_lossless(
        case_dir,
        client,
        manifest,
        dataset,
        dataset["samples"][1],
        "displacement",
        ra._normalize_component("y"),
        topo_cache=topo_cache,
    )
    assert np.all(np.abs(frame5["values"] - true_dy) < 1e-6), f"Expected +0.015 m, got {frame5['values']}"

    frame5_dy_alias = ra._load_frame_lossless(
        case_dir,
        client,
        manifest,
        dataset,
        dataset["samples"][1],
        "displacement_y",
        "magnitude",
        topo_cache=topo_cache,
    )
    assert np.all(np.abs(frame5_dy_alias["values"] - true_dy) < 1e-6)

    frame5_mag = ra._load_frame_lossless(
        case_dir,
        client,
        manifest,
        dataset,
        dataset["samples"][1],
        "displacement",
        "magnitude",
        topo_cache=topo_cache,
    )
    assert np.all(np.abs(frame5_mag["values"] - true_dy) < 1e-6)

    # Fallback: smallest step-* directory with time_s == 0.0 when step-000000 directory is absent
    alt0_dir = snaps_dir / "step-0000"
    step0_dir.rename(alt0_dir)
    dataset["samples"][0]["representations"][0]["artifact"]["path"] = "output/snapshots/step-0000/rigid_state.npz"
    frame5_alt = ra._load_frame_lossless(
        case_dir,
        client,
        manifest,
        dataset,
        dataset["samples"][1],
        "displacement",
        ra._normalize_component("y"),
        topo_cache={},
    )
    assert np.all(np.abs(frame5_alt["values"] - true_dy) < 1e-6)


def test_probe_a_and_c_host_surface_mesh_features_and_dual_phase_10km_unity(tmp_path: Path):
    """P0-1 & P0-3 cross-package regression assertions for surface_mesh features and 10 km dual-phase offset unity."""
    from particraft_cad.exchange import exchange
    from particraft_cad.result_preview import load_result_frame_binary
    from particraft_cad.service import dispatch

    # Probe A: imported .obj surface_mesh exposes parameters.features compatible with frontend model tree
    ws_cad = tmp_path / "ws_cad"
    ws_cad.mkdir()
    obj_path = tmp_path / "barge.obj"
    obj_path.write_text("v 0 0 0\nv 2 0 0\nv 0 2 0\nf 1 2 3\n", encoding="utf-8")
    res_imp = exchange(str(ws_cad), {"action": "import_model", "source_path": str(obj_path), "name": "Barge", "role_tag": "barge_hull"})
    assert res_imp["ok"] is True
    doc_label = res_imp["result"]["document"]["name"]
    state = dispatch(str(ws_cad), {"action": "workspace_state"})
    assert state["ok"] is True
    doc = state["result"]["documents"][0]
    assert doc["model_type"] == "surface_mesh"
    assert doc["parameters"]["features"] == [{"id": "barge_hull", "kind": "brep", "label": doc_label, "phase": "rigid"}]

    # Probe C: dual-phase straddling 10 km with computational_domain anchor and no grid_origin_m
    ws_res = tmp_path / "ws_res"
    run_dir = ws_res / "results" / "imported-run10k"
    (run_dir / "snapshots" / "s0").mkdir(parents=True)
    (run_dir / "snapshots" / "s1").mkdir(parents=True)
    (run_dir / "frames").mkdir(parents=True)

    comp_dom = {
        "bounding_box": [[9990.0, 0.0, 0.0], [10050.0, 10.0, 10.0]],
        "grid": {"kind": "uniform", "axes_m": {"x": [9990.0, 10020.0, 10050.0], "y": [0.0, 10.0], "z": [0.0, 10.0]}},
    }
    np.savez(run_dir / "snapshots" / "s0" / "solid.npz", coordinates=np.array([[9995.0, 1.0, 1.0], [9999.0, 1.0, 1.0]], dtype="<f8"))
    np.savez(run_dir / "snapshots" / "s0" / "water.npz", coordinates=np.array([[9999.0, 1.0, 1.0], [10040.0, 1.0, 1.0]], dtype="<f8"))
    np.savez(run_dir / "snapshots" / "s1" / "solid.npz", coordinates=np.array([[9995.0, 1.0, 1.0], [9999.0, 1.0, 1.0]], dtype="<f8"))
    np.savez(run_dir / "snapshots" / "s1" / "water.npz", coordinates=np.array([[10002.0, 1.0, 1.0], [10048.0, 1.0, 1.0]], dtype="<f8"))

    for idx in (0, 1):
        (run_dir / "frames" / f"{idx:06d}.json").write_text(
            json.dumps(
                {
                    "step": idx,
                    "time": float(idx),
                    "computational_domain": comp_dom,
                    "phases": {"solid": f"snapshots/s{idx}/solid.npz", "water": f"snapshots/s{idx}/water.npz"},
                }
            ),
            encoding="utf-8",
        )

    fr0, _ = load_result_frame_binary(ws_res, "results/imported-run10k/frames/000000.json", include_grid=True)
    fr1, _ = load_result_frame_binary(ws_res, "results/imported-run10k/frames/000001.json", include_grid=True)
    assert fr0["origin_offset_m"] == [10020.0, 5.0, 5.0]
    assert fr1["origin_offset_m"] == [10020.0, 5.0, 5.0]
    assert fr0["phases"]["solid"]["origin_offset_m"] == fr0["phases"]["water"]["origin_offset_m"] == [10020.0, 5.0, 5.0]
    assert fr0["computational_domain"]["grid"]["origin_offset_m"] == [10020.0, 5.0, 5.0]
    assert fr1["computational_domain"]["grid"]["origin_offset_m"] == [10020.0, 5.0, 5.0]

