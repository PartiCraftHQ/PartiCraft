from __future__ import annotations

import numpy as np
import pytest

from particraft_preprocessing.octree_preview import (
    CpuOctreeForest,
    build_octree_from_unified_spec,
    effective_octree_adapt,
    is_first_principles_adapt,
    morton_encode_3d,
    normalize_adapt_config,
    normalize_octree_grid_adapt,
    octree_leaf_wireframe,
)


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


def test_auto_amr_disabled_and_explicit_refinement_required() -> None:
    g_base = {"kind": "octree", "cells": [8, 4, 8], "lengths_m": [2.0, 1.0, 2.0], "max_level": 2}

    # Auto-AMR modes rejected at ANY max_level (including 0 and 2)
    for bad_mode in ("first_principles", "universal", "zz_equidistribution", "auto"):
        for ml in (0, 2):
            g_bad = {**g_base, "max_level": ml, "adapt": {"mode": bad_mode}}
            with pytest.raises(ValueError, match="OCTREE_AUTO_AMR_DISABLED"):
                effective_octree_adapt(g_bad)
            with pytest.raises(ValueError, match="OCTREE_AUTO_AMR_DISABLED"):
                build_octree_from_unified_spec(g_bad)
        with pytest.raises(ValueError, match="OCTREE_AUTO_AMR_DISABLED"):
            normalize_adapt_config({"enabled": False, "mode": bad_mode})

    # max_level == 0 static degenerate octree stays valid
    g_lvl0 = {**g_base, "max_level": 0}
    assert effective_octree_adapt(g_lvl0) is None
    t0, seed0 = build_octree_from_unified_spec(g_lvl0)
    assert seed0 is None and t0.nleaf == 8 * 4 * 8 and int(t0.level.max()) == 0

    # max_level >= 1 without refinement or explicit adapt indicators raises OCTREE_REFINEMENT_REQUIRED
    for bad_adapt in (None, True, {}, False, {"enabled": False}, {"every_steps": 5}):
        g_missing = dict(g_base)
        if bad_adapt is not None:
            g_missing["adapt"] = bad_adapt
        with pytest.raises(ValueError, match="OCTREE_REFINEMENT_REQUIRED"):
            effective_octree_adapt(g_missing)
        with pytest.raises(ValueError, match="OCTREE_REFINEMENT_REQUIRED"):
            build_octree_from_unified_spec(g_missing)

    # Static refinement without adapt -> valid static octree
    g_static = {**g_base, "refinement": [{"level": 2, "bounds_m": [0.2, 0.0, 0.2, 0.8, 1.0, 0.8]}]}
    assert effective_octree_adapt(g_static) is None

    # adapt.enabled: False with refinement -> preserved static octree
    norm_c = normalize_octree_grid_adapt(
        {**g_base, "adapt": {"enabled": False, "refinement": [{"level": 1, "bounds_m": [0.0, 0.0, 0.0, 1.0, 1.0, 1.0]}]}}
    )
    assert norm_c["adapt"] == {"enabled": False}
    assert len(norm_c["refinement"]) == 1

    # Explicit indicator dict -> normalized to mode="explicit"
    expl = normalize_adapt_config({"surface": {"level": 2, "bands_m": [0.2]}})
    assert expl is not None and expl["mode"] == "explicit" and not is_first_principles_adapt(expl)
    assert not is_first_principles_adapt(True)
    assert not is_first_principles_adapt({})


def test_new_static_refinement_shapes_sphere_slab_and_arbitrary_cylinder() -> None:
    grid = {
        "kind": "octree",
        "cells": [6, 4, 6],
        "lengths_m": [3.0, 2.0, 3.0],
        "max_level": 2,
        "refinement": [
            {"level": 2, "sphere": {"center_m": [0.5, 0.5, 0.5], "radius_m": 0.25}},
            {
                "level": 2,
                "elevation_band": {
                    "z_m": 2.5,
                    "half_thickness_m": 0.1,
                    "xy_bounds_m": [1.5, 0.0, 3.0, 2.0],
                },
            },
            {
                "level": 1,
                "slab": {"axis": "x", "min_m": 2.6, "max_m": 2.9},
            },
            {
                "level": 2,
                "cylinder": {
                    "center_xy_m": [1.5, 1.0],
                    "z_min_m": 0.2,
                    "z_max_m": 1.0,
                    "radius_m": 0.2,
                },
            },
            {
                "level": 2,
                "cylinder": {
                    "center_a_m": [0.4, 1.5, 1.5],
                    "center_b_m": [1.4, 1.5, 2.5],
                    "radius_m": 0.15,
                },
            },
        ],
    }
    tree, seed = build_octree_from_unified_spec(grid)
    assert seed is None
    assert tree.nleaf > 6 * 4 * 6
    assert int(tree.level.max()) == 2
    _assert_26n_balanced(tree)
    pts, edges, total = octree_leaf_wireframe(tree.lower_m, tree.size_m)
    assert len(pts) > 0 and len(edges) == total and total > 0

    lo, hi = tree.lower_m, tree.lower_m + tree.size_m
    for probe in (
        np.array([0.5, 0.5, 0.5]),   # sphere center
        np.array([2.2, 1.0, 2.5]),   # elevation_band
        np.array([1.5, 1.0, 0.6]),   # vertical cylinder z_min_m/z_max_m
        np.array([0.9, 1.5, 2.0]),   # inclined arbitrary-axis cylinder midpoint
    ):
        hit = np.all((lo <= probe) & (hi >= probe), axis=1)
        assert np.any(hit) and int(tree.level[hit].max()) == 2


def test_contact_zones_wildcard_active_bounds_and_near_media_only() -> None:
    base_params = {
        "schema_version": "1.1",
        "solver": "coupled",
        "time": {"end_s": 0.1, "max_dt_s": 0.01},
        "mpm": {
            "initial": {"kind": "box", "bounds_m": [0.0, 0.0, 0.0, 3.0, 1.0, 0.9]},
        },
        "rigids": [
            {
                "id": "pile_fixed",
                "geometry": {"kind": "box", "bounds_m": [0.4, 0.3, 0.5, 0.8, 0.7, 1.9]},
                "motion": {"kind": "fixed"},
            },
            {
                "id": "pile_moving",
                "geometry": {"kind": "box", "bounds_m": [2.0, 0.3, 1.5, 2.4, 0.7, 1.9]},
                "motion": {"kind": "constant_velocity", "velocity_m_s": [0.0, 0.0, -0.1]},
            },
        ],
    }

    grid_all = {
        "kind": "octree",
        "cells": [6, 2, 4],
        "lengths_m": [3.0, 1.0, 2.0],
        "max_level": 2,
        "adapt": {
            "mode": "explicit",
            "every_steps": 5,
            "contact_zones": [
                {
                    "rigids": ["*"],
                    "bands": [{"level": 2, "distance_m": 0.15}, {"level": 1, "distance_m": 0.3}],
                }
            ],
        },
    }
    t_all, _ = build_octree_from_unified_spec(grid_all, {**base_params, "grid": grid_all})
    assert t_all.nleaf > 6 * 2 * 4
    _assert_26n_balanced(t_all)

    # With near_media_only=True & media_clearance_m=0.1, high-in-air pile_moving (z>=1.5 vs media z<=0.9) is gated out!
    grid_gated = {
        **grid_all,
        "adapt": {
            "mode": "explicit",
            "every_steps": 5,
            "contact_zones": [
                {
                    "rigids": ["pile_fixed", "pile_moving"],
                    "near_media_only": True,
                    "media_clearance_m": 0.1,
                    "active_bounds_m": [0.0, 0.0, 0.0, 1.5, 1.0, 2.0],
                    "bands": [{"level": 2, "distance_m": 0.15}],
                }
            ],
        },
    }
    t_gated, _ = build_octree_from_unified_spec(grid_gated, {**base_params, "grid": grid_gated})
    assert t_gated.nleaf < t_all.nleaf
    _assert_26n_balanced(t_gated)
    lo, hi = t_gated.lower_m, t_gated.lower_m + t_gated.size_m
    high_air = np.all((lo <= np.array([2.2, 0.5, 1.7])) & (hi >= np.array([2.2, 0.5, 1.7])), axis=1)
    assert np.any(high_air) and int(t_gated.level[high_air].max()) == 0


def test_liquid_surface_spatial_window_and_quiescent_min_speed_gating() -> None:
    fluid_static = {"initial": {"kind": "box", "bounds_m": [0.0, 0.0, 0.0, 4.0, 1.0, 1.0]}}
    # Quiescent water + min_speed_m_s > 0 without bootstrap_t0: does NOT flood t=0 with fine cells
    grid_quiet = {
        "kind": "octree",
        "cells": [8, 2, 4],
        "lengths_m": [4.0, 1.0, 2.0],
        "max_level": 2,
        "adapt": {
            "mode": "explicit",
            "liquid_surface": {
                "level": 2,
                "min_speed_m_s": 0.15,
                "bounds_m": [0.0, 0.0, 0.6, 1.5, 1.0, 1.4],
            },
        },
    }
    t_quiet, _ = build_octree_from_unified_spec(grid_quiet, {"grid": grid_quiet, "fluid": fluid_static})
    assert t_quiet.nleaf == 8 * 2 * 4

    # With bootstrap_t0: true, refines ONLY inside the spatial bounds_m window
    grid_boot = {
        **grid_quiet,
        "adapt": {
            "mode": "explicit",
            "liquid_surface": {
                "level": 2,
                "min_speed_m_s": 0.15,
                "bootstrap_t0": True,
                "bounds_m": [0.0, 0.0, 0.6, 1.5, 1.0, 1.4],
            },
        },
    }
    t_boot, _ = build_octree_from_unified_spec(grid_boot, {"grid": grid_boot, "fluid": fluid_static})
    assert t_boot.nleaf > 8 * 2 * 4
    _assert_26n_balanced(t_boot)
    far_surf = np.all(
        (t_boot.lower_m <= np.array([3.6, 0.5, 1.0])) & (t_boot.lower_m + t_boot.size_m >= np.array([3.6, 0.5, 1.0])),
        axis=1,
    )
    assert np.any(far_surf) and int(t_boot.level[far_surf].max()) == 0


def test_disabled_adapt_suppresses_indicators_and_honors_static_refinement() -> None:
    box_ref = [{"level": 2, "bounds_m": [0.0, 0.0, 0.0, 0.5, 0.5, 0.5]}]
    grid_false = {
        "kind": "octree",
        "cells": [4, 2, 4],
        "lengths_m": [2.0, 1.0, 2.0],
        "max_level": 2,
        "adapt": False,
        "refinement": box_ref,
    }
    grid_dict_disabled = {
        "kind": "octree",
        "cells": [4, 2, 4],
        "lengths_m": [2.0, 1.0, 2.0],
        "max_level": 2,
        "adapt": {
            "enabled": False,
            "wall_layers": 2,
            "surface": {"level": 2, "bands_m": [0.5]},
            "refinement": box_ref,
        },
    }
    fluid_cfg = {"initial": {"kind": "box", "bounds_m": [0.0, 0.0, 0.0, 2.0, 1.0, 1.2]}}
    t1, _ = build_octree_from_unified_spec(grid_false, {"grid": grid_false, "fluid": fluid_cfg})
    t2, _ = build_octree_from_unified_spec(grid_dict_disabled, {"grid": grid_dict_disabled, "fluid": fluid_cfg})
    assert t1.nleaf == t2.nleaf
    assert t1.nleaf > 4 * 2 * 4
    far = np.all(t2.lower_m >= np.array([[1.49, 0.49, 1.49]]), axis=1)
    assert np.any(far) and np.all(t2.level[far] == 0)


def test_nonuniform_axes_negative_origin_and_tip_table_pose_path() -> None:
    for motion in (
        {"kind": "prescribed_velocity", "velocity_m_s": ["0.0", "0.0", "-0.25 * cos(pi * t)"]},
        {"kind": "prescribed_velocity", "velocity_m_s": {"table": [[0.0, 0.0, 0.0, -0.2], [0.5, 0.0, 0.0, -0.4]]}},
        {
            "kind": "pose_table",
            "pose_table": [
                {"time_s": 0.0, "translation_m": [-8.4, 5.5, -1.3]},
                {"time_s": 0.1, "translation_m": [-8.4, 5.5, -1.5]},
            ],
        },
        {
            "kind": "translation_path",
            "translation_path": [[0.0, -8.4, 5.5, -1.3], [0.1, -8.4, 5.5, -1.5]],
        },
    ):
        grid = {
            "kind": "octree",
            "axes_m": {
                "x": [-10.0, -8.5, -7.0, -5.0],
                "y": [5.0, 5.4, 6.0],
                "z": [-3.0, -2.0, -1.2, 0.0],
            },
            "max_level": 2,
            "adapt": {
                "mode": "explicit",
                "rigid_tip": {
                    "rigid": "auger_head",
                    "initial_point_m": [-8.4, 5.5, -1.3],
                    "bands": [{"level": 1, "distance_m": 0.35}, {"level": 2, "distance_m": 0.15}],
                    "point_frame": "world_initial",
                },
                "every_steps": 6,
            },
        }
        params = {
            "grid": grid,
            "time": {"end_s": 0.5, "max_dt_s": 0.01},
            "rigids": [
                {
                    "name": "auger_head",
                    "geometry": {"kind": "box", "bounds_m": [-8.6, 5.3, -1.5, -8.2, 5.7, -0.8]},
                    "motion": motion,
                }
            ],
        }
        tree, _ = build_octree_from_unified_spec(grid, params)
        assert tree.nleaf > 3 * 2 * 3
        assert np.all(tree.lower_m >= np.array([[-10.0, 5.0, -3.0]]) - 1.0e-12)
        assert np.all(tree.lower_m + tree.size_m <= np.array([[-5.0, 6.0, 0.0]]) + 1.0e-12)
        _assert_26n_balanced(tree)
