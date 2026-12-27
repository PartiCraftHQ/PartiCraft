from __future__ import annotations

import numpy as np
import pytest

from particraft_preprocessing import (
    CpuOctreeForest,
    build_boundary_ports_preview,
    build_octree_from_unified_spec,
    classify_boundary_ports,
    octree_leaf_wireframe,
    octree_port_refinement_hints,
    sample_octree_box_positions,
)
from particraft_preprocessing.boundary_ports import mark_octree_port_leaves
from particraft_preprocessing.octree_preview import (
    effective_octree_adapt,
    normalize_octree_grid_adapt,
)


def test_cpu_octree_forest_level0_bounds_and_geometry() -> None:
    axes_m = {
        "x": [-1.0, -0.4, 0.2, 1.0],
        "y": [0.0, 0.5, 1.5],
        "z": [2.0, 2.5, 3.0, 4.0],
    }
    tree = CpuOctreeForest(axes_m, 0)
    assert tree.is_level0 is True
    assert tree.max_level == 0
    assert tree.scale == 1
    assert tree.span == 1
    assert tree.nroot == 3 * 2 * 3
    assert tree.nleaf == 18
    assert np.array_equal(tree.key, np.arange(18, dtype=np.int64))
    assert np.array_equal(tree.level, np.zeros(18, dtype=np.int8))
    assert np.array_equal(tree.integer_size, np.ones(18, dtype=np.int64))
    np.testing.assert_allclose(np.sum(tree.cell_volume_m3), 2.0 * 1.5 * 2.0, rtol=1e-12)

    assert tree.refine(np.ones(18, dtype=bool)) is False
    tree.balance()
    assert tree.nleaf == 18

    tree12 = CpuOctreeForest({"x": [0.0, 1.0], "y": [0.0, 1.0], "z": [0.0, 1.0]}, 12)
    assert tree12.max_level == 12
    assert tree12.is_level0 is False

    for invalid_level in (-1, 13, True, False, 1.5):
        with pytest.raises(ValueError, match="max_level"):
            CpuOctreeForest(axes_m, invalid_level)  # type: ignore[arg-type]


def test_level0_octree_empty_refinement_wireframe_and_particle_seeding() -> None:
    grid_spec = {
        "kind": "octree",
        "origin_m": [0.0, 0.0, 0.0],
        "lengths_m": [2.0, 1.5, 1.0],
        "cells": [4, 3, 2],
        "max_level": 0,
        "refinement": [],
    }
    assert effective_octree_adapt(grid_spec) is None
    norm = normalize_octree_grid_adapt(grid_spec)
    assert norm["adapt"] is False
    assert norm["refinement"] == []

    params = {
        "schema_version": "1.1",
        "solver": "coupled",
        "grid": grid_spec,
        "mpm": {"initial": {"kind": "box", "bounds_m": [0.0, 0.0, 0.0, 1.0, 1.5, 0.5], "npp_cell": [2, 2, 2]}},
        "fluid": {"initial": {"kind": "box", "bounds_m": [1.0, 0.0, 0.0, 2.0, 1.5, 1.0], "npp_cell": [2, 2, 2]}},
    }
    live_tree, seed_tree = build_octree_from_unified_spec(grid_spec, params)
    assert seed_tree is None
    assert live_tree.is_level0 is True
    assert live_tree.nleaf == 4 * 3 * 2
    assert np.all(live_tree.level == 0)

    pts, edges, total_edges = octree_leaf_wireframe(live_tree.lower_m, live_tree.size_m)
    assert len(pts) == 5 * 4 * 3
    expected_edges = 4 * 4 * 3 + 5 * 3 * 3 + 5 * 4 * 2
    assert total_edges == expected_edges
    assert len(edges) == expected_edges

    solid_pts, err = sample_octree_box_positions(
        live_tree,
        {"bounds_m": [0.0, 0.0, 0.0, 1.0, 1.5, 0.5]},
        (2, 2, 2),
        100_000,
    )
    assert err is None
    assert solid_pts is not None
    assert solid_pts.shape == (2 * 3 * 1 * 8, 3)


def test_level0_octree_with_boundary_ports_preview_and_no_refinement() -> None:
    grid_spec = {
        "kind": "octree",
        "origin_m": [0.0, 0.0, 0.0],
        "lengths_m": [2.0, 1.0, 1.0],
        "cells": [4, 2, 2],
        "max_level": 0,
        "refinement": [],
    }
    case_doc = {
        "schema_version": "1.1",
        "solver": "coupled",
        "grid": grid_spec,
        "fluid": {"material": {"density_kg_m3": 1000.0}},
        "boundary": {
            "inlets": [
                {
                    "name": "nozzle_disk",
                    "shape": "disk",
                    "center_m": [0.3, 0.5, 0.8],
                    "normal": [0.6, 0.0, -0.8],
                    "radius_m": 0.05,
                    "flow_rate_m3_s": 0.01,
                },
                {
                    "name": "xmin_win",
                    "plane": "x_min",
                    "bounds_m": [0.0, 0.25, 0.3, 0.0, 0.75, 0.7],
                    "velocity_m_s": [1.0, 0.0, 0.0],
                },
            ],
            "outlets": [
                {
                    "name": "sump_cyl",
                    "shape": "cylinder",
                    "center_a_m": [1.7, 0.5, 0.05],
                    "center_b_m": [1.7, 0.5, 0.25],
                    "radius_m": 0.04,
                    "outlet_mode": "pressure_zero",
                },
                {
                    "name": "zmax_open",
                    "plane": "z_max",
                    "outlet_mode": "pressure_zero",
                },
            ],
        },
    }

    tree, seed = build_octree_from_unified_spec(grid_spec, case_doc)
    assert seed is None
    assert tree.max_level == 0
    assert tree.nleaf == 16
    assert np.all(tree.level == 0)

    ports = build_boundary_ports_preview(case_doc)
    assert len(ports) == 4
    for port in ports:
        assert port["recommended_octree_level"] == 0
        assert len(port["mesh"]["vertices"]) >= 4
        assert len(port["mesh"]["triangles"]) >= 2
        assert port["arrow"]["length_m"] > 0.0

    assert octree_port_refinement_hints(case_doc) == []
    marked = mark_octree_port_leaves(
        tree.lower_m,
        tree.size_m,
        tree.level,
        0,
        0,
        case_doc,
        np.array([0.0, 0.0, 0.0]),
        np.array([2.0, 1.0, 1.0]),
        [0.5, 0.5, 0.5],
    )
    assert not np.any(marked)

    cls_res = classify_boundary_ports(case_doc)
    assert cls_res["full_outlet_planes"] == ["z_max"]
    assert cls_res["window_inlet_planes"] == ["x_min"]
    assert len(cls_res["interior_inlets"]) == 1
    assert len(cls_res["interior_outlets"]) == 1
