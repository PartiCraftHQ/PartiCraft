"""Regression tests covering V12 comprehensive audit fixes in particraft-agent."""
from __future__ import annotations

import asyncio
import base64
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import httpx

from particraft_agent.agent import Agent
from particraft_agent.anthropic_protocol import request as build_anthropic_body
from particraft_agent.gemini_protocol import request as build_gemini_body
from particraft_agent.media import compress_image_b64
from particraft_agent.model import (
    Model,
    ModelError,
    _is_vision_incompatibility_error,
)
from particraft_agent.schedules import ScheduleService
from particraft_agent.store import SessionStore


def _make_animated_gif_bytes() -> bytes:
    """Create a tiny valid 2-frame animated GIF in memory."""
    from io import BytesIO
    from PIL import Image

    buf = BytesIO()
    frames = [Image.new("RGB", (8, 8), (255, 0, 0)), Image.new("RGB", (8, 8), (0, 0, 255))]
    frames[0].save(buf, format="GIF", save_all=True, append_images=frames[1:], duration=100, loop=0)
    return buf.getvalue()


class MediaGifRegressionTests(unittest.TestCase):
    def test_animated_gif_is_preserved_not_flattened(self):
        gif_bytes = _make_animated_gif_bytes()
        raw_b64 = base64.b64encode(gif_bytes).decode("ascii")
        out = compress_image_b64(raw_b64, "image/gif", prefer_png=True)
        self.assertIsNotNone(out)
        self.assertEqual(out["mimeType"], "image/gif")
        self.assertTrue(out.get("animated"))
        self.assertEqual(base64.b64decode(out["data"]), gif_bytes)


class ModelProtocolRegressionTests(unittest.IsolatedAsyncioTestCase):
    def _model(self, client: httpx.AsyncClient, url: str = "https://mock.local/v1") -> Model:
        return Model(client, url, "test-model", "sk-test-secret", protocol="chat")

    async def test_http_400_includes_detail_while_401_stays_private(self):
        async def noop_emit(_text: str) -> None:
            return None

        def handler_400(request: httpx.Request) -> httpx.Response:
            return httpx.Response(400, json={"error": {"message": "context_length_exceeded: max 128k"}})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler_400)) as client:
            model = self._model(client)
            with self.assertRaises(ModelError) as ctx:
                await model.complete([{"role": "user", "content": "hi"}], [], noop_emit)
            self.assertIn("context_length_exceeded", str(ctx.exception))

        def handler_401(request: httpx.Request) -> httpx.Response:
            return httpx.Response(401, json={"error": {"message": "invalid sk-test-secret"}})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler_401)) as client:
            model = self._model(client)
            with self.assertRaises(ModelError) as ctx:
                await model.complete([{"role": "user", "content": "hi"}], [], noop_emit)
            self.assertNotIn("sk-test-secret", str(ctx.exception))
            self.assertIn("Model endpoint returned HTTP 401:", str(ctx.exception))
            self.assertEqual((ctx.exception.data or {}).get("statusCode"), 401)

    def test_vision_incompatibility_classifier_does_not_flag_generic_400(self):
        self.assertFalse(_is_vision_incompatibility_error("context_length_exceeded"))
        self.assertFalse(_is_vision_incompatibility_error("Invalid JSON parameter"))
        self.assertTrue(_is_vision_incompatibility_error("image_url is not supported by this model"))
        self.assertTrue(_is_vision_incompatibility_error("This model does not support vision inputs"))

    async def test_transient_503_retries_and_succeeds(self):
        attempts = {"count": 0}
        emitted: list[str] = []

        async def emit(text: str) -> None:
            emitted.append(text)

        def handler(request: httpx.Request) -> httpx.Response:
            attempts["count"] += 1
            if attempts["count"] == 1:
                return httpx.Response(503, text="upstream overloaded")
            sse = (
                'data: {"choices":[{"delta":{"content":"Recovered!"},"finish_reason":null}]}\n\n'
                'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
                "data: [DONE]\n\n"
            )
            return httpx.Response(200, content=sse.encode("utf-8"), headers={"content-type": "text/event-stream"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            model = self._model(client)
            result = await model.complete([{"role": "user", "content": "hi"}], [], emit)
            self.assertEqual(attempts["count"], 2)
            self.assertEqual(result.content, "Recovered!")
            self.assertEqual("".join(emitted), "Recovered!")

    async def test_completed_text_stream_without_done_marker_succeeds(self):
        async def noop_emit(_text: str) -> None:
            return None

        def handler(request: httpx.Request) -> httpx.Response:
            sse = (
                'data: {"choices":[{"delta":{"content":"Hello"},"finish_reason":null}]}\n\n'
                'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
            )
            return httpx.Response(200, content=sse.encode("utf-8"), headers={"content-type": "text/event-stream"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            model = self._model(client)
            result = await model.complete([{"role": "user", "content": "hi"}], [], noop_emit)
            self.assertEqual(result.content, "Hello")

    def test_anthropic_prompt_caching_and_malformed_args_guard(self):
        long_system = "S" * 1600
        messages = [
            {"role": "system", "content": long_system},
            {"role": "user", "content": "q1"},
            {"role": "assistant", "content": "a1", "tool_calls": [{"id": "tc1", "function": {"name": "foo", "arguments": "{broken"}}]},
            {"role": "tool", "tool_call_id": "tc1", "content": "ok"},
            {"role": "user", "content": "q2"},
            {"role": "assistant", "content": "a2"},
            {"role": "user", "content": "q3"},
        ]
        tools = [
            {"type": "function", "function": {"name": f"t{i}", "description": "d", "parameters": {"type": "object"}}}
            for i in range(3)
        ]
        body = build_anthropic_body("claude-sonnet", messages, tools, {}, 4096)
        self.assertIsInstance(body["system"], list)
        self.assertEqual(body["system"][0]["cache_control"], {"type": "ephemeral"})
        self.assertEqual(body["tools"][-1]["cache_control"], {"type": "ephemeral"})
        # Malformed JSON arguments must fall back safely without raising
        assistant_blocks = body["messages"][1]["content"]
        tool_use = [b for b in assistant_blocks if b.get("type") == "tool_use"][0]
        self.assertEqual(tool_use["input"], {"_raw_arguments": "{broken"})

    def test_gemini_skips_orphaned_tool_and_handles_malformed_args(self):
        messages = [
            {"role": "user", "content": "q1"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "tc1", "function": {"name": "foo", "arguments": "{bad"}}]},
            {"role": "tool", "tool_call_id": "tc1", "content": "res1"},
            {"role": "tool", "tool_call_id": "orphan_id", "content": "ignored"},
        ]
        body = build_gemini_body(messages, [], {})
        # Should succeed without KeyError or JSONDecodeError
        self.assertGreaterEqual(len(body["contents"]), 2)


class AgentAndScheduleRegressionTests(unittest.TestCase):
    def test_clean_trailing_orphans_removes_dangling_tool_and_call(self):
        msgs = [
            {"role": "user", "content": "hi"},
            {"role": "tool", "tool_call_id": "missing", "content": "orphan"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "function": {"name": "x", "arguments": "{}"}}]},
        ]
        cleaned = Agent._clean_trailing_orphans(msgs)
        self.assertEqual(len(cleaned), 1)
        self.assertEqual(cleaned[0]["role"], "user")

    def test_compact_tool_payload_deduplicates_and_caps_size(self):
        huge = "X" * 30000
        payload = {
            "content": [{"type": "text", "text": huge}],
            "structuredContent": {"big": huge},
            "isError": False,
        }
        compacted = Agent._compact_tool_payload(payload)
        self.assertLessEqual(len(compacted), 17000)
        parsed = json.loads(compacted)
        self.assertTrue(parsed.get("truncated"))
        self.assertIn("structuredContent", parsed.get("preview", ""))

    def test_prepare_model_messages_prunes_old_images_keeps_recent(self):
        msgs = []
        for idx in range(5):
            msgs.append({"role": "user", "content": f"turn {idx}", "_images": [{"mimeType": "image/png", "data": "AA=="}]})
            msgs.append({"role": "assistant", "content": f"reply {idx}"})
        from particraft_agent.agent import Session
        from particraft_agent.context_compiler import compile_context
        prepared = compile_context(Session("audit", messages=msgs))
        self.assertEqual([m for m in prepared if m.get("_images")], [msgs[-2]])
        self.assertIs(prepared[-1], msgs[-1])
        self.assertTrue(all(m.get("_images") for m in msgs[::2]))

    def test_schedule_corrupt_json_is_backed_up_not_crashing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sched_file = root / "schedules-v1.json"
            sched_file.write_text("{not valid json!!!", encoding="utf-8")
            store = SessionStore(root / "sessions.db")
            service = ScheduleService(root, store, extensions=None, studio_mcp=False)
            self.assertEqual(service.items, {})
            backups = list(root.glob("schedules-v1.corrupt-*.json"))
            self.assertTrue(backups)

    def test_schedule_overdue_once_marked_missed_instead_of_firing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = SessionStore(root / "sessions.db")
            past = datetime.now().astimezone() - timedelta(minutes=10)
            sched_file = root / "schedules-v1.json"
            sched_file.write_text(
                json.dumps(
                    {
                        "format": 1,
                        "jobs": {
                            "once-old": {
                                "id": "once-old",
                                "cron": f"@once {past.isoformat()}",
                                "prompt": "hello",
                                "paused": False,
                                "currentlyRunning": False,
                                "lastRun": None,
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            service = ScheduleService(root, store, extensions=None, studio_mcp=False)
            self.assertEqual(service.items["once-old"].get("status"), "missed")


if __name__ == "__main__":
    unittest.main()
