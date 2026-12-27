import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from particraft_cad.service import dispatch


def rectangle():
    return {
        "id": "profile", "kind": "sketch", "profile": "constrained",
        "points_mm": {
            "a": [-0.2, -0.1], "b": [9.6, 0.3], "c": [9.8, 4.7], "d": [0.1, 5.2],
        },
        "lines": [
            {"id": "ab", "start": "a", "end": "b"}, {"id": "bc", "start": "b", "end": "c"},
            {"id": "cd", "start": "c", "end": "d"}, {"id": "da", "start": "d", "end": "a"},
        ],
        "constraints": [
            {"id": "anchor", "type": "fixed", "point": "a", "coordinates_mm": [0, 0]},
            {"id": "base", "type": "horizontal", "line": "ab"},
            {"id": "right", "type": "vertical", "line": "bc"},
            {"id": "upper", "type": "horizontal", "line": "cd"},
            {"id": "left", "type": "vertical", "line": "da"},
            {"id": "span", "type": "distance", "points": ["a", "b"], "distance_mm": 10},
            {"id": "height", "type": "vertical_distance", "points": ["b", "c"], "distance_mm": 5},
            {"id": "parallel", "type": "parallel", "lines": ["ab", "cd"]},
            {"id": "normal", "type": "perpendicular", "lines": ["ab", "bc"]},
            {"id": "equal", "type": "equal", "lines": ["ab", "cd"]},
            {"id": "x-span", "type": "horizontal_distance", "points": ["a", "b"], "distance_mm": 10},
        ],
    }


class ConstrainedSketchTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(dir=os.environ.get("PARTICRAFT_CAD_TEST_ROOT"))
        self.addCleanup(directory.cleanup)
        self.project = Path(directory.name)

    def request(self, action, **fields):
        return dispatch(self.project, {"action": action, "operation_id": str(uuid4()), **fields})

    def create(self, *features):
        result = self.request("create_model", features=list(features))
        self.assertTrue(result["ok"], result)
        return result["result"]

    def test_closed_rectangle_solves_and_extrudes_with_reported_redundancy(self):
        profile = rectangle()
        data = self.create(profile, {"id": "solid", "kind": "extrude", "profile": "profile", "distance_mm": 3})
        self.assertAlmostEqual(data["measurements"]["volume_mm3"], 150, places=6)
        sketch = data["sketches"]["profile"]
        self.assertEqual(sketch["status"], "fully_constrained")
        self.assertEqual(sketch["degrees_of_freedom"], 0)
        self.assertEqual(set(sketch["redundant_constraints"]), {"parallel", "normal", "equal", "x-span"})
        for expected, actual in zip([10, 5], sketch["points_mm"]["c"]):
            self.assertAlmostEqual(expected, actual, places=7)

    def test_underconstrained_circle_has_two_free_coordinates(self):
        sketch = {
            "id": "circle", "kind": "sketch", "profile": "constrained",
            "points_mm": {"center": [7, 8]},
            "circles": [{"id": "bore", "center": "center", "radius_mm": 2}],
            "constraints": [{"id": "radius", "type": "radius", "circle": "bore", "radius_mm": 3}],
        }
        result = self.create(sketch)
        self.assertAlmostEqual(result["measurements"]["surface_area_mm2"], 9 * math.pi, places=7)
        diagnostic = result["sketches"]["circle"]
        self.assertEqual(diagnostic["status"], "underconstrained")
        self.assertEqual(diagnostic["degrees_of_freedom"], 2)
        self.assertAlmostEqual(diagnostic["circle_radius_mm"], 3, places=8)

    def test_coincident_and_circle_center_equal_radius(self):
        sketch = {
            "id": "circle", "kind": "sketch", "profile": "constrained",
            "points_mm": {"a": [7, 8], "b": [7.1, 7.9], "c": [7.2, 8.1]},
            "circles": [
                {"id": "cut", "center": "b", "radius_mm": 2},
                {"id": "guide", "center": "c", "radius_mm": 2.9, "construction": True},
            ],
            "constraints": [
                {"id": "origin", "type": "fixed", "point": "a", "coordinates_mm": [7, 8]},
                {"id": "a-c", "type": "coincident", "points": ["a", "c"]},
                {"id": "align", "type": "center", "circle": "cut", "point": "a"},
                {"id": "size", "type": "radius", "circle": "guide", "radius_mm": 3},
                {"id": "equal", "type": "equal_radius", "circles": ["guide", "cut"]},
            ],
        }
        result = self.create(sketch)
        diagnostic = result["sketches"]["circle"]
        self.assertEqual(diagnostic["degrees_of_freedom"], 0)
        self.assertAlmostEqual(diagnostic["circle_radius_mm"], 3, places=8)
        for expected, actual in zip([7, 8, 0], result["measurements"]["centroid_mm"]):
            self.assertAlmostEqual(expected, actual, places=7)

    def test_conflicting_dimensions_report_ids_and_do_not_change_document(self):
        profile = rectangle()
        original = self.create(profile)["document"]
        profile["constraints"].append({
            "id": "conflicting-span", "type": "distance", "points": ["a", "b"], "distance_mm": 18,
        })
        response = self.request(
            "replace_feature", document_id=original["id"], expected_revision=1, feature=profile,
        )
        self.assertFalse(response["ok"], response)
        self.assertEqual(response["error"]["code"], "constraint_conflict", response)
        self.assertIn("conflicting-span", response["error"]["details"]["unsatisfied_constraints"])
        reopened = self.request("get_document", document_id=original["id"])
        self.assertEqual(reopened["result"]["document"], original)


if __name__ == "__main__":
    unittest.main()
