from concurrent.futures import ThreadPoolExecutor
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from particraft_cad.service import dispatch


class CadRuntimeTest(unittest.TestCase):
    def setUp(self):
        workspace = TemporaryDirectory(dir=os.environ.get("PARTICRAFT_CAD_TEST_ROOT"))
        self.addCleanup(workspace.cleanup)
        self.workspace = Path(workspace.name)
        self.state_path = self.workspace / ".particraft" / "cad" / "workspace-v1.json"

    def send(self, action, **arguments):
        return dispatch(self.workspace, {"action": action, **arguments})

    def invoke_cli(self, request):
        completed = subprocess.run(
            [sys.executable, "-m", "particraft_cad", str(self.workspace)],
            input=json.dumps(request).encode("utf-8"), capture_output=True, timeout=20, check=True,
        )
        self.assertEqual(completed.stderr, b"")
        return json.loads(completed.stdout)

    def result(self, response):
        self.assertTrue(response["ok"], response)
        return response["result"]

    def create_request(self, **overrides):
        return {
            "action": "create_plate", "operation_id": str(uuid4()),
            "width_mm": 40, "depth_mm": 30, "thickness_mm": 10, "hole_radius_mm": 3,
            **overrides,
        }

    def create(self):
        return self.result(dispatch(self.workspace, self.create_request()))

    def move_request(self, document, **overrides):
        return {
            "action": "move_face", "operation_id": str(uuid4()),
            "document_id": document["id"], "expected_revision": document["revision"],
            "face_id": "top", "distance_mm": 1,
            **overrides,
        }

    def test_plate_volume_topology_and_reopen_in_new_process(self):
        initial = self.result(self.invoke_cli(self.create_request()))
        document = initial["document"]
        self.assertEqual(document["revision"], 1)
        self.assertAlmostEqual(initial["measurements"]["volume_mm3"], 12000 - 90 * math.pi, places=8)
        self.assertEqual(initial["measurements"]["bounds_mm"], {"min": [0, 0, 0], "max": [40, 30, 10]})
        moved = self.result(self.invoke_cli(self.move_request(document)))
        current = moved["document"]
        self.assertEqual(current["id"], document["id"])
        self.assertEqual(current["revision"], 2)
        self.assertEqual(
            current["parameters"], {**document["parameters"], "thickness_mm": 11},
        )
        self.assertAlmostEqual(moved["measurements"]["volume_mm3"], 13200 - 99 * math.pi, places=8)
        self.assertEqual(moved["measurements"]["bounds_mm"], {"min": [0, 0, 0], "max": [40, 30, 11]})
        self.assertAlmostEqual(moved["measurements"]["centroid_mm"][2], 5.5)

        mesh = moved["mesh"]
        self.assertEqual(set(mesh["face_ids"]), {"top", "bottom", "left", "right", "front", "back", "hole"})
        self.assertEqual(len(mesh["triangles"]), len(mesh["face_ids"]))
        for indices, role in zip(mesh["triangles"], mesh["face_ids"], strict=True):
            self.assertTrue(all(0 <= index < len(mesh["vertices"]) for index in indices))
            if role not in ("top", "bottom"):
                continue
            a, b, c = [mesh["vertices"][index] for index in indices]
            expected_z = 11 if role == "top" else 0
            self.assertEqual([a[2], b[2], c[2]], [expected_z] * 3)
            normal_z = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
            self.assertGreater(normal_z * (1 if role == "top" else -1), 0)

        reopened = self.result(self.invoke_cli({"action": "get_document", "document_id": document["id"]}))
        self.assertEqual(reopened["document"], current)
        self.assertAlmostEqual(reopened["measurements"]["volume_mm3"], 13200 - 99 * math.pi, places=8)

    def test_operation_replay_uses_original_revision(self):
        create = self.create_request()
        initial = self.result(dispatch(self.workspace, create))
        move = self.move_request(initial["document"])
        second = self.result(dispatch(self.workspace, move))
        self.result(dispatch(self.workspace, self.move_request(second["document"])))

        create_replay = self.result(dispatch(self.workspace, create))
        move_replay = self.result(dispatch(self.workspace, move))
        self.assertEqual(create_replay["document"], initial["document"])
        self.assertEqual(move_replay["document"], second["document"])
        self.assertEqual(self.result(self.send("list_documents"))["documents"][0]["revision"], 3)
        conflict = dispatch(self.workspace, {**move, "distance_mm": 2})
        self.assertEqual(conflict["error"]["code"], "operation_conflict")

    def test_invalid_and_stale_edits_preserve_state(self):
        initial = self.create()
        first = initial["document"]
        second = self.result(dispatch(self.workspace, self.move_request(first)))["document"]
        original = self.state_path.read_bytes()
        cases = (
            (self.move_request(first), "revision_conflict"),
            (self.move_request(second, distance_mm=-11), "invalid_parameter"),
            (self.move_request(second, distance_mm=float("inf")), "invalid_parameter"),
            (self.move_request(second, expected_revision=True), "invalid_parameter"),
            (self.move_request(second, face_id="hole"), "unsupported_face"),
            (self.create_request(hole_radius_mm=15), "invalid_parameter"),
        )
        for request, error_code in cases:
            with self.subTest(error_code=error_code, action=request["action"]):
                response = dispatch(self.workspace, request)
                self.assertEqual(response["error"]["code"], error_code)
                self.assertEqual(self.state_path.read_bytes(), original)

    def test_workspace_selection_expires_on_revision_change(self):
        self.assertEqual(
            self.result(self.send("workspace_state")),
            {"documents": [], "selection": None, "datasets": [], "view_request": None},
        )
        self.assertEqual(self.result(self.send("list_documents")), {"documents": []})
        self.assertEqual(self.result(self.send("get_selection")), {"selection": None})
        document = self.create()["document"]
        selection = {"document_id": document["id"], "expected_revision": 1, "face_id": "top"}
        self.assertEqual(self.result(self.send("select_face", **selection)), {"selection": selection})
        self.assertEqual(self.result(self.send("get_selection")), {"selection": selection})
        self.assertEqual(
            self.result(self.send("workspace_state")),
            {"documents": [document], "selection": selection, "datasets": [], "view_request": None},
        )
        self.assertEqual(
            self.result(self.send("select_face", **{**selection, "face_id": None})), {"selection": None},
        )
        self.result(self.send("select_face", **selection))
        moved = self.result(dispatch(self.workspace, self.move_request(document)))["document"]
        self.assertEqual(self.result(self.send("get_selection")), {"selection": None})
        self.assertEqual(
            self.result(self.send("workspace_state")),
            {"documents": [moved], "selection": None, "datasets": [], "view_request": None},
        )
        self.assertEqual(self.send("select_face", **selection)["error"]["code"], "revision_conflict")

    def test_concurrent_writes_commit_only_one_new_revision(self):
        document = self.create()["document"]
        requests = [self.move_request(document), self.move_request(document, distance_mm=2)]
        with ThreadPoolExecutor(max_workers=2) as runner:
            responses = list(runner.map(self.invoke_cli, requests))
        successes = [response for response in responses if response["ok"]]
        failures = [response for response in responses if not response["ok"]]
        self.assertEqual(len(successes), 1, responses)
        self.assertEqual([response["error"]["code"] for response in failures], ["revision_conflict"])
        current = self.result(self.send("get_document", document_id=document["id"]))["document"]
        self.assertEqual(current, successes[0]["result"]["document"])
        self.assertEqual(current["revision"], 2)

    def test_corrupt_workspace_is_preserved(self):
        self.create()
        invalid = b"{incomplete"
        self.state_path.write_bytes(invalid)
        self.assertEqual(self.send("list_documents")["error"]["code"], "invalid_workspace_state")
        self.assertEqual(self.state_path.read_bytes(), invalid)


if __name__ == "__main__":
    unittest.main()
