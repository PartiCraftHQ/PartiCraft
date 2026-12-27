from __future__ import annotations

from copy import deepcopy
import hashlib
from http.server import ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.request import Request, build_opener, ProxyHandler

import numpy as np

from tianix_solver_mcp import (
    curve_plot,
    full_results,
    input_preview,
    integration_tools,
    parameter_report,
    precision_cad,
    studio_workflow_tools,
    unified_results,
)
from tianix_solver_sdk.distribution import ReferenceClient


class _UnifiedValidationClient:
    """In-memory /solver/v1 mock backed by the real unified solver JSON Schema when present."""

    workspace_id = "ws-hub020-unified"

    def __init__(self, schema_doc: dict):
        self.artifacts: dict[str, bytes] = {}
        self.schema_bytes = json.dumps(schema_doc, ensure_ascii=False).encode("utf-8")
        self.schema_sha = hashlib.sha256(self.schema_bytes).hexdigest()
        self.artifacts["schema-unified"] = self.schema_bytes
        self.descriptor = {
            "solver": {"id": "mpm.unified.implicit", "version": "1.9.1", "build": "hub020-test"},
            "revision": "f" * 64,
            "input_profiles": [
                {
                    "id": "mpm.unified.case",
                    "version": "1.1.0",
                    "schema": {"artifact_id": "schema-unified", "sha256": self.schema_sha},
                    "parameter_catalog": {"artifact_id": "schema-unified", "sha256": self.schema_sha},
                }
            ],
        }
        self._schema_doc = schema_doc
        self.validations = 0

    def protocol(self) -> dict:
        return {"name": "tianix-solver-integration", "version": "1.0.0"}

    def solvers(self) -> dict:
        return {"solvers": [deepcopy(self.descriptor)]}

    def profile(self, *, section: str | None = None, sections: str | None = None, view: str | None = None) -> dict:
        props = (self._schema_doc.get("properties") or {})
        if "parameters" in props and isinstance(props["parameters"], dict):
            props = props["parameters"].get("properties") or {}
        sec = section or "summary"
        if sec == "coupled":
            keys = [k for k in ("grid", "mpm", "fluid", "coupling", "rigids", "boundary", "loads", "time") if k in props]
            return {"level": "L1", "section": "coupled", "coupled_sections": keys, "schemas": {k: {"type": props[k].get("type", "object")} for k in keys}}
        return {"level": "L0", "section": sec, "top_level_sections": list(props)}

    def artifact_content(self, identity: str, sha256: str | None = None) -> bytes:
        raw = self.artifacts[identity]
        if sha256 and hashlib.sha256(raw).hexdigest() != sha256:
            raise ValueError("sha256 mismatch")
        return raw

    def upload_artifact(self, source: Path | bytes, name: str | None = None, role: str = "input", media_type: str = "application/octet-stream") -> dict:
        raw = Path(source).read_bytes() if not isinstance(source, bytes) else source
        digest = hashlib.sha256(raw).hexdigest()
        aid = f"art-{len(self.artifacts) + 1}-{digest[:10]}"
        self.artifacts[aid] = raw
        return {
            "artifact_id": aid,
            "sha256": digest,
            "size_bytes": len(raw),
            "role": role,
            "name": name or "asset.npz",
            "media_type": media_type,
        }

    def download_artifact(self, identity: str, target: Path, expected_sha256: str | None = None) -> Path:
        raw = self.artifact_content(identity, expected_sha256)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        return target

    def validate(self, envelope: dict) -> dict:
        from jsonschema import Draft202012Validator

        self.validations += 1
        doc = envelope["document"]
        params = doc["parameters"]
        assets = doc.get("assets") or []
        roles = [a.get("role") for a in assets if isinstance(a, dict)]
        issues: list[dict] = []
        if len(roles) != len(set(roles)):
            issues.append({"code": "ASSET_ROLE_DUPLICATE", "path": ["assets"], "message": f"Duplicate asset roles: {roles}"})
        target_schema = self._schema_doc
        if "parameters" in (target_schema.get("properties") or {}):
            validator_input = doc
        else:
            validator_input = params
        for err in Draft202012Validator(target_schema).iter_errors(validator_input):
            issues.append({"code": "SCHEMA_VALIDATION", "path": list(err.absolute_path), "message": err.message})
        valid = len(issues) == 0
        return {
            "validation_id": f"val-hub020-{self.validations}",
            "status": "valid" if valid else "invalid",
            "solver": envelope["solver"],
            "profile": envelope["profile"],
            "operation_id": envelope["operation_id"],
            "issues": issues,
        }


def _load_unified_case_schema() -> dict:
    fe_root = Path(__file__).resolve().parents[3]
    public_schema = fe_root / "contracts" / "solver_public" / "case.schema.json"
    if public_schema.is_file():
        return json.loads(public_schema.read_text(encoding="utf-8"))
    from tianix_solver_mcp.prepared_input import UNIFIED_CASE_PREPARATION_SCHEMA

    return UNIFIED_CASE_PREPARATION_SCHEMA


class Hub020ComposeAndAlignmentTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(dir=os.environ.get("TEMP"))
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        env_patch = patch.dict(os.environ, {"PARTICRAFT_UNIFIED_SOLVER": "1"}, clear=False)
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def test_compose_solver_case_end_to_end_multipart_unique_roles_and_schema_valid(self) -> None:
        if not precision_cad.available():
            self.skipTest("OCP precision CAD runtime is required for end-to-end compose_solver_case test")

        schema_doc = _load_unified_case_schema()
        client = _UnifiedValidationClient(schema_doc)
        integration_tools._save(self.root, {"workspace_id": client.workspace_id})

        # Create a 4-part CAD assembly: 2 rigids (pile + cap), 1 deformable cylinder (soil), 1 fluid cylinder (water)
        created = precision_cad.invoke(
            self.root,
            "create_precision_cad_model",
            {
                "features": [
                    {"id": "soil", "kind": "cylinder", "radius_mm": 120.0, "height_mm": 100.0, "origin_mm": [0.0, 0.0, 0.0]},
                    {"id": "water", "kind": "cylinder", "radius_mm": 120.0, "height_mm": 60.0, "origin_mm": [0.0, 0.0, 100.0]},
                    {"id": "pile", "kind": "box", "width_mm": 40.0, "depth_mm": 40.0, "height_mm": 180.0, "origin_mm": [-20.0, -20.0, 20.0]},
                    {"id": "cap", "kind": "box", "width_mm": 60.0, "depth_mm": 60.0, "height_mm": 20.0, "origin_mm": [-30.0, -30.0, 200.0]},
                ]
            },
        )
        self.assertTrue(created["ok"], created)

        with patch.object(integration_tools, "_client", side_effect=lambda root: (client, integration_tools._load(root))):
            # Purposely list soil & water BEFORE rigids + pass friendly material aliases to test auto-sorting & normalization
            composed = integration_tools.invoke(
                self.root,
                "compose_solver_case",
                {
                    "title": "桩土水耦合一步组装测试",
                    "spacing_mm": 20.0,
                    "parts": [
                        {
                            "id": "soil",
                            "feature_ids": ["soil"],
                            "role": "deformable",
                            "material": {
                                "model": "mohr_coulomb",
                                "density": 1950.0,
                                "E": 3.5e7,
                                "poissons_ratio": 0.32,
                                "friction_angle_deg": 31.0,
                                "cohesion": 8000.0,
                            },
                        },
                        {
                            "id": "water",
                            "feature_ids": ["water"],
                            "role": "fluid",
                            "material": {"density": 1000.0, "viscosity": 1.0e-3, "bulk_modulus": 2.0e7},
                        },
                        {
                            "id": "pile",
                            "feature_ids": ["pile"],
                            "role": "rigid",
                            "motion": {"kind": "fixed"},
                            "initial_pose": {"translation_m": [0.0, 0.0, 0.0], "rotation_quat_wxyz": [1.0, 0.0, 0.0, 0.0]},
                        },
                        {
                            "id": "cap",
                            "feature_ids": ["cap"],
                            "role": "rigid",
                            "motion": {"kind": "constant_velocity", "velocity_m_s": [0.0, 0.0, -0.05]},
                        },
                    ],
                    "loads": {"gravity": [0.0, 0.0, -9.81]},
                    "time": {"total_time": 0.5, "dt": 1.0e-3},
                },
            )

        self.assertTrue(composed["ok"], composed)
        self.assertTrue(composed["composed"])
        self.assertIn("validation_id", composed)
        assets = composed["assets"]
        roles = [a["role"] for a in assets]
        self.assertEqual(len(roles), 4)
        self.assertEqual(len(set(roles)), 4, f"Duplicate asset roles generated: {roles}")

        soil_part = next(p for p in composed["prepared_parts"] if p["part_id"] == "soil")
        self.assertGreater(soil_part["excluded_rigid_particles"], 0)

        params = composed["parameters"]
        self.assertEqual(params["schema_version"], "1.1")
        self.assertEqual(params["grid"]["kind"], "octree")
        self.assertEqual(params["mpm"]["material"]["E_pa"], 3.5e7)
        self.assertEqual(params["mpm"]["material"]["density_kg_m3"], 1950.0)
        self.assertNotIn("cohesion_pa", params["mpm"]["material"])
        self.assertNotIn("phi_deg", params["mpm"]["material"])
        self.assertEqual(params["mpm"]["material"]["mohr_coulomb"], {"phi_deg": 31.0, "cohesion_pa": 8000.0})
        self.assertEqual(params["fluid"]["material"]["dynamic_viscosity_pa_s"], 1.0e-3)
        self.assertEqual(len(params["rigids"]), 2)
        self.assertEqual(params["rigids"][0]["initial_pose"]["quaternion_wxyz"], [1.0, 0.0, 0.0, 0.0])
        self.assertEqual(params["time"]["end_s"], 0.5)
        self.assertEqual(params["loads"]["gravity_m_s2"], [0.0, 0.0, -9.81])

        preview = composed["input_preview"]
        self.assertIsInstance(preview["cells"], int)
        self.assertIsInstance(preview["particles"], int)
        self.assertGreater(preview["cells"], 0)
        self.assertGreater(preview["particles"], 0)

    def test_diagnose_common_parameter_mistakes_covers_12_plus_aliases_and_attaches_on_invalid(self) -> None:
        bad_case = {
            "schema_version": "1.1",
            "solid": {"material": {"youngs_modulus": 2e7, "poissons_ratio": 0.3, "density": 1800}},
            "mpm": {"material": {"model": "mohr_coulomb", "friction_angle": 30.0, "cohesion": 0.0}},
            "water": {"material": {"density": 1000, "viscosity": 1e-3}},
            "contact": {"bodies": []},
            "solver": {"total_time": 1.0, "dt": 0.001},
            "grid": {"nx": 10, "Lx": 1.0, "dx": 0.1, "origin": [0, 0, 0]},
            "fluid": {"material": {"density": 1000, "viscosity": 1e-3, "bulk_modulus": 2e7}, "initial": {"box": [0, 0, 0, 1, 1, 1]}},
            "rigids": [
                {
                    "name": "r1",
                    "file": "r.npz",
                    "rotation_quat_wxyz": [1, 0, 0, 0],
                    "motion": {"kind": "free_6dof", "inertia_diag_kg_m2": [0.1, 0.1, 0.1]},
                }
            ],
            "loads": {"gravity": [0, 0, -9.81], "geostatic": {"enabled": True, "rebalance_steps": 200}},
            "time": {"total_time": 2.0, "dt": 0.002},
            "boundary": {"outlet_planes": ["x_max"], "fixed_planes": ["z_min"], "inlet_planes": ["x_min"]},
        }
        corrections = integration_tools.diagnose_common_parameter_mistakes(bad_case)
        by_wrong = {c["wrong_path"]: c["canonical_path"] for c in corrections}
        expected_pairs = {
            "solid": "mpm",
            "water": "fluid",
            "contact": "rigids",
            "solver": "time",
            "grid.Lx": "grid.lengths_m",
            "grid.nx": "grid.cells",
            "grid.dx": "grid.cells",
            "mpm.material.friction_angle": "mpm.material.mohr_coulomb.phi_deg",
            "mpm.material.cohesion": "mpm.material.mohr_coulomb.cohesion_pa",
            "fluid.material.viscosity": "fluid.material.dynamic_viscosity_pa_s",
            "rigids[0].name": "rigids[0].id",
            "rigids[0].file": "rigids[0].mesh",
            "rigids[0].rotation_quat_wxyz": "rigids[0].initial_pose",
            "rigids[0].motion.kind": "rigids[0].motion.kind",
            "rigids[0].motion.inertia_diag_kg_m2": "rigids[0].motion.inertia_kg_m2",
            "loads.gravity": "loads.gravity_m_s2",
            "loads.geostatic.enabled": "loads.geostatic.enable",
            "loads.geostatic.rebalance_steps": "loads.geostatic.rebalance_time",
            "time.total_time": "time.end_s",
            "time.dt": "time.initial_dt_s",
            "boundary.outlet_planes": "boundary.outlets",
            "boundary.fixed_planes": "boundary.walls",
        }
        for wrong_k, canon_k in expected_pairs.items():
            self.assertEqual(by_wrong.get(wrong_k), canon_k, f"Missing or wrong mapping for {wrong_k}: {by_wrong}")

        schema_doc = _load_unified_case_schema()
        client = _UnifiedValidationClient(schema_doc)
        integration_tools._save(self.root, {"workspace_id": client.workspace_id})
        with patch.object(integration_tools, "_client", side_effect=lambda root: (client, integration_tools._load(root))):
            res = integration_tools.invoke(self.root, "validate_solver_input", {"parameters": bad_case})
        self.assertFalse(res["ok"])
        self.assertTrue(len(res.get("field_corrections") or []) >= 12)

    def test_get_solver_profile_starter_templates_and_preprocessing_http_profile(self) -> None:
        schema_doc = _load_unified_case_schema()
        client = _UnifiedValidationClient(schema_doc)
        integration_tools._save(self.root, {"workspace_id": client.workspace_id})
        with patch.object(integration_tools, "_client", side_effect=lambda root: (client, integration_tools._load(root))):
            default_prof = integration_tools.invoke(self.root, "get_solver_profile", {})
            coupled_prof = integration_tools.invoke(self.root, "get_solver_profile", {"section": "coupled"})

        self.assertIn("starter_templates", default_prof)
        self.assertIn("coupled_fsi_octree", default_prof["starter_templates"])
        self.assertLess(len(json.dumps(default_prof, ensure_ascii=False).encode("utf-8")), 35000)
        self.assertIn("starter_templates", coupled_prof)

        # Verify compute-service adapters.json & /solver/v1/profile in preprocessing_only mode
        fe_root = Path(__file__).resolve().parents[3]
        adapters_manifest = json.loads(
            (fe_root / "services/compute-service/src/tianix_compute/adapters.json").read_text("utf-8")
        )
        self.assertEqual(adapters_manifest["http"][0]["id"], "mpm.unified.implicit")

        rt_root = fe_root / ".local/runtime"
        if (rt_root / "solver-reference/reference-manifest.json").is_file():
            with patch.dict(os.environ, {"PARTICRAFT_EDITION": "preprocessing", "PARTICRAFT_RUNTIME_ROOT": str(rt_root)}, clear=False):
                ref_client = ReferenceClient(self.root)
                ref_slice = ref_client.profile(section="coupled")
                self.assertEqual(ref_slice["section"], "coupled")
                self.assertIn("mpm", ref_slice["coupled_sections"])

                from tianix_compute.server import handler
                from tianix_compute.store import ComputeStore

                secret_key = "test-secret-key-hub020"
                store = ComputeStore(self.root / "compute_store", "http://127.0.0.1:9", secret_key)
                self.addCleanup(store.close)
                srv = ThreadingHTTPServer(
                    ("127.0.0.1", 0),
                    handler(store, secret_key, "http://127.0.0.1:9", secret_key),
                )
                thread = threading.Thread(target=srv.serve_forever, daemon=True)
                thread.start()
                self.addCleanup(srv.shutdown)
                self.addCleanup(srv.server_close)
                port = srv.server_address[1]
                opener = build_opener(ProxyHandler({}))
                req = Request(
                    f"http://127.0.0.1:{port}/solver/v1/profile?section=coupled",
                    headers={"Authorization": f"Bearer {secret_key}"},
                )
                with opener.open(req, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    body = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(body["section"], "coupled")

    def test_input_preview_rigid_initial_pose_quaternion_and_show_preview_asset_reload(self) -> None:
        mesh_npz = self.root / "rigid_asym.npz"
        verts_local = np.array([[2.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 3.0]], dtype=np.float64)
        tris = np.array([[0, 1, 2]], dtype=np.int32)
        np.savez(mesh_npz, vertices=verts_local, triangles=tris)

        schema_doc = _load_unified_case_schema()
        client = _UnifiedValidationClient(schema_doc)
        integration_tools._save(self.root, {"workspace_id": client.workspace_id})

        s = math.sqrt(0.5)  # 90 deg rotation around +Z: (x, y, z) -> (-y, x, z)
        with patch.object(integration_tools, "_client", side_effect=lambda root: (client, integration_tools._load(root))):
            reg = integration_tools.invoke(
                self.root,
                "register_solver_asset",
                {"path": "rigid_asym.npz", "role": "rigid_asym_surface"},
            )
            params = {
                "schema_version": "1.1",
                "grid": {
                    "kind": "octree",
                    "origin_m": [-5.0, -5.0, -1.0],
                    "lengths_m": [10.0, 10.0, 6.0],
                    "cells": [4, 4, 4],
                    "max_level": 1,
                    "refinement": [{"level": 1, "bounds_m": [-2.0, -3.0, 0.0, 4.0, 2.0, 4.0]}],
                },
                "rigids": [
                    {
                        "id": "asym",
                        "mesh": "asset:rigid_asym_surface",
                        "initial_pose": {
                            "translation_m": [1.5, -2.0, 0.5],
                            "quaternion_wxyz": [s, 0.0, 0.0, s],
                        },
                        "motion": {"kind": "fixed"},
                    }
                ],
                "loads": {"gravity_m_s2": [0.0, 0.0, -9.81]},
                "time": {"end_s": 0.1},
            }
            val = integration_tools.invoke(
                self.root,
                "validate_solver_input",
                {"parameters": params, "assets": [reg["document_asset"]]},
            )
            self.assertTrue(val["ok"], val)

            # Check transformed vertices in generated input preview
            manifest_path = self.root / val["input_preview"]["manifest_path"]
            manifest = json.loads(manifest_path.read_text("utf-8"))
            self.assertEqual(len(manifest.get("rigids") or []), 1)
            v_world = np.load(manifest_path.parent / manifest["rigids"][0]["vertices"])
            expected = np.array(
                [
                    [0.0 + 1.5, 2.0 - 2.0, 0.0 + 0.5],
                    [-1.0 + 1.5, 0.0 - 2.0, 0.0 + 0.5],
                    [0.0 + 1.5, 0.0 - 2.0, 3.0 + 0.5],
                ],
                dtype=np.float32,
            )
            np.testing.assert_allclose(v_world, expected, atol=1e-5)

            # Remove local file & cached preview receipt to prove _show_input_preview re-downloads unified `asset:<role>`
            mesh_npz.unlink()
            st = integration_tools._load(self.root)
            st["asset_sources"] = {}
            integration_tools._save(self.root, st)
            integration_tools._preview_receipt(self.root, val["validation_id"]).unlink(missing_ok=True)

            rebuilt = integration_tools._show_input_preview(self.root, {"validation_id": val["validation_id"]}, show=False)
            self.assertTrue(rebuilt["ok"], rebuilt)

    def test_curve_plot_time_s_unified_results_versions_and_workflow_summary(self) -> None:
        cols = {
            "step": np.array([0.0, 1.0, 2.0]),
            "time_s": np.array([0.0, 0.05, 0.10]),
            "fn_n": np.array([0.0, 120.0, 240.0]),
        }
        x_name, x_arr = curve_plot._pick_x(cols, None)
        self.assertEqual(x_name, "time_s")
        np.testing.assert_allclose(x_arr, [0.0, 0.05, 0.10])
        self.assertEqual(curve_plot._display_field_name("fn_n", "zh-CN"), "法向接触力")
        self.assertEqual(curve_plot._display_field_name("time_s", "zh-CN"), "时间")

        # Unified results schema_version compatibility: 1, "1", "1.0", 1.1, "1.1"
        run_dir = self.root / "runs" / "r1"
        (run_dir / "output").mkdir(parents=True)
        np.savez(
            run_dir / "output" / "solid_state.npz",
            time_s=np.asarray(0.0, dtype=np.float64),
            x=np.zeros((1, 3), dtype=np.float32),
            v=np.zeros((1, 3), dtype=np.float32),
            m=np.ones((1,), dtype=np.float32),
            vol=np.ones((1,), dtype=np.float32),
        )
        for ver in (1, "1", "1.0", 1.1, "1.1"):
            (run_dir / "result.json").write_text(
                json.dumps({"solver": "coupled", "schema_version": ver, "files": {"solid_snapshots": ["output/solid_state.npz"]}}),
                encoding="utf-8",
            )
            opened = unified_results.open_run(self.root, "runs/r1/result.json")
            self.assertIsNotNone(opened)
        for bad_ver in (True, 2, "2.0"):
            (run_dir / "result.json").write_text(
                json.dumps({"solver": "coupled", "schema_version": bad_ver, "files": {"solid_snapshots": ["output/solid_state.npz"]}}),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "不是受支持的统一 MPM 运行结果"):
                unified_results.open_run(self.root, "runs/r1/result.json")

        # Unified workflow parameter_summary & parameter_report
        unified_case = {
            "schema_version": "1.1",
            "mpm": {"material": {"model": "linear_elastic", "density_kg_m3": 2100.0, "E_pa": 4.5e7, "nu": 0.28}},
            "fluid": {"material": {"density_kg_m3": 1025.0}},
            "rigids": [{"id": "hull", "mesh": "asset:hull_surf", "initial_pose": {"translation_m": [0, 0, 0.1], "quaternion_wxyz": [1, 0, 0, 0]}, "motion": {"kind": "fixed"}}],
            "loads": {"gravity_m_s2": [0.0, 0.0, -9.81]},
            "time": {"end_s": 2.5, "initial_dt_s": 0.002},
        }
        summary_txt = studio_workflow_tools.parameter_summary({"parameters": unified_case})
        self.assertIn("2.5 s", summary_txt)
        self.assertIn("45000000.0 Pa", summary_txt)
        self.assertIn("1025.0 kg/m³", summary_txt)
        rep = parameter_report.parameter_report(unified_case, [])
        self.assertIn("旋转四元数", rep["table"])

    def test_subprocess_hex_crash_codes_and_zero_deprecated_mcp_terms(self) -> None:
        # 1. precision_cad non-zero crash exit code (Windows 0xC0000005 = -1073741819)
        fake_completed = subprocess.CompletedProcess(
            args=["python"],
            returncode=-1073741819,
            stdout="",
            stderr="OCP native access violation in BRepAlgoAPI_Fuse\n",
        )
        with (
            patch.object(precision_cad, "available", return_value=True),
            patch.object(precision_cad.subprocess, "run", return_value=fake_completed),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                precision_cad.invoke(self.root, "list_precision_cad_documents", {})
        self.assertIn("0xC0000005", str(ctx.exception))
        self.assertIn("BRepAlgoAPI_Fuse", str(ctx.exception))

        # 2. full_results.ensure non-zero crash exit code + -m worker_module invocation
        req_file = self.root / "req.json"
        req_file.write_text(
            json.dumps({
                "python": sys.executable,
                "worker_module": "tianix_solver_mcp.full_result_worker",
                "cache_directory": str(self.root / "cache"),
                "sample": {"id": "s0"},
                "representation": {"artifact": {"artifact_id": "a0", "sha256": "0" * 64}},
            }),
            encoding="utf-8",
        )
        seen_cmds: list[list[str]] = []

        def fake_worker_run(cmd, **kwargs):
            seen_cmds.append(list(cmd))
            return subprocess.CompletedProcess(args=cmd, returncode=-1073741819, stdout="", stderr="VTK reader crashed")

        with patch.object(full_results.subprocess, "run", side_effect=fake_worker_run):
            with self.assertRaises(ValueError) as vctx:
                full_results.ensure(req_file, "water.pressure")
        self.assertIn("-m", seen_cmds[0])
        self.assertIn("tianix_solver_mcp.full_result_worker", seen_cmds[0])
        self.assertIn("0xC0000005", str(vctx.exception))
        self.assertIn("VTK reader crashed", str(vctx.exception))

        # 3. Active independent MCP tools reverse scan: ZERO deprecated terms
        fe_root = Path(__file__).resolve().parents[3]
        cmd = (
            "import os, sys; os.environ['PARTICRAFT_RUNTIME_ROOT']=sys.argv[1]; "
            "sys.path[:0] = sys.argv[2:]; "
            "from tianix_solver_mcp.studio_mcp import main; main()"
        )
        extra_paths = [
            str(fe_root / "packages/solver-mcp/src"),
            str(fe_root / "packages/solver-sdk/src"),
            str(fe_root / "packages/solver-adapter-sdk/src"),
            str(fe_root / "packages/preprocessing/src"),
            str(fe_root / "packages/cad-runtime/src"),
            str(fe_root / "packages/particraft-plot/src"),
        ]
        rt_site = fe_root / ".local/runtime/python/Lib/site-packages"
        if rt_site.is_dir():
            extra_paths.append(str(rt_site))
        rt_root = fe_root / ".local/runtime"
        if not (rt_root / "particraft-distribution.json").is_file():
            rt_root = self.root / "_indep_runtime"
            rt_root.mkdir(parents=True, exist_ok=True)
            (rt_root / "particraft-distribution.json").write_text(
                json.dumps({"included": ["precision_cad"]}), encoding="utf-8"
            )
            lock_src = fe_root / "packaging/windows/mpm-runtime.lock.json"
            if lock_src.is_file():
                (rt_root / "mpm-runtime.lock.json").write_bytes(lock_src.read_bytes())
        proc = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                "-X",
                "utf8",
                "-c",
                cmd,
                str(rt_root),
                *extra_paths,
            ],
            input=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n",
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
            check=True,
        )
        active_tools = json.loads(proc.stdout.splitlines()[0])["result"]["tools"]
        forbidden = (
            "run_native_geometry",
            "particles.npp_cell",
            "contact.bodies",
            "mpm.partitioned.solid-water",
            "prepare_particles",
        )
        for t in active_tools:
            blob = (t.get("description", "") + " " + json.dumps(t.get("inputSchema", {}), ensure_ascii=False)).lower()
            for word in forbidden:
                self.assertNotIn(word.lower(), blob, f"Deprecated term {word!r} leaked in active MCP tool {t['name']}")

    def test_round2_compose_schema_alignment_and_real_solver_facade_validation(self) -> None:
        from jsonschema import Draft202012Validator

        fe_root = Path(__file__).resolve().parents[3]
        public_schema_path = fe_root / "contracts" / "solver_public" / "case.schema.json"
        if not public_schema_path.is_file():
            self.skipTest("contracts/solver_public/case.schema.json is not present")
        public_validator = Draft202012Validator(json.loads(public_schema_path.read_text(encoding="utf-8")))

        class _PublicSchemaFacade:
            def validate_case(self, candidate: dict) -> dict:
                errs = [
                    {"pointer": "/" + "/".join(str(p) for p in e.path), "message": e.message}
                    for e in public_validator.iter_errors(candidate)
                ]
                return {"ok": len(errs) == 0, "status": "valid" if not errs else "invalid", "issues": errs}

        facade = _PublicSchemaFacade()

        # Helper to materialize NPZ v1 particle distributions & watertight box mesh for asset:* refs
        def _write_npz_v1_particles(target: Path, *, density_kg_m3: float) -> Path:
            pos = np.array([[0.15, 0.15, 0.10], [0.25, 0.15, 0.10]], dtype=np.float64)
            ds = np.full((2, 3), 0.05, dtype=np.float64)
            vol = np.full((2,), 1.25e-4, dtype=np.float64)
            mass = vol * float(density_kg_m3)
            pid = np.arange(2, dtype=np.int32)
            np.savez(
                target,
                version=np.int32(1),
                positions=pos,
                domain_sizes=ds,
                mass=mass,
                volume=vol,
                particle_id=pid,
            )
            return target

        def _write_closed_box_mesh(target: Path) -> Path:
            verts = np.array(
                [
                    [0.28, 0.18, 0.05],
                    [0.32, 0.18, 0.05],
                    [0.32, 0.22, 0.05],
                    [0.28, 0.22, 0.05],
                    [0.28, 0.18, 0.45],
                    [0.32, 0.18, 0.45],
                    [0.32, 0.22, 0.45],
                    [0.28, 0.22, 0.45],
                ],
                dtype=np.float64,
            )
            tris = np.array(
                [
                    [0, 2, 1], [0, 3, 2],
                    [4, 5, 6], [4, 6, 7],
                    [0, 1, 5], [0, 5, 4],
                    [2, 3, 7], [2, 7, 6],
                    [1, 2, 6], [1, 6, 5],
                    [3, 0, 4], [3, 4, 7],
                ],
                dtype=np.int32,
            )
            np.savez(target, vertices=verts, triangles=tris)
            return target

        def _resolve_assets_for_real_facade(case_dict: dict, asset_map: dict[str, str]) -> dict:
            resolved = json.loads(json.dumps(case_dict))
            text = json.dumps(resolved)
            for tag, rel_path in asset_map.items():
                text = text.replace(f"asset:{tag}", rel_path.replace("\\", "/"))
            return json.loads(text)

        # 1. [H-R3] Validate ALL UNIFIED_STARTER_TEMPLATES against real SolverFacade().validate_case()
        p_soil = _write_npz_v1_particles(self.root / "tmpl_soil.npz", density_kg_m3=1900.0)
        p_water = _write_npz_v1_particles(self.root / "tmpl_water.npz", density_kg_m3=1000.0)
        p_pile = _write_closed_box_mesh(self.root / "tmpl_pile.npz")
        tmpl_assets = {
            "deformable_soil_particles": str(p_soil),
            "fluid_water_particles": str(p_water),
            "rigid_pile_surface": str(p_pile),
        }
        template_count = 0
        for tmpl_key, tmpl_val in integration_tools.UNIFIED_STARTER_TEMPLATES.items():
            if not isinstance(tmpl_val, dict):
                continue
            template_count += 1
            candidate = _resolve_assets_for_real_facade(tmpl_val, tmpl_assets)
            res = facade.validate_case(candidate)
            self.assertTrue(res.get("ok"), f"Starter template {tmpl_key} failed real SolverFacade: {res}")
            self.assertEqual(res.get("status"), "valid", f"Starter template {tmpl_key} not valid: {res}")
        self.assertGreaterEqual(template_count, 4)

        # Verify solid_geotech_geostatic explicitly uses {"enable": True, "k0": 0.5, "rebalance_time": 0.2}
        geo_tmpl = integration_tools.UNIFIED_STARTER_TEMPLATES["solid_geotech_geostatic"]
        self.assertEqual(
            geo_tmpl["loads"]["geostatic"],
            {"enable": True, "k0": 0.5, "rebalance_time": 0.2},
        )

        # 2. [H-R2] Raw compose_solver_case MCP JSON Schema contract check (additionalProperties: False)
        compose_schema = next(s for n, _d, s in integration_tools.TOOLS if n == "compose_solver_case")
        schema_validator = Draft202012Validator(compose_schema)
        for ppc in (2, [2, 2, 2]):
            valid_payload = {
                "title": "Contract alignment check",
                "grid_mode": "orthogonal",
                "grid_override": {"cells": [6, 6, 6]},
                "particles_per_axis": ppc,
                "parts": [
                    {
                        "name": "sand_layer",
                        "feature_ids": ["sand_layer"],
                        "role": "deformable",
                        "particles_per_axis": ppc,
                        "initial_velocity_m_s": [0.0, 0.0, -0.05],
                        "material": {"model": "mohr_coulomb", "mohr_coulomb": {"phi_deg": 28.0}},
                    }
                ],
                "coupling": {"impermeable": True},
                "loads": {"geostatic": {"enable": True, "k0": 0.5, "rebalance_time": 0.2}},
            }
            self.assertEqual(list(schema_validator.iter_errors(valid_payload)), [])

        # 3. [H-R3] _normalize_solid_material cohesionless sand must default cohesion_pa to 0.0 nested (no 5 kPa pollution)
        dry_sand = integration_tools._normalize_solid_material(
            {"model": "mohr_coulomb", "mohr_coulomb": {"phi_deg": 28.0}}
        )
        self.assertNotIn("cohesion_pa", dry_sand)
        self.assertNotIn("phi_deg", dry_sand)
        self.assertEqual(dry_sand["mohr_coulomb"], {"phi_deg": 28.0, "cohesion_pa": 0.0})

        # 4. [H-R2 & H-R3] End-to-end compose_solver_case outputs validated by REAL SolverFacade().validate_case()
        self.assertTrue(precision_cad.available(), "OCP precision CAD must be available in test PYTHONPATH")
        created = precision_cad.invoke(
            self.root,
            "create_precision_cad_model",
            {
                "features": [
                    {"id": "sand_box", "kind": "box", "width_mm": 400.0, "depth_mm": 200.0, "height_mm": 200.0, "origin_mm": [0.0, 0.0, 0.0]},
                    {"id": "water_box", "kind": "box", "width_mm": 400.0, "depth_mm": 200.0, "height_mm": 120.0, "origin_mm": [0.0, 0.0, 0.0]},
                    {"id": "gate_wall", "kind": "box", "width_mm": 40.0, "depth_mm": 160.0, "height_mm": 220.0, "origin_mm": [180.0, 20.0, 10.0]},
                ]
            },
        )
        self.assertTrue(created["ok"], created)

        schema_doc = _load_unified_case_schema()
        client = _UnifiedValidationClient(schema_doc)
        integration_tools._save(self.root, {"workspace_id": client.workspace_id})

        with patch.object(integration_tools, "_client", side_effect=lambda root: (client, integration_tools._load(root))):
            # Missing both `name` and `id` must raise a clear ValueError
            with self.assertRaisesRegex(ValueError, "name"):
                integration_tools.invoke(
                    self.root,
                    "compose_solver_case",
                    {"parts": [{"feature_ids": ["sand_box"], "role": "deformable"}]},
                )

            def _compose_and_verify_with_real_solver(label: str, compose_args: dict) -> dict:
                out = integration_tools.invoke(self.root, "compose_solver_case", compose_args)
                self.assertFalse((self.root / ".particraft/precision-cad/view-request.json").exists())
                self.assertTrue(out["ok"], f"{label} MCP compose failed: {out}")
                asset_map = {
                    p["role_tag"]: str(self.root / p["asset_path"])
                    for p in out["prepared_parts"]
                    if p.get("asset_path")
                }
                real_params = _resolve_assets_for_real_facade(out["parameters"], asset_map)
                real_val = facade.validate_case(real_params)
                self.assertTrue(real_val.get("ok"), f"{label} failed real SolverFacade.validate_case: {real_val}\nparams={real_params}")
                self.assertEqual(real_val.get("status"), "valid", f"{label} status != valid: {real_val}")
                return out["parameters"]

            # Scenario A: Two-phase geostatic equilibrium (also exercising legacy `enabled`/`rebalance_steps` auto-normalization)
            p_geostatic = _compose_and_verify_with_real_solver(
                "two_phase_geostatic",
                {
                    "title": "Two-phase geostatic equilibrium",
                    "particles_per_axis": 2,
                    "parts": [
                        {
                            "name": "sand_layer",
                            "feature_ids": ["sand_box"],
                            "role": "deformable",
                            "material": {"model": "mohr_coulomb", "mohr_coulomb": {"phi_deg": 30.0, "cohesion_pa": 5000.0}},
                        },
                        {
                            "name": "phreatic_water",
                            "feature_ids": ["water_box"],
                            "role": "fluid",
                        },
                    ],
                    "loads": {"geostatic": {"enabled": True, "k0": 0.5, "rebalance_steps": 200}},
                    "time": {"end_s": 0.5, "initial_dt_s": 1.0e-3},
                },
            )
            self.assertEqual(p_geostatic["loads"]["geostatic"]["enable"], True)
            self.assertNotIn("enabled", p_geostatic["loads"]["geostatic"])
            self.assertNotIn("rebalance_steps", p_geostatic["loads"]["geostatic"])
            self.assertAlmostEqual(p_geostatic["loads"]["geostatic"]["rebalance_time"], 0.2)

            # Scenario B: `grid_mode="orthogonal"` + `grid_override` + `particles_per_axis=[2, 2, 2]` + cohesionless dry sand + initial_velocity_m_s
            p_ortho_dry = _compose_and_verify_with_real_solver(
                "orthogonal_cohesionless_dry_sand",
                {
                    "title": "Orthogonal dry sand",
                    "grid_mode": "orthogonal",
                    "grid_override": {"cells": [8, 4, 4]},
                    "particles_per_axis": [2, 2, 2],
                    "parts": [
                        {
                            "name": "dry_sand",
                            "feature_ids": ["sand_box"],
                            "role": "deformable",
                            "particles_per_axis": [2, 2, 2],
                            "initial_velocity_m_s": [0.0, 0.0, -0.01],
                            "material": {"model": "mohr_coulomb", "mohr_coulomb": {"phi_deg": 28.0}},
                        }
                    ],
                    "loads": {"geostatic": {"enable": True, "k0": 0.5}},
                },
            )
            self.assertEqual(p_ortho_dry["grid"]["kind"], "orthogonal")
            self.assertIn("axes_m", p_ortho_dry["grid"])
            self.assertEqual(set(p_ortho_dry["grid"].keys()), {"kind", "axes_m"})
            self.assertEqual(len(p_ortho_dry["grid"]["axes_m"]["x"]), 9)
            self.assertEqual(p_ortho_dry["mpm"]["initial"]["npp_cell"], [2, 2, 2])
            self.assertEqual(p_ortho_dry["mpm"]["initial"]["velocity_m_s"], [0.0, 0.0, -0.01])
            self.assertEqual(p_ortho_dry["mpm"]["material"]["mohr_coulomb"]["cohesion_pa"], 0.0)
            self.assertNotIn("cohesion_pa", p_ortho_dry["mpm"]["material"])

            # Scenario C: `coupling={"impermeable": True}` FSI (must NOT inject default porosity / permeability_m2)
            p_impermeable = _compose_and_verify_with_real_solver(
                "impermeable_coupled_fsi",
                {
                    "title": "Impermeable FSI",
                    "spacing_mm": 40.0,
                    "parts": [
                        {
                            "name": "gate",
                            "feature_ids": ["gate_wall"],
                            "role": "rigid",
                            "initial_velocity_m_s": [0.0, 0.0, 0.02],
                        },
                        {
                            "name": "rubber_seal",
                            "feature_ids": ["sand_box"],
                            "role": "deformable",
                            "material": {"model": "linear_elastic", "E_pa": 5.0e7, "nu": 0.4},
                        },
                        {
                            "name": "reservoir",
                            "feature_ids": ["water_box"],
                            "role": "fluid",
                        },
                    ],
                    "coupling": {"impermeable": True},
                },
            )
            self.assertIs(p_impermeable["coupling"]["impermeable"], True)
            self.assertNotIn("porosity", p_impermeable["coupling"])
            self.assertNotIn("permeability_m2", p_impermeable["coupling"])

            # Scenario D: `rigid.motion.kind = "free_6dof"` + `inertia_diag_kg_m2` normalized to `"dynamic"` + `"inertia_kg_m2"`
            p_free6dof = _compose_and_verify_with_real_solver(
                "rigid_free_6dof_normalization",
                {
                    "title": "Free 6DOF dynamic rigid normalization",
                    "spacing_mm": 40.0,
                    "parts": [
                        {
                            "name": "floating_block",
                            "feature_ids": ["gate_wall"],
                            "role": "rigid",
                            "motion": {
                                "kind": "free_6dof",
                                "mass_kg": 18.0,
                                "inertia_diag_kg_m2": [0.12, 0.15, 0.09],
                            },
                        },
                        {
                            "name": "reservoir",
                            "feature_ids": ["water_box"],
                            "role": "fluid",
                        },
                    ],
                },
            )
            self.assertEqual(p_free6dof["rigids"][0]["motion"]["kind"], "dynamic")
            self.assertEqual(p_free6dof["rigids"][0]["motion"]["inertia_kg_m2"], [0.12, 0.15, 0.09])
            self.assertNotIn("inertia_diag_kg_m2", p_free6dof["rigids"][0]["motion"])

    def test_wp3_explicit_octree_schema_extensions_and_three_foolproofing_warnings(self) -> None:
        from jsonschema import Draft202012Validator

        schema_doc = _load_unified_case_schema()
        validator = Draft202012Validator(schema_doc)
        rich_case = {
            "schema_version": "1.1",
            "grid": {
                "kind": "octree",
                "origin_m": [0.0, 0.0, 0.0],
                "lengths_m": [4.0, 2.0, 4.0],
                "cells": [8, 4, 8],
                "max_level": 2,
                "refinement": [
                    {"level": 2, "sphere": {"center_m": [1.0, 1.0, 1.0], "radius_m": 0.3}},
                    {"level": 2, "elevation_band": {"z_m": 1.5, "half_thickness_m": 0.15, "xy_bounds_m": [0.0, 0.0, 2.0, 2.0]}},
                    {"level": 1, "slab": {"axis": "x", "min_m": 3.0, "max_m": 3.8}},
                    {"level": 2, "cylinder": {"center_xy_m": [2.0, 1.0], "z_min_m": 0.0, "z_max_m": 1.2, "radius_m": 0.25}},
                    {"level": 2, "cylinder": {"center_a_m": [0.5, 0.5, 0.5], "center_b_m": [1.5, 1.5, 1.5], "radius_m": 0.2}},
                ],
                "adapt": {
                    "mode": "explicit",
                    "every_steps": 5,
                    "keep_fixed_regions": True,
                    "split_max_generations": 2,
                    "contact_zones": [
                        {
                            "rigids": ["pile"],
                            "near_media_only": True,
                            "media_clearance_m": 0.2,
                            "exclude_fixed_boxes": True,
                            "active_bounds_m": [0.0, 0.0, 0.0, 4.0, 2.0, 3.0],
                            "bands": [{"level": 2, "distance_m": 0.15}],
                        }
                    ],
                    "rigid_surfaces": [{"rigid": "*", "level": 1, "distance_m": 0.25}],
                    "rigid_tip": {
                        "rigid": "pile",
                        "initial_point_m": [2.0, 1.0, 2.5],
                        "bands": [{"level": 2, "distance_m": 0.2}],
                        "point_frame": "body_local",
                        "active_bounds_m": [0.0, 0.0, 0.0, 4.0, 2.0, 3.5],
                    },
                    "liquid_surface": {
                        "level": 2,
                        "steep_level": 2,
                        "min_speed_m_s": 0.0,
                        "release_speed_m_s": 0.0,
                        "bootstrap_t0": True,
                    },
                    "speed_m_s": 0.5,
                    "speed_level": 2,
                    "speed_bounds_m": [0.0, 0.0, 0.0, 4.0, 2.0, 3.0],
                    "wall_layers": 1,
                    "wall_level": 1,
                    "wall_planes": ["z_min"],
                    "solid_particles": {
                        "level": 2,
                        "min_plastic_strain": 0.02,
                        "bounds_m": [0.0, 0.0, 0.0, 4.0, 2.0, 1.5],
                    },
                },
            },
            "mpm": {
                "material": {"model": "mohr_coulomb", "density_kg_m3": 2650.0, "E_pa": 3.0e7, "nu": 0.3},
                "initial": {"kind": "box", "bounds_m": [0.0, 0.0, 0.0, 4.0, 2.0, 1.0], "npp_cell": [2, 2, 2]},
            },
            "fluid": {
                "material": {"density_kg_m3": 1000.0, "dynamic_viscosity_pa_s": 1.0e-3, "bulk_modulus_pa": 2.0e7},
                "initial": {"kind": "box", "bounds_m": [0.0, 0.0, 0.0, 4.0, 2.0, 1.5], "npp_cell": [2, 2, 2]},
            },
            "coupling": {"porosity": 0.40},
            "rigids": [
                {
                    "id": "pile",
                    "mesh": "asset:rigid_pile_surface",
                    "motion": {"kind": "fixed"},
                }
            ],
            "loads": {"gravity_m_s2": [0.0, 0.0, -9.81]},
            "time": {"end_s": 0.1},
        }
        errs = list(validator.iter_errors(rich_case))
        self.assertEqual(errs, [], f"Schema rejected valid WP-3 explicit octree case: {errs}")

        advisories = integration_tools.evaluate_modeling_guardrails(rich_case)
        codes = {a["code"] for a in advisories}
        self.assertIn("OCTREE_UNBOUNDED_SURFACE_RISK", codes)
        self.assertIn("COUPLED_DRY_DENSITY_SANITY", codes)
        self.assertNotIn("RIGID_EXCESSIVE_AIR_CLEARANCE", codes)

        # Verify warnings are also surfaced on validate_solver_input
        client = _UnifiedValidationClient(schema_doc)
        integration_tools._save(self.root, {"workspace_id": client.workspace_id})
        with patch.object(integration_tools, "_client", side_effect=lambda root: (client, integration_tools._load(root))):
            val = integration_tools.invoke(self.root, "validate_solver_input", {"parameters": rich_case})
        self.assertTrue(val["ok"], val)
        val_warn_codes = {w["code"] for w in val.get("warnings") or []}
        self.assertIn("OCTREE_UNBOUNDED_SURFACE_RISK", val_warn_codes)
        self.assertIn("COUPLED_DRY_DENSITY_SANITY", val_warn_codes)
        self.assertNotIn("RIGID_EXCESSIVE_AIR_CLEARANCE", val_warn_codes)


if __name__ == "__main__":
    unittest.main()
