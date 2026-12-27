"""HUB-009: numeric Bounds(), multi-document publish_parts and discretization_guide / rigid overlap purge."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from uuid import uuid4

import numpy as np

from particraft_cad.errors import CadError
from particraft_cad.preprocess import preprocess
from particraft_cad.sdk import box, publish_parts, publish_shape
from particraft_cad.service import dispatch


class Hub009Test(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory(dir=os.environ.get("PARTICRAFT_CAD_TEST_ROOT"))
        self.addCleanup(tmp.cleanup)
        self.ws = Path(tmp.name)

    def test_bounds_numeric_access(self) -> None:
        bb = box(40, 30, 10, origin=(1, 2, 3)).Bounds()
        self.assertEqual(bb["size"], [40.0, 30.0, 10.0])
        xmin, ymin, zmin, xmax, ymax, zmax = bb
        self.assertEqual((xmin, ymin, zmin, xmax, ymax, zmax), (1.0, 2.0, 3.0, 41.0, 32.0, 13.0))
        self.assertEqual(bb.zmax, 13.0)
        self.assertEqual(bb.center, [21.0, 17.0, 8.0])
        self.assertAlmostEqual(bb.bounds_m[3], 0.041)
        self.assertEqual(f"{bb[3]:.1f}", "41.0")
        json.dumps(bb)

    def _publish_parts_concurrently(self, names: list[str]) -> list[dict]:
        ready = Barrier(len(names))

        def publish(item: tuple[int, str]) -> dict:
            index, name = item
            part = box(10 + index, 10, 10)
            ready.wait(timeout=30)
            return publish_parts([("p", part)], name=name, workspace=self.ws, export_step=False)["document"]

        with ThreadPoolExecutor(max_workers=len(names)) as pool:
            return list(pool.map(publish, enumerate(names)))

    def test_publish_parts_concurrent_same_name_serializes_create_and_updates(self) -> None:
        first = self._publish_parts_concurrently(["同名装配"] * 8)
        doc_id = first[0]["id"]
        self.assertEqual({doc["id"] for doc in first}, {doc_id})
        self.assertEqual(sorted(doc["revision"] for doc in first), list(range(1, 9)))

        edits = self._publish_parts_concurrently(["同名装配"] * 8)
        self.assertEqual({doc["id"] for doc in edits}, {doc_id})
        self.assertEqual(sorted(doc["revision"] for doc in edits), list(range(9, 17)))
        docs = dispatch(self.ws, {"action": "list_documents"})["result"]["documents"]
        self.assertEqual([(doc["id"], doc["revision"]) for doc in docs], [(doc_id, 16)])

    def test_publish_parts_distinct_names_keep_documents_same_name_updates(self) -> None:
        a, b = self._publish_parts_concurrently(["方案A", "方案B"])
        self.assertNotEqual(a["id"], b["id"])
        self.assertEqual([a["revision"], b["revision"]], [1, 1])
        a2 = publish_parts([("p", box(12, 10, 10))], name="方案A", workspace=self.ws, export_step=False)
        self.assertEqual(a2["document"]["id"], a["id"])
        self.assertEqual(a2["document"]["revision"], 2)
        docs = dispatch(self.ws, {"action": "list_documents"})["result"]["documents"]
        self.assertEqual(len(docs), 2)
        self.assertEqual(docs[-1]["id"], a["id"])  # latest published is active

    def test_publish_named_operation_replays_original_revision(self) -> None:
        parts = [("p", box(10, 10, 10))]
        token = str(uuid4())
        first = publish_parts(parts, name="方案", operation_id=token, workspace=self.ws, export_step=False)
        publish_parts([("p", box(20, 10, 10))], name="方案", workspace=self.ws, export_step=False)

        replay = publish_parts(parts, label=" 方案 ", operation_id=token, workspace=self.ws, export_step=False)
        self.assertEqual(replay, first)
        docs = dispatch(self.ws, {"action": "list_documents"})["result"]["documents"]
        self.assertEqual([(doc["id"], doc["revision"]) for doc in docs], [(first["document"]["id"], 2)])

    def test_named_publish_keeps_legacy_duplicates_and_explicit_uuid_priority(self) -> None:
        feature = {"id": "p", "kind": "box", "width_mm": 10, "depth_mm": 10, "height_mm": 10, "label": "同名"}
        duplicate_ids = []
        for _ in range(2):
            reply = dispatch(self.ws, {
                "action": "create_model", "features": [feature], "operation_id": str(uuid4()),
            })
            duplicate_ids.append(reply["result"]["document"]["id"])
        older, newer = duplicate_ids
        named = publish_shape(box(12, 10, 10), name="同名", workspace=self.ws, export_step=False)["document"]
        self.assertEqual((named["id"], named["revision"]), (newer, 2))

        parts = [("p", box(14, 10, 10))]
        explicit = publish_parts(
            parts, name="同名", document_id=older, workspace=self.ws, export_step=False,
        )["document"]
        self.assertEqual((explicit["id"], explicit["revision"]), (older, 2))
        with self.assertRaises(CadError) as conflict:
            publish_parts(
                parts, name="同名", document_id=older, expected_revision=1, workspace=self.ws, export_step=False,
            )
        self.assertEqual(conflict.exception.code, "revision_conflict")
        docs = dispatch(self.ws, {"action": "list_documents"})["result"]["documents"]
        self.assertEqual({doc["id"]: doc["revision"] for doc in docs}, {older: 2, newer: 2})

    def _prep(self, doc_id: str, **kw) -> dict:
        reply = preprocess(str(self.ws), {
            "action": "prepare_solver_assets", "operation_id": str(uuid4()),
            "document_id": doc_id, "expected_revision": 1, **kw,
        })
        self.assertTrue(reply["ok"], reply)
        return reply["result"]

    def test_guide_and_rigid_overlap_purge(self) -> None:
        doc = dispatch(self.ws, {"action": "create_model", "operation_id": str(uuid4()), "features": [
            {"id": "soil", "kind": "cylinder", "radius_mm": 100.0, "height_mm": 100.0},
            {"id": "pile", "kind": "box", "width_mm": 40.0, "depth_mm": 40.0, "height_mm": 160.0,
             "origin_mm": [-20.0, -20.0, 20.0]},
        ]})["result"]["document"]
        rigid = self._prep(doc["id"], role="rigid", feature_ids=["pile"])
        self.assertIn("recommended_octree_grid", rigid["discretization_guide"])
        soil = self._prep(doc["id"], role="deformable", feature_ids=["soil"], spacing_mm=10.0)
        self.assertGreater(soil["excluded_rigid_particles"], 0)
        with np.load(self.ws / soil["asset_path"]) as data:
            pts = data["positions"]
        inside = (np.abs(pts[:, 0]) < 0.02) & (np.abs(pts[:, 1]) < 0.02) & (pts[:, 2] > 0.02)
        self.assertFalse(np.any(inside))
        guide = soil["discretization_guide"]
        grid = guide["recommended_octree_grid"]
        self.assertEqual(grid["kind"], "octree")
        self.assertIn(grid["max_level"], (1, 2, 3))
        h_min = grid["lengths_m"][0] / grid["cells"][0] / (2 ** grid["max_level"])
        self.assertAlmostEqual(h_min, 2 * guide["particle_spacing_m"], places=9)
        lo, hi = grid["origin_m"], [grid["origin_m"][i] + grid["lengths_m"][i] for i in range(3)]
        tight = guide["combined_tight_bounds_m"]
        for i in range(3):
            self.assertLessEqual(lo[i], tight[i])
            self.assertGreaterEqual(hi[i], tight[i + 3])
        self.assertEqual(guide["phase_particle_counts"]["deformable"], soil["particle_count"])
        self.assertEqual(guide["recommended_uniform_grid"]["kind"], "uniform")
        # Rigid + deformable assembly synthesizes explicit contact_zones and structured octree_refinement_guide
        self.assertEqual(grid["adapt"]["mode"], "explicit")
        self.assertTrue(grid["adapt"]["contact_zones"])
        self.assertTrue(grid["adapt"]["contact_zones"][0]["near_media_only"])
        self.assertIn("octree_refinement_guide", guide)
        self.assertIn("coupled_dry_density_rule", guide["octree_refinement_guide"])
        self.assertNotIn("rigid_water_entry_clearance_rule", guide["octree_refinement_guide"])

    def test_guide_synthesizes_explicit_rules_by_role_and_warns_excessive_air_clearance(self) -> None:
        # 1. Deformable-only -> static refinement box
        doc_def = dispatch(self.ws, {"action": "create_model", "operation_id": str(uuid4()), "features": [
            {"id": "block", "kind": "box", "width_mm": 200.0, "depth_mm": 200.0, "height_mm": 100.0},
        ]})["result"]["document"]
        res_def = self._prep(doc_def["id"], role="deformable", feature_ids=["block"], spacing_mm=20.0)
        oct_def = res_def["discretization_guide"]["recommended_octree_grid"]
        self.assertIn("refinement", oct_def)
        self.assertNotIn("adapt", oct_def)
        self.assertEqual(oct_def["refinement"][0]["level"], oct_def["max_level"])

        # 2. Fluid + rigid suspended > 0.50 m above water -> liquid_surface + contact_zones + RIGID_EXCESSIVE_AIR_CLEARANCE
        doc_air = dispatch(self.ws, {"action": "create_model", "operation_id": str(uuid4()), "features": [
            {"id": "water", "kind": "box", "width_mm": 400.0, "depth_mm": 400.0, "height_mm": 200.0, "origin_mm": [0.0, 0.0, 0.0]},
            {"id": "dropper", "kind": "box", "width_mm": 80.0, "depth_mm": 80.0, "height_mm": 100.0, "origin_mm": [160.0, 160.0, 900.0]},
        ]})["result"]["document"]
        self._prep(doc_air["id"], role="rigid", feature_ids=["dropper"])
        res_fluid = self._prep(doc_air["id"], role="fluid", feature_ids=["water"], spacing_mm=40.0)
        guide_air = res_fluid["discretization_guide"]
        oct_air = guide_air["recommended_octree_grid"]
        self.assertEqual(oct_air["adapt"]["mode"], "explicit")
        self.assertIn("contact_zones", oct_air["adapt"])
        self.assertIn("liquid_surface", oct_air["adapt"])
        self.assertGreater(oct_air["adapt"]["liquid_surface"]["min_speed_m_s"], 0.0)
        self.assertEqual(len(oct_air["adapt"]["liquid_surface"]["bounds_m"]), 6)
        warn_codes = {w["code"] for w in guide_air["warnings"]}
        self.assertNotIn("RIGID_EXCESSIVE_AIR_CLEARANCE", warn_codes)


if __name__ == "__main__":
    unittest.main()
