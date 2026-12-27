"""HUB-073 WP-3 pure-CPU regression tests:
1. Open-host public SDK (contracts/solver_public) zero-internal-import verification,
   read_compact_frame (udf_history, udf_history_names, as_pcbf=True) & read_octree_leaves.
2. MCP compose_solver_case & validate_solver_input automatic UDF .py asset binding
   (asset:<role> + workspace relative/absolute .py), security traversal & multi-file
   relative/sibling import rejection, SHA-256 deduplication, and REST POST
   /solver/v1/udf-selftests integration (200 pass, 200 fail, 422 error, 404 degrade).
3. prepared_input.py & contracts/solver_public/case.schema.json alignment: reject
   illegal top-level 'udf' key, accept all 5 Tier-2 custom/controller mount points
   and Tier-1 expressions.
"""
from __future__ import annotations

import ast
import copy
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib
import importlib.abc
import importlib.util
import json
from pathlib import Path
import struct
import sys
import threading

from jsonschema import Draft202012Validator
import numpy as np
import pytest

from tianix_solver_mcp import integration_tools as tools
from tianix_solver_mcp import precision_cad, prepared_input
from tianix_solver_sdk.integration import SolverIntegrationClient, SolverIntegrationError


STUDIO_ROOT = Path(__file__).resolve().parents[3]
PUBLIC_CONTRACTS = STUDIO_ROOT / "contracts" / "solver_public"
EXAMPLE_DIR = STUDIO_ROOT / "examples" / "udf-constitutive-and-postprocess"
FORBIDDEN_INTERNAL_MODULES = frozenset(
    {"agent_interface", "coupled_solver", "mpmgpu", "mpm", "simhub", "_core_rt"}
)


class _ClosedSolverImportBlocker(importlib.abc.MetaPathFinder):
    """Simulate a pure open-source host where closed solver modules do not exist."""

    def find_spec(self, fullname, path, target=None):
        top = fullname.split(".", 1)[0]
        if top in FORBIDDEN_INTERNAL_MODULES:
            raise ModuleNotFoundError(f"Blocked closed solver module in open-host test: {fullname}")
        return None


def _sample_valid_udf_source(plugin_id: str = "my_constitutive") -> str:
    return (
        "from unified_mpm_sdk import ConstitutiveOutput, ConstitutivePlugin, isotropic_elastic_mandel\n"
        f"class DemoLaw(ConstitutivePlugin):\n"
        f"    plugin_id = {plugin_id!r}\n"
        "    def evaluate(self, ctx):\n"
        "        C = isotropic_elastic_mandel(ctx.E_pa, ctx.nu, xp=ctx.xp)\n"
        "        return ConstitutiveOutput(stress=ctx.stress_rot, tangent_6x6=C)\n"
        "PLUGINS = (DemoLaw(),)\n"
    )


def _make_full_tier1_tier2_case(udf_file_ref: str = "asset:udf_law") -> dict:
    return {
        "schema_version": "1.1",
        "solver": "coupled",
        "name": "hub073_all_five_udf_mounts",
        "grid": {
            "kind": "octree",
            "origin_m": [0.0, 0.0, 0.0],
            "lengths_m": [1.0, 1.0, 1.0],
            "cells": [4, 4, 4],
            "max_level": 1,
            "refinement": [{"level": 1, "bounds_m": [0.0, 0.0, 0.0, 1.0, 1.0, 0.6]}],
        },
        "loads": {
            "gravity_m_s2": [0.0, 0.0, -9.81],
        },
        "time": {
            "end_s": 0.1,
            "initial_dt_s": 1.0e-3,
        },
        "mpm": {
            "material": {
                "model": "custom",
                "density_kg_m3": 1900.0,
                "E_pa": 2.0e7,
                "nu": 0.3,
                "custom": {
                    "plugin_id": "soil_udf",
                    "file": udf_file_ref,
                    "parameters": {"damage_threshold": 0.02},
                },
            },
            "regions": [
                {
                    "name": "layer_a",
                    "kind": "box",
                    "bounds_m": [0.0, 0.0, 0.0, 1.0, 1.0, 0.5],
                    "npp_cell": [2, 2, 2],
                    "material": {
                        "model": "custom",
                        "density_kg_m3": 2000.0,
                        "E_pa": 2.5e7,
                        "nu": 0.3,
                        "custom": {
                            "id": "region_udf",
                            "file": udf_file_ref,
                            "parameters": {"k": 1.5},
                        },
                    },
                }
            ],
        },
        "fluid": {
            "material": {
                "model": "custom",
                "density_kg_m3": 1000.0,
                "dynamic_viscosity_pa_s": {"expr": "1e-3 * (1.0 + 0.1 * t)"},
                "custom": {
                    "plugin_id": "mud_rheology",
                    "file": udf_file_ref,
                    "parameters": {"tau_y": 50.0},
                },
            },
            "initial": {
                "kind": "box",
                "bounds_m": [0.0, 0.0, 0.5, 1.0, 1.0, 0.9],
                "npp_cell": [2, 2, 2],
            },
        },
        "coupling": {
            "permeability_m2": {"expr": "1e-10 * (1.0 + 0.2 * t)"},
            "custom": {
                "plugin_id": "drag_udf",
                "file": udf_file_ref,
                "parameters": {"c_drag": 1.2},
            },
        },
        "rigids": [
            {
                "id": "pile",
                "mesh": "asset:rigid_pile_surface",
                "motion": {
                    "kind": "controller",
                    "mass_kg": 5.0,
                    "controller": {
                        "plugin_id": "pile_ctrl",
                        "file": udf_file_ref,
                        "parameters": {"kp": 100.0},
                    },
                },
            }
        ],
    }


def test_public_sdk_zero_internal_imports_and_compact_frame_octree_readers(tmp_path: Path, monkeypatch):
    # 1. Static AST audit on public SDK mirror
    for pkg in ("unified_mpm_sdk", "particraft_udf_sdk"):
        init_py = PUBLIC_CONTRACTS / pkg / "__init__.py"
        assert init_py.is_file()
        tree = ast.parse(init_py.read_text(encoding="utf-8-sig"), filename=str(init_py))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".", 1)[0] not in FORBIDDEN_INTERNAL_MODULES
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                assert node.module.split(".", 1)[0] not in FORBIDDEN_INTERNAL_MODULES

    # 2. Import strictly from contracts/solver_public with closed solver modules blocked
    #    (keep dont_write_bytecode=True so contracts/solver_public stays zero-.pyc clean)
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    blocker = _ClosedSolverImportBlocker()
    monkeypatch.setattr(sys, "meta_path", [blocker, *sys.meta_path])
    for mod_name in list(sys.modules):
        top = mod_name.split(".", 1)[0]
        if top in FORBIDDEN_INTERNAL_MODULES or top in ("unified_mpm_sdk", "particraft_udf_sdk"):
            monkeypatch.delitem(sys.modules, mod_name, raising=False)
    monkeypatch.syspath_prepend(str(PUBLIC_CONTRACTS))

    unified_mpm_sdk = importlib.import_module("unified_mpm_sdk")
    particraft_udf_sdk = importlib.import_module("particraft_udf_sdk")

    assert Path(unified_mpm_sdk.__file__).resolve().is_relative_to(PUBLIC_CONTRACTS.resolve())
    assert particraft_udf_sdk.SDK_VERSION == unified_mpm_sdk.SDK_VERSION == "2.0.0"
    assert particraft_udf_sdk.ConstitutivePlugin is unified_mpm_sdk.ConstitutivePlugin
    assert particraft_udf_sdk.read_compact_frame is unified_mpm_sdk.read_compact_frame
    assert particraft_udf_sdk.read_octree_leaves is unified_mpm_sdk.read_octree_leaves

    # 3. Synthesize a snapshot with udf_history, udf_history_names & octree leaves
    run_dir = tmp_path / "run_demo"
    snap_dir = run_dir / "output" / "snapshots" / "step-000008"
    snap_dir.mkdir(parents=True)
    coords = np.array([[0.1, 0.2, 0.3], [0.4, 0.5, 0.6], [0.7, 0.8, 0.9]], dtype=np.float32)
    vel = np.array([[1.0, 0.0, -0.5], [0.0, 2.0, 0.0], [-1.0, 0.5, 0.25]], dtype=np.float32)
    hist = np.array([[0.1, 0.01], [0.25, 0.03], [0.5, 0.08]], dtype=np.float32)
    hist_names = np.array(["damage", "eq_strain"], dtype="<U64")
    leaf_lower = np.array([[0.0, 0.0, 0.0], [0.5, 0.0, 0.0], [0.5, 0.5, 0.5]], dtype=np.float32)
    leaf_size = np.array([[0.5, 0.5, 0.5], [0.25, 0.25, 0.25], [0.25, 0.25, 0.25]], dtype=np.float32)
    leaf_level = np.array([0, 1, 1], dtype=np.uint8)

    np.savez_compressed(
        snap_dir / "solid_state.npz",
        coordinates=coords,
        velocity=vel,
        udf_history=hist,
        udf_history_names=hist_names,
        octree_leaf_lower_m=leaf_lower,
        octree_leaf_size_m=leaf_size,
        octree_leaf_level=leaf_level,
        time_s=np.asarray(0.04, dtype=np.float64),
    )

    frame = unified_mpm_sdk.read_compact_frame(
        run_dir,
        step_or_index=8,
        phase="solid",
        fields=("velocity", "udf_history", "udf_history_names"),
    )
    assert frame["step"] == 8
    assert frame["time_s"] == pytest.approx(0.04)
    assert frame["count"] == 3
    assert frame["udf_history_names"] == ["damage", "eq_strain"]
    assert list(frame["fields"]["udf_history_names"]) == ["damage", "eq_strain"]
    np.testing.assert_allclose(frame["positions"], coords)
    np.testing.assert_allclose(frame["fields"]["velocity"], vel)
    np.testing.assert_allclose(frame["fields"]["udf_history"], hist)

    pcbf_raw = unified_mpm_sdk.read_compact_frame(
        run_dir,
        step_or_index=8,
        phase="solid",
        fields=("udf_history",),
        as_pcbf=True,
    )
    assert isinstance(pcbf_raw, (bytes, bytearray))
    magic, version, _flags, hdr_len = struct.unpack_from("<4sHHI", pcbf_raw, 0)
    assert magic == b"PCBF" and version == 1
    hdr = json.loads(pcbf_raw[12 : 12 + hdr_len].decode("utf-8"))
    assert hdr["udf_history_names"] == ["damage", "eq_strain"]
    buf_map = {b["name"]: b for b in hdr["buffers"]}
    assert "positions" in buf_map and "udf_history" in buf_map
    assert buf_map["udf_history"]["components"] == ["damage", "eq_strain"]
    assert (12 + hdr_len) % 16 == 0
    payload_offset = 12 + hdr_len
    hist_buf = buf_map["udf_history"]
    hist_start = payload_offset + hist_buf["offset"]
    hist_decoded = np.frombuffer(
        pcbf_raw[hist_start : hist_start + hist_buf["nbytes"]], dtype="<f4"
    ).reshape(tuple(hist_buf["shape"]))
    np.testing.assert_allclose(hist_decoded, hist)

    leaves = unified_mpm_sdk.read_octree_leaves(run_dir, step_or_index=8)
    assert leaves["leaf_count"] == 3
    assert leaves["max_level"] == 1
    np.testing.assert_allclose(leaves["leaf_lower_m"], leaf_lower)
    np.testing.assert_allclose(leaves["leaf_size_m"], leaf_size)
    np.testing.assert_array_equal(leaves["leaf_level"], leaf_level)

    leaves_pcbf = unified_mpm_sdk.read_octree_leaves(run_dir, step_or_index=8, as_pcbf=True)
    l_magic, l_ver, _l_flags, l_hdr_len = struct.unpack_from("<4sHHI", leaves_pcbf, 0)
    assert l_magic == b"PCBF" and l_ver == 1
    l_hdr = json.loads(leaves_pcbf[12 : 12 + l_hdr_len].decode("utf-8"))
    assert l_hdr["leaf_count"] == 3 and l_hdr["max_level"] == 1

    # 4. Verify the bundled example UDF & postprocess script execute cleanly on CPU
    example_udf_path = EXAMPLE_DIR / "damage_elastic_udf.py"
    example_post_path = EXAMPLE_DIR / "postprocess_udf_frame.py"
    assert example_udf_path.is_file() and example_post_path.is_file()
    spec_udf = importlib.util.spec_from_file_location("_hub073_example_udf", example_udf_path)
    mod_udf = importlib.util.module_from_spec(spec_udf)
    spec_udf.loader.exec_module(mod_udf)
    plugin = mod_udf.PLUGINS[0]
    ctx = unified_mpm_sdk.ConstitutiveContext(
        d_strain=np.zeros((4, 6), dtype=np.float64),
        rotation=np.broadcast_to(np.eye(3), (4, 3, 3)).copy(),
        stress_rot=np.zeros((4, 6), dtype=np.float64),
        stress_n=np.zeros((4, 6), dtype=np.float64),
        grad=np.zeros((4, 3, 3), dtype=np.float64),
        F_n=np.broadcast_to(np.eye(3), (4, 3, 3)).copy(),
        F_trial=np.broadcast_to(np.eye(3), (4, 3, 3)).copy(),
        history_n=np.zeros((4, 2), dtype=np.float64),
        dt_s=1e-3,
        E_pa=2e7,
        nu=0.3,
        bulk_pa=2e7 / (3 * (1 - 0.6)),
        shear_pa=2e7 / (2 * 1.3),
        params=plugin.validate_parameters({}),
        xp=np,
    )
    out = plugin.evaluate(ctx)
    assert out.stress.shape == (4, 6) and out.tangent_6x6.shape == (4, 6, 6) and out.history.shape == (4, 2)

    spec_post = importlib.util.spec_from_file_location("_hub073_example_post", example_post_path)
    mod_post = importlib.util.module_from_spec(spec_post)
    spec_post.loader.exec_module(mod_post)
    post_summary = mod_post.inspect_run_output(run_dir, step=8)
    assert post_summary["particle_count"] == 3
    assert post_summary["udf_history_names"] == ["damage", "eq_strain"]
    assert post_summary["octree_leaf_count"] == 3


class _FakeSolverRestServer:
    """Real loopback HTTP server emulating /solver/v1 endpoints including /udf-selftests."""

    def __init__(self, *, selftest_mode: str = "pass"):
        self.selftest_mode = selftest_mode
        self.uploads: list[dict] = []
        self.validations: list[dict] = []
        self.selftests: list[tuple[str, dict]] = []
        self.artifacts: dict[str, dict] = {}
        self.raw_schema = json.dumps(prepared_input.UNIFIED_CASE_PREPARATION_SCHEMA).encode("utf-8")
        self.schema_sha = hashlib.sha256(self.raw_schema).hexdigest()
        self.descriptor = {
            "solver": {"id": "mpm.unified.implicit", "version": "1.0.0", "build": "hub073-test"},
            "revision": "a" * 64,
            "input_profiles": [
                {
                    "id": "mpm.unified.case",
                    "version": "1.0.0",
                    "schema": {"artifact_id": "schema-unified", "sha256": self.schema_sha},
                    "parameter_catalog": {"artifact_id": "schema-unified", "sha256": self.schema_sha},
                }
            ],
        }
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                pass

            def _reply(self, payload: dict | bytes, status: int = 200, content_type: str = "application/json"):
                body = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == "/solver/v1/protocol":
                    return self._reply({"protocol_version": "1.0.0"})
                if self.path == "/solver/v1/solvers":
                    return self._reply({"solvers": [outer.descriptor]})
                if self.path == "/solver/v1/artifacts/schema-unified/content":
                    return self._reply(outer.raw_schema, content_type="application/octet-stream")
                return self._reply({"error": {"code": "NOT_FOUND", "message": "Not found"}}, status=404)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length else b""
                ws_hdr = self.headers.get("X-Workspace-Id", "")
                if self.path == "/solver/v1/workspaces":
                    return self._reply({"workspace_id": "ws-hub073"})
                if self.path == "/solver/v1/artifacts":
                    sha = hashlib.sha256(raw).hexdigest()
                    aid = f"art-{len(outer.uploads) + 1:03d}"
                    rec = {
                        "artifact_id": aid,
                        "sha256": sha,
                        "size_bytes": len(raw),
                        "role": self.headers.get("X-Artifact-Role", "input"),
                        "display_name": self.headers.get("X-Artifact-Name", "asset.bin"),
                    }
                    outer.uploads.append(rec)
                    outer.artifacts[aid] = rec
                    return self._reply(rec)
                if self.path == "/solver/v1/validations":
                    body = json.loads(raw.decode("utf-8"))
                    outer.validations.append(body)
                    doc = body.get("document") or {}
                    bound_roles = {a["role"] for a in doc.get("assets") or [] if isinstance(a, dict) and a.get("role")}
                    # Enforce asset:<role> binding on both file & target just like real Service._prepare_case_dir
                    for ptr, spec in tools._iter_udf_mount_specs(doc.get("parameters")):
                        for ref_key in ("file", "target"):
                            f_ref = spec.get(ref_key)
                            if isinstance(f_ref, str) and f_ref.strip():
                                if not f_ref.startswith("asset:") or f_ref[6:] not in bound_roles:
                                    return self._reply(
                                        {
                                            "validation_id": "val-unbound",
                                            "status": "invalid",
                                            "issues": [
                                                {
                                                    "code": "UNBOUND_ASSET",
                                                    "pointer": f"/document/parameters{ptr}/{ref_key}",
                                                    "message": f"Unbound UDF reference {f_ref!r}",
                                                }
                                            ],
                                        }
                                    )
                    return self._reply(
                        {
                            "validation_id": f"val-{len(outer.validations)}",
                            "status": "valid",
                            "solver": body["solver"],
                            "profile": body["profile"],
                            "operation_id": body["operation_id"],
                            "issues": [],
                        }
                    )
                if self.path == "/solver/v1/udf-selftests":
                    body = json.loads(raw.decode("utf-8"))
                    outer.selftests.append((ws_hdr, body))
                    if outer.selftest_mode == "404":
                        return self._reply({"error": {"code": "NOT_FOUND", "message": "route absent"}}, status=404)
                    if outer.selftest_mode == "422":
                        return self._reply(
                            {
                                "error": {
                                    "code": "UNBOUND_ASSET",
                                    "message": "UDF asset missing in selftest.",
                                    "details": {"pointer": "/mpm/material/custom/file"},
                                }
                            },
                            status=422,
                        )
                    if outer.selftest_mode == "fail":
                        return self._reply(
                            {
                                "ok": False,
                                "status": "failed",
                                "plugin_count": 1,
                                "passed_count": 0,
                                "results": [{"ok": False, "plugin_id": "my_constitutive", "checks": []}],
                                "issues": [
                                    {
                                        "code": "UDF_TANGENT_MISMATCH",
                                        "pointer": "/mpm/material/custom",
                                        "message": "Algorithmic tangent relative error 0.42 exceeds tolerance.",
                                    }
                                ],
                            }
                        )
                    return self._reply(
                        {
                            "ok": True,
                            "status": "passed",
                            "plugin_count": len(tools._iter_udf_mount_specs(body.get("case"))),
                            "passed_count": len(tools._iter_udf_mount_specs(body.get("case"))),
                            "results": [
                                {
                                    "ok": True,
                                    "plugin_id": "my_constitutive",
                                    "checks": [{"name": "tangent_fd", "ok": True, "rel_err": 1.2e-7}],
                                    "issues": [],
                                }
                            ],
                            "issues": [],
                        }
                    )
                return self._reply({"error": {"code": "NOT_FOUND", "message": "Not found"}}, status=404)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *_exc):
        self._server.shutdown()
        self._server.server_close()


def _wire_rest_env(monkeypatch, base_url: str) -> None:
    monkeypatch.setenv("PARTICRAFT_UNIFIED_SOLVER", "1")
    monkeypatch.setenv("SOLVER_API_URL", base_url)
    monkeypatch.setenv("SOLVER_API_KEY", "test-key")
    monkeypatch.delenv("PARTICRAFT_PREPROCESSING_ONLY", raising=False)


def test_validate_auto_binds_asset_ref_and_relative_py_with_selftest_and_guards(tmp_path: Path, monkeypatch):
    ws = tmp_path / "project_ws"
    udf_dir = ws / "udfs"
    udf_dir.mkdir(parents=True)

    const_py = udf_dir / "my_constitutive.py"
    const_py.write_text(_sample_valid_udf_source("my_constitutive"), encoding="utf-8")
    rheo_py = udf_dir / "my_rheology.py"
    rheo_py.write_text(_sample_valid_udf_source("my_rheology"), encoding="utf-8")
    ctrl_py = udf_dir / "my_controller.py"
    ctrl_py.write_text(_sample_valid_udf_source("my_controller"), encoding="utf-8")

    # Outside file for path traversal test
    outside_py = tmp_path / "outside.py"
    outside_py.write_text(_sample_valid_udf_source("evil_outside"), encoding="utf-8")

    # Multi-file relative import & sibling import UDFs
    (udf_dir / "local_helper.py").write_text("SCALE = 2.0\n", encoding="utf-8")
    rel_import_py = udf_dir / "bad_rel_import.py"
    rel_import_py.write_text("from .local_helper import SCALE\nPLUGINS = ()\n", encoding="utf-8")
    sibling_import_py = udf_dir / "bad_sibling_import.py"
    sibling_import_py.write_text("import local_helper\nPLUGINS = ()\n", encoding="utf-8")

    with _FakeSolverRestServer(selftest_mode="pass") as srv:
        _wire_rest_env(monkeypatch, srv.base_url)

        # 1. Pre-register rheology UDF as asset:rheo_registered
        reg = tools.invoke(ws, "register_solver_asset", {"path": "udfs/my_rheology.py", "role": "rheo_registered"})
        assert reg["ok"] is True
        uploads_after_reg = len(srv.uploads)

        # 2. Validate case mixing:
        #    - relative path "udfs/my_constitutive.py" (on mpm.material.custom, mpm.regions[0], coupling.custom)
        #    - registered "asset:rheo_registered" (on fluid.material.custom)
        #    - workspace absolute path str(ctrl_py) (on rigids[0].motion.controller)
        case_params = _make_full_tier1_tier2_case("udfs/my_constitutive.py")
        case_params["fluid"]["material"]["custom"]["file"] = "asset:rheo_registered"
        case_params["rigids"][0]["motion"]["controller"]["file"] = str(ctrl_py)
        original_snapshot = copy.deepcopy(case_params)

        res = tools.invoke(ws, "validate_solver_input", {"parameters": case_params})
        assert res["ok"] is True, res
        # Caller's original dict MUST NOT be mutated!
        assert case_params == original_snapshot

        # Verify submitted envelope rewrote all local paths to asset:<role> and bound all roles
        sent_doc = srv.validations[-1]["document"]
        sent_params = sent_doc["parameters"]
        sent_roles = {a["role"] for a in sent_doc["assets"]}
        assert sent_params["mpm"]["material"]["custom"]["file"].startswith("asset:udf_my_constitutive_")
        assert sent_params["mpm"]["regions"][0]["material"]["custom"]["file"] == sent_params["mpm"]["material"]["custom"]["file"]
        assert sent_params["coupling"]["custom"]["file"] == sent_params["mpm"]["material"]["custom"]["file"]
        assert sent_params["fluid"]["material"]["custom"]["file"] == "asset:rheo_registered"
        assert sent_params["rigids"][0]["motion"]["controller"]["file"].startswith("asset:udf_my_controller_")
        assert "rheo_registered" in sent_roles
        assert sent_params["mpm"]["material"]["custom"]["file"][6:] in sent_roles
        assert sent_params["rigids"][0]["motion"]["controller"]["file"][6:] in sent_roles
        # Exactly 2 new uploads (const_py once even though referenced 3 times, + ctrl_py once)
        assert len(srv.uploads) == uploads_after_reg + 2

        # Verify POST /solver/v1/udf-selftests was invoked with X-Workspace-Id + bound assets + case
        assert len(srv.selftests) == 1
        ws_hdr, st_body = srv.selftests[0]
        assert ws_hdr == "ws-hub073"
        assert st_body["workspace_id"] == "ws-hub073"
        assert {a["role"] for a in st_body["assets"]} == sent_roles
        assert res["udf_selftest"]["ok"] is True
        assert res["udf_selftest"]["plugin_count"] == 5
        assert res["frozen_input"]["udf_selftest"]["ok"] is True

        # 3. Second validation with identical .py files reuses SHA-256 cache (ZERO extra uploads!)
        uploads_before_second = len(srv.uploads)
        res2 = tools.invoke(ws, "validate_solver_input", {"parameters": case_params})
        assert res2["ok"] is True
        assert len(srv.uploads) == uploads_before_second

        # 4. Path traversal ../outside.py MUST be rejected BEFORE any upload
        bad_rel = _make_full_tier1_tier2_case("../outside.py")
        with pytest.raises(ValueError, match="越界"):
            tools.invoke(ws, "validate_solver_input", {"parameters": bad_rel})
        assert len(srv.uploads) == uploads_before_second

        # 5. Absolute path outside workspace MUST be rejected BEFORE any upload
        bad_abs = _make_full_tier1_tier2_case(str(outside_py))
        with pytest.raises(ValueError, match="越界"):
            tools.invoke(ws, "validate_solver_input", {"parameters": bad_abs})
        assert len(srv.uploads) == uploads_before_second

        # 6. Multi-file relative import MUST be rejected with single-file hint BEFORE upload
        bad_rel_imp = _make_full_tier1_tier2_case("udfs/bad_rel_import.py")
        with pytest.raises(ValueError, match="单文件自包含"):
            tools.invoke(ws, "validate_solver_input", {"parameters": bad_rel_imp})
        assert len(srv.uploads) == uploads_before_second

        # 7. Sibling local module import MUST be rejected with single-file hint BEFORE upload
        bad_sib_imp = _make_full_tier1_tier2_case("udfs/bad_sibling_import.py")
        with pytest.raises(ValueError, match="单文件自包含"):
            tools.invoke(ws, "validate_solver_input", {"parameters": bad_sib_imp})
        assert len(srv.uploads) == uploads_before_second


@pytest.mark.parametrize(
    "mode,expected_ok,expected_code",
    [
        ("fail", False, "UDF_TANGENT_MISMATCH"),
        ("422", False, "UNBOUND_ASSET"),
        ("404", True, None),
    ],
)
def test_validate_udf_selftest_failure_422_and_404_graceful_degrade(
    tmp_path: Path, monkeypatch, mode: str, expected_ok: bool, expected_code: str | None
):
    ws = tmp_path / f"ws_{mode}"
    (ws / "udfs").mkdir(parents=True)
    (ws / "udfs" / "law.py").write_text(_sample_valid_udf_source("law"), encoding="utf-8")

    with _FakeSolverRestServer(selftest_mode=mode) as srv:
        _wire_rest_env(monkeypatch, srv.base_url)
        params = _make_full_tier1_tier2_case("udfs/law.py")
        res = tools.invoke(ws, "validate_solver_input", {"parameters": params})
        assert res["ok"] is expected_ok
        if expected_ok:
            assert res["udf_selftest"]["skipped"] is True
            assert res["validation_id"]
        else:
            assert res["status"] == "invalid"
            assert "validation_id" not in res
            assert tools._load(ws).get("validation_id") is None
            codes = {iss.get("code") for iss in res.get("issues", [])}
            assert expected_code in codes
            assert res["udf_selftest"]["ok"] is False


def test_compose_solver_case_binds_direct_and_override_udf_assets(tmp_path: Path, monkeypatch):
    ws = tmp_path / "compose_ws"
    (ws / "udfs").mkdir(parents=True)
    (ws / "udfs" / "solid_law.py").write_text(_sample_valid_udf_source("solid_law"), encoding="utf-8")
    (ws / "udfs" / "drag_law.py").write_text(_sample_valid_udf_source("drag_law"), encoding="utf-8")
    (ws / "udfs" / "ctrl_law.py").write_text(_sample_valid_udf_source("ctrl_law"), encoding="utf-8")

    # Stub precision_cad so this test runs 100% pure CPU without requiring OCP
    rigid_npz = ws / "inputs" / "rigid_pile.npz"
    rigid_npz.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(rigid_npz, vertices=np.zeros((3, 3), dtype=np.float32), faces=np.array([[0, 1, 2]], dtype=np.int32))

    def _fake_cad_invoke(root, tool_name, call_args, **kwargs):
        if tool_name == "list_precision_cad_documents":
            return {"ok": True, "documents": [{"id": "doc-1", "label": "demo", "revision": 1}]}
        if tool_name == "prepare_precision_cad_solver_assets":
            role = call_args["role"]
            if role == "rigid":
                return {
                    "ok": True,
                    "role": "rigid",
                    "role_tag": call_args["role_tag"],
                    "representation": "surface",
                    "asset_path": str(rigid_npz),
                    "sha256": hashlib.sha256(rigid_npz.read_bytes()).hexdigest(),
                    "world_bounds_m": [0.2, 0.2, 0.2, 0.4, 0.4, 0.6],
                    "discretization_guide": {
                        "world_bounds_m": [0.0, 0.0, 0.0, 1.0, 1.0, 1.0],
                        "recommended_cell_size_m": 0.25,
                    },
                }
            return {
                "ok": True,
                "role": role,
                "role_tag": call_args["role_tag"],
                "representation": "analytic",
                "analytic": {"bounds_m": [0.0, 0.0, 0.0, 1.0, 1.0, 0.5]},
                "world_bounds_m": [0.0, 0.0, 0.0, 1.0, 1.0, 0.5],
                "particle_count": 64,
                "discretization_guide": {
                    "world_bounds_m": [0.0, 0.0, 0.0, 1.0, 1.0, 1.0],
                    "recommended_cell_size_m": 0.25,
                },
            }
        raise AssertionError(f"Unexpected precision_cad tool: {tool_name}")

    monkeypatch.setattr(precision_cad, "invoke", _fake_cad_invoke)

    with _FakeSolverRestServer(selftest_mode="pass") as srv:
        _wire_rest_env(monkeypatch, srv.base_url)

        # Pre-register coupling UDF as asset:registered_drag
        reg = tools.invoke(ws, "register_solver_asset", {"path": "udfs/drag_law.py", "role": "registered_drag"})
        assert reg["ok"] is True

        compose_args = {
            "title": "hub073_compose_udf_demo",
            "parts": [
                {
                    "name": "soil",
                    "role": "deformable",
                    "material": {
                        "model": "custom",
                        "density_kg_m3": 1900.0,
                        "E_pa": 2.0e7,
                        "nu": 0.3,
                        "custom": {"plugin_id": "solid_law", "file": "udfs/solid_law.py"},
                    },
                },
                {
                    "name": "pile",
                    "role": "rigid",
                    "motion": {
                        "kind": "controller",
                        "mass_kg": 4.0,
                        "controller": {"plugin_id": "ctrl_law", "file": "udfs/ctrl_law.py"},
                    },
                },
            ],
            "overrides": {
                "coupling": {
                    "custom": {"plugin_id": "drag_law", "file": "asset:registered_drag"},
                }
            },
            "time": {"end_s": 0.05},
        }
        orig_compose_args = copy.deepcopy(compose_args)

        composed = tools.invoke(ws, "compose_solver_case", compose_args)
        assert composed["ok"] is True, composed
        assert composed["composed"] is True
        assert compose_args == orig_compose_args

        roles = {a["role"] for a in composed["assets"]}
        solid_ref = composed["parameters"]["mpm"]["material"]["custom"]["file"]
        ctrl_ref = composed["parameters"]["rigids"][0]["motion"]["controller"]["file"]
        drag_ref = composed["parameters"]["coupling"]["custom"]["file"]

        assert solid_ref.startswith("asset:udf_solid_law_")
        assert ctrl_ref.startswith("asset:udf_ctrl_law_")
        assert drag_ref == "asset:registered_drag"
        assert solid_ref[6:] in roles
        assert ctrl_ref[6:] in roles
        assert "registered_drag" in roles
        assert "rigid_pile_surface" in roles
        # Also verify selftest ran through compose_solver_case -> _validate
        assert composed["udf_selftest"]["ok"] is True
        assert composed["udf_selftest"]["plugin_count"] == 3


def test_prepared_input_and_public_schema_reject_top_level_udf_and_accept_all_5_mounts(tmp_path: Path):
    schema_path = prepared_input.find_public_case_schema_path()
    assert schema_path == (PUBLIC_CONTRACTS / "case.schema.json").resolve()

    public_schema = json.loads(schema_path.read_text(encoding="utf-8"))
    assert "udf" not in public_schema["properties"]
    assert public_schema.get("additionalProperties") is False
    assert "udf_spec" in public_schema.get("$defs", {})

    prep_schema = prepared_input.UNIFIED_CASE_PREPARATION_SCHEMA
    assert "udf" not in prep_schema["properties"]["parameters"]["properties"]
    assert prep_schema["properties"]["parameters"].get("additionalProperties") is False

    # 1. Valid case with ALL 5 Tier-2 custom/controller mount points + Tier-1 expressions MUST pass
    valid_case = _make_full_tier1_tier2_case("asset:udf_demo")
    public_errors = list(Draft202012Validator(public_schema).iter_errors(valid_case))
    assert public_errors == [], [e.message for e in public_errors]

    prep_errors = list(Draft202012Validator(prep_schema).iter_errors({"parameters": valid_case}))
    assert prep_errors == [], [e.message for e in prep_errors]

    # 2. Illegal ghost top-level 'udf' key MUST be rejected by BOTH public schema and prepared_input.prepare()
    illegal_case = {**valid_case, "udf": {"plugins": []}}
    assert list(Draft202012Validator(public_schema).iter_errors(illegal_case)) != []
    assert list(Draft202012Validator(prep_schema).iter_errors({"parameters": illegal_case})) != []

    from types import SimpleNamespace

    legacy_client = SimpleNamespace(
        solvers=lambda: {
            "solvers": [
                {
                    "solver": {"id": "mpm.partitioned.solid-water", "version": "2.1.0", "build": "rev08"},
                    "revision": "e" * 64,
                    "input_profiles": [
                        {"id": "mpm.explicit", "version": "2.1.0", "schema": {"artifact_id": "x", "sha256": "0" * 64}}
                    ],
                }
            ]
        },
        artifact_content=lambda _aid: pytest.fail("Offline unified preparation must not fetch legacy schema"),
    )
    ok_res = prepared_input.prepare(tmp_path, legacy_client, {}, {"parameters": valid_case})
    assert ok_res["ok"] is True and ok_res["issues"] == []

    bad_res = prepared_input.prepare(tmp_path, legacy_client, {}, {"parameters": illegal_case})
    assert bad_res["ok"] is False and bad_res["issues"] != []


def test_inline_rigid_controller_chinese_space_path_pose_table_and_dual_file_target_keys(
    tmp_path: Path, monkeypatch
):
    ws = tmp_path / "全中文 工程工作区"
    cn_udf_dir = ws / "自定义 脚本"
    cn_udf_dir.mkdir(parents=True)

    cn_ctrl_py = cn_udf_dir / "多插件 集合.py"
    cn_ctrl_py.write_text(
        "from unified_mpm_sdk import RigidControllerCommand, RigidControllerPlugin\n"
        "class CnInlineCtrl(RigidControllerPlugin):\n"
        "    plugin_id = 'cn_ctrl'\n"
        "    def compute_command(self, ctx):\n"
        "        return RigidControllerCommand(applied_force_n=(0.0, 0.0, 0.0))\n"
        "PLUGINS = (CnInlineCtrl(),)\n",
        encoding="utf-8",
    )
    alt_target_py = cn_udf_dir / "备用 目标脚本.py"
    alt_target_py.write_text(_sample_valid_udf_source("alt_target_law"), encoding="utf-8")
    fresh_valid_py = cn_udf_dir / "未上传 新脚本.py"
    fresh_valid_py.write_text(_sample_valid_udf_source("fresh_valid_law"), encoding="utf-8")
    bad_rel_py = cn_udf_dir / "相对导入 违规.py"
    bad_rel_py.write_text("from .helper import X\nPLUGINS = ()\n", encoding="utf-8")

    outside_py = tmp_path / "越界 外部脚本.py"
    outside_py.write_text(_sample_valid_udf_source("outside_evil"), encoding="utf-8")

    with _FakeSolverRestServer(selftest_mode="pass") as srv:
        _wire_rest_env(monkeypatch, srv.base_url)

        # 1. Pure-rigid case mixing:
        #    - rigids[0]: inline motion.kind == "controller" with Chinese+space relative path on motion.file
        #    - rigids[1]: motion.kind == "pose_table" with non-.py motion.file (MUST NOT be misclassified as UDF!)
        inline_rigid_case = {
            "schema_version": "1.1",
            "solver": "coupled",
            "name": "hub073_inline_rigid_controller_and_pose_table",
            "grid": {
                "kind": "octree",
                "origin_m": [0.0, 0.0, 0.0],
                "lengths_m": [1.0, 1.0, 1.0],
                "cells": [4, 4, 4],
                "max_level": 0,
            },
            "loads": {"gravity_m_s2": [0.0, 0.0, -9.81]},
            "time": {"end_s": 0.05, "initial_dt_s": 1.0e-3},
            "rigids": [
                {
                    "id": "inline_ctrl_pile",
                    "mesh": "asset:rigid_pile_a",
                    "motion": {
                        "kind": "controller",
                        "mass_kg": 5.0,
                        "plugin_id": "cn_ctrl",
                        "file": "自定义 脚本/多插件 集合.py",
                    },
                },
                {
                    "id": "pose_table_plate",
                    "mesh": "asset:rigid_plate_b",
                    "motion": {
                        "kind": "pose_table",
                        "file": "轨迹 数据/位姿表.csv",
                    },
                },
            ],
        }
        snapshot_inline = copy.deepcopy(inline_rigid_case)

        res_inline = tools.invoke(ws, "validate_solver_input", {"parameters": inline_rigid_case})
        assert res_inline["ok"] is True, res_inline
        assert inline_rigid_case == snapshot_inline

        sent_doc = srv.validations[-1]["document"]
        sent_rigids = sent_doc["parameters"]["rigids"]
        sent_roles = {a["role"] for a in sent_doc["assets"]}
        assert sent_rigids[0]["motion"]["file"].startswith("asset:udf_plugin_")
        assert sent_rigids[0]["motion"]["file"][6:] in sent_roles
        # pose_table motion.file MUST remain completely untouched
        assert sent_rigids[1]["motion"]["file"] == "轨迹 数据/位姿表.csv"
        # Inline rigid controller MUST trigger POST /solver/v1/udf-selftests
        assert len(srv.selftests) == 1
        assert res_inline["udf_selftest"]["ok"] is True
        assert res_inline["udf_selftest"]["plugin_count"] == 1

        # 2. Inline rigid controller security & single-file guards MUST reject BEFORE any upload
        uploads_checkpoint = len(srv.uploads)
        bad_inline_traversal = copy.deepcopy(inline_rigid_case)
        bad_inline_traversal["rigids"][0]["motion"]["file"] = "../越界 外部脚本.py"
        with pytest.raises(ValueError, match=r"越界.*/rigids/0/motion/file"):
            tools.invoke(ws, "validate_solver_input", {"parameters": bad_inline_traversal})
        assert len(srv.uploads) == uploads_checkpoint

        bad_inline_multifile = copy.deepcopy(inline_rigid_case)
        bad_inline_multifile["rigids"][0]["motion"]["file"] = "自定义 脚本/相对导入 违规.py"
        with pytest.raises(ValueError, match=r"单文件自包含"):
            tools.invoke(ws, "validate_solver_input", {"parameters": bad_inline_multifile})
        assert len(srv.uploads) == uploads_checkpoint

        # 3. Dual keys (`file` + `target`) on the same UDF spec: BOTH keys MUST be validated,
        #    bound into document.assets, and rewritten to asset:<role> (never leaking raw target!)
        dual_key_case = _make_full_tier1_tier2_case("自定义 脚本/多插件 集合.py")
        dual_key_case["mpm"]["material"]["custom"]["target"] = "自定义 脚本/备用 目标脚本.py"
        # Also test hybrid rigid motion with both nested `controller` and residual inline `target`
        dual_key_case["rigids"][0]["motion"] = {
            "kind": "controller",
            "mass_kg": 5.0,
            "target": "自定义 脚本/备用 目标脚本.py",
            "controller": {
                "plugin_id": "cn_ctrl",
                "file": "自定义 脚本/多插件 集合.py",
                "target": "自定义 脚本/多插件 集合.py",
            },
        }
        snapshot_dual = copy.deepcopy(dual_key_case)

        res_dual = tools.invoke(ws, "validate_solver_input", {"parameters": dual_key_case})
        assert res_dual["ok"] is True, res_dual
        assert dual_key_case == snapshot_dual

        dual_doc = srv.validations[-1]["document"]
        dual_params = dual_doc["parameters"]
        dual_roles = {a["role"] for a in dual_doc["assets"]}
        mpm_custom = dual_params["mpm"]["material"]["custom"]
        assert mpm_custom["file"].startswith("asset:udf_plugin_")
        assert mpm_custom["target"].startswith("asset:udf_plugin_")
        assert mpm_custom["file"] != mpm_custom["target"]
        assert mpm_custom["file"][6:] in dual_roles
        assert mpm_custom["target"][6:] in dual_roles

        rigid_mot = dual_params["rigids"][0]["motion"]
        assert rigid_mot["target"] == mpm_custom["target"]
        assert rigid_mot["controller"]["file"] == mpm_custom["file"]
        # Same file on both `file` and `target` deduplicates via SHA-256 to identical asset:<role>
        assert rigid_mot["controller"]["target"] == rigid_mot["controller"]["file"]
        # Only 1 new upload (`alt_target_py`); `cn_ctrl_py` reused SHA-256 cache from step 1
        assert len(srv.uploads) == uploads_checkpoint + 1

        # 4. Dual keys where `file` is a brand-new valid .py but `target` is out-of-workspace:
        #    MUST reject `target` with pointer .../target and perform ZERO partial uploads of `file`!
        uploads_before_bad_target = len(srv.uploads)
        bad_dual_target = _make_full_tier1_tier2_case("自定义 脚本/未上传 新脚本.py")
        bad_dual_target["mpm"]["material"]["custom"]["target"] = str(outside_py)
        with pytest.raises(ValueError, match=r"越界.*/mpm/material/custom/target"):
            tools.invoke(ws, "validate_solver_input", {"parameters": bad_dual_target})
        assert len(srv.uploads) == uploads_before_bad_target

        # 5. compose_solver_case with inline rigid controller (`motion.kind == "controller"` + `motion.file`)
        rigid_npz = ws / "inputs" / "rigid_inline.npz"
        rigid_npz.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(
            rigid_npz,
            vertices=np.zeros((3, 3), dtype=np.float32),
            faces=np.array([[0, 1, 2]], dtype=np.int32),
        )

        def _fake_cad_invoke(_root, tool_name, call_args, **_kwargs):
            if tool_name == "list_precision_cad_documents":
                return {"ok": True, "documents": [{"id": "doc-cn", "label": "demo", "revision": 1}]}
            if tool_name == "prepare_precision_cad_solver_assets":
                return {
                    "ok": True,
                    "role": "rigid",
                    "role_tag": call_args["role_tag"],
                    "representation": "surface",
                    "asset_path": str(rigid_npz),
                    "sha256": hashlib.sha256(rigid_npz.read_bytes()).hexdigest(),
                    "world_bounds_m": [0.2, 0.2, 0.2, 0.4, 0.4, 0.6],
                    "discretization_guide": {
                        "world_bounds_m": [0.0, 0.0, 0.0, 1.0, 1.0, 1.0],
                        "recommended_cell_size_m": 0.25,
                    },
                }
            raise AssertionError(f"Unexpected precision_cad tool: {tool_name}")

        monkeypatch.setattr(precision_cad, "invoke", _fake_cad_invoke)
        composed_inline = tools.invoke(
            ws,
            "compose_solver_case",
            {
                "title": "hub073_compose_inline_rigid_ctrl",
                "parts": [
                    {
                        "name": "pile_cn",
                        "role": "rigid",
                        "motion": {
                            "kind": "controller",
                            "mass_kg": 5.0,
                            "plugin_id": "cn_ctrl",
                            "file": "自定义 脚本/多插件 集合.py",
                        },
                    }
                ],
                "time": {"end_s": 0.02},
            },
        )
        assert composed_inline["ok"] is True, composed_inline
        composed_mot = composed_inline["parameters"]["rigids"][0]["motion"]
        assert composed_mot["file"].startswith("asset:udf_plugin_")
        assert composed_mot["file"][6:] in {a["role"] for a in composed_inline["assets"]}
        assert composed_inline["udf_selftest"]["ok"] is True
        assert composed_inline["udf_selftest"]["plugin_count"] == 1
