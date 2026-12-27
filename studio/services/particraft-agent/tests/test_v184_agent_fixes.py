"""Regression tests for v1.8.4 PartiCraft Agent fixes (Rows 6, 9, 10, 13)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest

import httpx

from particraft_agent.agent import Agent, Tool
from particraft_agent.codex_subscription import PLAN_SCOPE, RESOURCE, CodexSubscription
from particraft_agent.desktop import DesktopExtensions
from particraft_agent.model import ModelError, ModelTurn
from particraft_agent.providers import PROVIDERS
from particraft_agent.store import SessionStore

CLIENT = "oaiapp_fixture"
MODEL = "fixture-codex"


def event(kind: str, **data) -> str:
    return "data: " + json.dumps({"type": kind, **data}) + "\n\n"


class DummyServer:
    process = type("Proc", (), {"returncode": None})()

    async def close(self):
        return None


class DummyTool(Tool):
    def __init__(self, name: str, fn):
        super().__init__(name, name, f"Tool {name}", {"type": "object", "properties": {}}, DummyServer())
        self._fn = fn

    async def call(self, arguments: dict, meta: dict | None = None) -> dict:
        return await self._fn(arguments)


class SlowEchoModel:
    name = "deepseek-flash"
    replay_scope = ("slow-echo",)

    def __init__(self):
        self.gate = asyncio.Event()
        self.started = asyncio.Event()
        self.seen_tools: list[list[dict]] = []

    async def complete(self, messages, tools, emit, *, replay=None):
        self.seen_tools.append(list(tools))
        self.started.set()
        await self.gate.wait()
        await emit("ok")
        return ModelTurn("ok", [], "stop", usage={"inputTokens": 42, "outputTokens": 18, "totalTokens": 60})


class ToolCallingModel:
    name = "deepseek-flash"
    replay_scope = ("tool-calling",)

    def __init__(self, tool_names: list[str]):
        self.queue = list(tool_names)
        self.seen_tools: list[list[dict]] = []

    async def complete(self, messages, tools, emit, *, replay=None):
        self.seen_tools.append(list(tools))
        if tools and self.queue:
            tname = self.queue.pop(0)
            return ModelTurn(
                "",
                [{"id": f"call_{tname}", "type": "function", "function": {"name": tname, "arguments": "{}"}}],
                "tool_calls",
                usage={"inputTokens": 10, "outputTokens": 5, "totalTokens": 15},
            )
        await emit("done")
        return ModelTurn("done", [], "stop", usage={"inputTokens": 20, "outputTokens": 10, "totalTokens": 30})


class AgentV184FixesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.state = self.root / "agent"
        self.store = SessionStore(self.state)
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(self._http_handler))
        self.addAsyncCleanup(self.client.aclose)
        self.outbox: list[dict] = []
        self.extensions = DesktopExtensions(
            self.client, self.state, None, lambda key: self.store.preferences().get(key)
        )

    def _http_handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.deepseek.com":
            if request.url.path == "/models":
                return httpx.Response(200, json={"data": [{"id": "deepseek-flash"}]})
            if request.url.path == "/chat/completions":
                sse = 'data: {"choices":[{"index":0,"delta":{"content":"OK"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
                return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})
        if str(request.url) == f"{RESOURCE}/responses":
            return self._codex_response(request)
        return httpx.Response(200, json={"data": []})

    def _codex_response(self, request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="", headers={"content-type": "text/event-stream"})

    async def _rpc(self, agent: Agent, req_id: int, method: str, **params) -> dict:
        before = len(self.outbox)
        agent.receive({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
        for _ in range(200):
            for msg in self.outbox[before:]:
                if msg.get("id") == req_id:
                    if "error" in msg:
                        raise AssertionError(f"RPC {method} failed: {msg['error']}")
                    return msg["result"]
            await asyncio.sleep(0.01)
        raise TimeoutError(f"Timed out waiting for RPC {req_id} ({method})")

    async def test_set_thinking_effort_while_session_prompt_is_active_and_usage_records_resolved_model(self):
        slow_model = SlowEchoModel()
        self.extensions.model_for = lambda session: slow_model  # type: ignore[method-assign]
        agent = Agent(slow_model, self.outbox.append, store=self.store, extensions=self.extensions)
        self.addAsyncCleanup(agent.shutdown)
        await self._rpc(agent, 1, "initialize", protocolVersion=1)
        await self._rpc(
            agent,
            101,
            "_particraft/providers/config/save",
            providerId="custom_deepseek",
            fields=[{"key": PROVIDERS["custom_deepseek"].api_key, "value": "deepseek-fixture-key"}],
        )
        sess_id = (await self._rpc(agent, 2, "session/new", cwd=str(self.root), mcpServers=[]))["sessionId"]

        # Start an active prompt that blocks on slow_model.gate
        agent.receive(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "session/prompt",
                "params": {"sessionId": sess_id, "prompt": [{"type": "text", "text": "Run step 1"}]},
            }
        )
        await asyncio.wait_for(slow_model.started.wait(), timeout=2.0)
        self.assertIsNotNone(agent.sessions[sess_id].active_prompt)

        # Row 10: Changing thinking_effort WHILE active_prompt is running succeeds cleanly!
        updated = await self._rpc(
            agent, 4, "session/set_config_option", sessionId=sess_id, configId="thinking_effort", value="low"
        )
        effort_opt = next(o for o in updated["configOptions"] if o["id"] == "thinking_effort")
        self.assertEqual(effort_opt["currentValue"], "low")
        self.assertEqual(agent.sessions[sess_id].metadata.get("thinkingEffort"), "low")

        # Release active prompt and verify it completes cleanly AND records non-null model in usage_ledger
        slow_model.gate.set()
        for _ in range(200):
            if any(m.get("id") == 3 for m in self.outbox):
                break
            await asyncio.sleep(0.01)
        prompt_reply = next(m for m in self.outbox if m.get("id") == 3)
        self.assertEqual(prompt_reply["result"]["stopReason"], "end_turn")

        from contextlib import closing

        with closing(self.store._connect()) as conn:
            rows = conn.execute("SELECT model, provider, total_tokens FROM usage_ledger WHERE session_id = ?", (sess_id,)).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "deepseek-flash")
        self.assertEqual(rows[0][2], 60)

    async def test_particraft_mode_preferences_chat_only_and_smart_approve_permissions(self):
        tool_model = ToolCallingModel(["read_model_info", "write_project_file"])
        self.extensions.model_for = lambda session: tool_model  # type: ignore[method-assign]
        agent = Agent(tool_model, self.outbox.append, store=self.store, extensions=self.extensions)
        self.addAsyncCleanup(agent.shutdown)
        await self._rpc(agent, 1, "initialize", protocolVersion=1)
        await self._rpc(
            agent,
            101,
            "_particraft/providers/config/save",
            providerId="custom_deepseek",
            fields=[{"key": PROVIDERS["custom_deepseek"].api_key, "value": "deepseek-fixture-key"}],
        )
        sess_id = (await self._rpc(agent, 2, "session/new", cwd=str(self.root), mcpServers=[]))["sessionId"]

        called: list[str] = []

        async def run_read(_args):
            called.append("read_model_info")
            return {"content": [{"type": "text", "text": "info"}]}

        async def run_write(_args):
            called.append("write_project_file")
            return {"content": [{"type": "text", "text": "written"}]}

        agent.sessions[sess_id].tools["read_model_info"] = DummyTool("read_model_info", run_read)
        agent.sessions[sess_id].tools["write_project_file"] = DummyTool("write_project_file", run_write)

        # Row 6: Upsert PARTICRAFT_MODE='chat' disables tools
        await self._rpc(agent, 10, "_particraft/config/upsert", key="PARTICRAFT_MODE", value="chat", isSecret=False)
        cfg_all = await self._rpc(agent, 11, "_particraft/config/read-all")
        self.assertEqual(cfg_all["config"]["PARTICRAFT_MODE"], "chat")
        await self._rpc(
            agent, 12, "session/prompt", sessionId=sess_id, prompt=[{"type": "text", "text": "Just chat"}]
        )
        self.assertEqual(tool_model.seen_tools[-1], [])
        self.assertEqual(called, [])

        # Switch to PARTICRAFT_MODE='smart_approve': read_model_info runs automatically, write_project_file requests permission
        await self._rpc(agent, 13, "_particraft/config/upsert", key="PARTICRAFT_MODE", value="smart_approve", isSecret=False)
        agent.receive(
            {
                "jsonrpc": "2.0",
                "id": 14,
                "method": "session/prompt",
                "params": {"sessionId": sess_id, "prompt": [{"type": "text", "text": "Read then write"}]},
            }
        )
        perm_req = None
        for _ in range(200):
            perm_req = next((m for m in self.outbox if m.get("method") == "session/request_permission"), None)
            if perm_req is not None:
                break
            await asyncio.sleep(0.01)
        self.assertIsNotNone(perm_req)
        self.assertEqual(called, ["read_model_info"])  # Read tool ran without prompting!
        self.assertEqual(perm_req["params"]["toolCall"]["title"], "write_project_file")

        # Approve once via JSON-RPC client response
        agent.receive(
            {
                "jsonrpc": "2.0",
                "id": perm_req["id"],
                "result": {"outcome": {"outcome": "selected", "optionId": "allow_once"}},
            }
        )
        for _ in range(200):
            if any(m.get("id") == 14 for m in self.outbox):
                break
            await asyncio.sleep(0.01)
        self.assertEqual(called, ["read_model_info", "write_project_file"])

    async def test_codex_model_extracts_usage_and_reports_clear_quota_error(self):
        mode_box = {"mode": "ok"}

        def codex_transport(request: httpx.Request) -> httpx.Response:
            if mode_box["mode"] == "429":
                return httpx.Response(
                    429,
                    json={"error": {"type": "usage_limit_reached", "message": "You have hit your ChatGPT Plus usage limit."}},
                )
            sse = (
                event("response.reasoning_summary_text.delta", delta="Analyzing domain...")
                + event("response.output_text.delta", delta="Solved.")
                + event(
                    "response.completed",
                    response={
                        "status": "completed",
                        "output": [{"type": "message", "content": [{"type": "output_text", "text": "Solved."}]}],
                        "usage": {
                            "input_tokens": 1200,
                            "input_tokens_details": {"cached_tokens": 400},
                            "output_tokens": 350,
                            "total_tokens": 1550,
                        },
                    },
                )
            )
            return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(codex_transport)) as codex_http:
            sub = CodexSubscription(codex_http, self.root, lambda d, enc: d[::-1])
            sub._save(
                {
                    "access_token": "tok",
                    "refresh_token": "ref",
                    "scopes": PLAN_SCOPE,
                    "expires_at": time.time() + 600,
                    "client_id": CLIENT,
                    "subject": "acct-1",
                    "id_token": "id-tok",
                    "models": [{"id": MODEL, "name": "GPT-5.4"}],
                }
            )
            model = sub.model(MODEL, effort="high")
            emitted: list[str] = []
            thoughts: list[str] = []

            async def emit_cb(t: str):
                emitted.append(t)

            async def thought_cb(t: str):
                thoughts.append(t)

            # Row 13: Codex usage extraction + reasoning summary callback
            turn = await model.complete([{"role": "user", "content": "Hi"}], [], emit_cb, on_thought=thought_cb)
            self.assertEqual(turn.content, "Solved.")
            self.assertEqual(thoughts, ["Analyzing domain..."])
            self.assertEqual(
                turn.usage,
                {"inputTokens": 1200, "outputTokens": 350, "totalTokens": 1550, "cacheReadTokens": 400},
            )

            # Row 9: Clear HTTP 429 quota error with credits_exhausted reason
            mode_box["mode"] = "429"
            with self.assertRaises(ModelError) as ctx:
                await model.complete([{"role": "user", "content": "Hi"}], [], emit_cb)
            self.assertIn("429", str(ctx.exception))
            self.assertIn("切换", str(ctx.exception))
            self.assertEqual((ctx.exception.data or {}).get("reason"), "credits_exhausted")
