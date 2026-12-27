"""Exercise native model payloads, streaming, auth, and private continuation state."""

import asyncio
import json
from pathlib import Path
import tempfile
import unittest

import httpx

from particraft_agent.agent import Agent
from particraft_agent.model import Model, ModelError
from particraft_agent.store import SessionStore


MESSAGES = [{"role": "system", "content": "Use millimetres."}, {"role": "user", "content": "请测量。"}]
TOOLS = [{"type": "function", "function": {
    "name": "measure", "description": "Measure the selected face",
    "parameters": {"type": "object", "properties": {"depth": {"type": "integer"}}, "additionalProperties": False},
}}]


def sse(*events):
    return "".join("data: " + (event if isinstance(event, str) else json.dumps(event)) + "\n\n" for event in events)


def chat(delta, finish_reason=None):
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}]}


def gemini(*parts, finish=None):
    result = {"content": {"role": "model", "parts": list(parts)}}
    if finish:
        result["finishReason"] = finish
    return {"candidates": [result]}


class NativeModelTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.requests = []
        self.replies = []
        self.visible = []
        self.client = await self.enterAsyncContext(httpx.AsyncClient(transport=httpx.MockTransport(self.server)))

    def server(self, request):
        self.requests.append((request, json.loads(request.content)))
        status, events = self.replies.pop(0)
        return httpx.Response(status, text=sse(*events), headers={"Content-Type": "text/event-stream"})

    async def emit(self, text):
        self.visible.append(text)

    async def test_anthropic_stream_and_tool_continuation(self):
        model = Model(self.client, "https://api.anthropic.com", "test-claude", "test-key", protocol="anthropic")
        self.replies.append((200, [
            {"type": "message_start"}, {"type": "ping"},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": ""}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "private"}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "signed"}},
            {"type": "content_block_stop", "index": 0},
            {"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": "检查"}},
            {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "尺寸"}},
            {"type": "content_block_stop", "index": 1},
            {"type": "content_block_start", "index": 2,
             "content_block": {"type": "tool_use", "id": "tool-first", "name": "measure", "input": {}}},
            {"type": "content_block_delta", "index": 2, "delta": {"type": "input_json_delta", "partial_json": '{"dep'}},
            {"type": "content_block_delta", "index": 2, "delta": {"type": "input_json_delta", "partial_json": 'th":4}'}},
            {"type": "content_block_stop", "index": 2},
            {"type": "message_delta", "delta": {"stop_reason": "tool_use"}}, {"type": "message_stop"},
        ]))
        result = await model.complete(MESSAGES, TOOLS, self.emit)
        request, body = self.requests[0]
        self.assertEqual(request.url.path, "/v1/messages")
        self.assertEqual(request.headers["x-api-key"], "test-key")
        self.assertNotIn("authorization", request.headers)
        self.assertEqual(request.headers["anthropic-version"], "2023-06-01")
        self.assertEqual(body["system"], "Use millimetres.")
        self.assertEqual(body["tools"][0]["input_schema"], TOOLS[0]["function"]["parameters"])
        self.assertEqual(result.finish_reason, "tool_calls")
        self.assertEqual(self.visible, ["检查", "尺寸"])
        self.assertNotIn("private", repr(result))
        self.assertEqual(json.loads(result.calls[0]["function"]["arguments"]), {"depth": 4})

        assistant = {"role": "assistant", "content": result.content, "tool_calls": result.calls}
        follow_up = [{"role": "tool", "tool_call_id": "tool-first", "content": '{"outcome":"unknown"}'}]
        self.replies.append((200, [
            {"type": "message_start"},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": "未确认。"}},
            {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": {"stop_reason": "end_turn"}}, {"type": "message_stop"},
        ]))
        done = await model.complete([*MESSAGES, assistant, *follow_up], TOOLS, self.emit,
                                    replay={id(assistant): result.replay})
        native = self.requests[-1][1]["messages"]
        self.assertEqual(native[-2]["content"][0], {"type": "thinking", "thinking": "private", "signature": "signed"})
        self.assertEqual(native[-2]["content"][-1]["input"], {"depth": 4})
        self.assertEqual(native[-1], {"role": "user", "content": [{
            "type": "tool_result", "tool_use_id": "tool-first", "content": '{"outcome":"unknown"}', "is_error": True,
        }]})
        self.assertEqual(done.content, "未确认。")

    async def test_anthropic_rejects_truncated_tool_stream(self):
        model = Model(self.client, "https://api.anthropic.com/v1", "test-claude", None, protocol="anthropic")
        self.replies.append((200, [{"type": "message_start"}, {"type": "content_block_start", "index": 0,
            "content_block": {"type": "tool_use", "id": "tool-first", "name": "measure", "input": {}}},
            {"type": "content_block_stop", "index": 0}, {"type": "message_delta", "delta": {"stop_reason": "tool_use"}},
        ]))
        with self.assertRaisesRegex(ModelError, "without a complete response"):
            await model.complete(MESSAGES, TOOLS, self.emit)

    async def test_gemini_stream_preserves_parts_and_parallel_tool_ids(self):
        model = Model(self.client, "https://generativelanguage.googleapis.com/v1beta", "models/test-gemini",
                      "test-key", protocol="gemini")
        original_parts = [
            {"text": "private", "thought": True},
            {"functionCall": {"id": "from-google", "name": "measure", "args": {"depth": 4}},
             "thoughtSignature": "c2lnbmVk"},
            {"functionCall": {"name": "measure", "args": {"depth": 5}}},
        ]
        self.replies.append((200, [gemini({"text": "立即"}), gemini(*original_parts, finish="STOP")]))
        result = await model.complete(MESSAGES, TOOLS, self.emit)
        request, body = self.requests[0]
        self.assertEqual(request.url.path, "/v1beta/models/test-gemini:streamGenerateContent")
        self.assertEqual(dict(request.url.params), {"alt": "sse"})
        self.assertEqual(request.headers["x-goog-api-key"], "test-key")
        self.assertEqual(body["systemInstruction"], {"parts": [{"text": "Use millimetres."}]})
        self.assertEqual(body["tools"][0]["functionDeclarations"][0]["parametersJsonSchema"],
                         {k: v for k, v in TOOLS[0]["function"]["parameters"].items() if k != "additionalProperties"})
        self.assertEqual(self.visible, ["立即"])
        self.assertEqual(result.calls[0]["id"], "from-google")
        self.assertEqual(len(result.calls), 2)
        self.assertTrue(result.calls[1]["id"].startswith("particraft-gemini-"))

        assistant = {"role": "assistant", "content": result.content, "tool_calls": result.calls}
        follow_up = [{"role": "tool", "tool_call_id": call["id"], "content": '{"distance":12}'} for call in result.calls]
        self.replies.append((200, [gemini({"text": "完成。"}, finish="STOP")]))
        done = await model.complete([*MESSAGES, assistant, *follow_up], TOOLS, self.emit,
                                    replay={id(assistant): result.replay})
        contents = self.requests[-1][1]["contents"]
        self.assertEqual(contents[-2], {"role": "model", "parts": [{"text": "立即"}, *original_parts]})
        self.assertEqual(contents[-1], {"role": "user", "parts": [
            {"functionResponse": {"name": "measure", "id": "from-google", "response": {"distance": 12}}},
            {"functionResponse": {"name": "measure", "response": {"distance": 12}}},
        ]})
        self.assertEqual((done.content, done.finish_reason), ("完成。", "stop"))

    async def test_gemini_refusal_and_missing_finish_never_dispatch_tool(self):
        model = Model(self.client, "https://generativelanguage.googleapis.com", "test-gemini", None, protocol="gemini")
        function = {"functionCall": {"name": "measure"}}
        self.replies.extend([(200, [gemini(function, finish="SAFETY")]), (200, [gemini(function)])])
        blocked = await model.complete(MESSAGES, TOOLS, self.emit)
        self.assertEqual((blocked.finish_reason, blocked.calls), ("content_filter", []))
        with self.assertRaisesRegex(ModelError, "without a complete supported response"):
            await model.complete(MESSAGES, TOOLS, self.emit)

    async def test_deepseek_thinking_replay_is_private_and_current_turn_is_preserved(self):
        model = Model(self.client, "https://api.deepseek.com/v1", "test-deepseek", "key", thinking="enabled")
        call = {"index": 0, "id": "phone", "function": {"name": "measure", "arguments": "{}"}}
        self.replies.append((200, [chat({"reasoning_content": "private fragment"}), chat({"tool_calls": [call]}, "tool_calls"), "[DONE]"]))
        result = await model.complete(MESSAGES, TOOLS, self.emit)
        self.assertEqual(self.visible, [])
        self.assertEqual(result.replay, "private fragment")
        assistant = {"role": "assistant", "content": None, "tool_calls": result.calls}
        follow_up = {"role": "tool", "tool_call_id": "phone", "content": '{}'}
        self.replies.append((200, [chat({"reasoning_content": "private final", "content": "完成。"}, "stop"), "[DONE]"]))
        await model.complete([*MESSAGES, assistant, follow_up], TOOLS, self.emit, replay={id(assistant): result.replay})
        body = self.requests[-1][1]
        self.assertEqual(body["thinking"], {"type": "enabled"})
        self.assertEqual(body["messages"][-2]["reasoning_content"], "private fragment")
        self.assertNotIn("reasoning_content", assistant)
        self.assertEqual(self.visible, ["完成。"])

    async def test_deepseek_switches_depth_with_saved_public_history_and_tool_receipts(self):
        from particraft_agent.reasoning import capabilities

        model = Model(self.client, "https://api.deepseek.com", "deepseek-flash", "fixture",
                      reasoning=capabilities("custom_deepseek", "deepseek-flash"), effort="max")
        old_call = {"id": "old", "function": {"name": "measure", "arguments": "{}"}}
        history = [
            {"role": "user", "content": "Build the first part"},
            {"role": "assistant", "content": None, "tool_calls": [old_call]},
            {"role": "tool", "tool_call_id": "old", "content": '{"revision": 1}'},
            {"role": "assistant", "content": "The first part is saved."},
            {"role": "user", "content": "Check the existing part."},
        ]
        next_call = {"index": 0, "id": "check", "function": {"name": "measure", "arguments": "{}"}}
        self.replies.append((200, [chat({"reasoning_content": "new private step"}),
                                   chat({"tool_calls": [next_call]}, "tool_calls"), "[DONE]"]))
        first = await model.complete(history, TOOLS, self.emit)
        request = self.requests[-1][1]
        self.assertNotIn("reasoning_effort", request)
        self.assertEqual(request["thinking"], {"type": "enabled"})
        self.assertEqual(request["max_tokens"], 32768)
        self.assertEqual([row["role"] for row in request["messages"]], ["user", "assistant", "tool", "assistant", "user"])
        self.assertEqual(request["messages"][2]["content"], '{"revision": 1}')
        self.assertEqual(request["messages"][-1]["content"], "Check the existing part.")
        assistant = {"role": "assistant", "content": None, "tool_calls": first.calls}
        current = [*history, assistant, {"role": "tool", "tool_call_id": "check", "content": '{"revision": 1}'}]
        self.replies.append((200, [chat({"content": "Verified"}, "stop"), "[DONE]"]))
        result = await model.complete(current, TOOLS, self.emit, replay={id(assistant): first.replay})
        request = self.requests[-1][1]
        self.assertEqual(request["messages"][-2]["reasoning_content"], "new private step")
        self.assertEqual(request["messages"][-1]["tool_call_id"], "check")
        self.assertEqual(result.content, "Verified")

    async def test_nonthinking_deepseek_and_generic_chat_keep_endpoint_contract(self):
        for origin, options in (("https://api.deepseek.com", {"thinking": {"type": "disabled"}}),
                                ("https://api.example.test", {})):
            model = Model(self.client, origin + "/v1", "example", "fixture")
            self.replies.append((200, [chat({"content": "OK"}, "stop"), "[DONE]"]))
            result = await model.complete(MESSAGES, [], self.emit)
            request, body = self.requests[-1]
            self.assertEqual(request.url.path, "/v1/chat/completions")
            self.assertEqual(request.headers["authorization"], "Bearer fixture")
            self.assertEqual(body, {"model": "example", "messages": MESSAGES, "stream": True, "max_tokens": 8192, **options})
            self.assertEqual(result.content, "OK")

    async def test_native_moonshot_replays_reasoning_without_forcing_a_mode(self):
        for domain in ("api.moonshot.cn", "api.moonshot.ai"):
            with self.subTest(domain=domain):
                model = Model(self.client, f"https://{domain}/v1", "configured-kimi", "fixture")
                call = {"index": 0, "id": "kimi-measure", "function": {"name": "measure", "arguments": "{}"}}
                self.replies.append((200, [
                    chat({"reasoning_content": "private Kimi context"}), chat({"tool_calls": [call]}, "tool_calls"),
                    "[DONE]",
                ]))
                result = await model.complete(MESSAGES, TOOLS, self.emit)
                self.assertEqual(result.replay, "private Kimi context")
                self.assertNotIn("thinking", self.requests[-1][1])
                assistant = {"role": "assistant", "content": None, "tool_calls": result.calls}
                receipt = {"role": "tool", "tool_call_id": "kimi-measure", "content": '{}'}
                self.replies.append((200, [chat({"content": "Saved"}, "stop"), "[DONE]"]))
                await model.complete([*MESSAGES, assistant, receipt], TOOLS, self.emit,
                                     replay={id(assistant): result.replay})
                body = self.requests[-1][1]
                self.assertNotIn("thinking", body)
                self.assertEqual(body["messages"][-2]["reasoning_content"], "private Kimi context")
                self.assertEqual(body["messages"][-1], {**receipt, "name": "measure"})
                self.assertNotIn("reasoning_content", assistant)
        self.assertEqual(self.visible, ["Saved", "Saved"])

    async def test_agent_never_persists_private_provider_replay(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        store = SessionStore(directory / "agent")
        model = Model(self.client, "https://api.deepseek.com", "test-deepseek", "fixture", thinking="enabled")
        queue = asyncio.Queue()
        agent = Agent(model, queue.put_nowait, store=store)
        self.addAsyncCleanup(agent.shutdown)
        self.replies.append((200, [chat({"reasoning_content": "hidden provider evidence", "content": "公开"}, "stop"), "[DONE]"]))
        agent.receive({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": 1}})
        await asyncio.wait_for(queue.get(), 2)
        agent.receive({"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": {"cwd": str(directory), "mcpServers": []}})
        session_id = (await asyncio.wait_for(queue.get(), 2))["result"]["sessionId"]
        agent.receive({"jsonrpc": "2.0", "id": 3, "method": "session/prompt", "params": {
            "sessionId": session_id, "prompt": [{"type": "text", "text": "你好"}],
        }})
        self.assertNotIn("hidden provider evidence", json.dumps(await asyncio.wait_for(queue.get(), 2)))
        terminal = await asyncio.wait_for(queue.get(), 2)
        self.assertNotIn("hidden provider evidence", json.dumps(terminal))
        update = terminal["params"]["update"]
        self.assertEqual(update["sessionUpdate"], "session_info_update")
        meta = update["_meta"]["particraft"]
        self.assertEqual(meta["turnStatus"]["state"], "completed")
        self.assertIsNone(meta["usage"])
        self.assertIn("estimatedInputTokens", meta["usageBreakdown"])
        self.assertEqual((await asyncio.wait_for(queue.get(), 2))["result"]["stopReason"], "end_turn")
        self.assertNotIn("hidden provider evidence", json.dumps(store.read(session_id)))
        self.assertEqual(list(agent.sessions[session_id].provider_replay.values()), ["hidden provider evidence"])

    async def test_http_error_redacts_secrets_while_preserving_structured_detail(self):
        self.replies.append((401, [{"error": {"type": "authentication_error", "message": "invalid key sk-" + "ant-secret-token-123456"}}]))
        model = Model(self.client, "https://api.anthropic.com", "test-claude", "sk-" + "ant-secret-token-123456", protocol="anthropic")
        with self.assertRaises(ModelError) as ctx:
            await model.complete(MESSAGES, TOOLS, self.emit)
        self.assertNotIn("sk-" + "ant-secret-token-123456", str(ctx.exception))
        self.assertIn("HTTP 401", str(ctx.exception))
        self.assertIn("authentication_error", str(ctx.exception))
        self.assertEqual((ctx.exception.data or {}).get("reason"), "auth_failed")
