"""Regression tests for Precision CAD workspace integration with simulation geometry & validation freezing."""

import json
from pathlib import Path

from tianix_solver_mcp import engineering
from tianix_solver_mcp.studio_workflow_tools import WorkflowTools


def test_precision_cad_workspace_satisfies_simulation_geometry_and_validation_freshness(tmp_path: Path):
    cad_dir = tmp_path / ".particraft" / "cad"
    cad_dir.mkdir(parents=True, exist_ok=True)
    workspace = {
        "schema_version": 1,
        "documents": {
            "96f42518-6c5f-4381-b11a-d2519c5316bd": {
                "head": 2,
                "unit": "mm",
                "revisions": {
                    "1": {
                        "features": [
                            {"id": "soil", "kind": "box", "label": "饱和软黏土", "width_mm": 1800, "depth_mm": 1800, "height_mm": 1200, "origin_mm": [-900, -900, 0]},
                        ]
                    },
                    "2": {
                        "features": [
                            {"id": "soil", "kind": "box", "label": "饱和软黏土", "width_mm": 1800, "depth_mm": 1800, "height_mm": 1200, "origin_mm": [-900, -900, 0]},
                            {"id": "water", "kind": "box", "label": "孔隙水", "width_mm": 1800, "depth_mm": 1800, "height_mm": 600, "origin_mm": [-900, -900, 1200]},
                            {"id": "pile", "kind": "cylinder", "label": "圆钢桩", "radius_mm": 300, "height_mm": 1000, "axis_origin_mm": [0, 0, 1200], "axis_direction": [0, 0, 1]},
                        ]
                    },
                },
            }
        },
    }
    (cad_dir / "workspace-v1.json").write_text(json.dumps(workspace, ensure_ascii=False), encoding="utf-8")

    model, blocked = WorkflowTools.require_simulation_geometry(tmp_path)
    assert blocked is None
    assert model is not None
    assert len(model["sources"]) == 1
    assert sorted(model["sources"][0]["objects"]) == ["pile", "soil", "water"]

    # Register analysis & freeze validation record (exact sequence of integration_tools._validate)
    references = [{"document": item["document"], "objects": item["objects"]} for item in model["sources"]]
    params = {"schema_version": "1.1", "grid": {"kind": "uniform", "cells": [6, 6, 6], "lengths_m": [1.8, 1.8, 1.8]}}
    engineering.register_analysis(
        tmp_path,
        {"analysis_id": "model-test01", "label": "软土沉桩分析", "source_geometry": references, "parameters": params},
        model["document"],
    )
    engineering.capture_validation(
        tmp_path,
        "val_test_001",
        {"document": {"parameters": params}},
        analysis_id="model-test01",
        document=model["document"],
    )
    model_sub, blocked_sub = WorkflowTools.require_simulation_geometry(tmp_path, validation_id="val_test_001")
    assert blocked_sub is None
    assert model_sub is not None
    sub_snap = engineering.capture_submission(tmp_path, "val_test_001", require_current_model=True)
    assert sub_snap["submission_freshness"] == "current"

    # Mutate CAD head revision -> validation must detect geometry staleness
    workspace["documents"]["96f42518-6c5f-4381-b11a-d2519c5316bd"]["head"] = 1
    (cad_dir / "workspace-v1.json").write_text(json.dumps(workspace, ensure_ascii=False), encoding="utf-8")
    _, blocked_stale = WorkflowTools.require_simulation_geometry(tmp_path, validation_id="val_test_001")
    assert blocked_stale is not None
    assert blocked_stale["status"] == "model_validation_required"


def test_unified_dual_phase_materializer_and_in_turn_continuation_completion(tmp_path: Path, monkeypatch):
    import hashlib
    import io
    import numpy as np
    from particraft_cad.result_preview import load_result_frame_binary
    from tianix_solver_mcp import integration_tools, native_results, precision_cad

    def make_npz(**arrays) -> tuple[bytes, str]:
        buf = io.BytesIO()
        np.savez_compressed(buf, **arrays)
        raw = buf.getvalue()
        return raw, hashlib.sha256(raw).hexdigest()

    topo_bytes, topo_sha = make_npz(
        rigid_vertices_local=np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], dtype=np.float32),
        rigid_reference_coordinates=np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], dtype=np.float32),
        rigid_triangles=np.array([[0, 1, 2]], dtype=np.int32),
        rigid_face_ids=np.array([1], dtype=np.int32),
        rigid_point_body_index=np.array([0, 0, 0], dtype=np.int32),
        rigid_triangle_body_index=np.array([0], dtype=np.int32),
        rigid_body_names=np.array(["pile"]),
        solid_mass=np.array([10.0, 10.0], dtype=np.float32),
        solid_reference_coordinates=np.array([[0.1, 0.1, 0.1], [0.2, 0.2, 0.2]], dtype=np.float32),
    )
    solid_bytes, solid_sha = make_npz(
        coordinates=np.array([[0.1, 0.1, 0.09], [0.2, 0.2, 0.18]], dtype=np.float32),
        displacement=np.array([[0.0, 0.0, -0.01], [0.0, 0.0, -0.02]], dtype=np.float32),
        velocity=np.array([[0.0, 0.0, -0.1], [0.0, 0.0, -0.2]], dtype=np.float32),
        stress=np.zeros((2, 6), dtype=np.float32),
        equiv_plastic_strain=np.array([0.01, 0.02], dtype=np.float32),
        volume=np.array([0.005, 0.005], dtype=np.float32),
        time_s=np.float64(0.25),
        step=np.int64(25),
    )
    rigid_bytes, rigid_sha = make_npz(
        body_poses=np.array([[0.0, 0.0, -0.05, 1.0, 0.0, 0.0, 0.0]], dtype=np.float64),
        body_twists=np.zeros((1, 6), dtype=np.float64),
        contact_normal_force=np.array([[0.0, 0.0, 500.0]], dtype=np.float32),
        contact_tangent_force=np.array([[10.0, 0.0, 0.0]], dtype=np.float32),
        time_s=np.float64(0.25),
        step=np.int64(25),
    )

    job_id = "job-" + "a" * 32
    rev = "b" * 64
    manifest = {
        "job_id": job_id,
        "revision": rev,
        "provenance": {"solver": {"id": "mpm.unified.implicit"}},
        "artifacts": [
            {"artifact_id": "art_topo", "sha256": topo_sha, "role": "static-topology", "display_name": "static_topology.npz"},
            {"artifact_id": "art_solid", "sha256": solid_sha, "role": "snapshot", "display_name": "output/snapshots/step-000025/solid_state.npz"},
            {"artifact_id": "art_rigid", "sha256": rigid_sha, "role": "snapshot", "display_name": "output/snapshots/step-000025/rigid_state.npz"},
        ],
        "datasets": [
            {
                "id": "solid",
                "label": "Solid",
                "fields": [{"id": "displacement", "shape": [3], "components": ["x", "y", "z"], "association": {"kind": "particle", "entity_set": "solid", "spatial": True}}],
                "sample_index": {
                    "count": 1,
                    "inline": [{
                        "id": "step-000025",
                        "coordinates": {"time": 0.25},
                        "field_ids": ["displacement"],
                        "representations": [{"format_id": "mpm.unified.snapshot.npz", "format_version": "1.0.0", "lossy": False, "field_ids": ["displacement"], "metadata": {"phase": "solid"}, "artifact": {"artifact_id": "art_solid", "sha256": solid_sha}}],
                    }],
                },
            },
            {
                "id": "rigid_surface",
                "label": "Rigid",
                "fields": [{"id": "contact_normal_force", "shape": [3], "components": ["x", "y", "z"], "association": {"kind": "face", "entity_set": "rigid_surface", "spatial": True}}],
                "sample_index": {
                    "count": 1,
                    "inline": [{
                        "id": "step-000025",
                        "coordinates": {"time": 0.25},
                        "field_ids": ["contact_normal_force"],
                        "representations": [{"format_id": "mpm.unified.snapshot.npz", "format_version": "1.0.0", "lossy": False, "field_ids": ["contact_normal_force"], "metadata": {"phase": "rigid"}, "artifact": {"artifact_id": "art_rigid", "sha256": rigid_sha}}],
                    }],
                },
            },
        ],
    }

    blobs = {"art_topo": topo_bytes, "art_solid": solid_bytes, "art_rigid": rigid_bytes}

    class DummyClient:
        workspace_id = "c" * 32

        def results(self, jid):
            assert jid == job_id
            return manifest

        def local_artifact_location(self, ref):
            # Simulate uncached path that does not yet exist on disk
            return tmp_path / "nonexistent_cache" / ref["artifact_id"]

        def download_artifact(self, aid, dest, sha256=None):
            raw = blobs[aid]
            if sha256 is not None:
                assert hashlib.sha256(raw).hexdigest() == sha256
            Path(dest).parent.mkdir(parents=True, exist_ok=True)
            Path(dest).write_bytes(raw)

    monkeypatch.setenv(
        "PARTICRAFT_RUNTIME_ROOT",
        str(Path(__file__).resolve().parents[3] / ".local/runtime"),
    )
    client = DummyClient()
    integration_tools._save(tmp_path, {"workspace_id": client.workspace_id, "job_id": job_id, "jobs": {job_id: {"title": "软土沉桩耦合测试", "validation_id": "d" * 32}}})

    # Seed a waiting continuation and a running continuation
    cont_dir = tmp_path / ".particraft" / "continuations"
    cont_dir.mkdir(parents=True, exist_ok=True)
    (cont_dir / f"{job_id}.json").write_text(json.dumps({"id": "c1", "job_id": job_id, "state": "waiting"}), encoding="utf-8")
    running_id = "job-" + "e" * 32
    (cont_dir / f"{running_id}.json").write_text(json.dumps({"id": "c2", "job_id": running_id, "state": "running"}), encoding="utf-8")

    # Simulate production PartiCraft.exe where start_engine raises ValueError for missing native runtime
    def _raise_missing_native_engine(root, provider="native"):
        raise ValueError("native 运行环境未准备完成，请运行 scripts/sync-python-modules.py 并同步运行时。")

    monkeypatch.setattr(native_results.native_geometry, "start_engine", _raise_missing_native_engine)
    monkeypatch.setattr(precision_cad, "available", lambda: True)

    res = integration_tools._show_result(tmp_path, {}, client, job_id, None, None)
    assert res["ok"] is True
    assert res["presenter"] == "precision_cad_dual_phase"
    dual = res["dual_phase_series"]
    assert dual["frame_count"] == 1
    assert dual["phases"] == ["rigid", "solid"]

    # Verify result_preview decodes binary MPB1 frame with both solid particles & rigid mesh!
    series_doc = json.loads(Path(dual["series_path"]).read_text(encoding="utf-8"))
    rel_frame = series_doc["frames"][0]["path"]
    header, payload = load_result_frame_binary(tmp_path, rel_frame)
    assert len(payload) >= 36
    assert "solid" in header["phases"] and "rigid" in header["phases"]
    assert header["phases"]["rigid"]["triangle_count"] == 1

    # Waiting continuation completed in turn; running continuation untouched
    c1 = json.loads((cont_dir / f"{job_id}.json").read_text(encoding="utf-8"))
    assert c1["state"] == "completed" and c1.get("completed_in_turn") is True
    c2 = json.loads((cont_dir / f"{running_id}.json").read_text(encoding="utf-8"))
    assert c2["state"] == "running"

    # Verify capture_dual_phase_result_png renders PNG for capture_view(kind="result")
    cap = precision_cad.capture_dual_phase_result_png(tmp_path, presentation="deliverable")
    assert cap is not None and cap["ok"] is True
    assert cap["vision_context"]["presenter"] == "precision_cad_dual_phase"
    assert cap["vision_context"]["view"]["jobId"] == job_id


def test_udf_sdk_installed_and_solver_profile_udf_section(tmp_path: Path, monkeypatch):
    import hashlib
    import particraft_udf_sdk
    from tianix_solver_mcp import integration_tools

    assert hasattr(particraft_udf_sdk, "ConstitutivePlugin")
    assert hasattr(particraft_udf_sdk, "RigidControllerPlugin")

    schema_obj = {
        "type": "object",
        "properties": {"schema_version": {"enum": [1, "1.1"]}, "mpm": {"type": "object"}},
        "$comment": json.dumps(
            {
                "quick_reference": {
                    "tier2_udf_sdk": {"imports": "from particraft_udf_sdk import RigidControllerPlugin"},
                    "exclusions": "box, cylinder, sphere",
                }
            },
            ensure_ascii=False,
        ),
    }
    schema_bytes = json.dumps(schema_obj, ensure_ascii=False).encode("utf-8")
    schema_sha = hashlib.sha256(schema_bytes).hexdigest()

    class ProfileClient:
        workspace_id = "f" * 32

        def protocol(self):
            return {"protocol_version": "1.0.0"}

        def solvers(self):
            return {
                "solvers": [
                    {
                        "solver": {"id": "mpm.unified.implicit", "version": "1.0.0", "build": "dev"},
                        "revision": "rev1",
                        "input_profiles": [{"id": "mpm.unified.case", "version": "1.0.0", "schema": {"artifact_id": "art_schema", "sha256": schema_sha}}],
                        "operations": [{"id": "solve", "input_profiles": [{"id": "mpm.unified.case", "version": "1.0.0"}]}],
                        "discovery": {
                            "native_parameter_schema": {"artifact_id": "art_schema", "sha256": schema_sha},
                        },
                    }
                ]
            }

        def artifact_content(self, aid):
            assert aid == "art_schema"
            return schema_bytes

    monkeypatch.setenv("SOLVER_API_URL", "http://127.0.0.1:18788")
    monkeypatch.setattr(integration_tools, "_client", lambda root: (ProfileClient(), {"workspace_id": "f" * 32}))

    overview = integration_tools.invoke(tmp_path, "get_solver_profile", {})
    assert overview["ok"] is True
    assert "quick_reference" in overview

    udf_sec = integration_tools.invoke(tmp_path, "get_solver_profile", {"section": "udf"})
    assert udf_sec["ok"] is True
    assert "RigidControllerPlugin" in json.dumps(udf_sec["value"])


def test_precision_cad_invoke_reports_exact_unexpected_and_missing_keys(tmp_path, monkeypatch):
    import pytest
    from tianix_solver_mcp import precision_cad
    monkeypatch.setattr(precision_cad, 'available', lambda: True)

    with pytest.raises(ValueError) as exc_info:
        precision_cad.invoke(tmp_path, 'create_precision_cad_model', {'features': [], 'title': '螺旋桩'})
    msg = str(exc_info.value)
    assert '精确建模参数与操作契约不一致' in msg
    assert 'title' in msg
    assert 'features' in msg

    with pytest.raises(ValueError) as exc_info2:
        precision_cad.invoke(tmp_path, 'create_precision_cad_model', {})
    msg2 = str(exc_info2.value)
    assert '缺少必填字段' in msg2
    assert 'features' in msg2
