"""HUB-025 WP-H regression tests: 100% full-fidelity <f4 input preview without 24,000 truncation or eager wireframe."""
from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np

from tianix_solver_mcp import input_preview
from tianix_solver_mcp.full_results import UNIFIED_SOLVER


def test_input_preview_stores_full_60k_particles_and_50k_octree_leaves_without_wireframe(tmp_path: Path) -> None:
    # 20 x 20 x 16 = 6,400 root cells; refining 6,400 cells to level 1 -> 51,200 leaves!
    # Particles: 30 x 20 x 100 = 60,000 particles (> old 24,000 cap).
    params = {
        "grid": {
            "kind": "octree",
            "origin_m": [0.0, 0.0, 0.0],
            "lengths_m": [2.0, 2.0, 1.6],
            "cells": [20, 20, 16],
            "max_level": 1,
            "refinement": [
                {"level": 1, "bounds_m": [0.0, 0.0, 0.0, 2.0, 2.0, 1.6]},
            ],
        },
        "mpm": {
            "initial": {
                "kind": "box",
                "bounds_m": [0.0, 0.0, 0.0, 1.0, 2.0, 1.6],
                "npp_cell": [1, 1, 1],
            }
        },
        "fluid": {
            "initial": {
                "kind": "box",
                "bounds_m": [1.0, 0.0, 0.0, 2.0, 2.0, 1.6],
                "npp_cell": [1, 1, 2],
            }
        },
    }

    built = input_preview.build(
        tmp_path,
        params,
        validation_id="hub025-full-fidelity",
        input_path="case.yaml",
        solver_id=UNIFIED_SOLVER,
    )
    assert built is not None
    manifest_path, manifest = built
    out_dir = manifest_path.parent

    # Octree: 51,200 leaves stored compactly as <f4 lower/size + uint8 level; NO eager wireframe files!
    assert (out_dir / "octree_leaf_lower.npy").is_file()
    assert (out_dir / "octree_leaf_size.npy").is_file()
    assert (out_dir / "octree_leaf_level.npy").is_file()
    assert not (out_dir / "octree_points.npy").exists()
    assert not (out_dir / "octree_edges.npy").exists()

    lo = np.load(out_dir / "octree_leaf_lower.npy", allow_pickle=False)
    sz = np.load(out_dir / "octree_leaf_size.npy", allow_pickle=False)
    lvl = np.load(out_dir / "octree_leaf_level.npy", allow_pickle=False)
    assert lo.dtype == np.dtype("<f4") and lo.shape == (51_200, 3)
    assert sz.dtype == np.dtype("<f4") and sz.shape == (51_200, 3)
    assert lvl.dtype == np.uint8 and lvl.shape == (51_200,)
    assert manifest["grid"]["leaf_count"] == 51_200
    assert manifest["grid"]["cell_count"] == 51_200
    assert "points" not in manifest["grid"]
    assert "edges" not in manifest["grid"]
    assert isinstance(manifest["grid"].get("topology_digest"), str)
    assert len(manifest["grid"]["topology_digest"]) == 16

    # Particles: 25,600 solid + 51,200 fluid = 76,800 particles stored 100% as <f4 + uint8 phase_ids
    positions = np.load(out_dir / "positions.npy", allow_pickle=False)
    phase_ids = np.load(out_dir / "phase_ids.npy", allow_pickle=False)
    assert positions.dtype == np.dtype("<f4")
    assert phase_ids.dtype == np.uint8
    assert positions.shape == (76_800, 3)
    assert phase_ids.shape == (76_800,)
    assert int((phase_ids == 0).sum()) == 25_600
    assert int((phase_ids == 1).sum()) == 51_200
    assert manifest["particles"]["count"] == 76_800
    assert manifest["particles"]["stored_count"] == 76_800

    # Artifact identity computed via streaming file_digest matches exact file hash & size
    identities = manifest["artifact_identity"]
    for fname in ("positions.npy", "phase_ids.npy", "octree_leaf_lower.npy", "octree_leaf_size.npy", "octree_leaf_level.npy"):
        fpath = out_dir / fname
        with fpath.open("rb") as fh:
            expected_sha = hashlib.file_digest(fh, "sha256").hexdigest()
        assert identities[fname]["sha256"] == expected_sha
        assert identities[fname]["bytes"] == fpath.stat().st_size
