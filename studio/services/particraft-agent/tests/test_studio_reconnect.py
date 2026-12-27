"""Recover a Studio tool subprocess in the original ACP session."""

import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from particraft_agent.agent import Agent
from particraft_agent.model import Model, ModelTurn
from particraft_agent.store import SessionStore
from particraft_agent.tools import ToolServer


def tool_turn(call_id, name, arguments):
    call = {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}
    return ModelTurn("", [call], "tool_calls")


class StudioReconnectTest(unittest.IsolatedAsyncioTestCase):
    async def test_stop_after_write_reattaches_in_the_same_session(self):
        await self.check_recovery("stop")

    async def test_tool_disconnect_after_write_reattaches_in_the_same_session(self):
        await self.check_recovery("disconnect")

    async def check_recovery(self, interruption):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (directory / "conversation.json").write_text("{}", encoding="utf-8")
        design = directory / "design.json"
        model = Mock(spec=Model)
        model.name = "model-fixture"
        model.complete.side_effect = [
            tool_turn("original", "move_face", {"operation_id": "first", "expected_revision": 0, "distance_mm": 1}),
            tool_turn("inspect", "get_document", {}),
            tool_turn("follow-up", "move_face", {"operation_id": "second", "expected_revision": 1, "distance_mm": 2}),
            ModelTurn("Verified", [], "stop"),
        ]
        self.events = asyncio.Queue()
        store = SessionStore(directory / "agent")
        self.agent = Agent(model, self.events.put_nowait, store=store, studio_mcp=True)
        self.addAsyncCleanup(self.agent.shutdown)

        start_server = ToolServer.connect
        servers = []

        async def start_fixture(config, cwd):
            self.assertEqual(config["args"][-1], "tianix_solver_mcp.studio_mcp")
            self.assertEqual(cwd, directory)
            fixture = str(Path(__file__).with_name("studio_mcp_fixture.py"))
            server = await start_server({**config, "args": ["-B", fixture, str(design), interruption]}, cwd)
            servers.append(server)
            return server

        self.enterContext(patch.object(ToolServer, "connect", new=start_fixture))
        self.send(id=1, method="initialize", params={"protocolVersion": 1})
        self.assertEqual((await self.read())["id"], 1)
        self.send(id=2, method="session/new", params={"cwd": str(directory), "mcpServers": []})
        self.session_id = (await self.read())["result"]["sessionId"]

        self.prompt(3, "把选中的面向外移动一毫米，然后核对当前状态并继续向外移动两毫米。")
        original = await self.tool_started("move_face")
        async with asyncio.timeout(5):
            while not design.exists():
                await asyncio.sleep(0.01)
        if interruption == "stop":
            self.send(method="session/cancel", params={"sessionId": self.session_id})
        result = await self.tool_update(original, "failed")
        self.assertEqual(result["outcome"], "unknown")
        if interruption == "stop":
            response = await self.turn_response()
            self.assertEqual(response["id"], 3)
            self.assertEqual(response["result"]["stopReason"], "cancelled")
            self.assertEqual(model.complete.await_count, 1)
            self.assertEqual(len(servers), 1)
            self.prompt(4, "先核对模型，再把面继续向外移动两毫米。")
        self.assertIsNotNone(servers[0].process.returncode)
        verification = await self.tool_started("get_document")
        state = (await self.tool_update(verification, "completed"))["structuredContent"]
        self.assertEqual((state["revision"], state["offset_mm"], state["operations"]), (1, 1, ["first"]))
        self.assertEqual(len(servers), 2)
        self.assertIsNone(servers[1].process.returncode)
        replacement_pid = state["process_id"]
        prior_messages, reattached_tools, _ = model.complete.await_args_list[1].args
        self.assertIn('"outcome":"unknown"', json.dumps(prior_messages, ensure_ascii=False).replace('\\"', '"').replace(" ", ""))
        self.assertSetEqual({item["function"]["name"] for item in reattached_tools}, {"get_document", "move_face", "read_session_evidence", "load_skill"})

        follow_up = await self.tool_started("move_face")
        self.assertNotEqual(follow_up, original)
        state = (await self.tool_update(follow_up, "completed"))["structuredContent"]
        self.assertEqual(state["process_id"], replacement_pid)
        response = await self.turn_response()
        self.assertEqual(response["id"], 4 if interruption == "stop" else 3)
        self.assertEqual(response["result"]["stopReason"], "end_turn")
        self.assertEqual(model.complete.await_count, 4)
        self.assertEqual(json.loads(design.read_text("utf-8")), {
            "revision": 2, "offset_mm": 3, "operations": ["first", "second"],
        })
        await self.agent.shutdown()
        self.assertIsNotNone(servers[1].process.returncode)

    def send(self, **message):
        self.agent.receive({"jsonrpc": "2.0", **message})

    async def turn_response(self):
        event = await self.read()
        self.assertNotIn("id", event)
        self.assertNotIn("error", event)
        self.assertEqual(event["method"], "session/update")
        self.assertEqual(event["params"]["sessionId"], self.session_id)
        update = event["params"]["update"]
        self.assertEqual(update["sessionUpdate"], "session_info_update")
        meta = update["_meta"]["particraft"]
        self.assertIsNone(meta["activeRunId"])
        self.assertIn("usage", meta)
        self.assertIn("usageBreakdown", meta)
        response = await self.read()
        self.assertEqual(response["id"], self.prompt_id)
        return response

    async def read(self):
        return await asyncio.wait_for(self.events.get(), 8)

    def prompt(self, identity, text):
        self.prompt_id = identity
        self.send(id=identity, method="session/prompt", params={
            "sessionId": self.session_id, "prompt": [{"type": "text", "text": text}],
        })

    async def tool_started(self, name):
        event = await self.read()
        self.assertEqual(event["params"]["sessionId"], self.session_id)
        call = event["params"]["update"]
        self.assertEqual(call["sessionUpdate"], "tool_call")
        self.assertEqual(call["name"], name)
        await self.tool_update(call["toolCallId"], "in_progress")
        return call["toolCallId"]

    async def tool_update(self, call_id, status):
        event = await self.read()
        self.assertEqual(event["params"]["sessionId"], self.session_id)
        update = event["params"]["update"]
        self.assertEqual(update["toolCallId"], call_id)
        self.assertEqual(update["status"], status)
        raw = update.get("rawOutput")
        if isinstance(raw, dict) and raw.get("schema_version") == 1 and isinstance(raw.get("ui_view"), dict):
            return raw["ui_view"]
        return raw
