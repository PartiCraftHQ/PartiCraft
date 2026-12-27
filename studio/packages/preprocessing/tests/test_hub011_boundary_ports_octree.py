from __future__ import annotations

import math

import numpy as np

from particraft_preprocessing import (
    build_boundary_ports_preview,
    build_octree_from_unified_spec,
    classify_boundary_ports,
    octree_port_refinement_hints,
)
from particraft_preprocessing.octree_preview import CpuOctreeForest, morton_encode_3d


def _assert_26n_balanced(tree: CpuOctreeForest) -> None:
    dims = np.array([tree.nx * tree.scale, tree.ny * tree.scale, tree.nz * tree.scale], dtype=np.int64)
    directions = [
        (dx, dy, dz)
        for dz in (-1, 0, 1)
        for dy in (-1, 0, 1)
        for dx in (-1, 0, 1)
        if not (dx == 0 and dy == 0 and dz == 0)
    ]
    fine = np.flatnonzero(tree.level > 1)
    if not fine.size:
        return
    orig = tree.integer_origin[fine]
    sz = tree.integer_size[fine]
    lv = tree.level[fine]
    half = sz // 2
    for d in directions:
        q = np.empty_like(orig)
        for a in range(3):
            q[:, a] = orig[:, a] - 1 if d[a] < 0 else (orig[:, a] + sz if d[a] > 0 else orig[:, a] + half)
        valid = (
            (q[:, 0] >= 0) & (q[:, 0] < dims[0])
            & (q[:, 1] >= 0) & (q[:, 1] < dims[1])
            & (q[:, 2] >= 0) & (q[:, 2] < dims[2])
        )
        if not np.any(valid):
            continue
        qv = q[valid]
        ijk_root = qv // tree.scale
        loc = qv % tree.scale
        root_id = ijk_root[:, 0] + tree.nx * (ijk_root[:, 1] + tree.ny * ijk_root[:, 2])
        probe_key = root_id * tree.span + morton_encode_3d(loc, tree.max_level)
        owner = np.searchsorted(tree.key, probe_key, side="right") - 1
        assert np.all(tree.level[owner] >= lv[valid] - 1)


def test_s2_contract_all_port_shapes_modes_and_classification() -> None:
    case_doc = {
        "schema_version": "1.1",
        "grid": {
            "kind": "octree",
            "origin_m": [0.0, 0.0, 0.0],
            "lengths_m": [2.0, 1.0, 1.0],
            "cells": [8, 4, 4],
            "max_level": 3,
        },
        "boundary": {
            "inlets": [
                {
                    "name": "wall_rect_win",
                    "plane": "x_min",
                    "bounds_m": [0.0, 0.35, 0.4, 0.0, 0.65, 0.6],
                    "velocity_m_s": [1.5, 0.0, 0.0],
                },
                {
                    "name": "inclined_nozzle",
                    "shape": "disk",
                    "center_m": [0.4, 0.5, 0.8],
                    "normal": [1.0, 0.0, -1.0],
                    "radius_m": 0.05,
                    "flow_rate_m3_s": 0.012,
                    "active_time_s": [0.0, 0.5],
                },
            ],
            "outlets": [
                {
                    "name": "side_round_drain",
                    "plane": "x_max",
                    "center_m": [2.0, 0.5, 0.15],
                    "radius_m": 0.06,
                    "outlet_mode": "pressure_zero",
                    "unidirectional": True,
                },
                {
                    "name": "box_sump",
                    "shape": "box",
                    "bounds_m": [1.2, 0.35, 0.0, 1.4, 0.65, 0.12],
                    "outlet_mode": "pressure_specified",
                    "pressure_pa": 500.0,
                    "allow_backflow": True,
                },
                {
                    "name": "cyl_drain",
                    "shape": "cylinder",
                    "center_a_m": [1.6, 0.5, 0.02],
                    "center_b_m": [1.6, 0.5, 0.18],
                    "radius_m": 0.04,
                    "outlet_mode": "flow_rate",
                    "flow_rate_m3_s": 0.005,
                },
                {
                    "name": "top_open",
                    "plane": "z_max",
                    "outlet_mode": "pressure_zero",
                },
            ],
        },
        "stages": [
            {
                "name": "stage_grout",
                "boundary": {
                    "inlets": [
                        {
                            "name": "sphere_source",
                            "shape": "sphere",
                            "center_m": [0.9, 0.5, 0.3],
                            "radius_m": 0.05,
                            "flow_rate_m3_s": 0.002,
                        }
                    ],
                    "outlets": [
                        {
                            "name": "prism_sink",
                            "shape": "polygon_prism",
                            "vertices_xy_m": [[0.8, 0.2], [0.95, 0.2], [0.9, 0.35]],
                            "z_range_m": [0.0, 0.1],
                            "outlet_mode": "pressure_zero",
                        }
                    ],
                },
            }
        ],
    }

    ports = build_boundary_ports_preview(case_doc)
    assert len(ports) == 8
    by_id = {p["id"]: p for p in ports}

    required_keys = {
        "id", "label", "role", "placement", "plane", "shape",
        "mode", "mode_label", "unidirectional", "active_time_s",
        "center_m", "normal", "bounds_m", "arrow", "mesh",
    }
    for p in ports:
        assert required_keys.issubset(p.keys())
        assert {"origin_m", "direction", "length_m"} == set(p["arrow"].keys())
        assert {"vertices", "triangles", "outline_segments"} == set(p["mesh"].keys())
        assert len(p["mesh"]["vertices"]) >= 4
        assert len(p["mesh"]["triangles"]) >= 2
        assert len(p["mesh"]["outline_segments"]) >= 3

    nozzle = by_id["inclined_nozzle"]
    assert nozzle["role"] == "inlet"
    assert nozzle["placement"] == "interior_surface"
    assert nozzle["plane"] is None
    assert nozzle["shape"] == "disk"
    assert nozzle["mode"] == "flow_rate"
    assert "0.012" in nozzle["mode_label"]
    assert nozzle["active_time_s"] == [0.0, 0.5]
    np.testing.assert_allclose(nozzle["normal"], [math.sqrt(0.5), 0.0, -math.sqrt(0.5)], atol=1e-6)
    assert nozzle["recommended_octree_level"] == 3

    drain = by_id["side_round_drain"]
    assert drain["placement"] == "exterior_window"
    assert drain["plane"] == "x_max"
    assert drain["shape"] == "disk"
    assert drain["unidirectional"] is True

    sump = by_id["box_sump"]
    assert sump["placement"] == "interior_volume"
    assert sump["mode"] == "pressure_specified"
    assert sump["unidirectional"] is False
    assert "2-way" in sump["mode_label"]

    cyl = by_id["cyl_drain"]
    assert cyl["placement"] == "interior_volume"
    assert cyl["shape"] == "cylinder"
    assert cyl["mode"] == "flow_rate"

    hints = octree_port_refinement_hints(case_doc)
    hint_ids = {h["port_id"] for h in hints}
    assert {"inclined_nozzle", "side_round_drain", "box_sump", "cyl_drain"} <= hint_ids

    cls_info = classify_boundary_ports(case_doc)
    # x_max only has a local circular drain window, NOT a full-face open plane!
    assert cls_info["full_outlet_planes"] == ["z_max"]
    assert cls_info["window_outlet_planes"] == ["x_max"]
    assert cls_info["window_inlet_planes"] == ["x_min"]
    assert len(cls_info["interior_inlets"]) == 2
    assert len(cls_info["interior_outlets"]) == 3


def test_cpu_octree_dry_bed_inclined_nozzle_and_local_sump_refinement() -> None:
    grid = {
        "kind": "octree",
        "origin_m": [0.0, 0.0, 0.0],
        "lengths_m": [2.0, 2.0, 2.0],
        "cells": [4, 4, 4],
        "max_level": 3,
        "adapt": {
            "mode": "explicit",
            "every_steps": 5,
            "liquid_surface": {
                "level": 2,
                "min_speed_m_s": 0.15,
                "bounds_m": [0.0, 0.0, 0.0, 2.0, 2.0, 2.0],
            },
        },
    }
    dry_bed_case = {
        "schema_version": "1.1",
        "solver": "coupled",
        "grid": grid,
        "fluid": {"material": {"density_kg_m3": 1000.0}},
        "boundary": {
            "inlets": [
                {
                    "name": "tiny_nozzle",
                    "shape": "disk",
                    "center_m": [0.25, 0.25, 1.75],
                    "normal": [0.6, 0.0, -0.8],
                    "radius_m": 0.05,
                    "flow_rate_m3_s": 0.008,
                }
            ],
            "outlets": [
                {
                    "name": "sump_cyl",
                    "shape": "cylinder",
                    "center_m": [1.75, 1.75, 0.15],
                    "axis": "z",
                    "length_m": 0.2,
                    "radius_m": 0.05,
                    "outlet_mode": "pressure_zero",
                }
            ],
        },
    }
    tree, seed = build_octree_from_unified_spec(grid, dry_bed_case)
    assert seed is None
    assert tree.nleaf > 64
    _assert_26n_balanced(tree)

    lo = tree.lower_m
    hi = lo + tree.size_m
    nozzle_pt = np.array([0.25, 0.25, 1.75])
    sump_pt = np.array([1.75, 1.75, 0.15])
    far_pt = np.array([1.75, 0.25, 1.75])

    in_nozzle = np.all((lo <= nozzle_pt) & (hi >= nozzle_pt), axis=1)
    in_sump = np.all((lo <= sump_pt) & (hi >= sump_pt), axis=1)
    in_far = np.all((lo <= far_pt) & (hi >= far_pt), axis=1)
    assert np.any(in_nozzle) and int(tree.level[in_nozzle].max()) == 3
    assert np.any(in_sump) and int(tree.level[in_sump].max()) == 3
    assert np.any(in_far) and int(tree.level[in_far].max()) < 3

    # Static octree with adapt: False and explicit static refinement must NOT auto-refine ports
    static_grid = {
        **{k: v for k, v in grid.items() if k != "adapt"},
        "adapt": False,
        "refinement": [{"level": 1, "bounds_m": [1.5, 0.0, 1.5, 2.0, 0.5, 2.0]}],
    }
    static_tree, _ = build_octree_from_unified_spec(static_grid, {**dry_bed_case, "grid": static_grid})
    s_lo, s_hi = static_tree.lower_m, static_tree.lower_m + static_tree.size_m
    s_nozzle = np.all((s_lo <= nozzle_pt) & (s_hi >= nozzle_pt), axis=1)
    assert np.any(s_nozzle) and int(static_tree.level[s_nozzle].max()) == 0


def test_inlet_keyframe_modes():
    frames = [{"flow_rate_m3_s": 0.0}, {"value": 1.0}, {"velocity_m_s": [1, 0, 0]}]
    ports = [dict(plane="x_min", keyframes=[dict(time_s=0, **frame)]) for frame in frames]
    preview = build_boundary_ports_preview(dict(boundary=dict(inlets=ports)), [0, 0, 0, 1, 1, 1])
    assert [port["mode"] for port in preview] == ["flow_rate", "flow_rate", "velocity"]
