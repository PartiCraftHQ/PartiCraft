from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

import numpy as np

from particraft_cad.preprocess import SOLVER_INPUT_DOCUMENT_ID, _preview as cad_build_preview
from particraft_cad.result_preview import load_result_frame, load_result_frame_binary
from particraft_preprocessing.octree_preview import (
    build_octree_from_unified_spec,
    octree_leaf_wireframe,
    sample_octree_box_positions,
)
from tianix_solver_mcp import input_preview
from tianix_solver_mcp.full_results import UNIFIED_SOLVER


def _write_minimal_water_state(path: Path, positions_m: list[list[float]], **extra_arrays: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    pts = np.asarray(positions_m, dtype=np.float32)
    n = len(pts)
    np.savez_compressed(
        path,
        coordinates=pts,
        velocity=np.zeros((n, 3), dtype=np.float32),
        pressure=np.zeros(n, dtype=np.float32),
        volume=np.full(n, 1.0e-6, dtype=np.float32),
        step=np.asarray(0, dtype=np.int32),
        time_s=np.asarray(0.0, dtype=np.float64),
        **extra_arrays,
    )


class TestUniversalGridDisplay(unittest.TestCase):
    def test_cpu_octree_2_to_1_balance_box_cylinder_and_adapt(self) -> None:
        doc = {
            "grid": {
                "kind": "octree",
                "axes_m": {
                    "x": [0.0, 0.2, 0.5, 1.0],
                    "y": [0.0, 0.5, 1.0],
                    "z": [0.0, 0.5, 1.0],
                },
                "max_level": 3,
                "refinement": [
                    {
                        "level": 3,
                        "bounds_m": [0.0, 0.0, 0.0, 0.1, 0.25, 0.25],
                    },
                    {
                        "level": 2,
                        "cylinder": {
                            "center_xy_m": [0.75, 0.5],
                            "radius_m": 0.15,
                            "z_range_m": [0.0, 0.6],
                        },
                    },
                ],
                "particle_refinement": [
                    {
                        "level": 3,
                        "bounds_m": [0.2, 0.1, 0.1, 0.45, 0.45, 0.45],
                    }
                ],
                "adapt": {
                    "every_steps": 5,
                    "wall_layers": 1,
                    "surface": {"level": 2, "band_cells": 1},
                },
            },
            "fluid": {
                "initial": {
                    "kind": "box",
                    "bounds_m": [0.2, 0.1, 0.1, 0.45, 0.45, 0.45],
                    "npp_cell": [1, 1, 1],
                }
            },
        }
        live_tree, seed_tree = build_octree_from_unified_spec(doc["grid"], doc)
        self.assertEqual([len(live_tree.axes_m[a]) for a in "xyz"], [4, 3, 3])
        self.assertIsNotNone(seed_tree)
        self.assertGreater(live_tree.nleaf, 12)
        self.assertGreater(seed_tree.nleaf, live_tree.nleaf)

        # Verify 2:1 balance: adjacent leaves sharing any face/edge/corner must differ by at most 1 level
        lo_m = live_tree.lower_m
        hi_m = lo_m + live_tree.size_m
        lv = live_tree.level.astype(np.int32)
        eps = 1.0e-9
        touch_x = (lo_m[:, None, 0] <= hi_m[None, :, 0] + eps) & (hi_m[:, None, 0] >= lo_m[None, :, 0] - eps)
        touch_y = (lo_m[:, None, 1] <= hi_m[None, :, 1] + eps) & (hi_m[:, None, 1] >= lo_m[None, :, 1] - eps)
        touch_z = (lo_m[:, None, 2] <= hi_m[None, :, 2] + eps) & (hi_m[:, None, 2] >= lo_m[None, :, 2] - eps)
        neighbors = touch_x & touch_y & touch_z
        max_jump = int(np.max(np.abs(lv[:, None] - lv[None, :])[neighbors]))
        self.assertLessEqual(max_jump, 1)

        pts, edges, total_edges = octree_leaf_wireframe(lo_m, live_tree.size_m)
        self.assertEqual(pts.ndim, 2)
        self.assertEqual(pts.shape[1], 3)
        self.assertEqual(edges.ndim, 2)
        self.assertEqual(edges.shape[1], 2)
        self.assertEqual(total_edges, len(edges))
        self.assertLess(len(edges), 12 * live_tree.nleaf)

        seeded, reason = sample_octree_box_positions(
            seed_tree or live_tree,
            {"bounds_m": [0.0, 0.0, 0.0, 0.2, 0.5, 0.5]},
            (2, 2, 2),
            100_000,
        )
        self.assertIsNone(reason)
        self.assertIsNotNone(seeded)
        self.assertGreater(len(seeded), 8)

    def test_preprocess_preview_preserves_exact_uniform_orthogonal_and_octree_grids(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            # 1) 37x29x19 uniform grid -> exact 38, 30, 20 coordinates (no 24-line or 12-line truncation!)
            uniform_doc = {
                "grid": {
                    "kind": "uniform",
                    "origin_m": [0.0, -0.1, 0.05],
                    "lengths_m": [0.925, 0.725, 0.475],
                    "cells": [37, 29, 19],
                },
                "mpm": {
                    "initial": {
                        "kind": "box",
                        "bounds_m": [0.0, 0.0, 0.05, 0.2, 0.2, 0.25],
                        "npp_cell": [1, 1, 1],
                    }
                },
            }
            u_built = input_preview.build(
                ws, uniform_doc, validation_id="v-u", input_path="u.yaml", solver_id=UNIFIED_SOLVER
            )
            self.assertIsNotNone(u_built)
            u_mpath, _ = u_built
            u_prev = cad_build_preview(
                ws,
                {
                    "document_id": SOLVER_INPUT_DOCUMENT_ID,
                    "manifest_path": u_mpath.relative_to(ws).as_posix(),
                },
            )["preview"]
            self.assertEqual(u_prev["grid_kind"], "uniform")
            self.assertEqual(u_prev["cell_count"], 37 * 29 * 19)
            self.assertEqual(len(u_prev["axes_mm"]["x"]), 38)
            self.assertEqual(len(u_prev["axes_mm"]["y"]), 30)
            self.assertEqual(len(u_prev["axes_mm"]["z"]), 20)

            # 2) Graded orthogonal grid -> exact non-uniform spacing preserved
            ortho_x = [0.0, 0.05, 0.1, 0.11, 0.12, 0.13, 0.14, 0.2, 0.35]
            ortho_doc = {
                "grid": {
                    "kind": "orthogonal",
                    "axes_m": {
                        "x": ortho_x,
                        "y": [0.0, 0.04, 0.08, 0.16],
                        "z": [0.0, 0.025, 0.05, 0.15],
                    },
                },
                "fluid": {
                    "initial": {
                        "kind": "box",
                        "bounds_m": [0.1, 0.0, 0.0, 0.14, 0.08, 0.05],
                        "npp_cell": [1, 1, 1],
                    }
                },
            }
            o_built = input_preview.build(
                ws, ortho_doc, validation_id="v-o", input_path="o.yaml", solver_id=UNIFIED_SOLVER
            )
            self.assertIsNotNone(o_built)
            o_mpath, _ = o_built
            o_prev = cad_build_preview(
                ws,
                {
                    "document_id": SOLVER_INPUT_DOCUMENT_ID,
                    "manifest_path": o_mpath.relative_to(ws).as_posix(),
                },
            )["preview"]
            self.assertEqual(o_prev["grid_kind"], "orthogonal")
            self.assertEqual(o_prev["cell_count"], 8 * 3 * 3)
            self.assertTrue(np.allclose(o_prev["axes_mm"]["x"], [v * 1000.0 for v in ortho_x]))

            # 3) Octree grid -> supported_layers includes 'grid', full wireframe emitted in grid_edges_mm
            oct_doc = {
                "grid": {
                    "kind": "octree",
                    "origin_m": [0.0, 0.0, 0.0],
                    "lengths_m": [1.0, 1.0, 1.0],
                    "cells": [2, 2, 2],
                    "max_level": 2,
                    "refinement": [
                        {"level": 2, "bounds_m": [0.0, 0.0, 0.0, 0.25, 0.25, 0.25]}
                    ],
                },
                "fluid": {
                    "initial": {
                        "kind": "box",
                        "bounds_m": [0.0, 0.0, 0.0, 0.25, 0.25, 0.25],
                        "npp_cell": [1, 1, 1],
                    }
                },
            }
            self.assertEqual(input_preview.supported_layers(oct_doc, UNIFIED_SOLVER), ("grid", "particles"))
            oct_built = input_preview.build(
                ws, oct_doc, validation_id="v-oct", input_path="oct.yaml", solver_id=UNIFIED_SOLVER
            )
            self.assertIsNotNone(oct_built)
            oct_mpath, _ = oct_built
            self.assertTrue((oct_mpath.parent / "octree_leaf_lower.npy").is_file())
            self.assertTrue((oct_mpath.parent / "octree_leaf_size.npy").is_file())
            self.assertTrue((oct_mpath.parent / "octree_leaf_level.npy").is_file())
            self.assertFalse((oct_mpath.parent / "octree_points.npy").is_file())
            self.assertFalse((oct_mpath.parent / "octree_edges.npy").is_file())
            oct_prev = cad_build_preview(
                ws,
                {
                    "document_id": SOLVER_INPUT_DOCUMENT_ID,
                    "manifest_path": oct_mpath.relative_to(ws).as_posix(),
                },
            )["preview"]
            self.assertEqual(oct_prev["grid_kind"], "octree")
            self.assertGreater(oct_prev["cell_count"], 8)
            self.assertEqual(oct_prev["octree_max_level"], 2)
            self.assertGreaterEqual(len(oct_prev["grid_edges_mm"]), 12 * 6)
            self.assertEqual(len(oct_prev["grid_edges_mm"]) % 6, 0)

    def test_result_preview_json_binary_and_legacy_yaml_grid_reconstruction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            imp = ws / "results" / "imported-aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
            out = imp / "output"
            frames = imp / "frames"
            frames.mkdir(parents=True, exist_ok=True)
            out.mkdir(parents=True, exist_ok=True)

            # Initial octree at step 0: 8 leaves (2x2x2 of size 0.5m)
            lo_0 = np.array(
                [[ix * 0.5, iy * 0.5, iz * 0.5] for ix in range(2) for iy in range(2) for iz in range(2)],
                dtype=np.float32,
            )
            sz_0 = np.full((8, 3), 0.5, dtype=np.float32)
            np.savez_compressed(
                out / "static_topology.npz",
                format_version=np.asarray(1, dtype=np.int32),
                grid_kind=np.asarray("octree"),
                grid_origin_m=np.array([0.0, 0.0, 0.0], dtype=np.float64),
                grid_axes_x_m=np.array([0.0, 0.5, 1.0], dtype=np.float64),
                grid_axes_y_m=np.array([0.0, 0.5, 1.0], dtype=np.float64),
                grid_axes_z_m=np.array([0.0, 0.5, 1.0], dtype=np.float64),
                octree_leaf_lower_m=lo_0,
                octree_leaf_size_m=sz_0,
                octree_leaf_level=np.zeros(8, dtype=np.uint8),
                octree_max_level=np.asarray(1, dtype=np.int32),
            )
            _write_minimal_water_state(out / "step-000000" / "water_state.npz", [[0.25, 0.25, 0.25]])

            # Step 10: dynamic octree refines first octant into 8 sub-leaves -> 15 leaves total!
            sub_lo = np.array(
                [[ix * 0.25, iy * 0.25, iz * 0.25] for ix in range(2) for iy in range(2) for iz in range(2)],
                dtype=np.float32,
            )
            sub_sz = np.full((8, 3), 0.25, dtype=np.float32)
            lo_10 = np.vstack([sub_lo, lo_0[1:]])
            sz_10 = np.vstack([sub_sz, sz_0[1:]])
            _write_minimal_water_state(
                out / "step-000010" / "water_state.npz",
                [[0.125, 0.125, 0.125]],
                octree_leaf_lower_m=lo_10,
                octree_leaf_size_m=sz_10,
                octree_max_level=np.asarray(2, dtype=np.int32),
            )

            rel0 = "results/imported-aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa/frames/000000.json"
            rel1 = "results/imported-aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa/frames/000001.json"
            (frames / "000000.json").write_text(
                json.dumps(
                    {
                        "schema": "particraft.unified-dual-phase-frame/1",
                        "step": 0,
                        "time": 0.0,
                        "time_unit": "s",
                        "phases": {"water": "output/step-000000/water_state.npz"},
                    }
                ),
                encoding="utf-8",
            )
            (frames / "000001.json").write_text(
                json.dumps(
                    {
                        "schema": "particraft.unified-dual-phase-frame/1",
                        "step": 10,
                        "time": 0.1,
                        "time_unit": "s",
                        "phases": {"water": "output/step-000010/water_state.npz"},
                    }
                ),
                encoding="utf-8",
            )

            # Default include_grid=False omits heavy edges arrays; explicit include_grid=True retains full wireframe
            f0_lite = load_result_frame(ws, rel0)
            self.assertEqual(f0_lite["computational_domain"]["grid"]["kind"], "octree")
            self.assertNotIn("edges_m", f0_lite["computational_domain"]["grid"])

            f0 = load_result_frame(ws, rel0, include_grid=True)
            self.assertEqual(f0["computational_domain"]["grid"]["kind"], "octree")
            self.assertEqual(f0["computational_domain"]["grid"]["cell_count"], 8)
            self.assertEqual(len(f0["computational_domain"]["grid"]["edges_m"]), 54 * 6)

            f1 = load_result_frame(ws, rel1, include_grid=True)
            self.assertEqual(f1["computational_domain"]["grid"]["cell_count"], 15)
            self.assertEqual(f1["computational_domain"]["grid"]["max_level"], 2)
            self.assertGreater(
                len(f1["computational_domain"]["grid"]["edges_m"]),
                len(f0["computational_domain"]["grid"]["edges_m"]),
            )

            # Binary MPB1 path: load_result_frame_binary(include_grid=True) returns (header, raw_payload) with [byte_offset, float_count]
            header, raw_payload = load_result_frame_binary(ws, rel1, include_grid=True)
            byte_offset, float_count = header["computational_domain"]["grid"]["edges_binary_view"]
            self.assertEqual(byte_offset % 4, 0)
            self.assertEqual(float_count % 6, 0)
            arr_f32 = np.frombuffer(
                raw_payload,
                dtype=np.float32,
                count=float_count,
                offset=byte_offset,
            )
            self.assertTrue(np.allclose(arr_f32, f1["computational_domain"]["grid"]["edges_m"]))

            # Legacy pre-v1.7.2 YAML fallback when static_topology.npz lacks grid_* keys
            leg_imp = ws / "results" / "imported-bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
            (leg_imp / "frames").mkdir(parents=True, exist_ok=True)
            (leg_imp / "output").mkdir(parents=True, exist_ok=True)
            (leg_imp / "case.yaml").write_text(
                "\n".join(
                    [
                        "grid:",
                        "  kind: orthogonal",
                        "  axes_m:",
                        "    x: [0.0, 0.1, 0.15, 0.4]",
                        "    y: [0.0, 0.2, 0.5]",
                        "    z: [0.0, 0.1, 0.3]",
                    ]
                ),
                encoding="utf-8",
            )
            np.savez_compressed(leg_imp / "output" / "static_topology.npz", format_version=np.asarray(1, dtype=np.int32))
            _write_minimal_water_state(leg_imp / "output" / "step-000000" / "water_state.npz", [[0.12, 0.1, 0.1]])
            leg_rel = "results/imported-bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb/frames/000000.json"
            (leg_imp / "frames" / "000000.json").write_text(
                json.dumps(
                    {
                        "schema": "particraft.unified-dual-phase-frame/1",
                        "step": 0,
                        "time": 0.0,
                        "time_unit": "s",
                        "phases": {"water": "output/step-000000/water_state.npz"},
                    }
                ),
                encoding="utf-8",
            )
            f_leg = load_result_frame(ws, leg_rel)
            self.assertEqual(f_leg["computational_domain"]["grid"]["kind"], "orthogonal")
            self.assertEqual(f_leg["computational_domain"]["grid"]["cell_count"], 3 * 2 * 2)
            self.assertEqual(f_leg["computational_domain"]["grid"]["axes_m"]["x"], [0.0, 0.1, 0.15, 0.4])


if __name__ == "__main__":
    unittest.main()
