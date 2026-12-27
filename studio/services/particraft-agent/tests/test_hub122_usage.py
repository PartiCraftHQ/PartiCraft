"""Offline regression coverage for per-attempt metering and replayable turn status."""

import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx

from particraft_agent.agent import Agent, Session, _RunUsage
from particraft_agent.codex_subscription import CodexModel
from particraft_agent.model import Model, ModelError
from particraft_agent.model_protocol import normalize_usage
from particraft_agent.store import SessionStore


class Frames(httpx.AsyncByteStream):
    def __init__(self, *items):
        self.items = items

    async def __aiter__(self):
        for item in self.items:
            if isinstance(item, BaseException):
                raise item
            yield ("data: " + json.dumps(item) + "\n\n").encode()


class MeteringTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = SessionStore(self.root)
        self.session = Session("s", str(self.root), title="Test")
        self.out = []
        self.responses = []
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.MockTransport(lambda request: self.responses.pop(0)), trust_env=False,
        ))

    async def prompt(self, protocol, *responses):
        self.responses.extend(responses)
        if protocol == "codex":
            class Subscription:
                client = self.client

                async def access_token(self, *args):
                    return "mock"

            model = CodexModel(Subscription(), "gpt-5", ("x", "y"))
        else:
            model = Model(self.client, "https://offline.invalid", "test", "mock", protocol=protocol)
        agent = Agent(model, self.out.append, store=self.store)
        agent.sessions["s"] = self.session
        rpc = None
        try:
            await agent._prompt(self.session, [{"type": "text", "text": "test"}])
        except ModelError as exc:
            rpc = exc.data["turnStatus"]
            if exc.data.get("reason") == "credits_exhausted":
                self.assertEqual(rpc["reason"], "credits_exhausted")
        except asyncio.CancelledError:
            self.assertTrue(self.session.cancel_requested)
        self.assertFalse(self.responses)

        def terminal(events):
            return [e for e in events if e.get("_meta", {}).get("particraft", {}).get(
                "turnStatus", {}).get("state") not in (None, "waiting")]

        live = terminal(e["params"]["update"] for e in self.out if e.get("method") == "session/update")
        saved = SessionStore(self.root).read("s")[1]["history"]
        self.assertEqual(live, terminal(agent._replay_updates(saved)))
        self.assertEqual(len(live), 1)
        meta = live[0]["_meta"]["particraft"]
        if rpc:
            self.assertEqual(meta["turnStatus"], rpc)
        rows = self.store.list_usage_records("s")
        self.assertEqual(len(rows), len(responses))
        self.assertEqual(len(rows), len({r["attempt_id"] for r in rows}))
        self.assertTrue(all(r["user_action_id"] == meta["turnStatus"]["userMessageId"] for r in rows))
        return meta, rows

    async def test_anthropic_cumulative_output_before_disconnect(self):
        start = {"type": "message_start", "message": {"usage": {
            "input_tokens": 12, "cache_read_input_tokens": 5, "cache_creation_input_tokens": 3,
        }}}
        delta = {"type": "message_delta", "delta": {}, "usage": {"output_tokens": 3}}
        stream = Frames(start, delta, delta, httpx.ReadError("offline"))
        meta, rows = await self.prompt("anthropic", httpx.Response(200, stream=stream))
        self.assertEqual(meta["usage"]["totalTokens"], 23)
        self.assertEqual(rows[0]["cache_write_tokens"], 3)
        self.assertEqual(rows[0]["cache_read_tokens"], 5)

    async def test_gemini_error_frame(self):
        stream = Frames({"usageMetadata": {"promptTokenCount": 20, "thoughtsTokenCount": 2,
                                           "candidatesTokenCount": 1}, "error": {"code": 500}})
        meta, rows = await self.prompt("gemini", httpx.Response(200, stream=stream))
        self.assertEqual(meta["usage"]["totalTokens"], 23)
        self.assertEqual(rows[0]["total_tokens"], 23)

    async def test_cancelled_after_explicit_zero(self):
        self.session.cancel_requested = True
        stream = Frames({"usage": {"total_tokens": 0}}, asyncio.CancelledError())
        meta, rows = await self.prompt("chat", httpx.Response(200, stream=stream))
        self.assertEqual(meta["turnStatus"]["state"], "cancelled")
        self.assertEqual(meta["usage"], {"totalTokens": 0})
        self.assertEqual(rows[0]["cost_source"], "provider_reported")
        self.assertNotIn("estimatedInputTokens", meta["usageBreakdown"])

    async def test_quota_stops_immediately(self):
        error = httpx.Response(429, json={"error": {"code": "insufficient_quota"}})
        meta, rows = await self.prompt("chat", error)
        self.assertEqual(meta["turnStatus"]["reason"], "credits_exhausted")
        self.assertIsNone(meta["usage"])
        self.assertEqual(rows[0]["cost_source"], "estimated")
        self.assertEqual(meta["usageBreakdown"]["estimatedInputTokens"], rows[0]["est_input_tokens"])

    async def test_codex_failure(self):
        stream = Frames({"type": "response.failed", "response": {
            "error": {"code": "usage_limit_reached"}, "usage": {"total_tokens": 23},
        }})
        meta, rows = await self.prompt("codex", httpx.Response(200, stream=stream))
        self.assertEqual(meta["turnStatus"]["reason"], "credits_exhausted")
        self.assertEqual(meta["usage"]["totalTokens"], 23)
        self.assertEqual(rows[0]["total_tokens"], 23)

    async def test_rate_limit_retries_and_counts_each_attempt_once(self):
        error = httpx.Response(429, json={"error": {"code": "rate_limit_exceeded",
                              "message": "Quota exceeded per minute, see billing"}, "usage": {"total_tokens": 7}})
        data = {"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]}
        usage = {"usage": {"total_tokens": 23}}
        with patch("particraft_agent.model._retry_delay_seconds", return_value=0):
            meta, rows = await self.prompt("chat", error, httpx.Response(200, stream=Frames(data, usage, usage)))
        self.assertEqual(meta["turnStatus"]["state"], "completed")
        self.assertEqual(meta["usage"]["totalTokens"], 30)
        self.assertEqual(sorted(r["total_tokens"] for r in rows), [7, 23])

    def test_duplicate_attempt_and_later_unknown_round(self):
        agent = Agent(None, self.out.append, store=self.store)
        totals = _RunUsage()
        attempt = {"attempt_id": "a", "usage": {"totalTokens": 23}}
        for turn, requests in [("first", [attempt, attempt]), ("first", [attempt]), ("next", [{"attempt_id": "b"}])]:
            agent._record_model_usage(
                self.session, {}, created_timestamp=1, usage=requests[-1].get("usage"),
                user_action_id="u", model_turn_id=turn, trigger_reason="tool_loop",
                segments=None, attempts=requests, run_usage=totals,
            )
        self.assertEqual(totals.reported, {"totalTokens": 23})
        self.assertIsNone(totals.estimated_input)
        self.assertCountEqual([r["cost_source"] for r in self.store.list_usage_records("s")],
                              ["provider_reported", "unknown"])
        self.assertIsNone(normalize_usage(False, -1, "0"))

    async def test_codex_ordinary_quota_throttle(self):
        error = httpx.Response(429, json={"error": {
            "code": "rate_limit_exceeded", "message": "Requests per minute quota exceeded",
        }})
        meta, rows = await self.prompt("codex", error)
        self.assertEqual(meta["turnStatus"]["reason"], "rate_limited")
        self.assertIsNone(meta["usage"])
        self.assertEqual(rows[0]["cost_source"], "estimated")

    async def test_later_tool_failure_keeps_first_round(self):
        class Tool:
            name = "validate_solver_input"

            def model_tool(self):
                return {"type": "function", "function": {"name": self.name, "parameters": {"type": "object"}}}

            async def call(self, *args, **kwargs):
                return {"structuredContent": {"ok": True}}

        self.session.tools[Tool.name] = Tool()
        self.session.always_allowed_tools.add(Tool.name)
        call = {"index": 0, "id": "c", "type": "function", "function": {"name": Tool.name, "arguments": "{}"}}
        stream = Frames({"choices": [{"delta": {"tool_calls": [call]}, "finish_reason": "tool_calls"}]},
                        {"usage": {"total_tokens": 23}})
        failure = httpx.Response(429, json={"error": {"code": "credits_exhausted"}})
        meta, rows = await self.prompt("chat", httpx.Response(200, stream=stream), failure)
        self.assertEqual(meta["turnStatus"]["reason"], "credits_exhausted")
        self.assertEqual(meta["usage"]["totalTokens"], 23)
        self.assertEqual(meta["usageBreakdown"]["estimatedInputTokens"],
                         next(r["est_input_tokens"] for r in rows if r["cost_source"] == "estimated"))
