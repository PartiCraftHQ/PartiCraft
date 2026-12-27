from hashlib import sha256
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from OCP.TopAbs import TopAbs_WIRE
from OCP.TopExp import TopExp_Explorer

from particraft_cad.exchange import exchange, serialize_shape
from particraft_cad.model import build_model
from particraft_cad.service import dispatch


class LegacyMigrationTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(dir=os.environ.get("PARTICRAFT_CAD_TEST_ROOT"))
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name)

    def save(self, objects, extra_shapes=()):
        doc = ET.Element("Document")
        declarations = ET.SubElement(doc, "Objects")
        data = ET.SubElement(doc, "ObjectData")
        gui = ET.Element("Document")
        providers = ET.SubElement(gui, "ViewProviderData")
        path = self.project / f"{uuid4().hex}.FCStd"
        with ZipFile(path, "w") as target:
            for name, kind, features, values, placement, hidden in objects:
                ET.SubElement(declarations, "Object", name=name, type=kind)
                props = ET.SubElement(ET.SubElement(data, "Object", name=name), "Properties")
                shape = ET.SubElement(props, "Property", name="Shape")
                member = f"{name}.Shape.brp"
                ET.SubElement(shape, "Part", file=member)
                saved = build_model(features) if isinstance(features, list) else features
                target.writestr(member, serialize_shape(saved))
                for prop_name, (xml_tag, value) in values.items():
                    attribute = "file" if xml_tag == "Part" else "value"
                    ET.SubElement(ET.SubElement(props, "Property", name=prop_name), xml_tag,
                                  {attribute: str(value)})
                if placement:
                    ET.SubElement(
                        ET.SubElement(props, "Property", name="Placement"), "PropertyPlacement",
                        {key: str(value) for key, value in placement.items()},
                    )
                if hidden:
                    view = ET.SubElement(providers, "ViewProvider", name=name)
                    visibility = ET.SubElement(ET.SubElement(view, "Properties"), "Property", name="Visibility")
                    ET.SubElement(visibility, "Bool", value="false")
            for member, saved in extra_shapes:
                target.writestr(member, serialize_shape(saved))
            target.writestr("Document.xml", ET.tostring(doc))
            target.writestr("GuiDocument.xml", ET.tostring(gui))
            target.writestr("AttachedMacro.FCMacro", "raise RuntimeError('This must never execute')\n")
        return path

    def ingest(self, path):
        response = exchange(str(self.project), {
            "action": "import_model", "source_path": path.name, "operation_id": str(uuid4()),
        })
        self.assertTrue(response["ok"], response)
        result = response["result"]
        digest = sha256(path.read_bytes()).hexdigest()
        self.assertEqual(result["import"]["source_sha256"], digest)
        self.assertEqual(result["document"]["parameters"]["features"][-1]["source_sha256"], digest)
        return result

    def test_placed_box_migrates_editably_and_keeps_bounds(self):
        features = [
            {"id": "Box", "kind": "box", "width_mm": 8, "depth_mm": 4, "height_mm": 3},
            {"id": "Placement", "kind": "transform", "source": "Box", "translation_mm": [10, 20, 30],
             "rotation": {"axis_direction": [0, 0, 1], "angle_deg": 90}},
        ]
        values = {name: ("Float", value) for name, value in (("Length", 8), ("Width", 4), ("Height", 3))}
        quaternion = math.sqrt(0.5)
        placement = {"Px": 10, "Py": 20, "Pz": 30, "Q0": 0, "Q1": 0, "Q2": quaternion, "Q3": quaternion}
        result = self.ingest(self.save([("Box", "Part::Box", features, values, placement, False)]))
        self.assertEqual(result["import"]["editable_migration"]["status"], "editable")
        self.assertEqual([f["kind"] for f in result["document"]["parameters"]["features"]], ["box", "transform"])
        bounds = result["measurements"]["bounds_mm"]
        for actual, known in zip(bounds["min"] + bounds["max"], [6, 20, 30, 10, 28, 33], strict=True):
            self.assertAlmostEqual(actual, known, places=7)
        source = result["document"]
        modified = dispatch(self.project, {
            "action": "replace_feature", "operation_id": str(uuid4()),
            "document_id": source["id"], "expected_revision": source["revision"],
            "feature": {**source["parameters"]["features"][0], "width_mm": 10},
        })
        self.assertTrue(modified["ok"], modified)
        self.assertAlmostEqual(modified["result"]["measurements"]["volume_mm3"], 120, places=8)

    def test_hidden_operands_rebuild_binary_cut(self):
        base = {"id": "Box", "kind": "box", "width_mm": 10, "depth_mm": 8, "height_mm": 5}
        tool = {"id": "Cylinder", "kind": "cylinder", "radius_mm": 2, "height_mm": 7, "origin_mm": [5, 4, -1]}
        cut = {"id": "Result", "kind": "boolean", "operation": "cut", "left": "Box", "right": "Cylinder"}
        box_values = {key: ("Float", value) for key, value in (("Length", 10), ("Width", 8), ("Height", 5))}
        tool_values = {key: ("Float", value) for key, value in (("Radius", 2), ("Height", 7), ("Angle", 360))}
        pose = {"Px": 5, "Py": 4, "Pz": -1, "Q0": 0, "Q1": 0, "Q2": 0, "Q3": 1}
        cut_refs = {"Base": ("Link", "Box"), "Tool": ("Link", "Cylinder")}
        result = self.ingest(self.save([
            ("Box", "Part::Box", [base], box_values, None, True),
            ("Cylinder", "Part::Cylinder", [tool], tool_values, pose, True),
            ("Cut", "Part::Cut", [base, tool, cut], cut_refs, None, False),
        ]))
        self.assertEqual(result["import"]["editable_migration"]["status"], "editable")
        self.assertEqual(result["import"]["editable_migration"]["objects"], ["Box", "Cut", "Cylinder"])
        self.assertAlmostEqual(result["measurements"]["volume_mm3"], 400 - 20 * math.pi, places=7)

    def test_mismatched_parameters_preserve_exact_original_geometry(self):
        box = {"id": "Box", "kind": "box", "width_mm": 8, "depth_mm": 4, "height_mm": 3}
        values = {name: ("Float", value) for name, value in (("Length", 9), ("Width", 4), ("Height", 3))}
        result = self.ingest(self.save([("Box", "Part::Box", [box], values, None, False)]))
        self.assertEqual(result["import"]["editable_migration"], {
            "status": "geometry_only", "reason": "legacy_geometry_mismatch",
        })
        self.assertEqual(result["document"]["parameters"]["features"][0]["kind"], "brep")
        self.assertAlmostEqual(result["measurements"]["volume_mm3"], 96, places=7)

    def test_partdesign_pad_pocket_and_duplicate_body_tip(self):
        def wire(spec):
            return TopExp_Explorer(build_model([spec]), TopAbs_WIRE).Current()

        plate = {"id": "Plate", "kind": "sketch", "profile": "rectangle",
                 "width_mm": 10, "depth_mm": 8}
        pad = {"id": "Pad", "kind": "extrude", "profile": "Plate", "distance_mm": 5}
        circle = {"id": "Circle", "kind": "sketch", "profile": "circle", "radius_mm": 2,
                  "origin_mm": [5, 4, 5]}
        tool = {"id": "Tool", "kind": "extrude", "profile": "Circle", "distance_mm": -3}
        cut = {"id": "Pocket", "kind": "boolean", "operation": "cut", "left": "Pad", "right": "Tool"}
        model = [plate, pad, circle, tool, cut]
        pad_properties = {"Profile": ("LinkSub", "Sketch"), "Length": ("Float", 5),
                          "AddSubShape": ("Part", "Pad.AddSubShape.brp")}
        pocket_properties = {"Profile": ("LinkSub", "BoreSketch"), "Length": ("Float", 3),
                             "BaseFeature": ("Link", "Pad"),
                             "AddSubShape": ("Part", "Pocket.AddSubShape.brp")}
        source = self.save([
            ("Sketch", "Sketcher::SketchObject", wire(plate), {}, None, True),
            ("Pad", "PartDesign::Pad", [plate, pad], pad_properties, None, True),
            ("BoreSketch", "Sketcher::SketchObject", wire(circle), {}, None, True),
            ("Pocket", "PartDesign::Pocket", model, pocket_properties, None, False),
            ("Body", "PartDesign::Body", model, {"Tip": ("Link", "Pocket")}, None, False),
        ], extra_shapes=[
            ("Pad.AddSubShape.brp", build_model([plate, pad])),
            ("Pocket.AddSubShape.brp", build_model([circle, tool])),
        ])
        result = self.ingest(source)
        self.assertEqual(result["import"]["duplicate_body_tips"], ["Pocket"])
        self.assertEqual(result["import"]["editable_migration"]["status"], "editable")
        self.assertAlmostEqual(result["measurements"]["volume_mm3"], 400 - 12 * math.pi, places=7)
        document = result["document"]
        pocket = next(feature for feature in document["parameters"]["features"]
                      if feature.get("distance_mm") == -3)
        modified = dispatch(self.project, {
            "action": "replace_feature", "operation_id": str(uuid4()),
            "document_id": document["id"], "expected_revision": document["revision"],
            "feature": {**pocket, "distance_mm": -4},
        })
        self.assertTrue(modified["ok"], modified)
        self.assertAlmostEqual(modified["result"]["measurements"]["volume_mm3"], 400 - 16 * math.pi, places=7)


if __name__ == "__main__":
    unittest.main()
