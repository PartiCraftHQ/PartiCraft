"""HUB-025 WP-H regression tests: metadata-only preview (<4 KiB) + MPB1 full-fidelity discretization layers."""
from __future__ import annotations

import json
from pathlib import Path
import struct
import subprocess
import sys

import numpy as np
import pytest

from particraft_cad.errors import CadError
from particraft_cad.preprocess import (
    SOLVER_INPUT_DOCUMENT_ID,
    _preview,
    load_discretization_layer_binary,
)
from tianix_solver_mcp import input_preview
from tianix_solver_mcp.full_results import UNIFIED_SOLVER


def _build_octree_case(tmp_path: Path) -> Path:
    params = {
        "grid": {
            "kind": "octree",
            "origin_m": [0.0, 0.0, 0.0],
            "lengths_m": [1.0, 1.0, 1.0],
            "cells": [4, 4, 4],
            "max_level": 2,
            "refinement": [
                {"level": 2, "bounds_m": [0.0, 0.0, 0.0, 0.5, 0.5, 0.5]},
            ],
        },
        "mpm": {
            "initial": {
                "kind": "box",
                "bounds_m": [0.0, 0.0, 0.0, 0.5, 0.5, 0.5],
                "npp_cell": [2, 2, 2],
            }
        },
        "fluid": {
            "initial": {
                "kind": "box",
                "bounds_m": [0.5, 0.0, 0.0, 1.0, 1.0, 1.0],
                "npp_cell": [2, 2, 2],
            }
        },
        "rigids": [
            {
                "id": "plate_1",
                "label": "刚性压板",
                "geometry": {"kind": "box", "bounds_m": [0.1, 0.1, 0.8, 0.4, 0.4, 0.9]},
            }
        ],
    }
    built = input_preview.build(
        tmp_path,
        params,
        validation_id="hub025-layer-test",
        input_path="case.yaml",
        solver_id=UNIFIED_SOLVER,
    )
    assert built is not None
    return built[0]


def test_metadata_only_preview_is_under_4kib_and_contains_zero_arrays(tmp_path: Path) -> None:
    manifest_path = _build_octree_case(tmp_path)
    rel = manifest_path.relative_to(tmp_path).as_posix()
    res = _preview(
        tmp_path,
        {
            "document_id": SOLVER_INPUT_DOCUMENT_ID,
            "manifest_path": rel,
            "metadata_only": True,
        },
    )
    encoded = json.dumps(res, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    assert len(encoded) < 4096
    preview = res["preview"]
    assert preview["metadata_only"] is True
    assert preview["grid_kind"] == "octree"
    assert preview["leaf_count"] > 64
    assert preview["octree_max_level"] == 2
    assert preview["bounds_mm"] == [[0.0, 0.0, 0.0], [1000.0, 1000.0, 1000.0]]
    assert preview["total_particles"] > 0
    assert "particles_mm" not in preview
    assert "grid_edges_mm" not in preview
    assert "rigids" not in preview
    assert len(preview["rigids_meta"]) == 1
    assert preview["rigids_meta"][0]["id"] == "plate_1"
    for p_info in preview["phases"].values():
        assert "particles_mm" not in p_info
        assert p_info["total_particles"] > 0


def test_discretization_layers_binary_full_fidelity_and_budget_guard(tmp_path: Path) -> None:
    manifest_path = _build_octree_case(tmp_path)
    rel = manifest_path.relative_to(tmp_path).as_posix()
    base_req = {"document_id": SOLVER_INPUT_DOCUMENT_ID, "manifest_path": rel}

    # 1. Grid layer: 100% <f4 (N_leaf, 6) leaf_boxes_m
    grid_meta, grid_bin = load_discretization_layer_binary(tmp_path, {**base_req, "layer": "grid"})
    gv = grid_meta["leaf_boxes_binary_view"]
    assert gv["dtype"] == "<f4"
    assert gv["offset"] % 4 == 0
    assert gv["shape"] == [grid_meta["leaf_count"], 6]
    assert gv["nbytes"] == grid_meta["leaf_count"] * 6 * 4
    boxes = np.frombuffer(grid_bin, dtype="<f4", count=gv["length"], offset=gv["offset"]).reshape(gv["shape"])
    assert np.all(boxes[:, 3:] > 0.0)
    assert np.all(boxes[:, :3] >= -1e-6)
    assert np.all(boxes[:, :3] + boxes[:, 3:] <= 1.0 + 1e-6)

    # 2. Particles layer (solid, fluid, all): 100% full <f4 positions + |u1 phase_ids
    all_meta, all_bin = load_discretization_layer_binary(tmp_path, {**base_req, "layer": "particles", "phase": "all"})
    solid_meta, solid_bin = load_discretization_layer_binary(tmp_path, {**base_req, "layer": "particles", "phase": "solid"})
    fluid_meta, fluid_bin = load_discretization_layer_binary(tmp_path, {**base_req, "layer": "particles", "phase": "fluid"})
    assert all_meta["total_particles"] == solid_meta["total_particles"] + fluid_meta["total_particles"]
    pv = all_meta["positions_binary_view"]
    iv = all_meta["phase_ids_binary_view"]
    assert pv["offset"] % 4 == 0 and pv["dtype"] == "<f4" and pv["shape"] == [all_meta["total_particles"], 3]
    assert iv["dtype"] == "|u1" and iv["shape"] == [all_meta["total_particles"]]
    pos_all = np.frombuffer(all_bin, dtype="<f4", count=pv["length"], offset=pv["offset"]).reshape(-1, 3)
    pids_all = np.frombuffer(all_bin, dtype=np.uint8, count=iv["length"], offset=iv["offset"])
    assert int((pids_all == 0).sum()) == solid_meta["total_particles"]
    assert int((pids_all == 1).sum()) == fluid_meta["total_particles"]
    assert np.isfinite(pos_all).all()
    assert len(solid_bin) == solid_meta["total_particles"] * 12
    assert len(fluid_bin) == fluid_meta["total_particles"] * 12

    # 3. Rigids layer: <f4 vertices_m + <u4 triangles
    rigid_meta, rigid_bin = load_discretization_layer_binary(tmp_path, {**base_req, "layer": "rigids"})
    assert len(rigid_meta["rigids_binary_views"]) == 1
    rv = rigid_meta["rigids_binary_views"][0]
    assert rv["vertices_m"]["offset"] % 4 == 0 and rv["vertices_m"]["dtype"] == "<f4"
    assert rv["triangles"]["offset"] % 4 == 0 and rv["triangles"]["dtype"] == "<u4"
    verts = np.frombuffer(rigid_bin, dtype="<f4", count=rv["vertices_m"]["length"], offset=rv["vertices_m"]["offset"]).reshape(-1, 3)
    tris = np.frombuffer(rigid_bin, dtype="<u4", count=rv["triangles"]["length"], offset=rv["triangles"]["offset"]).reshape(-1, 3)
    assert verts.shape == (8, 3) and tris.shape == (12, 3)

    # 4. Budget overflow raises structured result_too_large (never falls back to JSON or downsamples!)
    with pytest.raises(CadError) as exc_info:
        load_discretization_layer_binary(tmp_path, {**base_req, "layer": "grid", "max_packet_bytes": 128})
    assert exc_info.value.code == "result_too_large"
    assert exc_info.value.details["budget_bytes"] == 128
    assert exc_info.value.details["required_bytes"] > 128


def test_uniform_degenerate_grid_layer_and_worker_mpb1_protocol(tmp_path: Path) -> None:
    params = {
        "grid": {
            "kind": "uniform",
            "origin_m": [0.0, 0.0, 0.0],
            "lengths_m": [0.6, 0.4, 0.2],
            "cells": [3, 2, 2],
        },
        "mpm": {
            "initial": {
                "kind": "box",
                "bounds_m": [0.0, 0.0, 0.0, 0.6, 0.4, 0.2],
                "npp_cell": [2, 2, 2],
            }
        },
    }
    built = input_preview.build(
        tmp_path,
        params,
        validation_id="hub025-uniform-test",
        input_path="uniform.yaml",
        solver_id=UNIFIED_SOLVER,
    )
    assert built is not None
    rel = built[0].relative_to(tmp_path).as_posix()

    req_line = json.dumps(
        {
            "action": "get_discretization_layer",
            "document_id": SOLVER_INPUT_DOCUMENT_ID,
            "manifest_path": rel,
            "layer": "grid",
        }
    ).encode("utf-8") + b"\n"

    proc = subprocess.run(
        [sys.executable, "-m", "particraft_cad", str(tmp_path), "--result-worker"],
        input=req_line,
        capture_output=True,
        timeout=20,
        check=True,
    )
    out = proc.stdout
    assert out[:4] == b"MPB1"
    meta_len, bin_len = struct.unpack("<II", out[4:12])
    meta = json.loads(out[12 : 12 + meta_len].decode("utf-8"))
    assert meta["ok"] is True
    layer_res = meta["result"]["discretization_layer"]
    assert layer_res["grid_kind"] == "uniform"
    assert layer_res["leaf_count"] == 3 * 2 * 2
    assert layer_res["octree_max_level"] == 0
    assert bin_len == 12 * 6 * 4
    boxes = np.frombuffer(out[12 + meta_len : 12 + meta_len + bin_len], dtype="<f4").reshape(12, 6)
    assert np.allclose(boxes[:, 3:], [0.2, 0.2, 0.1], atol=1e-5)
