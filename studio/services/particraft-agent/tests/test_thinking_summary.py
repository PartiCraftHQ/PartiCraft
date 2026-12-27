"""Verify live thinking summarization, streaming emission, and private CoT non-persistence."""

import asyncio
import json
from pathlib import Path
import tempfile
import unittest

import httpx

from particraft_agent.agent import Agent
from particraft_agent.model import Model
from particraft_agent.store import SessionStore
from particraft_agent.thinking_summary import ThinkingSummarizer


def sse(*events):
    return "".join("data: " + (event if isinstance(event, str) else json.dumps(event)) + "\n\n" for event in events)


def chat(delta, finish_reason=None):
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}]}


class ThinkingSummarizerTest(unittest.TestCase):
    def test_distills_chinese_steps_and_strips_filler_and_code(self):
        clock = [0.0]
        summarizer = ThinkingSummarizer(time_fn=lambda: clock[0], min_step_interval=1.0, heartbeat_interval=4.0)

        # First chunk immediately emits heartbeat to break silent waiting.
        first = summarizer.feed("好的，让我先")
        self.assertIsNotNone(first)
        self.assertEqual(first.current, "")
        self.assertEqual(first.steps, ())

        # Completing the first sentence emits the first distilled step immediately.
        clock[0] = 0.4
        second = summarizer.feed("分析塑料水瓶的整体尺寸与内部水体结构。\n")
        self.assertIsNotNone(second)
        self.assertEqual(second.current, "分析塑料水瓶的整体尺寸与内部水体结构")
        self.assertEqual(second.steps, ("分析塑料水瓶的整体尺寸与内部水体结构",))

        # Code block inside thought never leaks raw Python lines; emits a clean hint once.
        clock[0] = 2.0
        third = summarizer.feed("```python\nbody = Cylinder(30, 200)\n```\n")
        self.assertIsNotNone(third)
        self.assertEqual(third.current, "推演建模与计算脚本结构")
        self.assertNotIn("Cylinder", third.current)

        # Next heading produces a distinct step after throttle interval.
        clock[0] = 3.5
        fourth = summarizer.feed("**设计瓶肩过渡圆角与防滑加强筋**\n")
        self.assertIsNotNone(fourth)
        self.assertEqual(fourth.current, "设计瓶肩过渡圆角与防滑加强筋")
        self.assertEqual(len(fourth.steps), 3)

    def test_distills_english_deduplicates_and_emits_heartbeat(self):
        clock = [0.0]
        summarizer = ThinkingSummarizer(time_fn=lambda: clock[0], min_step_interval=1.0, heartbeat_interval=4.0)

        # Complete heading in first chunk commits immediately.
        first = summarizer.feed("Okay, let me first plan the water bottle geometry profile.\n")
        self.assertIsNotNone(first)
        self.assertEqual(first.current, "Plan the water bottle geometry profile")

        # Near-duplicate phrasing is deduplicated.
        clock[0] = 2.0
        dup = summarizer.feed("Let me plan the water bottle geometry profile.\n")
        self.assertIsNone(dup)

        # Continuing tokens without a new step emit a heartbeat after heartbeat_interval.
        clock[0] = 4.5
        beat = summarizer.feed("checking ")
        self.assertIsNotNone(beat)
        self.assertEqual(beat.current, "Plan the water bottle geometry profile")
        self.assertEqual(beat.steps, ("Plan the water bottle geometry profile",))

    def test_caps_step_window_and_length(self):
        clock = [0.0]
        summarizer = ThinkingSummarizer(max_steps=3, max_chars=24, min_step_interval=0.0, time_fn=lambda: clock[0])
        lines = [
            "分析整个塑料水瓶的几何参数与约束条件。\n",
            "规划瓶身中部收腰防滑纹理与局部凹槽。\n",
            "构造瓶口外螺纹与配套瓶盖密封结构。\n",
            "生成瓶内液面边界并校验实体封闭体积。\n",
        ]
        last = None
        for idx, line in enumerate(lines):
            clock[0] = float(idx)
            last = summarizer.feed(line)
        self.assertIsNotNone(last)
        self.assertEqual(len(last.steps), 3)
        self.assertTrue(all(len(step) <= 25 for step in last.steps))

    def test_strips_meta_prefixes_and_avoids_mid_parenthesis_cut(self):
        clock = [0.0]
        summarizer = ThinkingSummarizer(max_ascii_chars=52, min_step_interval=0.0, time_fn=lambda: clock[0])
        first = summarizer.feed("The user explicitly asks for a full assembly design plan.\n")
        self.assertIsNotNone(first)
        self.assertEqual(first.current, "A full assembly design plan")
        clock[0] = 1.0
        second = summarizer.feed("Embossed logo geometry (extrude boss projected onto cylindrical bottle wall).\n")
        self.assertIsNotNone(second)
        self.assertEqual(second.current, "Embossed logo geometry…")
        self.assertNotIn("(", second.current)


class LiveThinkingStreamTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.replies = []
        self.client = await self.enterAsyncContext(httpx.AsyncClient(transport=httpx.MockTransport(self.server)))

    def server(self, request):
        status, events = self.replies.pop(0)
        return httpx.Response(status, text=sse(*events), headers={"Content-Type": "text/event-stream"})

    async def test_deepseek_reasoning_emits_ephemeral_summary_and_never_persists_raw_cot(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        store = SessionStore(directory / "agent")
        model = Model(self.client, "https://api.deepseek.com", "deepseek-flash", "fixture", thinking="enabled")
        queue = asyncio.Queue()
        agent = Agent(model, queue.put_nowait, store=store)
        self.addAsyncCleanup(agent.shutdown)

        self.replies.append((200, [
            chat({"reasoning_content": "好的，让我先分析塑料水瓶整体尺寸与内部水体结构。\n"}),
            chat({"reasoning_content": "PRIVATE_RAW_COT_TOKEN_DO_NOT_LEAK\n"}),
            chat({"content": "已规划完成。"}, "stop"),
            "[DONE]",
        ]))

        agent.receive({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": 1}})
        await asyncio.wait_for(queue.get(), 2)
        agent.receive({"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": {"cwd": str(directory), "mcpServers": []}})
        session_id = (await asyncio.wait_for(queue.get(), 2))["result"]["sessionId"]
        agent.receive({"jsonrpc": "2.0", "id": 3, "method": "session/prompt", "params": {
            "sessionId": session_id, "prompt": [{"type": "text", "text": "建模水瓶"}],
        }})

        notifications = []
        result = None
        while result is None:
            msg = await asyncio.wait_for(queue.get(), 2)
            if "id" in msg:
                result = msg
            else:
                notifications.append(msg["params"]["update"])

        self.assertEqual(result["result"]["stopReason"], "end_turn")
        run_starts = [
            u["_meta"]["particraft"]["activeRunId"]
            for u in notifications
            if u.get("sessionUpdate") == "session_info_update" and u.get("_meta", {}).get("particraft", {}).get("activeRunId")
        ]
        self.assertEqual(len(run_starts), 1)
        run_id = run_starts[0]

        thought_updates = [u for u in notifications if u.get("sessionUpdate") == "agent_thought_chunk"]
        self.assertTrue(thought_updates)
        self.assertTrue(all(u["content"]["text"] == "" for u in thought_updates))
        self.assertTrue(all(u["_meta"]["particraft"]["activeRunId"] == run_id for u in thought_updates))
        summaries = [u["_meta"]["particraft"].get("thinkingSummary") for u in thought_updates if u["_meta"]["particraft"].get("thinkingSummary")]
        self.assertTrue(any("分析塑料水瓶整体尺寸与内部水体结构" in s["current"] for s in summaries))

        # Active run is cleared cleanly when the turn finishes.
        self.assertEqual(notifications[-1]["sessionUpdate"], "session_info_update")
        self.assertIsNone(notifications[-1]["_meta"]["particraft"]["activeRunId"])

        # Raw CoT and ephemeral summaries are NEVER persisted in SQLite history or messages.
        persisted = json.dumps(store.read(session_id), ensure_ascii=False)
        self.assertNotIn("PRIVATE_RAW_COT_TOKEN_DO_NOT_LEAK", persisted)
        self.assertNotIn("agent_thought_chunk", persisted)
        self.assertNotIn("thinkingSummary", persisted)

    async def test_anthropic_and_gemini_forward_thought_deltas_to_on_thought(self):
        anthropic = Model(self.client, "https://api.anthropic.com", "test-claude", "key", protocol="anthropic")
        self.replies.append((200, [
            {"type": "message_start"},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": ""}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "Step one.\n"}},
            {"type": "content_block_stop", "index": 0},
            {"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": "Done"}},
            {"type": "content_block_stop", "index": 1},
            {"type": "message_delta", "delta": {"stop_reason": "end_turn"}},
            {"type": "message_stop"},
        ]))
        anth_thoughts = []

        async def noop(_text):
            pass

        async def collect_anth(text):
            anth_thoughts.append(text)

        await anthropic.complete([{"role": "user", "content": "hi"}], [], noop, on_thought=collect_anth)
        self.assertEqual(anth_thoughts, ["Step one.\n"])

        gemini = Model(self.client, "https://generativelanguage.googleapis.com/v1beta", "models/test-gemini", "key", protocol="gemini")
        self.replies.append((200, [
            {"candidates": [{"content": {"role": "model", "parts": [{"text": "Gemini step.\n", "thought": True}]}}]},
            {"candidates": [{"finishReason": "STOP", "content": {"role": "model", "parts": [{"text": "Done"}]}}]},
        ]))
        gem_thoughts = []

        async def collect_gem(text):
            gem_thoughts.append(text)

        await gemini.complete([{"role": "user", "content": "hi"}], [], noop, on_thought=collect_gem)
        self.assertEqual(gem_thoughts, ["Gemini step.\n"])

    async def test_token_usage_captured_across_protocols_and_persisted_on_final_turn(self):
        # 1. Chat Completions (trailing usage-only chunk with choices: [])
        chat_model = Model(self.client, "https://api.deepseek.com", "deepseek-flash", "fixture", thinking="enabled")
        self.replies.append((200, [
            chat({"content": "结果"}, "stop"),
            {"choices": [], "usage": {
                "prompt_tokens": 820,
                "completion_tokens": 180,
                "total_tokens": 1000,
                "prompt_cache_hit_tokens": 512,
            }},
            "[DONE]",
        ]))

        async def noop(_text):
            pass

        chat_turn = await chat_model.complete([{"role": "user", "content": "hi"}], [], noop)
        self.assertEqual(chat_turn.usage, {
            "inputTokens": 820,
            "outputTokens": 180,
            "totalTokens": 1000,
            "cacheReadTokens": 512,
        })

        # 2. Anthropic Messages (message_start + message_delta usage)
        anthropic = Model(self.client, "https://api.anthropic.com", "test-claude", "key", protocol="anthropic")
        self.replies.append((200, [
            {"type": "message_start", "message": {"usage": {
                "input_tokens": 300,
                "cache_read_input_tokens": 200,
                "cache_creation_input_tokens": 50,
            }}},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": "OK"}},
            {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 90}},
            {"type": "message_stop"},
        ]))
        anth_turn = await anthropic.complete([{"role": "user", "content": "hi"}], [], noop)
        self.assertEqual(anth_turn.usage, {
            "inputTokens": 550,
            "outputTokens": 90,
            "totalTokens": 640,
            "cacheReadTokens": 200,
            "cacheWriteTokens": 50,
        })

        # 3. Gemini usageMetadata (including thoughtsTokenCount)
        gemini = Model(self.client, "https://generativelanguage.googleapis.com/v1beta", "models/test-gemini", "key", protocol="gemini")
        self.replies.append((200, [
            {
                "candidates": [{"finishReason": "STOP", "content": {"role": "model", "parts": [{"text": "Done"}]}}],
                "usageMetadata": {
                    "promptTokenCount": 400,
                    "candidatesTokenCount": 75,
                    "thoughtsTokenCount": 125,
                    "totalTokenCount": 600,
                },
            },
        ]))
        gem_turn = await gemini.complete([{"role": "user", "content": "hi"}], [], noop)
        self.assertEqual(gem_turn.usage, {
            "inputTokens": 400,
            "outputTokens": 200,
            "totalTokens": 600,
        })

        # 4. Agent emits and persists usage metadata chunk on the final assistant message
        directory = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        store = SessionStore(directory / "agent")
        queue = asyncio.Queue()
        agent = Agent(chat_model, queue.put_nowait, store=store)
        self.addAsyncCleanup(agent.shutdown)
        self.replies.append((200, [
            chat({"content": "回复正文"}, "stop"),
            {"choices": [], "usage": {"prompt_tokens": 900, "completion_tokens": 340, "total_tokens": 1240}},
            "[DONE]",
        ]))
        agent.receive({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": 1}})
        await asyncio.wait_for(queue.get(), 2)
        agent.receive({"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": {"cwd": str(directory), "mcpServers": []}})
        session_id = (await asyncio.wait_for(queue.get(), 2))["result"]["sessionId"]
        agent.receive({"jsonrpc": "2.0", "id": 3, "method": "session/prompt", "params": {
            "sessionId": session_id, "prompt": [{"type": "text", "text": "测试"}],
        }})

        updates = []
        done_msg = None
        while done_msg is None:
            msg = await asyncio.wait_for(queue.get(), 2)
            if "id" in msg:
                done_msg = msg
            else:
                updates.append(msg["params"]["update"])

        self.assertEqual(done_msg["result"]["stopReason"], "end_turn")
        usage_chunks = [
            u for u in updates
            if u.get("sessionUpdate") == "agent_message_chunk" and u.get("_meta", {}).get("particraft", {}).get("usage")
        ]
        self.assertEqual(len(usage_chunks), 1)
        self.assertEqual(usage_chunks[0]["content"]["text"], "")
        self.assertEqual(usage_chunks[0]["_meta"]["particraft"]["usage"], {
            "inputTokens": 900,
            "outputTokens": 340,
            "totalTokens": 1240,
        })
        # Persisted in session history for replay
        persisted = store.read(session_id)[1]["history"]
        self.assertTrue(any(
            entry.get("_meta", {}).get("particraft", {}).get("usage", {}).get("totalTokens") == 1240
            for entry in persisted
        ))


if __name__ == "__main__":
    unittest.main()
