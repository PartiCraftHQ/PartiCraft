"""HUB-087 J3-Host-2 & J3-Host-3 tests: lossless float64 analytics, path isolation, and model_view slimming."""
from __future__ import annotations

import csv
import hashlib
import json
import math
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from particraft_agent.agent import Session
from particraft_agent.context_compiler import compile_context
from particraft_agent.model_protocol import sanitize_tool_schema_for_provider
from particraft_agent.state_ledger import HistoryReader, project_model_view, receipt
from particraft_agent.tools import Tool
from tianix_solver_mcp import integration_tools as tools


def _write_synthetic_unified_run(run_dir: Path, *, frame_count: int = 4) -> dict:
    """Create a synthetic dual-phase + rigid + varying-count (AMR/inflow) run with exact float64 truth."""
    out_dir = run_dir / "output"
    snaps = out_dir / "snapshots"
    snaps.mkdir(parents=True, exist_ok=True)

    # Static topology: solid_mass + rigid cube
    verts = np.array(
        [
            [0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [1.0, 1.0, 0.0], [0.0, 1.0, 0.0],
            [0.0, 0.0, 1.0], [1.0, 0.0, 1.0], [1.0, 1.0, 1.0], [0.0, 1.0, 1.0],
        ],
        dtype=np.float64,
    )
    tris = np.array([[0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7]], dtype=np.int32)
    np.savez_compressed(
        out_dir / "static_topology.npz",
        rigid_vertices_local=verts,
        rigid_triangles=tris,
        rigid_point_body_index=np.zeros(len(verts), dtype=np.int32),
    )

    files_list: list[str] = []
    truth: dict = {"solid": [], "water": [], "rigid": []}

    for fi in range(frame_count):
        step = fi * 10
        t_s = fi * 0.125
        step_dir = snaps / f"step-{step:06d}"
        step_dir.mkdir(parents=True, exist_ok=True)

        # Solid phase: varying particle count (simulating adaptive octree / inflow) + inactive + NaN/Inf
        # Base 6 particles + fi extra particles entered later
        n_solid = 6 + fi
        pids = np.array([100 + i for i in range(n_solid)], dtype=np.int64)
        coords = np.zeros((n_solid, 3), dtype=np.float64)
        for i in range(n_solid):
            coords[i] = [0.1 * i + 0.01 * fi, 0.2 * i, 0.05 * fi + 1e-11 * i]

        # Exact float64 velocity with sub-float32 perturbation (1.0 + 1e-11)
        vel = np.zeros((n_solid, 3), dtype=np.float64)
        for i in range(n_solid):
            vel[i] = [1.0 + 0.5 * i + 0.25 * fi + 1.234567890123e-11, -0.3 * i, 0.4 * fi]

        # Exact 6-comp Voigt stress
        stress = np.zeros((n_solid, 6), dtype=np.float64)
        for i in range(n_solid):
            sxx = 1000.0 * (i + 1) + 50.0 * fi + 1e-9
            syy = 400.0 * (i + 1)
            szz = 200.0 * (i + 1)
            sxy = 150.0 * (i + 1)
            stress[i] = [sxx, syy, szz, sxy, 0.0, 0.0]

        active = np.ones(n_solid, dtype=np.int32)
        active[1] = 0  # pid=101 inactive — must be completely excluded even with huge value!
        vel[1] = [99999.0, 99999.0, 99999.0]
        stress[1] = [1e12, 0.0, 0.0, 0.0, 0.0, 0.0]

        # pid=102 is active but has NaN velocity — must count in active_count, excluded from finite_count & stats!
        vel[2] = [np.nan, 0.0, 0.0]
        # pid=103 is active with +Inf stress[0]
        stress[3, 0] = np.inf

        solid_p = step_dir / "solid_state.npz"
        np.savez_compressed(
            solid_p,
            coordinates=coords,
            velocity=vel,
            stress=stress,
            particle_id=pids,
            active=active,
            step=np.array(step, dtype=np.int32),
            time_s=np.array(t_s, dtype=np.float64),
        )
        files_list.append(solid_p.relative_to(run_dir).as_posix())

        # Water phase: exact float64 hydrostatic pressure
        w_coords = np.array(
            [[0.0, 0.0, 0.0], [0.0, 0.0, 0.5], [0.0, 0.0, 1.0], [1.0, 0.0, 0.0]],
            dtype=np.float64,
        )
        w_pids = np.array([200, 201, 202, 203], dtype=np.int64)
        w_press = np.array(
            [9810.0 + 100.0 * fi + 3.141592653589e-10, 4905.0 + 50.0 * fi, 0.0, 9810.0 + 100.0 * fi],
            dtype=np.float64,
        )
        water_p = step_dir / "water_state.npz"
        np.savez_compressed(
            water_p,
            coordinates=w_coords,
            pressure=w_press,
            particle_id=w_pids,
            step=np.array(step, dtype=np.int32),
            time_s=np.array(t_s, dtype=np.float64),
        )
        files_list.append(water_p.relative_to(run_dir).as_posix())

        # Rigid phase with face contact force
        rigid_p = step_dir / "rigid_state.npz"
        fn = np.array([[0.0, 0.0, 100.0 * (fi + 1)], [0.0, 0.0, 200.0 * (fi + 1)], [0.0, 0.0, -50.0], [0.0, 0.0, -25.0]], dtype=np.float64)
        np.savez_compressed(
            rigid_p,
            body_poses=np.array([[0.0, 0.0, 0.1 * fi, 1.0, 0.0, 0.0, 0.0]], dtype=np.float64),
            contact_normal_force=fn,
            step=np.array(step, dtype=np.int32),
            time_s=np.array(t_s, dtype=np.float64),
        )
        files_list.append(rigid_p.relative_to(run_dir).as_posix())

        truth["solid"].append(dict(step=step, time_s=t_s, pids=pids, coords=coords, vel=vel, stress=stress, active=active))
        truth["water"].append(dict(step=step, time_s=t_s, pids=w_pids, coords=w_coords, pressure=w_press))

    (run_dir / "result.json").write_text(
        json.dumps({
            "schema_version": "1.1",
            "solver": "coupled",
            "name": "hub087-j3-analytic",
            "state": "completed",
            "files": {"snapshots": files_list},
        }),
        encoding="utf-8",
    )
    return truth


def test_stats_exact_float64_precision_masks_inactive_and_nan(tmp_path: Path):
    run_dir = tmp_path / "runs" / "case1"
    truth = _write_synthetic_unified_run(run_dir, frame_count=4)
    rel_res = "runs/case1/result.json"

    # 1. Velocity magnitude on last frame (frame 3): check machine precision < 1e-12
    res = tools.invoke(tmp_path, "get_solver_results", {
        "run_result_path": rel_res,
        "query": "stats",
        "phase": "solid",
        "field_id": "velocity",
        "component": "magnitude",
        "frame": "last",
    })
    assert res["ok"] is True
    assert res["precision"] == "float64" and res["lossy"] is False
    assert res["phase"] == "solid" and res["unit"] == "m/s"
    assert res["frame_index"] == 3 and res["step"] == 30 and res["time_s"] == pytest.approx(0.375)

    t3 = truth["solid"][3]
    keep = t3["active"] > 0
    v_act = t3["vel"][keep]
    p_act = t3["coords"][keep]
    id_act = t3["pids"][keep]
    mags = np.sqrt(v_act[:, 0] ** 2 + v_act[:, 1] ** 2 + v_act[:, 2] ** 2)
    fin = np.isfinite(mags)
    f_vals = mags[fin]

    assert res["active_count"] == int(keep.sum()) == 8  # 9 total - 1 inactive
    assert res["finite_count"] == int(fin.sum()) == 7   # 8 active - 1 NaN
    assert abs(res["min"] - float(np.min(f_vals))) < 1e-12
    assert abs(res["max"] - float(np.max(f_vals))) < 1e-12
    assert abs(res["mean"] - float(np.mean(f_vals))) < 1e-12
    assert abs(res["std"] - float(np.std(f_vals))) < 1e-12
    assert abs(res["l2_norm"] - float(np.linalg.norm(f_vals))) < 1e-12
    q05, q50, q95 = np.quantile(f_vals, [0.05, 0.50, 0.95])
    assert abs(res["quantiles"]["p05"] - float(q05)) < 1e-12
    assert abs(res["quantiles"]["p50"] - float(q50)) < 1e-12
    assert abs(res["quantiles"]["p95"] - float(q95)) < 1e-12
    assert res["argmin"]["particle_id"] == int(id_act[fin][np.argmin(f_vals)])
    assert res["argmax"]["particle_id"] == int(id_act[fin][np.argmax(f_vals)])
    assert res["argmax"]["position_m"] == pytest.approx(p_act[fin][np.argmax(f_vals)].tolist(), abs=1e-14)

    # 2. Vector component=0 verifies sub-float32 precision (1e-11 delta would be destroyed by float32!)
    res_vx = tools.invoke(tmp_path, "get_solver_results", {
        "run_result_path": rel_res,
        "query": "stats",
        "phase": "solid",
        "field_id": "velocity",
        "component": 0,
        "frame": 0,
    })
    expected_min_vx = 1.0 + 1.234567890123e-11
    assert abs(res_vx["min"] - expected_min_vx) < 1e-14
    assert abs(float(np.float32(expected_min_vx)) - expected_min_vx) > 1e-12  # proves float64, not float32

    # 2b. Rigid face contact_normal_force stats work directly in float64
    res_rigid = tools.invoke(tmp_path, "get_solver_results", {
        "run_result_path": rel_res,
        "query": "stats",
        "phase": "rigid",
        "field_id": "contact_normal_force",
        "component": "magnitude",
        "frame": 3,
    })
    assert res_rigid["ok"] is True and res_rigid["phase"] == "rigid_surface"
    assert res_rigid["spatial_scope"] == "face_group_local_contact"
    assert res_rigid["sampled_step_count"] == 1 and res_rigid["temporal_sampling"] == "snapshots"
    assert abs(res_rigid["max"] - 800.0) < 1e-12
    assert abs(res_rigid["min"] - 25.0) < 1e-12

    # 3. Stress von Mises masks +Inf particle (pid=103) and inactive particle (pid=101)
    res_vm = tools.invoke(tmp_path, "get_solver_results", {
        "run_result_path": rel_res,
        "query": "stats",
        "phase": "solid",
        "field_id": "stress_von_mises",
        "frame": 0,
    })
    assert res_vm["active_count"] == 5 and res_vm["finite_count"] == 4
    s0 = truth["solid"][0]["stress"][0]
    vm0 = math.sqrt(0.5 * ((s0[0] - s0[1]) ** 2 + (s0[1] - s0[2]) ** 2 + (s0[2] - s0[0]) ** 2 + 6.0 * s0[3] ** 2))
    assert abs(res_vm["min"] - vm0) < 1e-10

    # 4. Water phase alias "fluid" + hydrostatic pressure exact float64
    res_w = tools.invoke(tmp_path, "get_solver_results", {
        "run_result_path": rel_res,
        "query": "stats",
        "phase": "fluid",
        "field_id": "pressure",
        "frame": 0,
    })
    assert res_w["phase"] == "water"
    assert abs(res_w["max"] - (9810.0 + 3.141592653589e-10)) < 1e-12


def test_probe_by_particle_ids_and_spatial_point_radius(tmp_path: Path):
    run_dir = tmp_path / "runs" / "case2"
    truth = _write_synthetic_unified_run(run_dir, frame_count=3)
    rel_res = "runs/case2/result.json"

    # Particle ID probe: active valid (100), inactive (101 -> not found), NaN (102 -> finite=False), missing (999)
    res = tools.invoke(tmp_path, "get_solver_results", {
        "run_result_path": rel_res,
        "query": "probe",
        "phase": "solid",
        "field_id": "velocity",
        "component": 0,
        "frame": 1,
        "particle_ids": [100, 101, 102, 999],
    })
    by_id = {p["particle_id"]: p for p in res["particles"]}
    assert by_id[100]["found"] is True and by_id[100]["finite"] is True
    assert abs(by_id[100]["value"] - (1.25 + 1.234567890123e-11)) < 1e-14
    assert by_id[101]["found"] is False  # inactive masked out
    assert by_id[102]["found"] is True and by_id[102]["finite"] is False and by_id[102]["value"] is None
    assert by_id[999]["found"] is False

    # Spatial point probe with k_nearest=2 and radius_m=0.6 on water phase
    sp_res = tools.invoke(tmp_path, "get_solver_results", {
        "run_result_path": rel_res,
        "query": "probe",
        "phase": "water",
        "field_id": "pressure",
        "frame": 0,
        "point_m": [0.0, 0.0, 0.2],
        "k_nearest": 2,
        "radius_m": 0.6,
    })
    sp = sp_res["spatial_probe"]
    assert len(sp["nearest"]) == 2
    assert sp["nearest"][0]["particle_id"] == 200 and abs(sp["nearest"][0]["distance_m"] - 0.2) < 1e-14
    assert sp["nearest"][1]["particle_id"] == 201 and abs(sp["nearest"][1]["distance_m"] - 0.3) < 1e-14

    nb = sp["neighborhood"]
    assert nb["sample_count"] == 2
    p0 = 9810.0 + 3.141592653589e-10
    p1 = 4905.0
    expected_idw = (p0 / 0.2 + p1 / 0.3) / (1.0 / 0.2 + 1.0 / 0.3)
    assert abs(nb["mean"] - 0.5 * (p0 + p1)) < 1e-12
    assert abs(nb["idw_value"] - expected_idw) < 1e-12


def test_time_series_tracking_aggregate_bounded_inline_and_csv_export(tmp_path: Path):
    run_dir = tmp_path / "runs" / "case3"
    _write_synthetic_unified_run(run_dir, frame_count=4)
    rel_res = "runs/case3/result.json"

    # 1. Cross-frame tracking of pid=107 (only enters at frame 2 due to inflow/AMR!)
    ts_pid = tools.invoke(tmp_path, "get_solver_results", {
        "run_result_path": rel_res,
        "query": "time_series",
        "phase": "solid",
        "field_id": "velocity",
        "component": 0,
        "particle_ids": [107],
    })
    assert ts_pid["mode"] == "particle_track"
    assert len(ts_pid["series"]) == 4
    assert ts_pid["series"][0][2] is None and ts_pid["series"][1][2] is None
    assert abs(ts_pid["series"][2][2] - (1.0 + 0.5 * 7 + 0.25 * 2 + 1.234567890123e-11)) < 1e-13
    assert abs(ts_pid["series"][3][2] - (1.0 + 0.5 * 7 + 0.25 * 3 + 1.234567890123e-11)) < 1e-13
    assert ts_pid["global_max"]["frame_index"] == 3

    # 2. Spatial fixed-point time series + save_csv_path
    ts_pt = tools.invoke(tmp_path, "get_solver_results", {
        "run_result_path": rel_res,
        "query": "time_series",
        "phase": "water",
        "field_id": "pressure",
        "point_m": [0.0, 0.0, 0.05],
        "save_csv_path": "results/water_probe_ts.csv",
    })
    assert ts_pt["csv_path"] == "results/water_probe_ts.csv"
    csv_file = tmp_path / "results" / "water_probe_ts.csv"
    assert csv_file.is_file()
    with csv_file.open("r", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    assert rows[0] == ["time_s", "frame_index", "value", "distance_m", "particle_id"]
    assert len(rows) == 5  # header + 4 frames
    assert abs(float(rows[4][2]) - (9810.0 + 300.0 + 3.141592653589e-10)) < 1e-12

    # 3. Path traversal in save_csv_path must be rejected
    with pytest.raises(ValueError):
        tools.invoke(tmp_path, "get_solver_results", {
            "run_result_path": rel_res,
            "query": "time_series",
            "phase": "water",
            "field_id": "pressure",
            "save_csv_path": "../escape.csv",
        })

    # 4. Large 150-frame series stays bounded <= 120 inline while full 150 rows go to CSV
    big_run = tmp_path / "runs" / "big150"
    out_dir = big_run / "output" / "snapshots"
    out_dir.mkdir(parents=True)
    flist = []
    for fi in range(150):
        sd = out_dir / f"step-{fi:06d}"
        sd.mkdir()
        p = sd / "water_state.npz"
        np.savez(p, coordinates=np.array([[0.0, 0.0, 0.0]]), pressure=np.array([float(fi) * 10.0]), time_s=np.array(fi * 0.01))
        flist.append(p.relative_to(big_run).as_posix())
    (big_run / "result.json").write_text(json.dumps({
        "schema_version": "1.1", "solver": "coupled", "name": "big150", "state": "completed",
        "files": {"snapshots": flist},
    }), encoding="utf-8")

    ts_big = tools.invoke(tmp_path, "get_solver_results", {
        "run_result_path": "runs/big150/result.json",
        "query": "time_series",
        "phase": "water",
        "field_id": "pressure",
        "metric": "max",
        "save_csv_path": "big150_max.csv",
    })
    assert ts_big["frame_count"] == 150
    assert ts_big["sampled_count"] <= 120
    assert ts_big["inline_truncated"] is True
    assert ts_big["series"][0][1] == 0 and ts_big["series"][-1][1] == 149
    assert len((tmp_path / ts_big["csv_path"]).read_text("utf-8").splitlines()) == 151  # header + all 150 frames


def test_run_result_path_enforces_project_and_sibling_conversation_isolation(tmp_path: Path):
    project = tmp_path / "proj"
    conv_a = project / "conversations" / "对话-A"
    conv_b = project / "conversations" / "对话-B"
    shared_run = project / "shared_runs" / "ok_run"
    outside_run = tmp_path / "outside_run"

    for d in (conv_a, conv_b, shared_run, outside_run):
        d.mkdir(parents=True, exist_ok=True)
    (conv_a / "conversation.json").write_text(json.dumps({"project": {"rootPath": str(project)}}), encoding="utf-8")
    (conv_b / "conversation.json").write_text(json.dumps({"project": {"rootPath": str(project)}}), encoding="utf-8")

    _write_synthetic_unified_run(conv_a / "my_run", frame_count=1)
    _write_synthetic_unified_run(conv_b / "secret_run", frame_count=1)
    _write_synthetic_unified_run(shared_run, frame_count=1)
    _write_synthetic_unified_run(outside_run, frame_count=1)

    # Own conversation run: allowed
    ok1 = tools.invoke(conv_a, "get_solver_results", {
        "run_result_path": "my_run/result.json",
        "query": "stats", "phase": "water", "field_id": "pressure",
    })
    assert ok1["ok"] is True

    # Shared non-conversation project run: allowed (and writes no .particraft into project root)
    ok2 = tools.invoke(conv_a, "get_solver_results", {
        "run_result_path": str(shared_run / "result.json"),
        "query": "stats", "phase": "water", "field_id": "pressure",
    })
    assert ok2["ok"] is True
    assert not (project / ".particraft").exists()

    # Sibling conversation run (relative or absolute): BLOCKED
    with pytest.raises(ValueError, match="跨会话"):
        tools.invoke(conv_a, "get_solver_results", {
            "run_result_path": "../对话-B/secret_run/result.json",
            "query": "stats", "phase": "water", "field_id": "pressure",
        })
    with pytest.raises(ValueError, match="跨会话"):
        tools.invoke(conv_a, "get_solver_results", {
            "run_result_path": str(conv_b / "secret_run" / "result.json"),
            "query": "stats", "phase": "water", "field_id": "pressure",
        })

    # Outside project root: BLOCKED
    with pytest.raises(ValueError, match="越界"):
        tools.invoke(conv_a, "get_solver_results", {
            "run_result_path": str(outside_run / "result.json"),
            "query": "stats", "phase": "water", "field_id": "pressure",
        })


def test_get_solver_results_schema_flattens_zero_combinators_across_three_dialects():
    entry = next(t for t in tools.TOOLS if t[0] == "get_solver_results")
    for dialect in ("chat", "anthropic", "gemini"):
        sanitized = sanitize_tool_schema_for_provider(entry[2], protocol=dialect)
        dumped = json.dumps(sanitized)
        for kw in ('"oneOf":', '"anyOf":', '"allOf":'):
            assert kw not in dumped, f"{kw} leaked in dialect={dialect}"


def test_registered_job_id_and_lossless_vtu_analytics(tmp_path: Path, monkeypatch):
    """Registered job_id works for both NPZ and lossless float64 VTU representations."""
    vtu_path = tmp_path / "frame0.vtu"
    vtu_xml = """<?xml version="1.0"?>
<VTKFile type="UnstructuredGrid" version="0.1" byte_order="LittleEndian">
  <UnstructuredGrid>
    <FieldData>
      <DataArray type="Float64" Name="TimeValue" NumberOfTuples="1" format="ascii">0.5</DataArray>
    </FieldData>
    <Piece NumberOfPoints="3" NumberOfCells="0">
      <Points>
        <DataArray type="Float64" NumberOfComponents="3" format="ascii">0 0 0 1 0 0 0 2 0</DataArray>
      </Points>
      <PointData>
        <DataArray type="Int64" Name="particle_id" format="ascii">10 20 30</DataArray>
        <DataArray type="Float64" Name="pressure" format="ascii">100.000000000012 200.0 300.0</DataArray>
      </PointData>
      <Cells>
        <DataArray type="Int32" Name="connectivity" format="ascii"></DataArray>
        <DataArray type="Int32" Name="offsets" format="ascii"></DataArray>
        <DataArray type="UInt8" Name="types" format="ascii"></DataArray>
      </Cells>
    </Piece>
  </UnstructuredGrid>
</VTKFile>
"""
    vtu_path.write_text(vtu_xml, encoding="utf-8")
    vtu_sha = hashlib.sha256(vtu_path.read_bytes()).hexdigest()

    manifest = {
        "protocol_version": "1.0.0",
        "job_id": "job-vtu-1",
        "revision": "rev-vtu-1",
        "complete": True,
        "datasets": [
            {
                "id": "water",
                "label": "液相粒子",
                "fields": [{"id": "pressure", "unit": "Pa", "association": {"spatial": True, "entity_set": "water"}}],
                "sample_index": {
                    "count": 1,
                    "inline": [
                        {
                            "id": "s-0",
                            "coordinates": {"time": 0.5},
                            "field_ids": ["pressure"],
                            "representations": [
                                {
                                    "format_id": "mpm.native.vtu",
                                    "format_version": "1.0.0",
                                    "artifact": {"artifact_id": "art-vtu-0", "sha256": vtu_sha},
                                    "lossy": False,
                                }
                            ],
                        }
                    ],
                },
            }
        ],
        "artifacts": [{"artifact_id": "art-vtu-0", "sha256": vtu_sha, "display_name": "frame0.vtu"}],
    }

    class FakeClient:
        workspace_id = "ws-1"

        def results(self, job_id, revision=None):
            return manifest

        def local_artifact(self, ref):
            assert ref["artifact_id"] == "art-vtu-0" and ref["sha256"] == vtu_sha
            return vtu_path

    state = {"workspace_id": "ws-1", "job_id": "job-vtu-1", "jobs": {"job-vtu-1": {"workspace_id": "ws-1"}}}
    monkeypatch.setattr(tools, "_checked_result_context", lambda root, ref, guard: (FakeClient(), state, "job-vtu-1", None))
    monkeypatch.setattr(tools, "_manifest", lambda root, client, st, jid: (manifest, tmp_path / "m.json"))

    res = tools.invoke(tmp_path, "get_solver_results", {
        "job_id": "job-vtu-1",
        "query": "stats",
        "phase": "water",
        "field_id": "pressure",
    })
    assert res["ok"] is True and res["precision"] == "float64"
    assert abs(res["min"] - 100.000000000012) < 1e-13
    assert res["argmax"]["particle_id"] == 30 and res["argmax"]["position_m"] == [0.0, 2.0, 0.0]


def test_j3_host_3_high_freq_result_tools_compact_model_view_and_preserve_refs(tmp_path: Path):
    ws = tmp_path / "conv"
    ws.mkdir()
    abs_manifest = str(ws / ".particraft" / "result-manifests" / "job-1" / "manifest.json")
    abs_run_dir = str(ws / "results" / "imported-1")

    # 1. Bloated get_solver_job payload (200 events + huge parameters + 20 diagnostic artifacts)
    job_raw = {
        "ok": True,
        "summary": "作业运行中（已输出 12 帧）。",
        "finished": False,
        "job_link": "tianix-job:mpm:job-1",
        "job": {
            "job_id": "job-1",
            "status": "running",
            "progress": 0.48,
            "step": 1200,
            "time_s": 0.48,
            "frame_count": 12,
            "parameters": {"huge_blob": "x" * 10000},
            "diagnostic_artifacts": [
                {"artifact_id": f"diag-{i}", "display_name": f"log_{i}.txt", "role": "diagnostic", "size_bytes": 1024}
                for i in range(20)
            ],
        },
        "events": {
            "next_seq": 200,
            "events": [
                {"seq": i, "type": "progress", "message": f"step {i} ok", "extra": "pad" * 20}
                for i in range(199)
            ] + [{"seq": 199, "type": "warning", "level": "warning", "message": "dt reduced near contact"}],
        },
    }

    # 2. Bloated get_solver_results default overview/page payload
    results_raw = {
        "ok": True,
        "summary": "已读取真实结果清单。",
        "counts": {"datasets": 2, "fields": 16, "artifacts": 250},
        "manifest": {"job_id": "job-1", "revision": "rev-abc", "complete": True, "protocol_version": "1.0.0", "provenance": {"extra": "y" * 2000}},
        "manifest_inline_complete": False,
        "path": abs_manifest,
        "overview": [
            {
                "dataset_id": "solid",
                "phases": ["solid"],
                "sample_count": 100,
                "complete_index_resolved": True,
                "first_sample": {"id": "s0", "coordinates": {"time": 0.0}, "representations": [{"blob": "z" * 1000}]},
                "last_sample": {"id": "s99", "coordinates": {"time": 1.0}, "representations": [{"blob": "z" * 1000}]},
            }
        ],
        "page": {
            "query": "datasets",
            "offset": 0,
            "limit": 40,
            "total_count": 2,
            "matched_count": 2,
            "next_offset": None,
            "items": [
                {
                    "id": "solid",
                    "label": "固相粒子",
                    "phases": ["solid"],
                    "sample_count": 100,
                    "fields": [{"id": f"f_{i}", "label": f"Field {i}", "unit": "Pa", "association": {"spatial": True}} for i in range(12)],
                }
            ],
        },
        "usage": {
            "source": "长段重复说明文字" * 40,
            "index": "长段重复说明文字" * 40,
            "sample": "长段重复说明文字" * 40,
            "numeric": "长段重复说明文字" * 40,
        },
    }

    # 3. Bloated show_solver_result payload (150-frame dual_phase_series + source_assets + abs paths)
    show_raw = {
        "ok": True,
        "status": "applied",
        "applied": True,
        "pending": False,
        "presenter": "precision_cad_dual_phase",
        "job_id": "job-1",
        "manifest_revision": "rev-abc",
        "job_link": "tianix-job:mpm:job-1",
        "summary": "已登记独立三维结果序列（共 150 帧，包含 solid, water 相）。",
        "catalog_path": str(ws / ".particraft" / "results" / "catalog.json"),
        "source_assets": [{"path": str(ws / f"a_{i}.npz"), "sha256": "a" * 64} for i in range(50)],
        "dual_phase_series": {
            "kind": "unified-dual-phase",
            "frame_count": 150,
            "ready_frame_count": 5,
            "phases": ["solid", "water"],
            "materialization": "on_demand",
            "source_run_dir": abs_run_dir,
            "series_path": str(ws / "results" / "imported-1" / "series.json"),
            "selected_frame_path": "results/imported-1/frames/000149.json",
            "frames": [{"name": f"step-{i:06d}", "path": f"results/imported-1/frames/{i:06d}.json", "step": i, "time": i * 0.01} for i in range(150)],
        },
    }

    for tool_name, payload in (
        ("get_solver_job", job_raw),
        ("get_solver_results", results_raw),
        ("show_solver_result", show_raw),
        ("set_result_view", show_raw),
    ):
        mv = project_model_view(payload, tool_name=tool_name, folded=False, workspace_root=ws)
        encoded = json.dumps(mv, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        assert len(encoded) <= 2048, f"{tool_name} model_view bloated: {len(encoded)} bytes"
        text = encoded.decode("utf-8")
        assert str(ws) not in text, f"Absolute workspace path leaked in {tool_name}: {text}"

    # Verify warning event preserved in get_solver_job model_view
    mv_job = project_model_view(job_raw, tool_name="get_solver_job", workspace_root=ws)
    assert mv_job["events"]["total_events"] == 200
    assert any("dt reduced" in str(e.get("message")) for e in mv_job["events"]["recent"])
    assert "parameters" not in mv_job["job"]

    # Verify dual_phase_series frames dropped in model_view while first/last frame & count preserved
    mv_show = project_model_view(show_raw, tool_name="show_solver_result", workspace_root=ws)
    assert "frames" not in mv_show["dual_phase_series"]
    assert mv_show["dual_phase_series"]["frame_count"] == 150
    assert mv_show["dual_phase_series"]["first_frame"]["step"] == 0
    assert mv_show["dual_phase_series"]["last_frame"]["step"] == 149
    assert mv_show["source_asset_count"] == 50

    # Verify full end-to-end compile_context + receipt (ui_view intact + refs recover original)
    session = Session(
        "s-j3",
        cwd=str(ws),
        messages=[
            {"role": "user", "content": "check results"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c1", "function": {"name": "show_solver_result", "arguments": "{}"}},
            ]},
            {"role": "tool", "tool_call_id": "c1", "content": json.dumps(show_raw, ensure_ascii=False)},
        ],
    )
    compiled = compile_context(session, SimpleNamespace(context_window=128000))
    active_tool_content = compiled[-1]["content"]
    assert len(active_tool_content.encode("utf-8")) <= 2400
    assert "evidence_refs" in json.loads(active_tool_content)

    rec = receipt(session, 2)
    assert "frames" not in rec["model_view"]["dual_phase_series"]
    assert len(rec["ui_view"]["dual_phase_series"]["frames"]) == 150  # UI compatibility preserved!
    assert len(rec["refs"]) == 1
    # Lossless original recoverable via HistoryReader
    import asyncio
    restored = asyncio.run(HistoryReader(session).call({"handle": rec["refs"][0]["handle"], "start": 0, "end": 500}))
    assert "structuredContent" in restored and "original" in restored["structuredContent"]


def _rotate_voigt6(voigt6: np.ndarray, Q: np.ndarray) -> np.ndarray:
    """Apply 3D orthogonal rotation T' = Q T Q^T to symmetric Voigt 6-vectors [xx, yy, zz, xy, xz, yz]."""
    arr = np.asarray(voigt6, dtype=np.float64)
    out = np.empty_like(arr)
    for i in range(arr.shape[0]):
        xx, yy, zz, xy, xz, yz = arr[i]
        T = np.array([[xx, xy, xz], [xy, yy, yz], [xz, yz, zz]], dtype=np.float64)
        Tp = Q @ T @ Q.T
        out[i] = [Tp[0, 0], Tp[1, 1], Tp[2, 2], Tp[0, 1], Tp[0, 2], Tp[1, 2]]
    return out


def test_t4b_voigt6_orthogonal_rotation_invariance_aliases_and_unknown_6col_redline(tmp_path: Path, monkeypatch):
    """[SV-P0-2] T4b: Case-insensitive stress/sigma & strain/eps aliases maintain < 1e-12 SO(3) invariance; unknown 6-col rejects magnitude."""
    # Arbitrary 3D proper orthogonal rotation via QR decomposition
    rng = np.random.default_rng(20261220)
    A = rng.normal(size=(3, 3))
    Q, R = np.linalg.qr(A)
    Q = Q @ np.diag(np.sign(np.diag(R)))
    if np.linalg.det(Q) < 0:
        Q[:, 0] = -Q[:, 0]
    assert np.allclose(Q.T @ Q, np.eye(3), atol=1e-15)

    # Anisotropic 3D stress (Pa) and strain (1) tensors across 3 particles
    sigma_base = np.array(
        [
            [120e3, -45e3, 30e3, 25e3, -18e3, 12e3],
            [-100.0, -100.0, -100.0, 0.0, 0.0, 0.0],  # pure hydrostatic
            [0.0, 0.0, 0.0, 80e3, -30e3, 40e3],         # pure shear in original axes
        ],
        dtype=np.float64,
    )
    eps_base = np.array(
        [
            [0.012, -0.005, -0.004, 0.0035, -0.002, 0.0015],
            [-0.01, -0.01, -0.01, 0.0, 0.0, 0.0],       # isotropic compression
            [0.0, 0.0, 0.0, 0.02, -0.01, 0.015],        # pure shear
        ],
        dtype=np.float64,
    )
    sigma_rot = _rotate_voigt6(sigma_base, Q)
    eps_rot = _rotate_voigt6(eps_base, Q)
    # Verify non-objective 6D Euclidean norm WOULD jump dramatically under Q!
    assert abs(np.linalg.norm(sigma_rot[2]) - np.linalg.norm(sigma_base[2])) > 1e3

    coords = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], dtype=np.float64)
    pids = np.array([1, 2, 3], dtype=np.int64)
    mystery6 = rng.normal(size=(3, 6)).astype(np.float64)

    snap_base = tmp_path / "base.npz"
    snap_rot = tmp_path / "rot.npz"
    np.savez_compressed(
        snap_base,
        coordinates=coords,
        particle_id=pids,
        stress=sigma_base,
        strain=eps_base,
        mystery_6col=mystery6,
        steps_data=mystery6,  # 'eps' substring inside 'steps' must NOT be misclassified as strain!
        time_s=np.array(0.1, dtype=np.float64),
    )
    np.savez_compressed(
        snap_rot,
        coordinates=(coords @ Q.T),
        particle_id=pids,
        SIGMA=sigma_rot,
        EPS=eps_rot,
        Cauchy_Stress=sigma_rot,
        Epsilon=eps_rot,
        mystery_6col=mystery6,
        steps_data=mystery6,
        time_s=np.array(0.1, dtype=np.float64),
    )

    from tianix_solver_mcp import result_analytics as ra

    def _make_manifest_and_client(npz_file: Path, field_names: list[str]):
        sha = hashlib.sha256(npz_file.read_bytes()).hexdigest()
        mf = {
            "protocol_version": "1.0.0",
            "job_id": "job-rot",
            "revision": "rev-rot",
            "complete": True,
            "datasets": [
                {
                    "id": "solid",
                    "label": "固相",
                    "fields": [
                        {"id": fn, "unit": "Pa" if "sig" in fn.lower() or "stress" in fn.lower() else "1", "association": {"spatial": True, "entity_set": "solid"}}
                        for fn in field_names
                    ],
                    "sample_index": {
                        "count": 1,
                        "inline": [
                            {
                                "id": "s0",
                                "coordinates": {"time": 0.1},
                                "field_ids": field_names,
                                "representations": [
                                    {"format_id": "mpm.native.npz", "format_version": "1.0.0", "artifact": {"artifact_id": "a0", "sha256": sha}, "lossy": False}
                                ],
                            }
                        ],
                    },
                }
            ],
            "artifacts": [{"artifact_id": "a0", "sha256": sha, "display_name": npz_file.name}],
        }

        class _Client:
            def local_artifact(self, _ref):
                return npz_file

        return mf, _Client()

    mf_base, cl_base = _make_manifest_and_client(snap_base, ["stress", "strain", "mystery_6col", "steps_data"])
    mf_rot, cl_rot = _make_manifest_and_client(snap_rot, ["SIGMA", "EPS", "Cauchy_Stress", "Epsilon", "mystery_6col", "steps_data"])

    ref_vm = ra.execute_query(tmp_path, cl_base, cl_base, mf_base, {"query": "probe", "phase": "solid", "field_id": "stress", "component": "magnitude", "particle_ids": [1, 2, 3]})
    ref_sm = ra.execute_query(tmp_path, cl_base, cl_base, mf_base, {"query": "probe", "phase": "solid", "field_id": "stress_mean", "particle_ids": [1, 2, 3]})
    ref_eq = ra.execute_query(tmp_path, cl_base, cl_base, mf_base, {"query": "probe", "phase": "solid", "field_id": "strain", "component": "magnitude", "particle_ids": [1, 2, 3]})
    ref_ev = ra.execute_query(tmp_path, cl_base, cl_base, mf_base, {"query": "probe", "phase": "solid", "field_id": "strain_volumetric", "particle_ids": [1, 2, 3]})

    for s_alias in ("SIGMA", "sigma", "Cauchy_Stress", "stress_von_mises", "sigma_von_mises"):
        got = ra.execute_query(tmp_path, cl_rot, cl_rot, mf_rot, {"query": "probe", "phase": "solid", "field_id": s_alias, "component": "magnitude", "particle_ids": [1, 2, 3], "frame": "0"})
        for p_ref, p_got in zip(ref_vm["particles"], got["particles"]):
            assert abs(p_got["value"] - p_ref["value"]) < 1e-12 * max(1.0, abs(p_ref["value"])), f"Rotation invariance broken for {s_alias}"
            assert abs(p_got["value"] - p_ref["value"]) < 1e-9  # even at 120 kPa absolute delta is ~1e-11!

    # Exact sub-unit scale check (< 1e-12 absolute invariance error!)
    got_sm = ra.execute_query(tmp_path, cl_rot, cl_rot, mf_rot, {"query": "probe", "phase": "solid", "field_id": "sigma_mean", "particle_ids": [1, 2, 3]})
    for p_ref, p_got in zip(ref_sm["particles"], got_sm["particles"]):
        assert abs(p_got["value"] - p_ref["value"]) < 1e-10

    for e_alias in ("EPS", "eps", "Epsilon", "strain_equivalent", "eps_equivalent"):
        got_e = ra.execute_query(tmp_path, cl_rot, cl_rot, mf_rot, {"query": "probe", "phase": "solid", "field_id": e_alias, "component": "magnitude", "particle_ids": [1, 2, 3]})
        for p_ref, p_got in zip(ref_eq["particles"], got_e["particles"]):
            assert abs(p_got["value"] - p_ref["value"]) < 1e-12, f"Strain rotation invariance broken for {e_alias}"

    got_ev = ra.execute_query(tmp_path, cl_rot, cl_rot, mf_rot, {"query": "probe", "phase": "solid", "field_id": "eps_volumetric", "particle_ids": [1, 2, 3]})
    for p_ref, p_got in zip(ref_ev["particles"], got_ev["particles"]):
        assert abs(p_got["value"] - p_ref["value"]) < 1e-12

    # Physics redline: unknown 6-col arrays MUST raise ValueError on component="magnitude", while explicit 0..5 works!
    for unk_field in ("mystery_6col", "steps_data"):
        with pytest.raises(ValueError, match="component=0..5"):
            ra.execute_query(tmp_path, cl_rot, cl_rot, mf_rot, {"query": "stats", "phase": "solid", "field_id": unk_field, "component": "magnitude"})
        comp3 = ra.execute_query(tmp_path, cl_rot, cl_rot, mf_rot, {"query": "probe", "phase": "solid", "field_id": unk_field, "component": 3, "particle_ids": [1]})
        assert abs(comp3["particles"][0]["value"] - float(mystery6[0, 3])) < 1e-15


def test_t5a_to_t5d_vtu_derived_invariants_1d_split_columns_and_ep_eq_aliases(tmp_path: Path):
    """[SV-P0-1] T5a-T5d: VTU stress_mean, strain_volumetric, 1D split stress_zz/velocity_z, ep_eq alias, and frame='0'."""
    from tianix_solver_mcp import result_analytics as ra

    # Two particles:
    # Particle 10: hydrostatic stress [-100,-100,-100,0,0,0], isotropic strain [-0.01,-0.01,-0.01,0,0,0]
    # Particle 20: pure shear stress [0,0,0,100,0,0], pure shear strain [0,0,0,0.05,0,0]
    vtu_xml = """<?xml version="1.0"?>
<VTKFile type="UnstructuredGrid" version="0.1" byte_order="LittleEndian">
  <UnstructuredGrid>
    <FieldData>
      <DataArray type="Float64" Name="TimeValue" NumberOfTuples="1" format="ascii">0.25</DataArray>
    </FieldData>
    <Piece NumberOfPoints="2" NumberOfCells="0">
      <Points>
        <DataArray type="Float64" NumberOfComponents="3" format="ascii">
          0.0 0.0 0.0  1.0 2.0 3.0
        </DataArray>
      </Points>
      <PointData>
        <DataArray type="Int64" Name="particle_id" NumberOfComponents="1" format="ascii">10 20</DataArray>
        <DataArray type="Float64" Name="stress" NumberOfComponents="6" format="ascii">
          -100.0 -100.0 -100.0 0.0 0.0 0.0
          0.0 0.0 0.0 100.0 0.0 0.0
        </DataArray>
        <DataArray type="Float64" Name="strain" NumberOfComponents="6" format="ascii">
          -0.01 -0.01 -0.01 0.0 0.0 0.0
          0.0 0.0 0.0 0.05 0.0 0.0
        </DataArray>
        <DataArray type="Float64" Name="stress_zz" NumberOfComponents="1" format="ascii">-123.45 678.9</DataArray>
        <DataArray type="Float64" Name="velocity_z" NumberOfComponents="1" format="ascii">-1.5 2.75</DataArray>
        <DataArray type="Float64" Name="ep_eq" NumberOfComponents="1" format="ascii">0.0025 0.0175</DataArray>
        <DataArray type="Float64" Name="unknown_6col" NumberOfComponents="6" format="ascii">
          1.0 2.0 3.0 4.0 5.0 6.0  6.0 5.0 4.0 3.0 2.0 1.0
        </DataArray>
      </PointData>
      <Cells>
        <DataArray type="Int32" Name="connectivity" format="ascii"></DataArray>
        <DataArray type="Int32" Name="offsets" format="ascii"></DataArray>
        <DataArray type="UInt8" Name="types" format="ascii"></DataArray>
      </Cells>
    </Piece>
  </UnstructuredGrid>
</VTKFile>"""
    vtu_p = tmp_path / "t5.vtu"
    vtu_p.write_text(vtu_xml, encoding="utf-8")
    vtu_sha = hashlib.sha256(vtu_p.read_bytes()).hexdigest()
    f_ids = ["stress", "strain", "stress_zz", "velocity_z", "ep_eq", "unknown_6col"]
    manifest = {
        "protocol_version": "1.0.0",
        "job_id": "job-t5",
        "revision": "rev-t5",
        "complete": True,
        "datasets": [
            {
                "id": "solid",
                "label": "固相",
                "fields": [{"id": fid, "unit": "1", "association": {"spatial": True, "entity_set": "solid"}} for fid in f_ids],
                "sample_index": {
                    "count": 1,
                    "inline": [
                        {
                            "id": "s-vtu-0",
                            "coordinates": {"time": 0.25},
                            "field_ids": f_ids,
                            "representations": [
                                {"format_id": "mpm.native.vtu", "format_version": "1.0.0", "artifact": {"artifact_id": "v0", "sha256": vtu_sha}, "lossy": False}
                            ],
                        }
                    ],
                },
            }
        ],
        "artifacts": [{"artifact_id": "v0", "sha256": vtu_sha, "display_name": "t5.vtu"}],
    }

    class _VtuClient:
        def local_artifact(self, _ref):
            return vtu_p

    cl = _VtuClient()

    # T5a: stress_mean (hydrostatic -> -100.0, pure shear -> 0.0; string frame="0" tolerated)
    sm = ra.execute_query(tmp_path, cl, cl, manifest, {"query": "probe", "phase": "solid", "field_id": "stress_mean", "particle_ids": [10, 20], "frame": "0"})
    assert sm["component"] == "mean"
    assert abs(sm["particles"][0]["value"] - (-100.0)) < 1e-14
    assert abs(sm["particles"][1]["value"] - 0.0) < 1e-14

    # T5b: strain_volumetric (isotropic -> -0.03, pure shear -> 0.0)
    ev = ra.execute_query(tmp_path, cl, cl, manifest, {"query": "probe", "phase": "solid", "field_id": "strain_volumetric", "particle_ids": [10, 20]})
    assert ev["component"] == "volumetric"
    assert abs(ev["particles"][0]["value"] - (-0.03)) < 1e-15
    assert abs(ev["particles"][1]["value"] - 0.0) < 1e-15

    # T5c: 1D already-split VTU component columns (stress_zz, velocity_z) must NOT crash trying to slice component 2!
    szz = ra.execute_query(tmp_path, cl, cl, manifest, {"query": "probe", "phase": "solid", "field_id": "stress_zz", "particle_ids": [10, 20]})
    assert abs(szz["particles"][0]["value"] - (-123.45)) < 1e-13
    assert abs(szz["particles"][1]["value"] - 678.9) < 1e-13
    vz = ra.execute_query(tmp_path, cl, cl, manifest, {"query": "stats", "phase": "solid", "field_id": "velocity_z"})
    assert abs(vz["min"] - (-1.5)) < 1e-14 and abs(vz["max"] - 2.75) < 1e-14

    # T5d: equiv_plastic_strain resolves ep_eq (and accumulated_plastic_strain) alias in VTU
    epeq = ra.execute_query(tmp_path, cl, cl, manifest, {"query": "probe", "phase": "solid", "field_id": "equiv_plastic_strain", "particle_ids": [10, 20]})
    assert abs(epeq["particles"][0]["value"] - 0.0025) < 1e-15
    assert abs(epeq["particles"][1]["value"] - 0.0175) < 1e-15

    # Unknown 6-col in VTU also enforces ValueError on magnitude
    with pytest.raises(ValueError, match="component=0..5"):
        ra.execute_query(tmp_path, cl, cl, manifest, {"query": "stats", "phase": "solid", "field_id": "unknown_6col"})


def test_t7_t9_t10_equidistant_probe_determinism_tetrahedron_face_priority_and_tangent_traction(tmp_path: Path):
    """[SV-P1-4] T7 equidistant probe permutation invariance, T9 V=4=F tetrahedron face centroids, T10 contact_tangent_traction_pa."""
    from tianix_solver_mcp import result_analytics as ra

    # --- T7: Equidistant spatial probe 100% permutation-invariant determinism ---
    # 6 octahedral particles all at exact distance 0.5 m from [1.0, 2.0, 3.0] (plus sub-1e-15 float jitter)
    center = np.array([1.0, 2.0, 3.0], dtype=np.float64)
    offsets = np.array(
        [
            [0.5, 0.0, 0.0],
            [-0.5, 0.0, 0.0],
            [0.0, 0.5 + 1e-15, 0.0],
            [0.0, -0.5, 0.0],
            [0.0, 0.0, 0.5],
            [0.0, 0.0, -0.5 - 1e-15],
            [1.0, 0.0, 0.0],  # farther particle
        ],
        dtype=np.float64,
    )
    base_coords = center[None, :] + offsets
    base_pids = np.array([50, 12, 37, 8, 91, 23, 4], dtype=np.int64)
    base_vals = base_pids.astype(np.float64) * 10.0

    rng = np.random.default_rng(8707)
    permutations = [
        np.arange(len(base_pids)),
        np.arange(len(base_pids))[::-1],
        *[rng.permutation(len(base_pids)) for _ in range(10)],
    ]
    for perm in permutations:
        fdata = dict(
            values=base_vals[perm],
            vectors=None,
            positions_m=base_coords[perm],
            particle_ids=base_pids[perm],
        )
        probed = ra._probe_frame(fdata, particle_ids=None, point_m=center, k_nearest=3, radius_m=None)
        got_ids = [row["particle_id"] for row in probed["spatial_probe"]["nearest"]]
        # The 6 equidistant particles have IDs {8, 12, 23, 37, 50, 91}; top-3 MUST always be [8, 12, 23]!
        assert got_ids == [8, 12, 23], f"Permutation {perm.tolist()} returned non-deterministic IDs {got_ids}"

    # --- T9 & T10: Rigid tetrahedron (V=4 vertices == F=4 faces!) & contact_tangent_traction_pa derivation ---
    run_dir = tmp_path / "runs" / "tet_case"
    out_dir = run_dir / "output"
    step_dir = out_dir / "snapshots" / "step-000010"
    step_dir.mkdir(parents=True, exist_ok=True)

    # Tetrahedron with V=4 vertices and F=4 faces
    tet_verts = np.array(
        [
            [0.0, 0.0, 0.0],
            [2.0, 0.0, 0.0],
            [0.0, 3.0, 0.0],  # face (0,1,2) in z=0 plane has area = 0.5 * 2 * 3 = 3.0 m^2, centroid = [2/3, 1.0, 0.0]
            [0.0, 0.0, 6.0],
        ],
        dtype=np.float64,
    )
    tet_tris = np.array(
        [
            [0, 2, 1],  # area = 3.0 m^2, centroid = [2/3, 1.0, 0.0]
            [0, 1, 3],  # area = 6.0 m^2, centroid = [2/3, 0.0, 2.0]
            [0, 3, 2],  # area = 9.0 m^2, centroid = [0.0, 1.0, 2.0]
            [1, 2, 3],  # area = 0.5 * ||[-2,3,0] x [-2,0,6]|| = 0.5 * ||[18,12,6]|| = 3*sqrt(14) = 11.224972160321824 m^2
        ],
        dtype=np.float64,
    ).astype(np.int32)
    expected_centroids = (tet_verts[tet_tris[:, 0]] + tet_verts[tet_tris[:, 1]] + tet_verts[tet_tris[:, 2]]) / 3.0

    np.savez_compressed(
        out_dir / "static_topology.npz",
        rigid_vertices_local=tet_verts,
        rigid_triangles=tet_tris,
        rigid_point_body_index=np.zeros(4, dtype=np.int32),
    )

    # Only store contact_normal_force and contact_tangent_force (NO precomputed *_traction_pa!)
    fn = np.array(
        [
            [0.0, 0.0, 300.0],   # face 0 outward normal is (0,0,-1) -> compressive pn = 300 / 3.0 = 100.0 Pa
            [0.0, 600.0, 0.0],   # face 1
            [900.0, 0.0, 0.0],   # face 2
            [0.0, 0.0, 0.0],     # face 3
        ],
        dtype=np.float64,
    )
    ft = np.array(
        [
            [90.0, -120.0, 0.0],  # face 0 (area=3.0): traction = [30.0, -40.0, 0.0] Pa, mag = 50.0 Pa
            [120.0, 0.0, -240.0], # face 1 (area=6.0): traction = [20.0, 0.0, -40.0] Pa
            [0.0, 180.0, -90.0],  # face 2 (area=9.0): traction = [0.0, 20.0, -10.0] Pa
            [0.0, 0.0, 0.0],      # face 3: traction = [0, 0, 0] Pa
        ],
        dtype=np.float64,
    )
    rigid_snap = step_dir / "rigid_state.npz"
    np.savez_compressed(
        rigid_snap,
        body_poses=np.array([[0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0]], dtype=np.float64),
        body_twists=np.array([[1.5, 0.0, 0.0, 0.0, 0.0, 0.0]], dtype=np.float64),
        contact_normal_force=fn,
        contact_tangent_force=ft,
        step=np.array(10, dtype=np.int32),
        time_s=np.array(0.1, dtype=np.float64),
    )
    (run_dir / "result.json").write_text(
        json.dumps({
            "schema_version": "1.1",
            "solver": "coupled",
            "name": "tet-v4-f4",
            "state": "completed",
            "files": {"snapshots": [rigid_snap.relative_to(run_dir).as_posix()]},
        }),
        encoding="utf-8",
    )
    rel_res = "runs/tet_case/result.json"

    # T9: Face field on V=4=F tetrahedron MUST bind to triangle centroids, never vertex coordinates!
    fn_probe = tools.invoke(tmp_path, "get_solver_results", {
        "run_result_path": rel_res,
        "query": "probe",
        "phase": "rigid",
        "field_id": "contact_normal_force",
        "particle_ids": [0, 1, 2, 3],
    })
    assert fn_probe["ok"] is True
    for face_idx in range(4):
        got_pos = fn_probe["particles"][face_idx]["position_m"]
        assert got_pos == pytest.approx(expected_centroids[face_idx].tolist(), abs=1e-14)
        assert got_pos != pytest.approx(tet_verts[face_idx].tolist(), abs=1e-6)

    # Vertex field (velocity) on the exact same V=4=F tetrahedron STILL binds to the 4 vertex coordinates!
    vel_probe = tools.invoke(tmp_path, "get_solver_results", {
        "run_result_path": rel_res,
        "query": "probe",
        "phase": "rigid",
        "field_id": "velocity",
        "particle_ids": [0, 1, 2, 3],
    })
    assert vel_probe["ok"] is True
    for v_idx in range(4):
        assert vel_probe["particles"][v_idx]["position_m"] == pytest.approx(tet_verts[v_idx].tolist(), abs=1e-14)

    # T10: contact_tangent_traction_pa (and component/suffix queries) derived accurately from contact_tangent_force / area!
    tt_stats = tools.invoke(tmp_path, "get_solver_results", {
        "run_result_path": rel_res,
        "query": "stats",
        "phase": "rigid",
        "field_id": "contact_tangent_traction_pa",
        "component": "magnitude",
    })
    assert tt_stats["ok"] is True and tt_stats["unit"] == "Pa"
    assert abs(tt_stats["max"] - 50.0) < 1e-12
    assert tt_stats["argmax"]["particle_id"] == 0
    assert tt_stats["argmax"]["position_m"] == pytest.approx(expected_centroids[0].tolist(), abs=1e-14)

    tt_probe = tools.invoke(tmp_path, "get_solver_results", {
        "run_result_path": rel_res,
        "query": "probe",
        "phase": "rigid",
        "field_id": "contact_tangent_traction_pa",
        "component": "y",
        "particle_ids": [0, 2],
    })
    assert tt_probe["ok"] is True
    assert abs(tt_probe["particles"][0]["value"] - (-40.0)) < 1e-12
    assert tt_probe["particles"][0]["vector"] == pytest.approx([30.0, -40.0, 0.0], abs=1e-12)
    assert abs(tt_probe["particles"][1]["value"] - 20.0) < 1e-12


def test_hub092_time_series_global_extrema_cover_all_selected_frames_without_csv_or_memory_bloat(tmp_path: Path, monkeypatch):
    """HUB-092 #1: 121-frame spike at frame 60 must be captured regardless of save_csv_path across aggregate/probe/particle/stride/frames with O(1) frame memory."""
    import tracemalloc
    from tianix_solver_mcp import result_analytics as ra, unified_results

    # 1. Exact 121-frame counterexample: frame 60 is skipped by 120-point uniform inline subsampling.
    run121 = tmp_path / "runs" / "spike121"
    out121 = run121 / "output"
    snaps121 = out121 / "snapshots"
    snaps121.mkdir(parents=True)

    verts = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], dtype=np.float64)
    tris = np.array([[0, 1, 2]], dtype=np.int32)
    np.savez_compressed(
        out121 / "static_topology.npz",
        rigid_vertices_local=verts,
        rigid_triangles=tris,
        rigid_point_body_index=np.zeros(3, dtype=np.int32),
    )

    flist: list[str] = []
    coords = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0]], dtype=np.float64)
    pids = np.array([10, 20], dtype=np.int64)
    for fi in range(121):
        sd = snaps121 / f"step-{fi:06d}"
        sd.mkdir()
        if fi == 60:
            p_vals = np.array([999.0, -77.0], dtype=np.float64)
            fn_vals = np.array([[0.0, 0.0, 999.0]], dtype=np.float64)
        else:
            p_vals = np.array([1.0, 1.0], dtype=np.float64)
            fn_vals = np.array([[0.0, 0.0, 1.0]], dtype=np.float64)
        wp = sd / "water_state.npz"
        np.savez(wp, coordinates=coords, particle_id=pids, pressure=p_vals, time_s=np.array(float(fi), dtype=np.float64))
        flist.append(wp.relative_to(run121).as_posix())
        rp = sd / "rigid_state.npz"
        np.savez(
            rp,
            body_poses=np.array([[0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0]], dtype=np.float64),
            contact_normal_force=fn_vals,
            time_s=np.array(float(fi), dtype=np.float64),
        )
        flist.append(rp.relative_to(run121).as_posix())

    (run121 / "result.json").write_text(
        json.dumps({
            "schema_version": "1.1",
            "solver": "coupled",
            "name": "hub092-spike121",
            "state": "completed",
            "files": {"snapshots": flist},
        }),
        encoding="utf-8",
    )
    rel121 = "runs/spike121/result.json"

    # A) Aggregate metric="all": both execute_query and production tools.invoke MUST return 999.0/-77.0 without CSV!
    lr = unified_results.open_run(tmp_path, rel121)
    direct_no_csv = ra.execute_query(tmp_path, lr, lr, lr.manifest, {
        "query": "time_series",
        "phase": "water",
        "field_id": "pressure",
        "metric": "all",
    })
    prod_no_csv = tools.invoke(tmp_path, "get_solver_results", {
        "run_result_path": rel121,
        "query": "time_series",
        "phase": "water",
        "field_id": "pressure",
        "metric": "all",
    })
    prod_with_csv = tools.invoke(tmp_path, "get_solver_results", {
        "run_result_path": rel121,
        "query": "time_series",
        "phase": "water",
        "field_id": "pressure",
        "metric": "all",
        "save_csv_path": "spike121_all.csv",
    })

    inline_frame_ids = [row[1] for row in prod_no_csv["series"]]
    assert 60 in inline_frame_ids, "Frame 60 global extremum must be anchored in 120-point inline series"
    assert inline_frame_ids == sorted(set(inline_frame_ids)) and len(inline_frame_ids) == 120
    for res in (direct_no_csv, prod_no_csv, prod_with_csv):
        assert res["lossy"] is False
        assert res["frame_count"] == 121
        assert "selected_count" not in res
        assert "inline_count" not in res
        assert "evaluation_scope" not in res
        assert "inline_scope" not in res
        assert "auto_eval_stride" not in res
        assert res["evaluated_count"] == 121
        assert res["sampled_count"] == 120
        assert res["inline_truncated"] is True
        assert res["global_max"] == {"time_s": 60.0, "frame_index": 60, "value": 999.0}
        assert res["global_min"] == {"time_s": 60.0, "frame_index": 60, "value": -77.0}
        assert res["extrema_by_metric"]["mean"]["max"] == {"time_s": 60.0, "frame_index": 60, "value": 461.0}
        assert "121/121" in res["summary"] and "120" in res["summary"]
    assert len((tmp_path / prod_with_csv["csv_path"]).read_text("utf-8").splitlines()) == 122

    # Single-metric aggregate (metric="max") without CSV also hits frame 60 = 999.0
    agg_max = tools.invoke(tmp_path, "get_solver_results", {
        "run_result_path": rel121,
        "query": "time_series",
        "phase": "water",
        "field_id": "pressure",
        "metric": "max",
    })
    assert agg_max["global_max"] == {"time_s": 60.0, "frame_index": 60, "value": 999.0}
    assert agg_max["evaluated_count"] == 121 and agg_max["sampled_count"] == 120

    # B) Spatial fixed-point branch (with and without radius_m) without CSV
    sp_no_csv = tools.invoke(tmp_path, "get_solver_results", {
        "run_result_path": rel121,
        "query": "time_series",
        "phase": "water",
        "field_id": "pressure",
        "point_m": [0.02, 0.0, 0.0],
    })
    assert sp_no_csv["mode"] == "spatial_probe"
    assert sp_no_csv["evaluated_count"] == 121 and sp_no_csv["sampled_count"] == 120
    assert sp_no_csv["global_max"]["frame_index"] == 60 and sp_no_csv["global_max"]["value"] == 999.0
    assert sp_no_csv["global_max"]["particle_id"] == 10

    sp_rad_no_csv = tools.invoke(tmp_path, "get_solver_results", {
        "run_result_path": rel121,
        "query": "time_series",
        "phase": "water",
        "field_id": "pressure",
        "point_m": [0.5, 0.0, 0.0],
        "radius_m": 0.6,
    })
    assert sp_rad_no_csv["global_max"] == {
        "time_s": 60.0,
        "frame_index": 60,
        "value": 461.0,
        "distance_m": 0.5,
        "particle_id": 10,
    }

    # C) Particle tracking branch (multi-particle and single-particle) without CSV
    pt_multi = tools.invoke(tmp_path, "get_solver_results", {
        "run_result_path": rel121,
        "query": "time_series",
        "phase": "water",
        "field_id": "pressure",
        "particle_ids": [10, 20],
    })
    assert pt_multi["mode"] == "particle_track"
    assert pt_multi["evaluated_count"] == 121 and pt_multi["sampled_count"] == 120
    assert len(pt_multi["series_by_particle"]["10"]) == 120
    assert pt_multi["extrema_by_particle"]["10"]["max"] == {"time_s": 60.0, "frame_index": 60, "value": 999.0}
    assert pt_multi["extrema_by_particle"]["20"]["min"] == {"time_s": 60.0, "frame_index": 60, "value": -77.0}

    pt_single = tools.invoke(tmp_path, "get_solver_results", {
        "run_result_path": rel121,
        "query": "time_series",
        "phase": "water",
        "field_id": "pressure",
        "particle_ids": [10],
    })
    assert pt_single["global_max"] == {"time_s": 60.0, "frame_index": 60, "value": 999.0}

    # D) Stride & explicit frames selection boundaries:
    # 242 frames with stride=2 -> 121 selected even frames (0, 2, ..., 240); 61st selected is frame 120 (skipped inline!).
    # Unselected odd frame 61 has poison value 55555.0 that MUST NOT leak into stride=2 global_max!
    run242 = tmp_path / "runs" / "stride242"
    snaps242 = run242 / "output" / "snapshots"
    snaps242.mkdir(parents=True)
    flist242 = []
    for fi in range(242):
        sd = snaps242 / f"step-{fi:06d}"
        sd.mkdir()
        val = 55555.0 if fi == 61 else (999.0 if fi == 120 else 1.0)
        wp = sd / "water_state.npz"
        np.savez(wp, coordinates=np.array([[0.0, 0.0, 0.0]]), pressure=np.array([val]), time_s=np.array(float(fi)))
        flist242.append(wp.relative_to(run242).as_posix())
    (run242 / "result.json").write_text(
        json.dumps({"schema_version": "1.1", "solver": "coupled", "name": "s242", "state": "completed", "files": {"snapshots": flist242}}),
        encoding="utf-8",
    )
    stride_no_csv = tools.invoke(tmp_path, "get_solver_results", {
        "run_result_path": "runs/stride242/result.json",
        "query": "time_series",
        "phase": "water",
        "field_id": "pressure",
        "stride": 2,
    })
    assert stride_no_csv["evaluated_count"] == 121 and stride_no_csv["sampled_count"] == 120
    assert stride_no_csv["selected_count"] == 121
    assert 120 in [row[1] for row in stride_no_csv["series"]]
    assert stride_no_csv["global_max"] == {"time_s": 120.0, "frame_index": 120, "value": 999.0}

    frames_pick = tools.invoke(tmp_path, "get_solver_results", {
        "run_result_path": rel121,
        "query": "time_series",
        "phase": "water",
        "field_id": "pressure",
        "frames": [0, 60, 120],
    })
    assert frames_pick["selected_count"] == 3
    assert frames_pick["evaluated_count"] == 3 and frames_pick["sampled_count"] == 3
    assert frames_pick["inline_truncated"] is False
    assert frames_pick["global_max"] == {"time_s": 60.0, "frame_index": 60, "value": 999.0}

    # D2) Even if PARTICRAFT_SERIES_MAX_EVAL_FRAMES is set low, time_series MUST stream all selected frames without skipping spikes
    monkeypatch.setenv("PARTICRAFT_SERIES_MAX_EVAL_FRAMES", "50")
    default_all = tools.invoke(tmp_path, "get_solver_results", {
        "run_result_path": "runs/stride242/result.json",
        "query": "time_series",
        "phase": "water",
        "field_id": "pressure",
        "metric": "max",
    })
    assert "auto_eval_stride" not in default_all
    assert default_all["frame_count"] == 242
    assert default_all["evaluated_count"] == 242
    assert default_all["sampled_count"] == 120
    assert len(default_all["series"]) == 120
    assert default_all["series"][0][1] == 0 and default_all["series"][-1][1] == 241
    assert default_all["global_max"] == {"time_s": 61.0, "frame_index": 61, "value": 55555.0}
    assert 61 in [row[1] for row in default_all["series"]]

    # Explicit stride=1 scans all 242 frames (capturing spike 55555.0 at frame 61)
    explicit_all = tools.invoke(tmp_path, "get_solver_results", {
        "run_result_path": "runs/stride242/result.json",
        "query": "time_series",
        "phase": "water",
        "field_id": "pressure",
        "metric": "max",
        "stride": 1,
    })
    assert "auto_eval_stride" not in explicit_all
    assert explicit_all["selected_count"] == 242
    assert explicit_all["evaluated_count"] == 242
    assert explicit_all["sampled_count"] == 120
    assert explicit_all["inline_truncated"] is True
    assert explicit_all["global_max"] == {"time_s": 61.0, "frame_index": 61, "value": 55555.0}
    assert 61 in [row[1] for row in explicit_all["series"]]

    # Explicit save_csv_path writes all 242 frames
    explicit_csv = tools.invoke(tmp_path, "get_solver_results", {
        "run_result_path": "runs/stride242/result.json",
        "query": "time_series",
        "phase": "water",
        "field_id": "pressure",
        "metric": "max",
        "save_csv_path": "full242.csv",
    })
    assert "auto_eval_stride" not in explicit_csv
    assert explicit_csv["evaluated_count"] == 242
    assert explicit_csv["global_max"] == {"time_s": 61.0, "frame_index": 61, "value": 55555.0}
    assert len((tmp_path / explicit_csv["csv_path"]).read_text("utf-8").splitlines()) == 243
    monkeypatch.delenv("PARTICRAFT_SERIES_MAX_EVAL_FRAMES", raising=False)

    # E) Static topology lazy + single-copy deduplication & bounded peak memory verification
    orig_np_load = np.load
    topo_open_count = 0

    def _counting_np_load(file, *a, **kw):
        nonlocal topo_open_count
        if Path(file).name == "static_topology.npz":
            topo_open_count += 1
        return orig_np_load(file, *a, **kw)

    monkeypatch.setattr(np, "load", _counting_np_load)
    # Non-rigid water query over 121 frames must open static_topology.npz 0 times
    ra.execute_query(tmp_path, lr, lr, lr.manifest, {"query": "time_series", "phase": "water", "field_id": "pressure", "metric": "all"})
    assert topo_open_count == 0

    # Rigid contact query over 121 frames must open static_topology.npz exactly 1 time (not 121 times!)
    tracemalloc.start()
    try:
        rigid_ts = ra.execute_query(tmp_path, lr, lr, lr.manifest, {
            "query": "time_series",
            "phase": "rigid",
            "field_id": "contact_normal_force",
            "metric": "max",
            "save_csv_path": "rigid_121.csv",
        })
        _cur_mem, peak_mem = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert topo_open_count == 1
    assert rigid_ts["global_max"] == {"time_s": 60.0, "frame_index": 60, "value": 999.0}
    assert peak_mem < 8 * 1024 * 1024, f"Unexpected multi-frame memory residency: {peak_mem} bytes"


def test_hub096_time_series_601_frames_transient_spike_all_modes_without_stride_or_csv(tmp_path: Path):
    """HUB-096: 601-frame sequence with transient spike [999.0, -77.0] at frame 300 must never be missed in aggregate/particle/point modes."""
    from tianix_solver_mcp import result_analytics as ra

    # Write 2 tiny shared NPZ files (baseline vs spike) and reference them across 601 manifest samples for fast I/O.
    coords = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0]], dtype=np.float64)
    pids = np.array([10, 20], dtype=np.int64)
    base_npz = tmp_path / "water_base.npz"
    spike_npz = tmp_path / "water_spike.npz"
    np.savez(base_npz, coordinates=coords, particle_id=pids, pressure=np.array([1.0, 1.0], dtype=np.float64))
    np.savez(spike_npz, coordinates=coords, particle_id=pids, pressure=np.array([999.0, -77.0], dtype=np.float64))
    base_sha = hashlib.sha256(base_npz.read_bytes()).hexdigest()
    spike_sha = hashlib.sha256(spike_npz.read_bytes()).hexdigest()

    samples = []
    for fi in range(601):
        art_id = "art-spike" if fi == 300 else "art-base"
        sha = spike_sha if fi == 300 else base_sha
        samples.append({
            "id": f"s-{fi:04d}",
            "coordinates": {"time": float(fi)},
            "field_ids": ["pressure"],
            "representations": [{
                "format_id": "mpm.unified.snapshot.npz",
                "format_version": "1.0.0",
                "artifact": {"artifact_id": art_id, "sha256": sha},
                "lossy": False,
            }],
        })
    manifest = {
        "protocol_version": "1.0.0",
        "job_id": "job-spike-601",
        "revision": "rev-spike-601",
        "complete": True,
        "datasets": [{
            "id": "water",
            "label": "液相粒子",
            "fields": [{"id": "pressure", "unit": "Pa", "association": {"spatial": True, "entity_set": "water"}}],
            "sample_index": {"count": 601, "inline": samples},
        }],
        "artifacts": [
            {"artifact_id": "art-base", "sha256": base_sha, "display_name": "water_base.npz"},
            {"artifact_id": "art-spike", "sha256": spike_sha, "display_name": "water_spike.npz"},
        ],
    }

    class _Spike601Client:
        def local_artifact(self, ref):
            return spike_npz if ref["artifact_id"] == "art-spike" else base_npz

    cl = _Spike601Client()

    # 1. Aggregate mode (metric="all", default call: no stride, no save_csv_path)
    agg = ra.execute_query(tmp_path, cl, cl, manifest, {
        "query": "time_series",
        "phase": "water",
        "field_id": "pressure",
        "metric": "all",
    })
    assert agg["lossy"] is False and "auto_eval_stride" not in agg
    assert agg["frame_count"] == 601 and agg["evaluated_count"] == 601
    assert agg["sampled_count"] == 120 and len(agg["series"]) == 120
    assert agg["global_max"] == {"time_s": 300.0, "frame_index": 300, "value": 999.0}
    assert agg["global_min"] == {"time_s": 300.0, "frame_index": 300, "value": -77.0}
    assert agg["extrema_by_metric"]["max"]["max"] == {"time_s": 300.0, "frame_index": 300, "value": 999.0}
    assert agg["extrema_by_metric"]["min"]["min"] == {"time_s": 300.0, "frame_index": 300, "value": -77.0}
    agg_frames = [row[1] for row in agg["series"]]
    assert agg_frames[0] == 0 and agg_frames[-1] == 600 and 300 in agg_frames
    assert agg_frames == sorted(set(agg_frames))
    row300 = next(row for row in agg["series"] if row[1] == 300)
    assert row300[2] == -77.0 and row300[3] == 999.0

    # 2. Single-particle tracking mode (pid=10 max=999.0, pid=20 min=-77.0; default call: no stride, no save_csv_path)
    pt10 = ra.execute_query(tmp_path, cl, cl, manifest, {
        "query": "time_series",
        "phase": "water",
        "field_id": "pressure",
        "particle_ids": [10],
    })
    assert pt10["evaluated_count"] == 601 and pt10["sampled_count"] == 120 and len(pt10["series"]) == 120
    assert pt10["global_max"] == {"time_s": 300.0, "frame_index": 300, "value": 999.0}
    assert [300.0, 300, 999.0] in pt10["series"]

    pt20 = ra.execute_query(tmp_path, cl, cl, manifest, {
        "query": "time_series",
        "phase": "water",
        "field_id": "pressure",
        "particle_ids": [20],
    })
    assert pt20["evaluated_count"] == 601 and pt20["sampled_count"] == 120 and len(pt20["series"]) == 120
    assert pt20["global_min"] == {"time_s": 300.0, "frame_index": 300, "value": -77.0}
    assert [300.0, 300, -77.0] in pt20["series"]

    # 3. Spatial point probe mode (near pid=10 -> 999.0, near pid=20 -> -77.0; default call: no stride, no save_csv_path)
    sp_max = ra.execute_query(tmp_path, cl, cl, manifest, {
        "query": "time_series",
        "phase": "water",
        "field_id": "pressure",
        "point_m": [0.01, 0.0, 0.0],
    })
    assert sp_max["evaluated_count"] == 601 and sp_max["sampled_count"] == 120 and len(sp_max["series"]) == 120
    assert sp_max["global_max"]["frame_index"] == 300 and sp_max["global_max"]["value"] == 999.0
    assert [300.0, 300, 999.0] in sp_max["series"]

    sp_min = ra.execute_query(tmp_path, cl, cl, manifest, {
        "query": "time_series",
        "phase": "water",
        "field_id": "pressure",
        "point_m": [0.99, 0.0, 0.0],
    })
    assert sp_min["evaluated_count"] == 601 and sp_min["sampled_count"] == 120 and len(sp_min["series"]) == 120
    assert sp_min["global_min"]["frame_index"] == 300 and sp_min["global_min"]["value"] == -77.0
    assert [300.0, 300, -77.0] in sp_min["series"]
