"""Regression tests for multimodal tool image handling, truncate/fork, inference metadata, and particraft_plot."""

import base64
import io
import json
from pathlib import Path
import tempfile
import unittest

import httpx

from particraft_agent.agent import Agent
from particraft_agent.desktop import DesktopExtensions
from particraft_agent.media import extract_tool_images, supports_vision
from particraft_agent.model import Model, _VISION_UNSUPPORTED_SCOPES
from particraft_agent.model_protocol import ModelTurn
from particraft_agent.store import SessionStore
from particraft_agent.tools import Tool


def _make_png_b64(width: int = 320, height: int = 240, color: tuple[int, int, int] = (37, 99, 235)) -> str:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _sse_response(events: list[dict | str], status: int = 200) -> httpx.Response:
    lines = []
    for event in events:
        payload = event if isinstance(event, str) else json.dumps(event)
        lines.append(f"data: {payload}\n\n")
    return httpx.Response(status, content="".join(lines).encode("utf-8"))


class _StubToolServer:
    def __init__(self, handler):
        self.handler = handler
        self.closed = False

    async def request(self, method: str, params: dict):
        return await self.handler(params.get("name"), params.get("arguments") or {})

    async def close(self):
        self.closed = True


class _ScriptedModel:
    def __init__(self, name: str, turns: list[ModelTurn], effort: str = "high"):
        self.name = name
        self.effort = effort
        self._turns = list(turns)
        self.seen_messages: list[list[dict]] = []

    @property
    def replay_scope(self):
        return ("scripted", self.name)

    async def complete(self, messages, tools, emit, *, replay=None, on_thought=None):
        self.seen_messages.append([dict(m) for m in messages])
        turn = self._turns.pop(0)
        if turn.content:
            await emit(turn.content)
        return turn


class BatchFeaturesTest(unittest.IsolatedAsyncioTestCase):
    def test_extract_tool_images_strips_huge_base64_and_keeps_compact_previews(self):
        huge_b64 = _make_png_b64(1600, 1200)
        outcome = {
            "content": [
                {"type": "text", "text": "已读取图片"},
                {
                    "type": "image",
                    "data": huge_b64,
                    "mimeType": "image/png",
                    "annotations": {"audience": ["assistant"]},
                    "_meta": {"particraft/presentation": "diagnostic", "particraft/source_path": "/tmp/a.png"},
                },
            ],
            "isError": False,
        }
        sanitized, model_images, ui_images = extract_tool_images(outcome)
        dumped = json.dumps(sanitized, ensure_ascii=False)
        self.assertNotIn(huge_b64[:40], dumped)
        self.assertIn("a.png", dumped)
        self.assertEqual(len(model_images), 1)
        self.assertEqual(len(ui_images), 1)
        self.assertEqual(ui_images[0]["type"], "image")
        self.assertEqual(ui_images[0]["mimeType"], "image/png")
        self.assertEqual(ui_images[0]["_meta"]["particraft/source_path"], "/tmp/a.png")

    async def test_deepseek_vision_enabled_and_http_400_caches_unsupported_scope(self):
        self.assertTrue(supports_vision("openai", "api.deepseek.com", "deepseek-flash"))
        self.assertTrue(supports_vision("openai", "api.deepseek.com", "deepseek-v4-pro"))
        self.assertFalse(supports_vision("openai", "api.deepseek.com", "deepseek-coder"))

        captured: list[dict] = []
        replies: list[httpx.Response] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(json.loads(request.content.decode("utf-8")))
            return replies.pop(0)

        transport = httpx.MockTransport(handler)
        _VISION_UNSUPPORTED_SCOPES.clear()
        try:
            async with httpx.AsyncClient(transport=transport) as client:
                messages = [
                    {"role": "user", "content": "看图", "_created": 100, "_message_id": "m1"},
                    {"role": "assistant", "content": None, "tool_calls": [
                        {"id": "c1", "type": "function", "function": {"name": "inspect", "arguments": "{}"}}
                    ], "_created": 100},
                    {"role": "tool", "tool_call_id": "c1", "content": '{"ok":true}', "_created": 100,
                     "_images": [{"mimeType": "image/jpeg", "data": _make_png_b64(64, 64)}]},
                ]
                chunks: list[str] = []

                async def emit(text: str):
                    chunks.append(text)

                # 1) Modern DeepSeek model sends image_url while stripping private metadata keys
                ds = Model(client, "https://api.deepseek.com", "deepseek-flash", "k")
                replies.append(_sse_response([
                    {"choices": [{"index": 0, "delta": {"content": "看到蓝色方块"}, "finish_reason": None}]},
                    {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
                    "[DONE]",
                ]))
                turn = await ds.complete(messages, [], emit)
                self.assertEqual(turn.content, "看到蓝色方块")
                self.assertEqual(len(captured), 1)
                body_text = json.dumps(captured[0])
                self.assertIn("image_url", body_text)
                self.assertNotIn("_images", body_text)
                self.assertNotIn("_created", body_text)

                # 2) Legacy text-only model never sends image_url
                captured.clear()
                legacy = Model(client, "https://api.deepseek.com", "deepseek-coder", "k")
                replies.append(_sse_response([
                    {"choices": [{"index": 0, "delta": {"content": "纯文本回复"}, "finish_reason": None}]},
                    {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
                    "[DONE]",
                ]))
                turn_legacy = await legacy.complete(messages, [], emit)
                self.assertEqual(turn_legacy.content, "纯文本回复")
                self.assertNotIn("image_url", json.dumps(captured[0]))

                # 3) Endpoint returning HTTP 400 on image_url retries without image AND caches scope
                captured.clear()
                compat = Model(client, "https://api.openai.com/v1", "gpt-5-mini", "k")
                replies.append(httpx.Response(400, json={"error": {"message": "image_url not supported"}}))
                replies.append(_sse_response([
                    {"choices": [{"index": 0, "delta": {"content": "重试成功"}, "finish_reason": None}]},
                    {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
                    "[DONE]",
                ]))
                turn2 = await compat.complete(messages, [], emit)
                self.assertEqual(turn2.content, "重试成功")
                self.assertEqual(len(captured), 2)
                self.assertIn("image_url", json.dumps(captured[0]))
                self.assertNotIn("image_url", json.dumps(captured[1]))
                self.assertIn(compat.replay_scope, _VISION_UNSUPPORTED_SCOPES)

                # Subsequent call on the same cached scope skips image_url immediately
                captured.clear()
                replies.append(_sse_response([
                    {"choices": [{"index": 0, "delta": {"content": "缓存命中"}, "finish_reason": None}]},
                    {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
                    "[DONE]",
                ]))
                turn3 = await compat.complete(messages, [], emit)
                self.assertEqual(turn3.content, "缓存命中")
                self.assertEqual(len(captured), 1)
                self.assertNotIn("image_url", json.dumps(captured[0]))
        finally:
            _VISION_UNSUPPORTED_SCOPES.clear()

    async def test_deepseek_thinking_output_budget_and_legacy_compatible_fields(self):
        from particraft_agent.reasoning import capabilities

        captured: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(json.loads(request.content.decode("utf-8")))
            return _sse_response([
                {"choices": [{"index": 0, "delta": {"content": "ok"}, "finish_reason": None}]},
                {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
                "[DONE]",
            ])

        async def emit(_text: str):
            pass

        img_messages = [
            {"role": "user", "content": "看图", "_images": [{"mimeType": "image/png", "data": _make_png_b64(32, 32)}]},
        ]
        text_messages = [{"role": "user", "content": "纯文本"}]

        _VISION_UNSUPPORTED_SCOPES.clear()
        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                pro_reasoning = capabilities("custom_deepseek", "deepseek-v4-pro")
                pro = Model(
                    client, "https://api.deepseek.com", "deepseek-v4-pro", "k",
                    reasoning=pro_reasoning, effort="max",
                )
                await pro.complete(img_messages, [], emit)
                await pro.complete(text_messages, [], emit)

                flash_reasoning = capabilities("custom_deepseek", "deepseek-flash")
                flash = Model(
                    client, "https://api.deepseek.com", "deepseek-flash", "k",
                    reasoning=flash_reasoning, effort="max",
                )
                await flash.complete(img_messages, [], emit)

                self.assertEqual(len(captured), 3)
                for request in captured:
                    self.assertNotIn("reasoning_effort", request)
                    self.assertEqual(request["thinking"], {"type": "enabled"})
                    self.assertEqual(request["max_tokens"], 32768)
        finally:
            _VISION_UNSUPPORTED_SCOPES.clear()

    async def test_truncate_partial_fork_inference_and_tool_ui_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = SessionStore(root / "state")
            sent: list[dict] = []
            model = _ScriptedModel("model-alpha", [
                ModelTurn("", [{"id": "tc1", "type": "function", "function": {"name": "inspect_img", "arguments": "{}"}}], "tool_calls"),
                ModelTurn("第一轮回复", [], "stop"),
                ModelTurn("第二轮回复", [], "stop"),
                ModelTurn("编辑后的回复", [], "stop"),
            ], effort="high")
            agent = Agent(model, sent.append, store=store)
            async with httpx.AsyncClient() as client:
                agent.extensions = DesktopExtensions(client, root / "state", model)

                await agent._dispatch("initialize", {"protocolVersion": 1})
                sid = (await agent._dispatch("session/new", {"cwd": str(root), "mcpServers": []}))["sessionId"]
                session = agent.sessions[sid]

                # Register a mock image tool
                async def fake_tool(_name, _args):
                    return {
                        "content": [
                            {"type": "text", "text": "ok"},
                            {"type": "image", "data": _make_png_b64(400, 300), "mimeType": "image/png",
                             "annotations": {"audience": ["assistant"]},
                             "_meta": {"particraft/source_path": str(root / "pic.png")}},
                        ],
                        "isError": False,
                    }

                server = _StubToolServer(fake_tool)
                session.tools["inspect_img"] = Tool(
                    server=server, name="inspect_project_image", public_name="inspect_img",
                    description="inspect", schema={"type": "object", "properties": {}},
                )

                # Turn 1
                await agent._dispatch("session/prompt", {
                    "sessionId": sid,
                    "prompt": [{"type": "text", "text": "请检查图片"}],
                    "_meta": {"particraft": {"created": 1700000100, "messageId": "user-1"}},
                })
                # Verify tool_call_update emitted compact UI image and sanitized rawOutput
                updates = [m["params"]["update"] for m in sent if m.get("method") == "session/update"]
                completed = [u for u in updates if u.get("sessionUpdate") == "tool_call_update" and u.get("status") == "completed"]
                self.assertEqual(len(completed), 1)
                self.assertTrue(completed[0].get("content"))
                self.assertEqual(completed[0]["content"][0]["content"]["type"], "image")

                # Verify inference metadata emitted on assistant chunk including thinkingEffort
                assistant_chunks = [u for u in updates if u.get("sessionUpdate") == "agent_message_chunk"]
                self.assertTrue(any(
                    u.get("_meta", {}).get("particraft", {}).get("inference", {}).get("resolvedModel") == "model-alpha"
                    and u.get("_meta", {}).get("particraft", {}).get("inference", {}).get("thinkingEffort") == "high"
                    for u in assistant_chunks
                ))

                # Turn 2
                await agent._dispatch("session/prompt", {
                    "sessionId": sid,
                    "prompt": [{"type": "text", "text": "第二个问题"}],
                    "_meta": {"particraft": {"created": 1700000200, "messageId": "user-2"}},
                })

                # Fork before Turn 2 -> should keep ONLY Turn 1!
                forked_id = (await agent._dispatch("session/fork", {
                    "sessionId": sid,
                    "cwd": str(root),
                    "_meta": {"conversationBefore": 1700000200},
                }))["sessionId"]
                forked_rec = agent.find_record(forked_id)
                self.assertIsNotNone(forked_rec)
                forked_users = [m["content"] for m in forked_rec["messages"] if m["role"] == "user"]
                self.assertEqual(forked_users, ["请检查图片"])

                # In-place truncate at Turn 2 via DesktopExtensions -> keeps only Turn 1!
                await agent._dispatch("_particraft/session/conversation/truncate", {
                    "sessionId": sid,
                    "truncateFrom": 1700000200,
                })
                remaining_users = [m["content"] for m in session.messages if m["role"] == "user"]
                self.assertEqual(remaining_users, ["请检查图片"])

                # Re-submit edited Turn 2
                await agent._dispatch("session/prompt", {
                    "sessionId": sid,
                    "prompt": [{"type": "text", "text": "修改后的第二个问题"}],
                    "_meta": {"particraft": {"created": 1700000201, "messageId": "user-2-edited"}},
                })
                final_users = [m["content"] for m in session.messages if m["role"] == "user"]
                self.assertEqual(final_users, ["请检查图片", "修改后的第二个问题"])

    def test_particraft_plot_generates_crisp_charts(self):
        import particraft_plot as pp

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "reports"
            p1 = pp.line_chart(
                {"真空负压": ([0, 2000, 4000, 6000, 9600], [0, 3.2, 7.5, 13.8, 28.4]),
                 "传统堆载": ([0, 2000, 4000, 6000, 9600], [0, 3.6, 8.2, 15.1, 31.2])},
                title="荷载-沉降曲线对比",
                subtitle="SZH2 试桩实测结果",
                xlabel="荷载 Q (kN)",
                ylabel="沉降 s (mm)",
                annotate_peaks=True,
                output=out_dir / "line.png",
                svg=True,
            )
            self.assertTrue(p1.is_file() and p1.stat().st_size > 10_000)
            self.assertTrue(p1.with_suffix(".svg").is_file())

            p2 = pp.bar_chart(
                ["方案A", "方案B", "方案C"],
                {"最大沉降": [28.4, 31.2, 24.8], "残余沉降": [9.1, 10.5, 7.6]},
                title="方案对比",
                output=out_dir / "bar.png",
            )
            self.assertTrue(p2.is_file() and p2.stat().st_size > 8_000)

            p3 = pp.multi_panel(
                [
                    {"kind": "line", "title": "沉降曲线", "series": ([0, 1, 2, 3], [0, 2, 5, 11]), "xlabel": "t (s)", "ylabel": "s (mm)"},
                    {"kind": "bar", "title": "峰值统计", "categories": ["A", "B"], "values": [12.5, 9.8], "ylabel": "kN"},
                ],
                title="综合试验结果",
                output=out_dir / "panel.png",
            )
            self.assertTrue(p3.is_file() and p3.stat().st_size > 10_000)
