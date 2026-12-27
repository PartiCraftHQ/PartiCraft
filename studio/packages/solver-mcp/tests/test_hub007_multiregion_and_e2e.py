from __future__ import annotations

from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import threading

import jsonschema
import pytest

from particraft_cad.sdk import Scene, cylinder, fuse, helical_blade
from particraft_plot import gif_frame_durations_ms, save_gif
from tianix_compute.protocol_gateway import ProtocolGateway
from tianix_solver_mcp import input_preview, integration_tools, precision_cad
from tianix_solver_mcp.full_results import UNIFIED_SOLVER
from tianix_solver_mcp.prepared_input import UNIFIED_CASE_PREPARATION_SCHEMA


def test_multiregion_shapes_without_mpm_initial(tmp_path: Path) -> None:
    ws = tmp_path / "多分区 预览测试"
    ws.mkdir(parents=True, exist_ok=True)
    params = {
        "schema_version": "1.1",
        "solver": "coupled",
        "grid": {
            "kind": "octree",
            "cells": [8, 4, 8],
            "lengths_m": [4.0, 2.0, 4.0],
            "origin_m": [-2.0, -1.0, 0.0],
            "max_level": 2,
            "refinement": [
                {"level": 2, "bounds_m": [-1.2, -1.0, 0.8, 1.8, 1.0, 2.6]},
            ],
        },
        "time": {"end_s": 0.1},
        "mpm": {
            "npp_cell": [2, 2, 2],
            "regions": [
                {
                    "name": "bedrock",
                    "shape": "axis_aligned_box",
                    "bounds": [-2.0, -1.0, 0.0, 2.0, 1.0, 1.0],
                },
                {
                    "name": "slope_embankment",
                    "shape": "polygon_prism",
                    "vertices_xz_m": [[-2.0, 1.0], [1.5, 1.0], [0.2, 2.4], [-2.0, 2.4]],
                    "y_range_m": [-1.0, 1.0],
                    "exclusions": [
                        {"shape": "cylinder", "center_m": [-0.8, 0.0, 1.6], "axis": "y", "radius_m": 0.25}
                    ],
                },
                {
                    "name": "grout_column",
                    "shape": "cylinder",
                    "center_xy_m": [1.2, 0.0],
                    "radius_m": 0.3,
                },
                {
                    "name": "boulder",
                    "shape": {"kind": "sphere", "center_m": [0.0, 0.0, 3.0], "radius_m": 0.35},
                },
            ],
        },
        "fluid": {
            "regions": [
                {"shape": "box", "bounds_m": [0.5, -1.0, 1.0, 2.0, 1.0, 1.6], "npp_cell": 8}
            ]
        },
    }
    layers = input_preview.supported_layers(params, UNIFIED_SOLVER)
    assert layers == ("grid", "particles")

    built = input_preview.build(
        ws, params, validation_id="val-hub007", input_path="", solver_id=UNIFIED_SOLVER
    )
    assert built is not None
    _, manifest = built
    assert manifest["grid"]["kind"] == "octree"
    assert manifest["grid"]["cell_count"] > 8 * 4 * 8
    assert manifest["particles"]["solid_particle_count"] > 200
    assert manifest["particles"]["fluid_particle_count"] > 20


def test_prepared_input_schema_accepts_boolean_adapt() -> None:
    for adapt_val in (True, False):
        doc = {
            "parameters": {
                "schema_version": "1.1",
                "solver": "coupled",
                "grid": {
                    "kind": "octree",
                    "cells": [6, 4, 6],
                    "lengths_m": [3.0, 2.0, 3.0],
                    "max_level": 2,
                    "adapt": adapt_val,
                    **({"refinement": [{"level": 1, "bounds_m": [0.0, 0.0, 0.0, 1.0, 1.0, 1.0]}]} if not adapt_val else {}),
                },
                "loads": {"gravity_m_s2": [0.0, 0.0, -9.81]},
                "time": {"end_s": 0.05},
                "mpm": {
                    "material": {"model": "linear_elastic", "density_kg_m3": 1800.0, "E_pa": 1.0e7, "nu": 0.3},
                    "initial": {"kind": "box", "bounds_m": [0.0, 0.0, 0.0, 3.0, 2.0, 1.5], "npp_cell": 8},
                },
            }
        }
        jsonschema.validate(doc, UNIFIED_CASE_PREPARATION_SCHEMA)


def test_gif_timing_edge_cases(tmp_path: Path) -> None:
    from PIL import Image

    with pytest.raises(ValueError):
        gif_frame_durations_ms([])
    idx1, durs1 = gif_frame_durations_ms([0.0])
    assert idx1 == [0] and durs1 == [180]
    idx_w, durs = gif_frame_durations_ms([0.0, 0.0, -0.5, float("nan"), 0.2], speed=1.5)
    assert len(idx_w) == len(durs) >= 1 and all(isinstance(d, int) and d >= 20 for d in durs)

    img1 = Image.new("RGB", (24, 24), (30, 60, 90))
    img2 = Image.new("RGB", (24, 24), (120, 40, 50))
    out_single = save_gif([img1], tmp_path / "single.gif", frame_times=[0.0])
    assert out_single.is_file() and out_single.stat().st_size > 0
    out_weird = save_gif([img1, img2], tmp_path / "weird.gif", frame_times=[0.5, 0.1], speed=2.0)
    assert out_weird.is_file() and out_weird.stat().st_size > 0


def test_hostile_proxy_chinese_workspace_e2e_toolchain_and_gateway(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    solver_root = Path(__file__).resolve().parents[4] / "unified-mpm-solver"
    if (solver_root / "simhub" / "case.py").is_file() and (solver_root / "agent_interface" / "rest.py").is_file():
        monkeypatch.syspath_prepend(str(solver_root))
    else:
        pytest.skip("Closed-source unified-mpm-solver source directory is not present in open-host mode")
    from simhub import case as solver_case, jobs as solver_jobs
    from agent_interface.rest import Handler
    from agent_interface.service import Service

    svc = Service(tmp_path / "求解器 存储_B")

    def _cpu_preflight_validate(case_file: Path) -> dict:
        loaded = json.loads(case_file.read_text("utf-8"))
        assert loaded["grid"]["kind"] == "octree"
        return {
            "source_identity": svc.solver["build"],
            "summary": {"phases": ["solid", "rigid"]},
            "backend": "cpu",
            "estimate": None,
        }

    def _fake_submit_frozen(_case_path: Path, job_dir: Path, _build: str) -> None:
        job_dir.mkdir(parents=True, exist_ok=True)
        solver_jobs.write(job_dir / "request.json", {"mock": True})
        solver_jobs.write(job_dir / "progress.json", {"state": "queued", "status": "queued", "step": 0, "time_s": 0.0})

    monkeypatch.setattr(solver_jobs, "validate", _cpu_preflight_validate)
    monkeypatch.setattr(solver_jobs, "submit_frozen", _fake_submit_frozen)

    ws = tmp_path / "中文 算例工作区_B"
    ws.mkdir(parents=True, exist_ok=True)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    srv.service = svc  # type: ignore[attr-defined]
    srv.auth = b"Bearer hub007-token"  # type: ignore[attr-defined]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    endpoint = f"http://localhost:{srv.server_address[1]}"

    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("SOLVER_API_URL", endpoint)
    monkeypatch.setenv("SOLVER_API_KEY", "hub007-token")

    try:
        scene = Scene("螺旋钻进场景", workspace=ws)
        auger = fuse(
            cylinder(radius=80.0, height=500.0, origin=(0.0, 0.0, 200.0)),
            helical_blade(inner_radius=75.0, outer_radius=180.0, pitch=200.0, turns=1.0, thickness=18.0, z_start=260.0),
        ).moved(dx=500.0, dy=500.0, dz=0.0)
        oid = scene.add(auger, label="螺旋钻杆", phase="rigid", material="steel")
        pub = scene.publish(export_step=False)

        cad_assets = precision_cad.invoke(
            ws,
            "prepare_precision_cad_solver_assets",
            {
                "document_id": pub["document"]["id"],
                "expected_revision": pub["document"]["revision"],
                "feature_ids": [oid],
                "role": "rigid",
            },
        )
        assert cad_assets["is_closed"] is True

        reg = integration_tools.invoke(
            ws,
            "register_solver_asset",
            {"path": cad_assets["asset_path"], "role": "auger_mesh"},
        )
        doc_asset = reg["document_asset"]
        assert doc_asset["artifact_id"]

        clay_mat = {
            "model": "drucker_prager",
            "density_kg_m3": 1900.0,
            "young_Pa": 1.5e7,
            "poisson": 0.3,
            "friction_deg": 24.0,
            "cohesion_Pa": 12000.0,
            "dilation_deg": 4.0,
            "viscoplastic_eta_s": 0.02,
        }
        params = {
            "schema_version": "1.1",
            "solver": "coupled",
            "grid": {
                "kind": "octree",
                "cells": [6, 6, 6],
                "lengths_m": [1.2, 1.2, 1.2],
                "max_level": 2,
                "refinement": [
                    {"level": 1, "bounds_m": [0.2, 0.2, 0.0, 0.9, 0.9, 0.9]},
                ],
            },
            "time": {"end_s": 0.02, "initial_dt_s": 1.0e-3, "max_dt_s": 2.0e-3},
            "loads": {"gravity_m_s2": [0.0, 0.0, -9.81], "geostatic": {"enabled": True, "rebalance_steps": 5}},
            "mpm": {
                "npp_cell": [2, 2, 2],
                "regions": [
                    {"name": "soil_lower", "material": clay_mat, "bounds_m": [0.0, 0.0, 0.0, 1.2, 1.2, 0.6]},
                    {"name": "soil_upper", "material": dict(clay_mat), "bounds_m": [0.0, 0.0, 0.6, 1.2, 1.2, 0.9]},
                ],
            },
            "rigids": [
                {
                    "id": "auger",
                    "mesh": "asset:auger_mesh",
                    "motion": {"kind": "constant_velocity", "velocity_m_s": [0.0, 0.0, -0.05]},
                }
            ],
        }
        val = integration_tools.invoke(
            ws,
            "validate_solver_input",
            {"parameters": params, "assets": [doc_asset]},
        )
        assert val["ok"] is True, val

        sub = integration_tools.invoke(
            ws,
            "submit_solver_job",
            {"validation_id": val["validation_id"], "idempotency_key": "hub007-idem-1", "title": "螺旋钻进测试"},
        )
        assert sub["ok"] is True
        job_id = sub["job_id"]

        status_res = integration_tools.invoke(ws, "get_solver_job", {"job_id": job_id, "wait_seconds": 0})
        assert status_res["ok"] is True

        # Verify ProtocolGateway.detail() populates refined octree wireframe & cell_count
        gw_root = ws / "gw_state"
        gw_root.mkdir(parents=True, exist_ok=True)
        gw = ProtocolGateway(gw_root, endpoint, "hub007-token")
        ws_id = integration_tools._load(ws)["workspace_id"]
        frozen_val = solver_jobs.read(svc.workspace(ws_id) / "validations" / val["validation_id"] / "validation.json")
        gw.index["validations"][val["validation_id"]] = {
            "workspace_id": ws_id,
            "workspace": str(ws),
            "response": frozen_val["response"],
        }
        gw.observe(
            "POST",
            "/solver/v1/jobs",
            {"validation_id": val["validation_id"], "idempotency_key": "hub007-idem-1", "title": "螺旋钻进测试"},
            status_res["job"],
            workspace=ws_id,
            title="螺旋钻进测试",
        )
        gw.index["jobs"][job_id]["workspace_id"] = ws_id
        detail = gw.detail(job_id)
        oct_doc = detail["input_summary"]["computational_domain"]["grid"]
        assert oct_doc["kind"] == "octree"
        assert oct_doc["cell_count"] > 6 * 6 * 6
        assert "edges_m" not in oct_doc
        assert isinstance(oct_doc.get("topology_digest"), str) and len(oct_doc["topology_digest"]) == 16
    finally:
        srv.shutdown()
        srv.server_close()
