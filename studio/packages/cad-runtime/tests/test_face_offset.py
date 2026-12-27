import math
import os
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from particraft_cad.service import dispatch


class ExactFaceOffsetTest(unittest.TestCase):
    def setUp(self):
        self.directory = self.enterContext(TemporaryDirectory(dir=os.environ.get("PARTICRAFT_CAD_TEST_ROOT")))

    def request(self, action, **fields):
        return dispatch(self.directory, {"action": action, **fields})

    def success(self, action, **fields):
        reply = self.request(action, **fields)
        self.assertTrue(reply["ok"], reply)
        return reply["result"]

    def cylinder(self):
        return self.success(
            "create_model", operation_id=str(uuid4()), variables={"height": 6}, features=[
                {"id": "tube", "kind": "cylinder", "radius_mm": 2, "height_mm": {"parameter": "height"}},
            ],
        )

    def face_at_height(self, result, height):
        mesh = result["mesh"]
        by_face = {}
        for face_id, triangle in zip(mesh["face_ids"], mesh["triangles"], strict=True):
            by_face.setdefault(face_id, set()).update(mesh["vertices"][i][2] for i in triangle)
        candidates = [face for face, heights in by_face.items()
                      if all(math.isclose(z, height, abs_tol=1e-8) for z in heights)]
        self.assertEqual(len(candidates), 1)
        return candidates[0]

    def select(self, result, face_id):
        reference = {
            "document_id": result["document"]["id"], "expected_revision": result["document"]["revision"],
            "face_id": face_id,
        }
        self.assertEqual(self.success("select_face", **reference)["selection"], reference)
        return reference

    def test_bottom_cap_moves_by_signed_distance_and_reopens(self):
        initial = self.cylinder()
        self.assertEqual(len(initial["movable_face_ids"]), 2)
        bottom = self.face_at_height(initial, 0)
        self.assertIn(bottom, initial["movable_face_ids"])
        request = {**self.select(initial, bottom), "operation_id": str(uuid4()), "distance_mm": 2}
        extended = self.success("move_face", **request)
        self.assertEqual(extended["measurements"]["bounds_mm"], {"min": [-2, -2, -2], "max": [2, 2, 6]})
        self.assertAlmostEqual(extended["measurements"]["volume_mm3"], 32 * math.pi)
        self.assertEqual(extended["document"]["revision"], 2)
        self.assertEqual(self.success("move_face", **request)["document"], extended["document"])
        self.assertIsNone(self.success("get_selection")["selection"])
        bottom = self.face_at_height(extended, -2)
        shortened = self.success("move_face", operation_id=str(uuid4()), distance_mm=-1.5,
                                 **self.select(extended, bottom))
        self.assertEqual(shortened["measurements"]["bounds_mm"], {"min": [-2, -2, -0.5], "max": [2, 2, 6]})
        self.assertAlmostEqual(shortened["measurements"]["volume_mm3"], 26 * math.pi)
        reopened = self.success("get_document", document_id=initial["document"]["id"])
        self.assertEqual(reopened["document"], shortened["document"])

    def test_stale_curved_and_invalid_offsets_leave_revision_intact(self):
        initial = self.cylinder()
        bottom = self.face_at_height(initial, 0)
        curved = (set(initial["mesh"]["face_ids"]) - set(initial["movable_face_ids"])).pop()
        selection = self.select(initial, curved)
        reply = self.request("move_face", operation_id=str(uuid4()), distance_mm=1,
                             **{**selection, "face_id": bottom})
        self.assertEqual(reply["error"]["code"], "selection_conflict")
        reply = self.request("move_face", operation_id=str(uuid4()), distance_mm=1, **selection)
        self.assertEqual(reply["error"]["code"], "unsupported_face")
        selection = self.select(initial, bottom)
        reply = self.request("move_face", operation_id=str(uuid4()), distance_mm=-7, **selection)
        self.assertEqual(reply["error"]["code"], "invalid_face_offset")
        self.assertEqual(self.success("get_document", document_id=initial["document"]["id"])["document"]["revision"], 1)

        moved = self.success("move_face", operation_id=str(uuid4()), distance_mm=1, **selection)
        reply = self.request("set_parameter", document_id=moved["document"]["id"], expected_revision=2,
                             operation_id=str(uuid4()), name="height", value=10)
        self.assertEqual(reply["error"]["code"], "stale_face_reference")
        self.assertEqual(self.success("get_document", document_id=initial["document"]["id"])["document"]["revision"], 2)

    def test_offset_preserves_exact_through_hole(self):
        initial = self.success("create_model", operation_id=str(uuid4()), features=[
            {"id": "block", "kind": "box", "width_mm": 10, "depth_mm": 8, "height_mm": 5},
            {"id": "bore", "kind": "cylinder", "radius_mm": 2, "height_mm": 8, "origin_mm": [5, 4, -1]},
            {"id": "bored", "kind": "boolean", "operation": "cut", "left": "block", "right": "bore"},
        ])
        top = self.face_at_height(initial, 5)
        moved = self.success("move_face", operation_id=str(uuid4()), distance_mm=2,
                             **self.select(initial, top))
        self.assertAlmostEqual(moved["measurements"]["volume_mm3"], 7 * (80 - 4 * math.pi))
        self.assertEqual(moved["measurements"]["bounds_mm"], {"min": [0, 0, 0], "max": [10, 8, 7]})
