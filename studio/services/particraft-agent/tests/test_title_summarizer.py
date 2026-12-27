"""Tests for intelligent concise conversation title summarization (heuristic + async LLM)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import tempfile
import unittest

import httpx

from particraft_agent.agent import Agent
from particraft_agent.model import Model
from particraft_agent.store import SessionStore
from particraft_agent.title_summarizer import (
    display_units,
    heuristic_session_title,
    needs_llm_title_summary,
    sanitize_llm_title,
)


def _sse(*events: dict | str) -> str:
    return "".join(f"data: {e if isinstance(e, str) else json.dumps(e, ensure_ascii=False)}\n\n" for e in events)


def _chat_chunk(delta: dict, finish: str | None = None) -> dict:
    return {"choices": [{"delta": delta, "finish_reason": finish}]}


class TitleSummarizerTests(unittest.IsolatedAsyncioTestCase):
    def test_heuristic_condenses_verbose_chinese_and_english_prompts(self):
        long_zh = (
            "你好！请帮我建立一个三维货船在波浪冲击条件下的流固耦合数值仿真模型，"
            "船长20m、型宽4m，能上网帮我查查看资料吗？"
        )
        title_zh = heuristic_session_title(long_zh)
        self.assertLessEqual(display_units(title_zh), 32)
        self.assertNotIn("你好", title_zh)
        self.assertNotIn("请帮我", title_zh)
        self.assertNotIn("上网", title_zh)
        self.assertIn("货船", title_zh)

        multi_clause = "目前计算任务可以选择暂停，继续了吧。另外，对话标题目前都太长，应该智能性的总结一个不至于太长的标题。"
        title_mc = heuristic_session_title(multi_clause)
        self.assertLessEqual(display_units(title_mc), 32)
        self.assertLess(len(title_mc), 20)

        long_en = (
            "Can you please help me build a 3D dam break fluid-structure interaction simulation "
            "with an elastic baffle plate and plot the impact force history?"
        )
        title_en = heuristic_session_title(long_en)
        self.assertLessEqual(len(title_en), 36)
        self.assertFalse(title_en.lower().startswith("can you"))
        self.assertIn("dam break", title_en.lower())

    def test_sanitize_llm_title_strips_quotes_prefixes_and_punctuation(self):
        self.assertEqual(sanitize_llm_title('标题：“三维货船波浪冲击流固耦合。”\n多余解释'), "三维货船波浪冲击流固耦合")
        self.assertEqual(sanitize_llm_title("《砂土边坡降雨失稳分析》"), "砂土边坡降雨失稳分析")
        self.assertIsNone(sanitize_llm_title("抱歉，我无法为您生成标题。"))
        self.assertFalse(needs_llm_title_summary("三维溃坝"))
        self.assertTrue(needs_llm_title_summary("请帮我建立一个三维溃坝冲击弹性挡板的流固耦合算例并输出冲击力曲线"))

    async def test_agent_upgrades_session_title_via_llm_and_emits_live_session_info_update(self):
        requests_seen: list[dict] = []

        def transport_handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            requests_seen.append(body)
            sys_text = json.dumps(body.get("messages", []), ensure_ascii=False)
            if "标题提炼助手" in sys_text:
                return httpx.Response(
                    200,
                    text=_sse(_chat_chunk({"content": "“货船波浪冲击流固耦合”"}, "stop"), "[DONE]"),
                    headers={"Content-Type": "text/event-stream"},
                )
            return httpx.Response(
                200,
                text=_sse(_chat_chunk({"content": "好的，我将为您构建三维货船流固耦合模型。"}, "stop"), "[DONE]"),
                headers={"Content-Type": "text/event-stream"},
            )

        client = await self.enterAsyncContext(httpx.AsyncClient(transport=httpx.MockTransport(transport_handler)))
        directory = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        store = SessionStore(directory / "agent")
        model = Model(client, "https://api.openai.com/v1/chat/completions", "gpt-4o-mini", "fixture")
        model.allow_mock_title_summary = True
        queue: asyncio.Queue[dict] = asyncio.Queue()
        agent = Agent(model, queue.put_nowait, store=store)
        self.addAsyncCleanup(agent.shutdown)

        agent.receive({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": 1}})
        await asyncio.wait_for(queue.get(), 2)
        agent.receive({"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": {"cwd": str(directory), "mcpServers": []}})
        session_id = (await asyncio.wait_for(queue.get(), 2))["result"]["sessionId"]

        long_prompt = "你好，我想模拟一艘大型货船在极端波浪冲击作用下的三维流固耦合动力响应，请先帮我规划几何与网格。"
        agent.receive({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "session/prompt",
            "params": {"sessionId": session_id, "prompt": [{"type": "text", "text": long_prompt}]},
        })

        title_updates: list[str] = []
        while True:
            msg = await asyncio.wait_for(queue.get(), 3)
            if msg.get("method") == "session/update":
                upd = msg["params"]["update"]
                if upd.get("sessionUpdate") == "session_info_update" and upd.get("title"):
                    title_updates.append(upd["title"])
            if msg.get("id") == 3:
                break

        self.assertTrue(title_updates)
        self.assertEqual(title_updates[-1], "货船波浪冲击流固耦合")
        _, persisted = store.read(session_id)
        self.assertEqual(persisted["title"], "货船波浪冲击流固耦合")
        self.assertTrue(persisted["metadata"].get("llmTitleGenerated"))

    async def test_manual_user_set_name_is_never_overwritten_by_auto_summarizer(self):
        def transport_handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                text=_sse(_chat_chunk({"content": "收到。"}, "stop"), "[DONE]"),
                headers={"Content-Type": "text/event-stream"},
            )

        client = await self.enterAsyncContext(httpx.AsyncClient(transport=httpx.MockTransport(transport_handler)))
        directory = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        store = SessionStore(directory / "agent")
        model = Model(client, "https://api.openai.com/v1/chat/completions", "gpt-4o-mini", "fixture")
        model.allow_mock_title_summary = True
        queue: asyncio.Queue[dict] = asyncio.Queue()
        agent = Agent(model, queue.put_nowait, store=store)
        self.addAsyncCleanup(agent.shutdown)

        agent.receive({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": 1}})
        await asyncio.wait_for(queue.get(), 2)
        agent.receive({"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": {"cwd": str(directory), "mcpServers": []}})
        session_id = (await asyncio.wait_for(queue.get(), 2))["result"]["sessionId"]

        # Simulate user manually setting a custom title before sending the prompt
        agent.sessions[session_id].title = "我的专属船体方案A"
        agent.sessions[session_id].metadata["userSetName"] = True
        agent.save(agent.sessions[session_id])

        agent.receive({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "session/prompt",
            "params": {
                "sessionId": session_id,
                "prompt": [{"type": "text", "text": "请帮我详细分析这艘货船在波浪冲击下的流固耦合应力与运动响应"}],
            },
        })
        while True:
            msg = await asyncio.wait_for(queue.get(), 3)
            if msg.get("id") == 3:
                break

        _, persisted = store.read(session_id)
        self.assertEqual(persisted["title"], "我的专属船体方案A")
