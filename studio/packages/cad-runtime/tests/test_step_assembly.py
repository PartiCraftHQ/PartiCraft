from io import BytesIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from OCP.gp import gp_Trsf, gp_Vec
from OCP.IFSelect import IFSelect_RetDone
from OCP.Quantity import Quantity_Color, Quantity_TOC_RGB
from OCP.STEPCAFControl import STEPCAFControl_Writer
from OCP.TCollection import TCollection_ExtendedString
from OCP.TDataStd import TDataStd_Name
from OCP.TDocStd import TDocStd_Document
from OCP.TopLoc import TopLoc_Location
from OCP.XCAFDoc import XCAFDoc_ColorSurf, XCAFDoc_DocumentTool

from particraft_cad.exchange import exchange
from particraft_cad.model import build_model
from particraft_cad.service import dispatch


def located(x, y, z):
    transform = gp_Trsf()
    transform.SetTranslation(gp_Vec(x, y, z))
    return TopLoc_Location(transform)


class StepAssemblyTest(unittest.TestCase):
    def test_native_model_exports_nested_reused_definition_and_flattened_step(self):
        features = [
            {"id": "plate", "kind": "box", "width_mm": 4, "depth_mm": 3, "height_mm": 2,
             "label": "PartiCraft Plate", "color_rgb": [0.1, 0.7, 0.2]},
            {"id": "pair", "kind": "assembly", "label": "Twin Plate", "instances": [
                {"id": "first", "source": "plate", "label": "Fixed plate"},
                {"id": "second", "source": "plate", "label": "Turned plate",
                 "rotation": {"angle_deg": 90, "axis_direction": [0, 0, 1]},
                 "translation_mm": [{"parameter": "offset"}, 0, 0]},
            ]},
            {"id": "root", "kind": "assembly", "label": "Main Frame", "instances": [
                {"id": "subassembly", "source": "pair", "label": "Plate subassembly",
                 "translation_mm": [2, 20, 0]},
            ]},
        ]
        with TemporaryDirectory(dir=os.environ.get("PARTICRAFT_CAD_TEST_ROOT")) as directory:
            workspace = Path(directory) / "装配验收"
            workspace.mkdir()
            created = dispatch(workspace, {"action": "create_model", "operation_id": str(uuid4()),
                                           "features": features, "variables": {"offset": 10}})
            self.assertTrue(created["ok"], created)
            baseline = created["result"]
            document = baseline["document"]
            export = {"action": "export_model", "format": "step", "document_id": document["id"],
                      "expected_revision": document["revision"]}
            outputs = {}
            for mode in ("assembly", "flattened"):
                with self.subTest(mode=mode):
                    exported = exchange(str(workspace), {**export, "step_mode": mode})
                    self.assertTrue(exported["ok"], exported)
                    receipt = exported["result"]
                    outputs[mode] = receipt["export_path"]
                    self.assertEqual(receipt["step_mode"], mode)
                    reopened = exchange(str(workspace), {"action": "import_model", "operation_id": str(uuid4()),
                                                        "source_path": receipt["export_path"]})
                    self.assertTrue(reopened["ok"], reopened)
                    result = reopened["result"]
                    self.assertAlmostEqual(result["measurements"]["volume_mm3"], 48, places=8)
                    self.assertEqual(result["measurements"]["bounds_mm"], baseline["measurements"]["bounds_mm"])
                    if mode == "flattened":
                        self.assertNotIn("assembly_hierarchy", result["import"]["retained"])
                        continue
                    self.assertEqual(result["import"]["assembly_import"], "xcaf_verified")
                    part, pair, root = result["document"]["parameters"]["features"]
                    self.assertEqual([part["label"], pair["label"], root["label"]],
                                     ["PartiCraft Plate", "Twin Plate", "Main Frame"])
                    for actual, expected in zip(part["color_rgb"], [0.1, 0.7, 0.2], strict=True):
                        self.assertAlmostEqual(actual, expected, places=7)
                    self.assertEqual([item["source"] for item in pair["instances"]], [part["id"], part["id"]])
                    self.assertEqual(pair["instances"][1]["label"], "Turned plate")
                    self.assertAlmostEqual(pair["instances"][1]["rotation"]["angle_deg"], 90, places=7)
                    self.assertEqual(root["instances"][0]["source"], pair["id"])
            self.assertNotEqual(outputs["assembly"], outputs["flattened"])
            stale = exchange(str(workspace), {**export, "expected_revision": 2})
            self.assertEqual(stale["error"]["code"], "revision_conflict")

    def test_import_preserves_nested_instances_and_part_color_on_unicode_path(self):
        doc = TDocStd_Document(TCollection_ExtendedString("BinXCAF"))
        shapes = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
        colors = XCAFDoc_DocumentTool.ColorTool_s(doc.Main())
        shape = build_model([{"id": "part", "kind": "box", "width_mm": 4, "depth_mm": 3, "height_mm": 2}])
        part = shapes.AddShape(shape, False)
        TDataStd_Name.Set_s(part, TCollection_ExtendedString("Specimen"))
        colors.SetColor(part, Quantity_Color(0.8, 0.1, 0.2, Quantity_TOC_RGB), XCAFDoc_ColorSurf)
        pair = shapes.NewShape()
        for index, x in enumerate((0, 10), start=1):
            component = shapes.AddComponent(pair, part, located(x, 0, 0))
            TDataStd_Name.Set_s(component, TCollection_ExtendedString(f"Part {index}"))
        root = shapes.NewShape()
        shapes.AddComponent(root, pair, located(2, 20, 0))
        shapes.UpdateAssemblies()
        writer = STEPCAFControl_Writer()
        self.assertTrue(writer.Transfer(doc))
        stream = BytesIO()
        self.assertEqual(writer.WriteStream(stream), IFSelect_RetDone)

        with TemporaryDirectory(dir=os.environ.get("PARTICRAFT_CAD_TEST_ROOT")) as directory:
            source = Path(directory) / "装配.step"
            source.write_bytes(stream.getvalue())
            result = exchange(directory, {"action": "import_model", "source_path": source.name,
                                          "operation_id": str(uuid4())})
            self.assertTrue(result["ok"], result)
            result = result["result"]
            self.assertEqual(result["import"]["assembly_import"], "xcaf_verified")
            self.assertIn("object_colors", result["import"]["retained"])
            self.assertIn("assembly_hierarchy", result["import"]["retained"])
            part, pair, root = result["document"]["parameters"]["features"]
            self.assertEqual(part["label"], "Specimen")
            for actual, expected in zip(part["color_rgb"], [0.8, 0.1, 0.2], strict=True):
                self.assertAlmostEqual(actual, expected, places=7)
            self.assertEqual([instance["source"] for instance in pair["instances"]], [part["id"], part["id"]])
            self.assertEqual(pair["instances"][1]["translation_mm"], [10, 0, 0])
            self.assertEqual(root["instances"][0]["source"], pair["id"])
            self.assertEqual(root["instances"][0]["translation_mm"], [2, 20, 0])
            self.assertEqual(result["measurements"]["bounds_mm"], {"min": [2, 20, 0], "max": [16, 23, 2]})
            self.assertAlmostEqual(result["measurements"]["volume_mm3"], 48, places=8)


if __name__ == "__main__":
    unittest.main()
