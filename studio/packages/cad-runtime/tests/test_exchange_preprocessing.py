import json
import math
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4


class CadExchangeAndPreprocessingTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(dir=os.environ.get("PARTICRAFT_CAD_TEST_ROOT"))
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name)
        self.plate = self.result(
            "create_plate", operation_id=str(uuid4()), width_mm=40, depth_mm=30,
            thickness_mm=10, hole_radius_mm=3,
        )
        self.document = {"document_id": self.plate["document"]["id"], "expected_revision": 1}

    def send(self, action, **arguments):
        child = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", "-m", "particraft_cad", str(self.workspace)],
            input=json.dumps({"action": action, **arguments}).encode("utf-8"),
            capture_output=True, timeout=30, check=True,
        )
        return json.loads(child.stdout)

    def result(self, action, **arguments):
        reply = self.send(action, **arguments)
        self.assertTrue(reply["ok"], reply)
        return reply["result"]

    def test_brep_step_and_iges_round_trip(self):
        for format_name in ("brep", "step", "iges"):
            with self.subTest(format=format_name):
                exported = self.result("export_model", **self.document, format=format_name)
                imported = self.result(
                    "import_model", source_path=exported["export_path"], operation_id=str(uuid4()),
                )
                self.assertAlmostEqual(imported["measurements"]["volume_mm3"], 12000 - 90 * math.pi, places=6)
                self.assertEqual(imported["measurements"]["bounds_mm"], self.plate["measurements"]["bounds_mm"])

    def test_cartesian_mesh_and_particles_preserve_a_hole(self):
        options = {"spacing_mm": 5, "operation_id": str(uuid4()), "particles_per_axis": 2}
        result = self.result("discretize_model", **self.document, **options)
        self.assertEqual(result["grid"]["cell_count"], 96)
        self.assertEqual(result["particles"]["count"], 752)
        self.assertEqual(self.result("discretize_model", **self.document, **options), result)
        preview = self.result("get_discretization_preview", **self.document, manifest_path=result["manifest"])["preview"]
        self.assertEqual(preview["unit"], "mm")
        self.assertEqual(len(preview["particles_mm"]), 752)
        self.assertTrue(all((x - 20) ** 2 + (y - 15) ** 2 >= 9 for x, y, _ in preview["particles_mm"]))
        self.result(
            "move_face", **self.document, face_id="top", distance_mm=1, operation_id=str(uuid4()),
        )
        stale = self.send("get_discretization_preview", **self.document, manifest_path=result["manifest"])
        self.assertEqual(stale["error"]["code"], "revision_conflict")

    def test_gmsh_independent_volume_mesh(self):
        result = self.result("mesh_model", **self.document, spacing_mm=5, operation_id=str(uuid4()))
        self.assertGreater(result["element_count"], 0)
        self.assertGreater(result["node_count"], 0)
        self.assertTrue((self.workspace / result["mesh_path"]).is_file())

    def test_project_python_publication_preserves_exact_torus(self):
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeTorus
        from particraft_cad.sdk import open_shape, publish_shape

        token = str(uuid4())
        solid = BRepPrimAPI_MakeTorus(12., 3.).Shape()
        published = publish_shape(solid, operation_id=token, workspace=self.workspace)
        self.assertAlmostEqual(published["measurements"]["volume_mm3"], 2 * math.pi ** 2 * 12 * 9, places=7)
        self.assertEqual(publish_shape(solid, operation_id=token, workspace=self.workspace), published)
        state, shape = open_shape(published["document"]["id"], expected_revision=1, workspace=self.workspace)
        self.assertFalse(shape.IsNull())
        self.assertEqual(state["revision"], 1)

    def test_overlapping_assembly_is_discretized_as_a_union(self):
        model = self.result("create_model", operation_id=str(uuid4()), features=[
            {"id": "box", "kind": "box", "width_mm": 10, "depth_mm": 10, "height_mm": 10},
            {"id": "assembly", "kind": "assembly", "instances": [
                {"id": "a", "source": "box"},
                {"id": "b", "source": "box", "translation_mm": [5, 0, 0]},
            ]},
        ])
        result = self.result(
            "discretize_model", document_id=model["document"]["id"], expected_revision=1,
            spacing_mm=5, particles_per_axis=1, operation_id=str(uuid4()),
        )
        self.assertEqual(result["particles"]["count"], 12)
        self.assertAlmostEqual(result["validation"]["source_exact_volume"], 1500 / 1e9, places=14)

    def test_discretization_preview_separates_solid_and_fluid_phases(self):
        import numpy as np

        options = {"spacing_mm": 5, "operation_id": str(uuid4()), "particles_per_axis": 2}
        result = self.result("discretize_model", **self.document, **options)
        manifest_file = self.workspace / result["manifest"]
        folder = manifest_file.parent
        manifest = json.loads(manifest_file.read_text("utf-8"))
        solid_pts = np.array([[0.001, 0.002, 0.003], [0.004, 0.005, 0.006]], dtype=np.float64)
        fluid_pts = np.array([[0.010, 0.010, 0.005]], dtype=np.float64)
        np.save(folder / "solid_positions.npy", solid_pts)
        np.save(folder / "fluid_positions.npy", fluid_pts)
        manifest["phases"] = {
            "solid": {"positions": "solid_positions.npy", "label": "Slope soil"},
            "fluid": {"positions": "fluid_positions.npy", "label": "Reservoir water"},
        }
        manifest_file.write_text(json.dumps(manifest), encoding="utf-8")

        preview = self.result(
            "get_discretization_preview", **self.document, manifest_path=result["manifest"]
        )["preview"]
        self.assertIn("phases", preview)
        self.assertEqual(preview["phases"]["solid"]["total_particles"], 2)
        self.assertEqual(preview["phases"]["solid"]["label"], "Slope soil")
        self.assertEqual(preview["phases"]["fluid"]["total_particles"], 1)
        self.assertEqual(preview["phases"]["fluid"]["label"], "Reservoir water")

    def test_publish_parts_multi_part_assembly_and_optional_operation_id(self):
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
        from particraft_cad.sdk import publish_parts, publish_shape

        single = publish_shape(
            BRepPrimAPI_MakeBox(10, 10, 10).Shape(),
            label="单体盒子", material="steel", phase="solid",
            workspace=self.workspace,
        )
        self.assertEqual(single["document"]["revision"], 1)
        self.assertEqual(single["document"]["parameters"]["features"][0]["label"], "单体盒子")

        hull = BRepPrimAPI_MakeBox(200, 40, 20).Shape()
        water = BRepPrimAPI_MakeBox(500, 200, 10).Shape()
        crate = BRepPrimAPI_MakeBox(12, 8, 8).Shape()
        parts = [
            {"id": "货船船体", "shape": hull, "label": "货船船体", "material": "steel", "phase": "solid"},
            {"id": "水域", "shape": water, "label": "水域", "material": "water", "phase": "fluid", "translation_mm": [0, 0, -10]},
        ]
        # Verify >128 assembly instances and shared shape BRep deduplication work cleanly.
        for idx in range(150):
            parts.append({
                "id": f"container_{idx}",
                "shape": crate,
                "label": f"集装箱-{idx + 1}",
                "material": "polymer",
                "phase": "solid",
                "translation_mm": [(idx % 10) * 15, (idx // 10) * 10, 20],
            })
        published = publish_parts(parts, workspace=self.workspace)
        features = published["document"]["parameters"]["features"]
        brep_features = [f for f in features if f["kind"] == "brep"]
        self.assertEqual(len(brep_features), 3)
        self.assertEqual(len(published["instance_ids"]), 152)
        self.assertEqual(features[-1]["kind"], "assembly")
        self.assertEqual(features[-1]["instances"][0]["label"], "货船船体")
        self.assertEqual(features[-1]["instances"][1]["phase"], "fluid")

