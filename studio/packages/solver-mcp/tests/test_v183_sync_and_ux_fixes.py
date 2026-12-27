"""Regression tests for v1.8.3 client-solver sync (A1-A9) and user UX fixes (Rows 2-15)."""
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path

import numpy as np
import pytest

from particraft_cad import result_preview
from particraft_preprocessing.octree_preview import build_octree_from_unified_spec
from tianix_solver_mcp import input_preview, integration_tools as tools, parameter_report, prepared_input


def test_a1_a5_a6_result_preview_octree_and_static_topology_ids(tmp_path: Path) -> None:
    results_dir = tmp_path / "results" / "job-1"
    snap_dir = results_dir / "snapshots" / "step-000001"
    snap_dir.mkdir(parents=True)

    yaml_text = """schema_version: "1.1"
grid:
  kind: octree
  origin_m: [0.0, 0.0, 0.0]
  lengths_m: [0.4, 0.4, 0.4]
  cells: [2, 2, 2]
  max_level: 2
  refinement:
    - bounds_m: [0.0, 0.0, 0.0, 0.2, 0.2, 0.2]
      level: 2
"""
    (results_dir / "case.yaml").write_text(yaml_text, encoding="utf-8")

    np.savez_compressed(
        results_dir / "static_topology.npz",
        solid_particle_id=np.array([0, 1, 2], dtype=np.int64),
        solid_body_id=np.array([0, 1, 1], dtype=np.int32),
        solid_region_id=np.array([10, 20, 20], dtype=np.int32),
        solid_material_id=np.array([1, 2, 2], dtype=np.int32),
    )
    snap_file = snap_dir / "solid_state.npz"
    np.savez_compressed(
        snap_file,
        step=np.int64(1),
        time_s=np.float64(0.01),
        x=np.array([[0.05, 0.05, 0.05], [0.15, 0.05, 0.05], [0.25, 0.05, 0.05]], dtype=np.float64),
        velocities=np.zeros((3, 3), dtype=np.float64),
    )

    domain_doc, edges_f32 = result_preview._legacy_yaml_domain_fallback(results_dir, [snap_file], include_grid=True)
    assert domain_doc is not None
    assert domain_doc["grid"]["kind"] == "octree"
    assert domain_doc["grid"]["cell_count"] > 8
    assert edges_f32 is not None and len(edges_f32) > 0

    phase_meta, field_arrays, _, _ = result_preview._read_phase_npz_arrays(snap_file, "solid")
    field_keys = {f["key"] for f in phase_meta["fields"]}
    assert {"body_id", "region_id", "material_id"} <= field_keys
    b_vals = field_arrays["scalars"]["body_id"]
    r_vals = field_arrays["scalars"]["region_id"]
    assert list(b_vals) == [0.0, 1.0, 1.0]
    assert list(r_vals) == [10.0, 20.0, 20.0]
    assert "body_id" in result_preview._FIELD_METADATA
    assert "region_id" in result_preview._FIELD_METADATA


def test_a2_octree_preview_v17_bands_npz_rigid_and_cylinder_surface(tmp_path: Path) -> None:
    verts = np.array(
        [[0.1, 0.1, 0.1], [0.2, 0.1, 0.1], [0.1, 0.2, 0.1], [0.1, 0.1, 0.2]],
        dtype=np.float64,
    )
    tris = np.array([[0, 1, 2], [0, 1, 3], [0, 2, 3], [1, 2, 3]], dtype=np.int32)
    rigid_npz = tmp_path / "impeller.npz"
    np.savez_compressed(rigid_npz, vertices_m=verts, triangles=tris)

    grid_spec = {
        "kind": "octree",
        "origin_m": [0.0, 0.0, 0.0],
        "lengths_m": [0.4, 0.4, 0.4],
        "cells": [2, 2, 2],
        "max_level": 2,
        "adapt": {
            "rigid_surface": {
                "bands": [
                    {"level": 2, "distance_m": 0.05},
                    {"level": 1, "distance_m": 0.12},
                ]
            },
            "free_surface": {"band_cells": 2.0, "level": 2},
        },
    }
    params = {
        "grid": grid_spec,
        "rigids": [
            {"id": "impeller", "geometry": {"kind": "mesh", "file": "impeller.npz"}},
        ],
        "fluid": {
            "initial": {
                "kind": "cylinder",
                "center_m": [0.3, 0.3, 0.0],
                "axis": [0.0, 0.0, 1.0],
                "radius_m": 0.06,
                "height_m": 0.2,
            }
        },
    }
    tree, _ = build_octree_from_unified_spec(
        grid_spec,
        params,
        root_dir=tmp_path,
        input_path=str(tmp_path / "case.yaml"),
    )
    assert tree.nleaf > 8
    assert int(tree.level.max()) >= 1


def test_a3_rows_12_14_input_preview_shapes_exclusions_world_npz_and_rigids(tmp_path: Path) -> None:
    ext_dir = tmp_path / "external_case"
    ext_dir.mkdir()

    r_verts = np.array(
        [[-0.05, -0.05, 0.0], [0.05, -0.05, 0.0], [0.0, 0.05, 0.0], [0.0, 0.0, 0.08]],
        dtype=np.float64,
    )
    r_tris = np.array([[0, 1, 2], [0, 1, 3], [0, 2, 3], [1, 2, 3]], dtype=np.int32)
    np.savez_compressed(ext_dir / "vessel.npz", vertices_m=r_verts, triangles=r_tris)

    s_pts = np.array([[-0.02, 0.0, 0.03], [0.02, 0.0, 0.03]], dtype=np.float64)
    np.savez_compressed(
        ext_dir / "hull_particles.npz",
        positions=s_pts,
        volume=np.array([1e-6, 1e-6], dtype=np.float64),
        mass=np.array([1e-3, 1e-3], dtype=np.float64),
        coordinate_frame="world",
        domain_origin_m=np.zeros(3, dtype=np.float64),
    )

    params = {
        "schema_version": "1.1",
        "grid": {
            "kind": "uniform",
            "origin_m": [-0.2, -0.2, 0.0],
            "lengths_m": [0.4, 0.4, 0.3],
            "cells": [8, 8, 6],
        },
        "mpm": {
            "initial": {
                "kind": "distribution",
                "file": "hull_particles.npz",
                "reference_bounds_m": [-0.03, -0.01, 0.02, 0.03, 0.01, 0.04],
            }
        },
        "fluid": {
            "initial": {
                "kind": "cylinder",
                "center_m": [0.0, 0.0, 0.0],
                "axis": [0.0, 0.0, 1.0],
                "radius_m": 0.12,
                "height_m": 0.15,
                "exclusions": [
                    {"kind": "box", "bounds_m": [-0.04, -0.04, 0.0, 0.04, 0.04, 0.15]}
                ],
            }
        },
        "rigids": [
            {"id": "vessel", "geometry": {"kind": "mesh", "file": "vessel.npz"}}
        ],
    }

    built = input_preview.build(
        tmp_path,
        parameters=params,
        validation_id="val-ext-1",
        input_path=str(ext_dir / "case.yaml"),
        solver_id=input_preview.UNIFIED_SOLVER,
    )
    assert built is not None
    manifest_file, manifest = built
    assert manifest["particles"]["solid_particle_count"] == 2
    assert manifest["particles"]["fluid_particle_count"] > 0
    assert len(manifest.get("rigids", [])) == 1

    all_pos = np.load(manifest_file.parent / manifest["particles"]["positions"])
    psets = {s["phase"]: s for s in manifest["particles"]["phase_sets"]}
    solid_pos = all_pos[psets["solid"]["start"] : psets["solid"]["start"] + psets["solid"]["count"]]
    np.testing.assert_allclose(solid_pos, s_pts, atol=1e-6)

    fluid_pos = all_pos[psets["fluid"]["start"] : psets["fluid"]["start"] + psets["fluid"]["count"]]
    in_hole = (np.abs(fluid_pos[:, 0]) < 0.039) & (np.abs(fluid_pos[:, 1]) < 0.039)
    assert not np.any(in_hole)


def test_a4_prepared_input_accepts_schema_v10_v11_and_cut_cell_seeding() -> None:
    for sv in (1, "1", "1.0", 1.0, "1.1", 1.1):
        case_doc = {
            "schema_version": sv,
            "grid": {
                "kind": "uniform",
                "cells": [4, 4, 4],
                "lengths_m": [0.2, 0.2, 0.2],
                "cut_cell_seeding": {"enabled": True},
            },
            "time": {"end_s": 0.1},
        }
        assert prepared_input._is_unified_case(case_doc) is True
    grid_props = (
        prepared_input.UNIFIED_CASE_PREPARATION_SCHEMA["properties"]["parameters"]
        ["properties"]["grid"]["properties"]
    )
    assert "cut_cell_seeding" in grid_props
    sv_enum = (
        prepared_input.UNIFIED_CASE_PREPARATION_SCHEMA["properties"]["parameters"]
        ["properties"]["schema_version"]["enum"]
    )
    assert set(sv_enum) >= {1, "1", "1.0", "1.1", 1.1}


def test_a7_row5_parameter_report_renders_v18_chinese_labels() -> None:
    params = {
        "schema_version": "1.1",
        "contact": {"formulation": "penalty", "friction_mu": 0.3},
        "coupling": {"rigid_substeps": 4},
        "fluid": {"seeding": {"mode": "cut_cell"}},
        "output": {"snapshot_format": "npz"},
    }
    report = parameter_report.parameter_report(params, assumptions=[])
    flat_text = json.dumps(report, ensure_ascii=False)
    assert any(k in flat_text for k in ("接触", "刚体", "流体", "输出"))


def test_row4_compute_service_loopback_retry_configured() -> None:
    server_py = (
        Path(__file__).resolve().parents[3]
        / "services" / "compute-service" / "src" / "tianix_compute" / "server.py"
    ).read_text(encoding="utf-8")
    assert "_LOOPBACK_RETRY_DELAYS" in server_py
    assert "retry_delays=list(_LOOPBACK_RETRY_DELAYS) if (is_local_managed and self.command == 'GET') else []" in server_py


def test_row11_batch_download_preserves_clean_paths_and_hides_manifest_hash(tmp_path: Path, monkeypatch) -> None:
    job_id = "job-" + "d" * 32

    class DummyClient:
        workspace_id = "ws-clean"

        def results(self, _job_id):
            return {
                "job_id": job_id,
                "revision": "rev-1",
                "artifacts": [
                    {
                        "artifact_id": "a" * 32,
                        "display_name": "snapshots/step-000010/solid_state.npz",
                        "sha256": hashlib.sha256(b"npz-bytes").hexdigest(),
                    },
                    {
                        "artifact_id": "b" * 32,
                        "display_name": "history.csv",
                        "sha256": hashlib.sha256(b"t,ke\n0,1\n").hexdigest(),
                    },
                ],
                "datasets": [],
            }

        def download_artifact(self, key, path: Path, _sha: str) -> None:
            path.write_bytes(b"npz-bytes" if key == "a" * 32 else b"t,ke\n0,1\n")

    client = DummyClient()
    tools._save(tmp_path, {"workspace_id": client.workspace_id, "job_id": job_id, "jobs": {job_id: {}}})
    monkeypatch.setattr(tools, "_client", lambda root: (client, tools._load(root)))

    manifest_resp = tools.invoke(tmp_path, "get_solver_results", {"full": True})
    assert ".particraft" in Path(manifest_resp["path"]).parts
    if (tmp_path / "results" / job_id).exists():
        assert not list((tmp_path / "results" / job_id).glob("result-manifest-*.json"))

    dl = tools.invoke(tmp_path, "download_solver_artifacts", {"artifact_ids": ["a" * 32, "b" * 32]})
    paths = [Path(item["path"]) for item in dl["files"]]
    assert (tmp_path / "results" / job_id / "snapshots" / "step-000010" / "solid_state.npz") in paths
    assert (tmp_path / "results" / job_id / "history.csv") in paths
    assert not any(("a" * 32) in p.parts or ("b" * 32) in p.parts for p in paths)


def test_row13_rename_allowed_during_active_prompt_and_preserves_manual_title(tmp_path: Path) -> None:
    from particraft_agent.agent import Agent, Session
    from particraft_agent.desktop import DesktopExtensions
    from particraft_agent.store import SessionStore

    store = SessionStore(tmp_path / "agent.db")
    agent = Agent(model=None, store=store, write=lambda *_: None)
    sid = "session-active-1"
    session = Session(id=sid, cwd=str(tmp_path))
    agent.sessions[sid] = session
    session.active_prompt = "prompt-in-flight"

    ext = DesktopExtensions(client=None, state_dir=tmp_path, model=None)
    asyncio.run(ext(agent, "session/rename", {"sessionId": sid, "title": "水射流冲击仿真"}))
    assert session.title == "水射流冲击仿真"
    assert session.metadata.get("userSetName") is True
