from io import BytesIO
import json
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from OCP.BRepTools import BRepTools

from particraft_cad.service import dispatch, document_shape


def box(**parameters):
    return {"id": "base", "kind": "box", "width_mm": 4, "depth_mm": 3, "height_mm": 5, **parameters}


def sketch_circle(**parameters):
    return {"id": "circle", "kind": "sketch", "profile": "circle", "radius_mm": 2, **parameters}


class FeatureGraphTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(dir=os.environ.get("PARTICRAFT_CAD_TEST_ROOT"))
        self.addCleanup(directory.cleanup)
        self.workspace = Path(directory.name)
        self.state_path = self.workspace / ".particraft" / "cad" / "workspace-v1.json"

    def call(self, action, **args):
        return dispatch(self.workspace, {"action": action, "operation_id": str(uuid4()), **args})

    def result(self, response):
        self.assertTrue(response["ok"], response)
        return response["result"]

    def create(self, *features, **args):
        return self.result(self.call("create_model", features=list(features), **args))

    def edit(self, action, document, **args):
        return self.call(
            action, document_id=document["id"], expected_revision=document["revision"], **args,
        )

    def volume(self, result, expected):
        self.assertAlmostEqual(result["measurements"]["volume_mm3"], expected, places=6)

    def test_exact_primitives(self):
        examples = [
            (box(), 60),
            ({"id": "c", "kind": "cylinder", "radius_mm": 2, "height_mm": 7,
              "axis_direction": [1, 0, 0]}, 28 * math.pi),
            ({"id": "s", "kind": "sphere", "radius_mm": 3, "center_mm": [5, 6, 7]}, 36 * math.pi),
            ({"id": "frustum", "kind": "cone", "radius1_mm": 3, "radius2_mm": 1,
              "height_mm": 10}, 130 * math.pi / 3),
        ]
        for primitive, exact in examples:
            with self.subTest(kind=primitive["kind"]):
                self.volume(self.create(primitive), exact)

    def test_boolean_fuse_cut_and_common(self):
        operands = [box(), box(id="tool", origin_mm=[2, 0, 0])]
        for operation, expected in [("fuse", 90), ("common", 30), ("cut", 30)]:
            with self.subTest(operation=operation):
                result = self.create(*operands, {
                    "id": "result", "kind": "boolean", "operation": operation, "left": "base", "right": "tool",
                })
                self.volume(result, expected)

    def test_sketch_extrusion_and_upstream_parametric_cut(self):
        section = {"id": "profile", "kind": "sketch", "profile": "rectangle", "width_mm": 7, "depth_mm": 6}
        block = {"id": "block", "kind": "extrude", "profile": "profile", "distance_mm": 5}
        drill = {"id": "drill", "kind": "extrude", "profile": "circle", "distance_mm": 7}
        cut = {"id": "finished", "kind": "boolean", "operation": "cut", "left": "block", "right": "drill"}
        face = self.create(section)
        self.assertAlmostEqual(face["measurements"]["surface_area_mm2"], 42, places=8)
        self.volume(face, 0)

        result = self.create(section, block, sketch_circle(origin_mm=[3.5, 3, -1]), drill, cut)
        self.volume(result, 210 - 20 * math.pi)
        updated = self.result(self.edit(
            "replace_feature", result["document"],
            feature=sketch_circle(origin_mm=[3.5, 3, -1], radius_mm=1),
        ))
        self.volume(updated, 210 - 5 * math.pi)
        self.assertEqual(updated["document"]["revision"], 2)
        selected = updated["mesh"]["face_ids"][0]
        response = self.call(
            "select_face", document_id=result["document"]["id"], expected_revision=2, face_id=selected,
        )
        self.assertEqual(self.result(response)["selection"]["face_id"], selected)
        reopened = self.result(self.call("get_document", document_id=result["document"]["id"]))
        self.assertEqual(reopened["document"], updated["document"])
        self.assertEqual(reopened["mesh"]["face_ids"], updated["mesh"]["face_ids"])

    def test_polygon_on_non_xy_plane(self):
        profile = {
            "id": "profile", "kind": "sketch", "profile": "polygon",
            "plane": "yz", "origin_mm": [7, 0, 0], "points_mm": [[0, 0], [4, 0], [0, 3]],
        }
        result = self.create(profile, {"id": "out", "kind": "extrude", "profile": "profile", "distance_mm": 2})
        self.volume(result, 12)
        self.assertEqual(result["measurements"]["bounds_mm"], {"min": [7, 0, 0], "max": [9, 4, 3]})

    def test_revolution_loft_and_hollow_polyline_sweep(self):
        ring = self.create(
            {"id": "ring_profile", "kind": "sketch", "profile": "rectangle",
             "plane": "xz", "origin_mm": [3, 0, 0], "width_mm": 4, "depth_mm": 3},
            {"id": "ring", "kind": "revolve", "profile": "ring_profile", "angle_deg": 360},
        )
        self.volume(ring, 120 * math.pi)
        loft = self.create(
            sketch_circle(), sketch_circle(id="end", radius_mm=3, origin_mm=[0, 0, 10]),
            {"id": "loft", "kind": "loft", "profiles": ["circle", "end"], "ruled": True},
        )
        self.volume(loft, 190 * math.pi / 3)
        route = [[0, 0, 0], [0, 0, 10], [0, 7, 10]]
        pipe = self.create(
            sketch_circle(),
            {"id": "outer", "kind": "sweep", "profile": "circle", "path_points_mm": route},
            sketch_circle(id="bore", radius_mm=1),
            {"id": "inner", "kind": "sweep", "profile": "bore", "path_points_mm": route},
            {"id": "tube", "kind": "boolean", "operation": "cut", "left": "outer", "right": "inner"},
        )
        self.volume(pipe, 51 * math.pi)

    def test_transform_fillet_and_chamfer(self):
        moved = self.create(box(), {
            "id": "placement", "kind": "transform", "source": "base",
            "translation_mm": [7, 0, 0], "rotation": {"angle_deg": 90},
        })
        self.volume(moved, 60)
        self.assertEqual(moved["measurements"]["bounds_mm"], {"min": [4, 0, 0], "max": [7, 4, 5]})
        for kind, parameter, volume in (
            ("chamfer", "distance_mm", 60 - 0.625),
            ("fillet", "radius_mm", 60 - 1.25 * (1 - math.pi / 4)),
        ):
            with self.subTest(kind=kind):
                result = self.create(box(), {
                    "id": "round", "kind": kind, "source": "base", "edge_indices": [1], parameter: 0.5,
                })
                self.volume(result, volume)

    def test_assembly_instances_and_formula_recomputation(self):
        assembly = {
            "id": "pair", "kind": "assembly", "instances": [
                {"id": "first", "source": "base"},
                {"id": "second", "source": "base", "translation_mm": [20, 0, 0]},
            ],
        }
        initial = self.create(
            box(width_mm={"parameter": "span"}), assembly,
            variables={"width": 8, "span": {"expression": "width / 2"}},
        )
        self.volume(initial, 120)
        self.assertEqual(initial["measurements"]["instance_count"], 2)
        self.assertEqual(initial["measurements"]["volume_basis"], "sum_of_instances")
        mesh = initial["mesh"]
        self.assertEqual(set(mesh["instance_ids"]), {"first", "second"})
        for face, instance in zip(mesh["face_ids"], mesh["instance_ids"], strict=True):
            self.assertTrue(face.startswith(f"pair:{instance}:face:"))
        revised = self.result(self.edit("set_parameter", initial["document"], name="width", value=10))
        self.volume(revised, 150)
        self.assertEqual(revised["measurements"]["bounds_mm"]["max"], [25, 3, 5])
        self.assertEqual(
            revised["document"]["parameters"]["variables"], {"width": 10, "span": {"expression": "width / 2"}},
        )
        before_failure = self.state_path.read_bytes()
        cycle = self.edit("set_parameter", revised["document"], name="width", value={"expression": "span"})
        self.assertEqual(cycle["error"]["code"], "parameter_cycle")
        self.assertEqual(self.state_path.read_bytes(), before_failure)

    def test_invalid_feature_and_stale_edge_preserve_state(self):
        rounded = {"id": "edge", "kind": "fillet", "source": "base", "edge_indices": [1], "radius_mm": 0.5}
        model = self.create(box(), rounded)["document"]
        before_failure = self.state_path.read_bytes()
        stale = self.edit("replace_feature", model, feature=box(width_mm=7))
        self.assertEqual(stale["error"]["code"], "stale_edge_reference")
        invalid = self.edit("append_feature", model, feature={
            "id": "bad", "kind": "boolean", "operation": "cut", "left": "base", "right": "missing",
        })
        self.assertEqual(invalid["error"]["code"], "invalid_feature_reference")
        self.assertEqual(self.state_path.read_bytes(), before_failure)
        fixed = self.result(self.edit("replace_model", model, features=[box(width_mm=7), rounded]))
        self.assertEqual(fixed["document"]["revision"], 2)

    def test_internal_import_sources_are_persisted_once_and_hidden_from_summary(self):
        exported = self.create(box())
        _, shape = document_shape(self.workspace, exported["document"]["id"], 1)
        stream = BytesIO()
        BRepTools.Write_s(shape, stream)
        data = stream.getvalue().decode("ascii")
        request = {"action": "create_model", "operation_id": str(uuid4()),
                   "features": [{"id": "imported", "kind": "brep", "data": data}]}
        self.assertEqual(dispatch(self.workspace, request)["error"]["code"], "unsupported_feature")
        imported = self.result(dispatch(self.workspace, request, allow_embedded_brep=True))
        self.volume(imported, 60)
        source_info = imported["document"]["parameters"]["features"][0]
        self.assertEqual({key: source_info[key] for key in ("id", "kind", "data_bytes")},
                         {"id": "imported", "kind": "brep", "data_bytes": len(data)})
        self.assertAlmostEqual(source_info["characteristic_thickness_mm"], 120 / 94)
        self.assertAlmostEqual(source_info["volume_mm3"], 60)
        replay = self.result(dispatch(self.workspace, request, allow_embedded_brep=True))
        self.assertEqual(replay["document"], imported["document"])
        placed = self.result(self.edit("append_feature", imported["document"], feature={
            "id": "placed", "kind": "transform", "source": "imported", "translation_mm": [10, 0, 0],
        }))
        self.assertEqual(placed["measurements"]["bounds_mm"]["min"], [10, 0, 0])
        document = json.loads(self.state_path.read_text(encoding="utf-8"))["documents"][placed["document"]["id"]]
        self.assertEqual(list(document["brep_sources"].values()), [data])
        for revision in document["revisions"].values():
            self.assertNotIn("data", revision["features"][0])


if __name__ == "__main__":
    unittest.main()
