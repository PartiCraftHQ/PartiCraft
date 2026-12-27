import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest

from particraft_cad.sdk import (
    Scene,
    box,
    cone,
    cut,
    cylinder,
    extrude_polygon,
    fuse,
    loft_sections,
    revolve_polygon,
    sphere,
)
from particraft_cad.service import dispatch


class SdkSceneAndPerformanceTest(unittest.TestCase):
    def setUp(self):
        workspace = TemporaryDirectory(dir=os.environ.get("PARTICRAFT_CAD_TEST_ROOT"))
        self.addCleanup(workspace.cleanup)
        self.workspace = Path(workspace.name)

    def test_shape_helpers_and_forgiving_builders(self):
        b1 = box(40, 30, 10, center=(0, 0, 5))
        self.assertAlmostEqual(b1.Volume(), 12000.0, places=3)
        self.assertGreater(b1.Area(), 0.0)
        self.assertEqual(b1.Bounds()["size"], [40.0, 30.0, 10.0])

        # Swapped corners in box(p1=..., p2=...) should never fail
        b2 = box(p1=(10, 20, 30), p2=(-10, -20, 0))
        self.assertAlmostEqual(b2.Volume(), 20.0 * 40.0 * 30.0, places=3)

        hole = cylinder(3, 20, origin=(0, 0, -5))
        drilled = cut(b1, hole)
        self.assertLess(drilled.Volume(), b1.Volume())

        merged = fuse(sphere(5, center=(0, 0, 0)), cone(5, 2, 10, origin=(0, 0, 0)))
        self.assertGreater(merged.Volume(), 0.0)

        prism = extrude_polygon([(0, 0), (20, 0), (20, 10), (0, 10)], 5, plane="xy")
        self.assertAlmostEqual(prism.Volume(), 1000.0, places=3)

        ring = revolve_polygon([(10, 0), (14, 0), (14, 6), (10, 6)], angle_deg=360.0, plane="xz")
        self.assertGreater(ring.Volume(), 0.0)

    def test_multi_stage_curved_hull_364_parts_under_two_seconds_with_cache_and_live_steps(self):
        t0 = time.perf_counter()
        scene = Scene("货船与集装箱水面场景", workspace=self.workspace)
        water = box(360000, 140000, 12000, origin=(-180000, -70000, -12000))
        scene.add(
            "water", water, label="水面", material="water", phase="fluid",
            color="#1f7fbf", step="构建水域环境",
        )
        hull = loft_sections(
            [
                (-90000, [(-4000, 0), (-7000, 14000), (7000, 14000), (4000, 0)]),
                (-50000, [(-13000, 0), (-16000, 14000), (16000, 14000), (13000, 0)]),
                (50000, [(-13000, 0), (-16000, 14000), (16000, 14000), (13000, 0)]),
                (92000, [(-1500, 4000), (-4500, 15500), (4500, 15500), (1500, 4000)]),
            ],
            axis="x",
            ruled=False,
        )
        self.assertGreater(hull.Volume(), 1e12)
        scene.add(
            "hull", hull, label="船体", material="steel", phase="solid",
            color="#243447", step="放样生成 182m 流线型船体",
        )
        bridge = box(16000, 26000, 18000, origin=(-75000, -13000, 14000))
        funnel = cylinder(2200, 9000, origin=(-80000, 0, 26000))
        scene.add("bridge", bridge, label="驾驶楼", material="steel", color="#f1f5f9")
        scene.add("funnel", funnel, label="烟囱", material="steel", color="#d9480f", step="安装驾驶楼与烟囱")

        proto = box(12000, 2440, 2590)
        palette = ["#d9483b", "#2563eb", "#16a34a", "#ea580c", "#eab308", "#0891b2"]
        idx = 0
        for bx in range(-48000, 60000, 13200):
            for by in range(-12500, 12501, 2700):
                for bz in range(4):
                    idx += 1
                    scene.add(
                        f"cnt_{idx}",
                        proto,
                        label=f"集装箱-{idx}",
                        material="steel",
                        color=palette[idx % len(palette)],
                        translation_mm=[bx, by - 1220, 14000 + bz * 2620],
                    )
        published = scene.publish(f"完成 {idx} 个集装箱装载")
        build_elapsed = time.perf_counter() - t0

        self.assertIsInstance(published, dict)
        self.assertEqual(published["document"]["revision"], 4)
        self.assertEqual(len(published["instance_ids"]), idx + 4)
        self.assertLess(len(str(published)), 1200)
        self.assertIn(f"'part_count': {idx + 4}", str(published))
        self.assertIn("'measurements':", str(published))
        self.assertLess(build_elapsed, 2.0, f"Expected < 2.0s for 4-stage 364-part scene, got {build_elapsed:.3f}s")

        # Verify cached get_document is fast and preserves instance_ids and color_rgb
        t_doc = time.perf_counter()
        doc_reply = dispatch(self.workspace, {"action": "get_document", "document_id": published["document"]["id"]})
        doc_elapsed = time.perf_counter() - t_doc
        self.assertTrue(doc_reply["ok"])
        self.assertLess(doc_elapsed, 0.25)
        assembly_feat = doc_reply["result"]["document"]["parameters"]["features"][-1]
        self.assertEqual(assembly_feat["kind"], "assembly")
        self.assertIn("color_rgb", assembly_feat["instances"][0])

        # Verify workspace_state exposes completed live_status steps
        ws_reply = dispatch(self.workspace, {"action": "workspace_state"})
        self.assertTrue(ws_reply["ok"])
        live = ws_reply["result"].get("live_status")
        self.assertIsNotNone(live)
        self.assertEqual(live["status"], "completed")
        self.assertGreaterEqual(len(live["steps"]), 5)

        # Verify automatic STEP deliverable was exported cleanly
        exported = self.workspace / published["export_path"]
        self.assertEqual(exported.read_bytes(), (self.workspace / "models/货船与集装箱水面场景.step").read_bytes())

        # Verify intermediate revision playback via get_document(revision=1) vs revision=4
        rev1 = dispatch(
            self.workspace,
            {"action": "get_document", "document_id": published["document"]["id"], "revision": 1},
        )
        self.assertTrue(rev1["ok"])
        self.assertEqual(rev1["result"]["document"]["revision"], 1)
        rev1_instances = rev1["result"]["document"]["parameters"]["features"][-1]["instances"]
        self.assertEqual(len(rev1_instances), 1)

    def test_scene_resume_across_two_stages_preserves_parts_and_exports_step(self):
        s1 = Scene("两阶段装配模型", workspace=self.workspace)
        s1.add("base", box(100, 80, 12, origin=(-50, -40, 0)), label="底板", material="steel", phase="solid")
        s1.add("unit_proto", box(16, 16, 16), label="标准模块", material="aluminum", phase="solid")
        p1 = s1.publish("完成第一阶段底板")
        doc_id = p1["document"]["id"]
        self.assertEqual(p1["document"]["revision"], 1)
        self.assertEqual(len(p1["instance_ids"]), 2)

        s2 = Scene("两阶段装配模型", workspace=self.workspace, resume=True)
        self.assertEqual(s2.document_id, doc_id)
        self.assertEqual(s2.expected_revision, 1)
        s2.add("pillar", cylinder(10, 45, origin=(0, 0, 12)), label="立柱", material="steel", phase="solid")
        s2.add("unit_2", source="unit_proto", label="模块副本", material="aluminum", translation_mm=[25, 0, 12])
        p2 = s2.publish("完成第二阶段装配")
        self.assertEqual(p2["document"]["id"], doc_id)
        self.assertEqual(p2["document"]["revision"], 2)
        self.assertEqual(len(p2["instance_ids"]), 4)
        self.assertNotEqual(p1["export_path"], p2["export_path"])
        self.assertTrue((self.workspace / p1["export_path"]).is_file())
        self.assertEqual(
            (self.workspace / p2["export_path"]).read_bytes(),
            (self.workspace / "models/两阶段装配模型.step").read_bytes(),
        )


if __name__ == "__main__":
    unittest.main()
