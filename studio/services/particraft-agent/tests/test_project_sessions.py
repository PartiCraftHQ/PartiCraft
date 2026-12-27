"""Project archive session isolation, rebinding, and rollback."""

import json
from pathlib import Path
import tempfile
import unittest

from particraft_agent.project_sessions import (
    PROJECT_PATH, ProjectSessionError, conversation_path, export_sessions, import_sessions, portable_snapshot,
)
from particraft_agent.store import SessionStore


class ProjectSessionTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.live = root / "原始项目"
        self.stage = root / "副本项目"
        self.state = root / "agent"
        self.receiving = root / "mounted-agent"
        for directory, identity in ((self.live, "original-project"), (self.stage, "copied-project")):
            directory.mkdir()
            self.write_json(directory / "particraft-project.json", {"project_id": identity})
        self.store = SessionStore(self.state)

    @staticmethod
    def write_json(path, value):
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")

    def bind(self, directory, seed, session_id):
        cwd = directory / conversation_path(seed)
        cwd.mkdir(parents=True)
        self.write_json(cwd / "conversation.json", {"seed": seed, "sessionId": session_id})
        return cwd

    def original_record(self, seed="a", source_id="source", target_id="copied"):
        cwd = self.bind(self.live, seed, source_id)
        self.bind(self.stage, seed, target_id)
        source_file = str(cwd / "models" / "圆柱.step")
        outcome = {"outcome": "unknown", "source_path": source_file, "session_id": source_id}
        record = {
            "id": source_id, "cwd": str(cwd), "title": "修改圆柱",
            "created_at": "2026-11-18T11:00:00+00:00", "updated_at": "2026-11-18T11:01:00+00:00",
            "metadata": {"projectId": "original-project", "userSetName": True, "apiKey": "never-exported"},
            "messages": [
                {"role": "user", "content": PROJECT_PATH + "literal", "_message_id": "anchor", "_created": 42},
                {"role": "assistant", "content": None, "reasoning_content": "never-exported",
                 "_inference": {"resolvedModel": "gpt-5.4", "thinkingEffort": "high", "private": "never-exported"},
                 "tool_calls": [{
                    "type": "function", "id": "model-call", "function": {
                        "name": "inspect", "arguments": json.dumps({"source_path": source_file}),
                    },
                }]},
                {"role": "tool", "tool_call_id": "model-call", "content": json.dumps(outcome),
                 "_images": [{"mimeType": "image/png", "data": "AAAA", "sourcePath": str(cwd / "reports" / "plot.png"),
                              "diagnostic": "never-exported"}]},
            ],
            "history": [{
                "sessionUpdate": "tool_call_update", "status": "failed", "toolCallId": "public-message-id",
                "rawOutput": outcome,
            }],
        }
        self.store.write(source_id, 0, record)
        return record

    def test_copy_rebinds_ids_and_project_paths_and_preserves_public_receipts(self):
        original = self.original_record()
        self.store.set_preference("secret", "never-exported")
        other = {**original, "id": "unrelated", "title": "unrelated"}
        self.store.write("unrelated", 0, other)
        self.assertEqual(export_sessions(self.state, self.live, self.stage), 1)
        snapshot = portable_snapshot(self.stage)
        text = snapshot.read_text("utf-8")
        self.assertNotIn("never-exported", text)
        self.assertNotIn("unrelated", text)
        archived = json.loads(text)["sessions"][0]["record"]
        self.assertEqual(archived["cwd"], conversation_path("a"))
        self.assertEqual(archived["id"], "copied")
        self.assertEqual(archived["metadata"]["projectId"], "copied-project")
        self.assertTrue(archived["history"][0]["rawOutput"]["source_path"].startswith(PROJECT_PATH))

        mounted = self.stage.with_name("Mounted project")
        self.stage.rename(mounted)
        self.assertEqual(import_sessions(self.receiving, mounted), 1)
        recipient = SessionStore(self.receiving)
        version, restored = recipient.read("copied")
        cwd = mounted / conversation_path("a")
        self.assertEqual(restored["cwd"], str(cwd))
        self.assertEqual(restored["messages"][0]["content"], PROJECT_PATH + "literal")
        self.assertEqual(restored["metadata"], {"projectId": "copied-project", "userSetName": True})
        self.assertEqual(restored["messages"][0]["_message_id"], "anchor")
        self.assertEqual(restored["messages"][0]["_created"], 42)
        self.assertEqual(restored["messages"][1]["_inference"], {"resolvedModel": "gpt-5.4", "thinkingEffort": "high"})
        self.assertEqual(restored["messages"][2]["_images"][0]["sourcePath"], str(cwd / "reports" / "plot.png"))
        expected_path = str(cwd / "models" / "圆柱.step")
        self.assertEqual(json.loads(restored["messages"][1]["tool_calls"][0]["function"]["arguments"]),
                         {"source_path": expected_path})
        expected_receipt = {"outcome": "unknown", "source_path": expected_path, "session_id": "copied"}
        self.assertEqual(json.loads(restored["messages"][2]["content"]), expected_receipt)
        self.assertEqual(restored["history"][0]["rawOutput"], expected_receipt)
        self.assertEqual(restored["history"][0]["toolCallId"], "public-message-id")
        recipient.write("copied", version, {**restored, "title": "Local edit"})
        self.assertEqual(import_sessions(self.receiving, mounted), 0)
        self.assertEqual(recipient.read("copied")[1]["title"], "Local edit")
        self.assertEqual(self.store.read("source")[1], original)

    def test_temporary_import_rebinds_tool_history_and_sidebar_summary(self):
        original = self.original_record()
        original["metadata"]["archivedAt"] = "2026-01-01"
        original["history"].append({"sessionUpdate": "session_info_update", "_meta": {
            "particraft": {"turnStatus": {"status": "completed"}}}})
        self.store.write("source", 1, original)
        self.assertEqual(export_sessions(self.state, self.live, self.stage), 1)
        self.assertEqual(import_sessions(self.state, self.stage, temporary_id="local-id"), 1)
        restored = self.store.read("local-id")[1]
        self.assertNotIn("archivedAt", restored["metadata"])
        self.assertEqual(restored["history"][0]["rawOutput"]["session_id"], "local-id")
        self.assertEqual(restored["history"][-1]["sessionUpdate"], "session_info_update")
        row = next(item for item in self.store.list_summaries() if item["id"] == "local-id")
        self.assertEqual(row["cwd"], str(self.stage / conversation_path("a")))
        self.assertEqual(row["title"], "修改圆柱")
        self.assertEqual(row["message_count"], len(original["messages"]))

    def test_collision_rolls_back_all_inserts(self):
        first = self.original_record("a", "a", "first")
        self.original_record("b", "b", "second")
        self.assertEqual(export_sessions(self.state, self.live, self.stage), 2)
        recipient = SessionStore(self.receiving)
        existing = {**first, "id": "second"}
        recipient.write("second", 0, existing)
        with self.assertRaisesRegex(ProjectSessionError, "already bound to another working directory"):
            import_sessions(self.receiving, self.stage)
        self.assertIsNone(recipient.read("first"))
        self.assertEqual(recipient.read("second")[1], existing)

    def test_rejects_mismatched_cwd_and_out_of_project_portable_reference(self):
        self.original_record()
        self.assertEqual(export_sessions(self.state, self.live, self.stage), 1)
        snapshot = portable_snapshot(self.stage)
        original = snapshot.read_text("utf-8")
        for field, value, error in (
            ("cwd", "../outside", "mismatched working directory"),
            ("title", PROJECT_PATH + "%2e%2e/outside", "escapes the project directory"),
        ):
            with self.subTest(field=field):
                invalid = json.loads(original)
                invalid["sessions"][0]["record"][field] = value
                self.write_json(snapshot, invalid)
                with self.assertRaisesRegex(ProjectSessionError, error):
                    import_sessions(self.receiving, self.stage)
                self.assertFalse(self.receiving.exists())

    def test_unbound_project_is_a_noop(self):
        self.bind(self.stage, "empty", None)
        self.assertEqual(export_sessions(self.state, self.live, self.stage), 0)
        self.assertFalse(portable_snapshot(self.stage).exists())
        self.assertEqual(import_sessions(self.receiving, self.stage), 0)
        self.assertFalse(self.receiving.exists())
