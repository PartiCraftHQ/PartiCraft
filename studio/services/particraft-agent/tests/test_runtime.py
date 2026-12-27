"""Exercise the Agent executable, HTTP streaming, and a subprocess tool."""

import asyncio
from collections import deque
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest


def chunks(*items):
    encoded = [
        "data: " + json.dumps({"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]})
        for delta, finish in items
    ]
    return ("\n\n".join([*encoded, "data: [DONE]"]) + "\n\n").encode()


def call_chunks(depth_mm=30):
    return chunks(
        ({"tool_calls": [{"index": 0, "id": "model-call-1", "function": {
            "name": "measure_plate", "arguments": '{"width_mm":40,',
        }}]}, None),
        ({"tool_calls": [{"index": 0, "function": {"arguments": '"depth_mm":' + str(depth_mm) + '}'}}]}, None),
        ({}, "tool_calls"),
    )


CALL = call_chunks()


class AgentTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.cwd = Path(directory.name)
        self.dispatches = self.cwd / "calls.jsonl"
        self.replies = deque()
        self.received = []
        self.endpoint = await asyncio.start_server(self.model, "127.0.0.1", 0)
        self.addAsyncCleanup(self.close_endpoint)
        await self.start_agent()
        self.session_id = await self.new_session()

    async def start_agent(self):
        port = self.endpoint.sockets[0].getsockname()[1]
        root = Path(__file__).resolve().parents[1]
        self.agent = await asyncio.create_subprocess_exec(
            sys.executable, "-B", "-m", "particraft_agent", "--model", "test-model",
            "--base-url", f"http://127.0.0.1:{port}/v1", "--state-dir", str(self.cwd / "state"),
            cwd=self.cwd, env=dict(
                os.environ, PYTHONPATH=str(root / "src"), HTTP_PROXY="http://127.0.0.1:1", NO_PROXY="",
                PARTICRAFT_AGENT_API_KEY="",
            ),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        )
        self.addAsyncCleanup(self.close_agent, self.agent)
        await self.send(id=1, method="initialize", params={"protocolVersion": 1, "clientCapabilities": {}})
        self.assertEqual((await self.read())["result"]["agentInfo"]["name"], "particraft-agent")

    def mcp_servers(self, version="2025-06-18"):
        return [{
            "name": "geometry", "command": sys.executable,
            "args": ["-B", str(Path(__file__).with_name("mcp_fixture.py").resolve()), str(self.dispatches), version],
            "env": [],
        }]

    async def new_session(self, message_id=2, version="2025-06-18"):
        await self.send(id=message_id, method="session/new", params={
            "cwd": str(self.cwd),
            "mcpServers": self.mcp_servers(version),
        })
        return (await self.read())["result"]["sessionId"]

    async def model(self, reader, writer):
        try:
            headers = await reader.readuntil(b"\r\n\r\n")
            length = next(int(line.split(b":", 1)[1]) for line in headers.splitlines()
                          if line.lower().startswith(b"content-length:"))
            self.received.append(json.loads(await reader.readexactly(length)))
            body = self.replies.popleft()
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\nContent-Length: "
                + str(len(body)).encode() + b"\r\n\r\n" + body
            )
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    async def send(self, **message):
        self.agent.stdin.write(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n")
        await self.agent.stdin.drain()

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
        return json.loads(await asyncio.wait_for(self.agent.stdout.readline(), 8))

    async def prompt(self, message_id=3):
        self.prompt_id = message_id
        await self.send(id=message_id, method="session/prompt", params={
            "sessionId": self.session_id, "prompt": [{"type": "text", "text": "测量矩形板面积"}],
        })

    async def close_endpoint(self):
        self.endpoint.close()
        await self.endpoint.wait_closed()

    async def close_agent(self, agent):
        if agent.returncode is not None:
            return
        agent.stdin.close()
        try:
            await asyncio.wait_for(agent.communicate(), 8)
        except TimeoutError:
            agent.kill()
            await agent.communicate()
        self.assertEqual(agent.returncode, 0)

    async def test_model_and_mcp_repeat_uses_one_dispatch(self):
        self.replies.extend([
            CALL, CALL, chunks(({"content": "面积为"}, None), ({"content": " 1200 mm²。"}, "stop")),
        ])
        await self.prompt()
        tool_call = (await self.read())["params"]["update"]
        self.assertEqual(tool_call["name"], "measure_plate")
        progress = (await self.read())["params"]["update"]
        completed = (await self.read())["params"]["update"]
        self.assertEqual(progress["status"], "in_progress")
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(completed["toolCallId"], tool_call["toolCallId"])
        self.assertEqual(completed["rawOutput"]["schema_version"], 1)
        self.assertNotIn("model_view", completed["rawOutput"])
        self.assertEqual(completed["rawOutput"]["ui_view"]["structuredContent"]["area_mm2"], 1200)
        notifications = [(await self.read())["params"]["update"] for _ in range(2)]
        self.assertEqual("".join(notification["content"]["text"] for notification in notifications), "面积为 1200 mm²。")
        self.assertEqual(notifications[0]["messageId"], notifications[1]["messageId"])
        self.assertEqual((await self.turn_response())["result"]["stopReason"], "end_turn")
        self.assertEqual(len(self.dispatches.read_text(encoding="utf-8").splitlines()), 1)
        self.assertEqual(self.received[-1]["messages"][-1]["tool_call_id"], "model-call-1")

    async def test_invalid_tool_arguments_do_not_dispatch(self):
        invalid = {"index": 0, "id": "invalid", "function": {"name": "measure_plate", "arguments": "[]"}}
        self.replies.extend([chunks(({"tool_calls": [invalid]}, "tool_calls")),
                             chunks(({"content": "工具参数无效"}, "stop"))])
        await self.prompt()
        await self.read()
        update = (await self.read())["params"]["update"]
        self.assertEqual(update["status"], "failed")
        self.assertEqual(update["rawOutput"]["ui_view"]["outcome"], "not_dispatched")
        await self.read()
        self.assertEqual((await self.turn_response())["result"]["stopReason"], "end_turn")
        self.assertFalse(self.dispatches.exists())

    async def test_cancel_then_prompt_again(self):
        self.replies.extend([call_chunks(902), chunks(({"content": "已继续"}, "stop"))])
        await self.prompt()
        await self.read()
        self.assertEqual((await self.read())["params"]["update"]["status"], "in_progress")
        async with asyncio.timeout(5):
            while not self.dispatches.exists():
                await asyncio.sleep(0.01)
        await self.send(method="session/cancel", params={"sessionId": self.session_id})
        update = (await self.read())["params"]["update"]
        self.assertEqual(update["rawOutput"]["ui_view"]["outcome"], "unknown")
        self.assertEqual((await self.turn_response())["result"]["stopReason"], "cancelled")
        await self.prompt(4)
        self.assertEqual((await self.read())["params"]["update"]["content"]["text"], "已继续")
        self.assertEqual((await self.turn_response())["result"]["stopReason"], "end_turn")
        self.assertEqual(len(self.dispatches.read_text(encoding="utf-8").splitlines()), 1)

    async def test_interrupted_function_stream_does_not_dispatch(self):
        self.replies.append(CALL.rsplit(b"\n\ndata: ", 2)[0] + b"\n\n")
        await self.prompt()
        response = await self.turn_response()
        self.assertEqual(response["id"], 3)
        self.assertIn("complete response", response["error"]["message"])
        self.assertFalse(self.dispatches.exists())

    async def test_interrupted_tool_records_unknown_and_does_not_retry(self):
        self.replies.extend([call_chunks(901), chunks(({"content": "模型状态需要核对。"}, "stop"))])
        await self.prompt()
        await self.read()
        self.assertEqual((await self.read())["params"]["update"]["status"], "in_progress")
        failed = (await self.read())["params"]["update"]
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["rawOutput"]["ui_view"]["outcome"], "unknown")
        self.assertEqual((await self.read())["params"]["update"]["content"]["text"], "模型状态需要核对。")
        self.assertEqual((await self.turn_response())["result"]["stopReason"], "end_turn")
        self.assertEqual(len(self.received), 2)
        self.assertEqual(json.loads(self.received[-1]["messages"][-1]["content"])["outcome"], "unknown")
        self.assertEqual(len(self.dispatches.read_text(encoding="utf-8").splitlines()), 1)

    async def test_process_crash_recovers_completed_and_unconfirmed_tools(self):
        calls = [{
            "index": index,
            "id": call_id,
            "function": {"name": "measure_plate", "arguments": json.dumps({"width_mm": 40, "depth_mm": depth})},
        } for index, (call_id, depth) in enumerate([("completed-call", 30), ("interrupted-call", 902)])]
        self.replies.append(chunks(({"tool_calls": calls}, "tool_calls")))
        await self.prompt()
        for index in range(2):
            await self.read()
            self.assertEqual((await self.read())["params"]["update"]["status"], "in_progress")
            if index == 0:
                self.assertEqual((await self.read())["params"]["update"]["status"], "completed")
        async with asyncio.timeout(5):
            while len(self.dispatches.read_text(encoding="utf-8").splitlines()) < 2:
                await asyncio.sleep(0.01)
        self.agent.kill()
        await asyncio.wait_for(self.agent.communicate(), 8)

        await self.start_agent()
        await self.send(id=2, method="session/load", params={
            "sessionId": self.session_id, "cwd": str(self.cwd), "mcpServers": self.mcp_servers(),
        })
        updates = []
        while "id" not in (message := await self.read()):
            updates.append(message["params"]["update"])
        self.assertEqual(message["id"], 2)
        self.assertIn("result", message)
        results = [update for update in updates if update.get("rawOutput")]
        self.assertEqual([update["status"] for update in results], ["completed", "failed"])
        self.assertEqual(results[0]["rawOutput"]["ui_view"]["structuredContent"]["area_mm2"], 1200)
        self.assertEqual(results[1]["rawOutput"]["outcome"], "unknown")
        self.assertEqual(len(self.received), 1)

        self.replies.append(chunks(({"content": "需要先检查项目状态。"}, "stop")))
        await self.prompt(4)
        self.assertEqual((await self.read())["params"]["update"]["content"]["text"], "需要先检查项目状态。")
        self.assertEqual((await self.turn_response())["result"]["stopReason"], "end_turn")
        context = self.received[-1]["messages"]
        results = [r for r in json.loads(context[0]["content"].split("\n", 1)[1]) if r[0] == "result"]
        self.assertEqual([r[1] for r in results], ["completed-call", "interrupted-call"])
        self.assertEqual(results[0][2]["structuredContent"]["area_mm2"], 1200)
        self.assertEqual(results[1][2]["outcome"], "unknown")
        self.assertEqual(len(self.dispatches.read_text(encoding="utf-8").splitlines()), 2)

    async def test_accepts_earlier_mcp_protocol_version(self):
        session_id = await self.new_session(5, "2024-11-05")
        self.assertNotEqual(self.session_id, session_id)
        await self.send(id=6, method="session/close", params={"sessionId": session_id})
        self.assertEqual((await self.read())["result"], {})

    async def test_wrap_up_reply_when_tool_turn_limit_reached(self):
        from particraft_agent.agent import Agent
        from particraft_agent.model_protocol import ModelTurn

        class FakeTool:
            public_name = "echo_tool"
            name = "echo_tool"

            def model_tool(self):
                return {"type": "function", "function": {"name": "echo_tool", "description": "", "parameters": {"type": "object"}}}

            async def call(self, arguments, meta=None):
                seen_meta.append(meta)
                return {"content": [{"type": "text", "text": "ok"}], "isError": False}

        class FakeModel:
            replay_scope = ("fake",)
            turn = 0

            async def complete(self, messages, tools, emit, *, replay=None):
                self.turn += 1
                if tools:
                    call = {"id": f"c{self.turn}", "type": "function", "function": {"name": "echo_tool", "arguments": "{}"}}
                    return ModelTurn("", [call], "tool_calls")
                await emit("已完成总结。")
                return ModelTurn("已完成总结。", [], "stop")

        seen_meta = []
        sent = []
        ag = Agent(FakeModel(), sent.append)
        ag.MAX_TURN_REQUESTS = 2
        session = await ag._new_session({"cwd": str(self.cwd), "mcpServers": []})
        session.tools["echo_tool"] = FakeTool()
        stop_reason = await ag._prompt(session, [{"type": "text", "text": "做完任务"}])
        self.assertEqual(stop_reason, "end_turn")
        self.assertEqual(seen_meta, [{"agent-session-id": session.id}, {"agent-session-id": session.id}])
        chunks_text = "".join(
            item["params"]["update"]["content"]["text"]
            for item in sent
            if item.get("method") == "session/update" and item["params"]["update"].get("sessionUpdate") == "agent_message_chunk"
        )
        self.assertIn("已完成总结。", chunks_text)

