from __future__ import annotations

import ast
import importlib.util
import json
from pathlib import Path

import numpy as np
import pytest

from particraft_cad.preprocess import SOLVER_INPUT_DOCUMENT_ID, _preview as cad_build_preview
from particraft_cad.result_preview import load_result_frame, load_result_frame_binary
from tianix_solver_mcp import input_preview, integration_tools, parameter_report
from tianix_solver_mcp.full_results import UNIFIED_SOLVER


def _write_water_snap(path: Path, pts: list[list[float]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    arr = np.asarray(pts, dtype=np.float32)
    np.savez_compressed(
        path,
        coordinates=arr,
        velocity=np.zeros_like(arr),
        pressure=np.zeros(len(arr), dtype=np.float32),
        volume=np.full(len(arr), 1.0e-6, dtype=np.float32),
        step=np.asarray(5, dtype=np.int32),
        time_s=np.asarray(0.05, dtype=np.float64),
    )


def test_input_and_preprocess_preview_emit_boundary_ports_and_dry_bed_octree(tmp_path: Path) -> None:
    dry_octree_doc = {
        "schema_version": "1.1",
        "solver": "coupled",
        "grid": {
            "kind": "octree",
            "origin_m": [0.0, 0.0, 0.0],
            "lengths_m": [1.0, 1.0, 1.0],
            "cells": [4, 4, 4],
            "max_level": 2,
            "adapt": {
                "mode": "explicit",
                "every_steps": 5,
                "liquid_surface": {
                    "level": 2,
                    "min_speed_m_s": 0.15,
                    "bounds_m": [0.0, 0.0, 0.0, 1.0, 1.0, 1.0],
                },
            },
        },
        "fluid": {"material": {"density_kg_m3": 1000.0}},
        "boundary": {
            "faces": [{"plane": "x_max", "kind": "wall"}],
            "inlets": [
                {
                    "name": "jet_disk",
                    "shape": "disk",
                    "center_m": [0.25, 0.5, 0.8],
                    "normal": [0.7071, 0.0, -0.7071],
                    "radius_m": 0.05,
                    "flow_rate_m3_s": 0.01,
                    "active_time_s": [0.0, 0.4],
                }
            ],
            "outlets": [
                {
                    "name": "wall_hole",
                    "plane": "x_max",
                    "center_m": [1.0, 0.5, 0.15],
                    "radius_m": 0.06,
                    "outlet_mode": "pressure_zero",
                },
                {
                    "name": "sump_box",
                    "shape": "box",
                    "bounds_m": [0.7, 0.35, 0.0, 0.9, 0.65, 0.12],
                    "outlet_mode": "pressure_specified",
                    "pressure_pa": 0.0,
                },
            ],
        },
    }

    built = input_preview.build(
        tmp_path,
        dry_octree_doc,
        validation_id="val-hub011-dry",
        input_path="dry_nozzle.yaml",
        solver_id=UNIFIED_SOLVER,
    )
    assert built is not None
    mpath, manifest = built
    assert manifest["source"]["particles_omitted"] is False
    assert manifest["grid"]["kind"] == "octree"
    assert manifest["grid"]["cell_count"] > 64
    assert len(manifest["boundary_ports"]) == 3

    prev = cad_build_preview(
        tmp_path,
        {
            "document_id": SOLVER_INPUT_DOCUMENT_ID,
            "manifest_path": mpath.relative_to(tmp_path).as_posix(),
        },
    )["preview"]
    assert prev["grid_kind"] == "octree"
    assert prev["cell_count"] > 64
    assert len(prev["boundary_ports"]) == 3
    roles = {p["id"]: p["role"] for p in prev["boundary_ports"]}
    assert roles == {"jet_disk": "inlet", "wall_hole": "outlet", "sump_box": "outlet"}

    lvl0_doc = {
        **dry_octree_doc,
        "loads": {"gravity_m_s2": [0.0, 0.0, -9.81]},
        "time": {"end_s": 0.1},
        "fluid": {**dry_octree_doc["fluid"], "initial": {"kind": "empty"}},
        "grid": {
            **{k: v for k, v in dry_octree_doc["grid"].items() if k != "adapt"},
            "max_level": 0,
            "refinement": [],
        },
    }
    from jsonschema import Draft202012Validator
    from tianix_solver_mcp.prepared_input import UNIFIED_CASE_PREPARATION_SCHEMA

    assert list(Draft202012Validator(UNIFIED_CASE_PREPARATION_SCHEMA).iter_errors({"parameters": lvl0_doc})) == []
    built_lvl0 = input_preview.build(
        tmp_path,
        lvl0_doc,
        validation_id="val-hub014-lvl0",
        input_path="dry_nozzle_lvl0.yaml",
        solver_id=UNIFIED_SOLVER,
    )
    assert built_lvl0 is not None
    mpath0, manifest0 = built_lvl0
    assert manifest0["grid"]["kind"] == "octree"
    assert manifest0["grid"]["max_level"] == 0
    assert manifest0["grid"]["cell_count"] == 64
    assert len(manifest0["boundary_ports"]) == 3

    prev0 = cad_build_preview(
        tmp_path,
        {
            "document_id": SOLVER_INPUT_DOCUMENT_ID,
            "manifest_path": mpath0.relative_to(tmp_path).as_posix(),
        },
    )["preview"]
    assert prev0["grid_kind"] == "octree"
    assert prev0["octree_max_level"] == 0
    assert prev0["cell_count"] == 64
    assert len(prev0["boundary_ports"]) == 3


def test_result_preview_attaches_boundary_ports_without_false_full_outlet_plane(tmp_path: Path) -> None:
    imp = tmp_path / "results" / "imported-11111111-2222-4333-8444-555555555555"
    out = imp / "output"
    frames = imp / "frames"
    frames.mkdir(parents=True)
    out.mkdir(parents=True)

    (imp / "case.yaml").write_text(
        "\n".join(
            [
                'schema_version: "1.1"',
                "grid:",
                "  kind: uniform",
                "  origin_m: [0.0, 0.0, 0.0]",
                "  lengths_m: [1.0, 0.6, 0.5]",
                "  cells: [10, 6, 5]",
                "boundary:",
                "  inlets:",
                "    - name: rect_win",
                "      plane: x_min",
                "      bounds_m: [0.0, 0.2, 0.2, 0.0, 0.4, 0.35]",
                "      velocity_m_s: [1.2, 0.0, 0.0]",
                "  outlets:",
                "    - name: hole_x_max",
                "      plane: x_max",
                "      center_m: [1.0, 0.3, 0.1]",
                "      radius_m: 0.05",
                "      outlet_mode: pressure_zero",
                "    - name: open_top",
                "      plane: z_max",
                "      outlet_mode: pressure_zero",
            ]
        ),
        encoding="utf-8",
    )
    np.savez_compressed(
        out / "static_topology.npz",
        format_version=np.asarray(1, dtype=np.int32),
        grid_kind=np.asarray("uniform"),
        grid_axes_x_m=np.linspace(0.0, 1.0, 11, dtype=np.float64),
        grid_axes_y_m=np.linspace(0.0, 0.6, 7, dtype=np.float64),
        grid_axes_z_m=np.linspace(0.0, 0.5, 6, dtype=np.float64),
    )
    _write_water_snap(out / "step-000005" / "water_state.npz", [[0.2, 0.3, 0.15]])
    rel = "results/imported-11111111-2222-4333-8444-555555555555/frames/000000.json"
    (frames / "000000.json").write_text(
        json.dumps(
            {
                "schema": "particraft.unified-dual-phase-frame/1",
                "step": 5,
                "time": 0.05,
                "phases": {"water": "output/step-000005/water_state.npz"},
            }
        ),
        encoding="utf-8",
    )

    frame_json = load_result_frame(tmp_path, rel)
    dom = frame_json["computational_domain"]
    assert dom["outlet_planes"] == ["z_max"]
    assert "x_max" not in dom["outlet_planes"]
    assert len(dom["boundary_ports"]) == 3
    assert len(frame_json["boundary_ports"]) == 3

    bin_header, _ = load_result_frame_binary(tmp_path, rel)
    assert bin_header["computational_domain"]["outlet_planes"] == ["z_max"]
    assert len(bin_header["boundary_ports"]) == 3


def test_parameter_report_and_integration_port_classification() -> None:
    params = {
        "schema_version": "1.1",
        "grid": {"kind": "orthogonal", "axes_m": {"x": [0.0, 0.5, 1.0], "y": [0.0, 0.5], "z": [0.0, 0.5]}},
        "boundary": {
            "inlets": [
                {
                    "shape": "disk",
                    "center_m": [0.2, 0.25, 0.4],
                    "normal": [1.0, 0.0, -0.5],
                    "radius_m": 0.05,
                    "flow_rate_m3_s": 0.015,
                }
            ],
            "outlets": [
                {
                    "plane": "x_max",
                    "bounds_m": [1.0, 0.1, 0.05, 1.0, 0.4, 0.2],
                    "outlet_mode": "pressure_zero",
                },
                {
                    "shape": "cylinder",
                    "center_a_m": [0.6, 0.25, 0.0],
                    "center_b_m": [0.6, 0.25, 0.15],
                    "radius_m": 0.04,
                    "outlet_mode": "pressure_specified",
                    "pressure_pa": 1200.0,
                    "unidirectional": True,
                },
            ],
        },
    }
    cls_res = integration_tools.classify_fluid_boundary_ports(params)
    assert cls_res["full_outlet_planes"] == []
    assert cls_res["window_outlet_planes"] == ["x_max"]
    assert len(cls_res["interior_inlets"]) == 1
    assert len(cls_res["interior_outlets"]) == 1

    rep = parameter_report.parameter_report(params, assumptions=[])
    doc = rep["document"]
    assert "外表面局部窗口 · X 最大端，同面其余保持封闭壁" in doc
    assert "外表面整面开放" not in doc
    assert "域内任意截面 · 圆盘截面" in doc
    assert "域内任意体源汇 · 圆柱体" in doc
    assert "体积流量（m³/s） | 0.015" in doc
    assert "指定背压出口" in doc

    coupled_rep = parameter_report.parameter_report(
        {
            "schema_version": "1.1",
            "grid": {"kind": "octree", "origin_m": [0, 0, 0], "lengths_m": [1, 1, 1], "cells": [4, 4, 4], "max_level": 0},
            "mpm": {"material": {"model": "mohr_coulomb", "density_kg_m3": 1590.0, "E_pa": 2e7, "nu": 0.3}},
            "fluid": {"material": {"density_kg_m3": 1000.0}},
            "coupling": {"porosity": 0.4},
        },
        assumptions=[],
    )
    assert "干骨架表观密度 ρ_d=(1-n₀)ρ_s（kg/m³） | 1590.0" in coupled_rep["document"]
    assert "流体相设置 / 固体材料 / 密度（kg/m³） | 1000.0" in coupled_rep["document"]


def test_modified_host_modules_pass_ast_cleaner_and_cython3(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    studio_root = Path(__file__).resolve().parents[3]
    release_script = studio_root.parent / "unified-mpm-solver" / "scripts" / "build_full_particraft_release.py"
    if not release_script.is_file():
        pytest.skip("Closed-source unified-mpm-solver release script is not present in open-host mode")
    pytest.importorskip("Cython")
    from Cython.Compiler import Main as cython_main
    from Cython.Compiler.Options import CompilationOptions
    monkeypatch.syspath_prepend(str(release_script.parent))
    spec = importlib.util.spec_from_file_location("_rel_ast_check", release_script)
    assert spec is not None and spec.loader is not None
    rel_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rel_mod)
    cleaner = rel_mod._HostAstCleaner()

    targets = [
        studio_root / "packages/preprocessing/src/particraft_preprocessing/boundary_ports.py",
        studio_root / "packages/preprocessing/src/particraft_preprocessing/octree_preview.py",
        studio_root / "packages/solver-mcp/src/tianix_solver_mcp/input_preview.py",
        studio_root / "packages/solver-mcp/src/tianix_solver_mcp/prepared_input.py",
        studio_root / "packages/solver-mcp/src/tianix_solver_mcp/parameter_report.py",
        studio_root / "packages/solver-mcp/src/tianix_solver_mcp/integration_tools.py",
        studio_root / "packages/cad-runtime/src/particraft_cad/preprocess.py",
        studio_root / "packages/cad-runtime/src/particraft_cad/result_preview.py",
        studio_root / "services/compute-service/src/tianix_compute/protocol_gateway.py",
        studio_root / "services/particraft-agent/src/particraft_agent/agent.py",
    ]

    for idx, src in enumerate(targets):
        raw = src.read_text(encoding="utf-8-sig")
        tree = ast.parse(raw, filename=src.name)
        cleaned = ast.fix_missing_locations(cleaner.visit(tree))
        unparsed = ast.unparse(cleaned)
        compile(unparsed, src.name, "exec")

        py_out = tmp_path / f"mod_{idx}_{src.stem}.py"
        c_out = tmp_path / f"mod_{idx}_{src.stem}.c"
        py_out.write_text(unparsed + "\n", encoding="utf-8")
        opts = CompilationOptions(cython_main.default_options)
        opts.language_level = 3
        opts.output_file = str(c_out)
        res = cython_main.compile(str(py_out), opts)
        assert res.num_errors == 0, f"Cython failed on {src.name}"
        assert c_out.is_file() and c_out.stat().st_size > 0
