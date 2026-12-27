"""HUB-059 tests: OAuth catalog flagship sorting, session/new atomic binding, and upstream resolved_model echo."""

import asyncio
from contextlib import closing
import json
import sqlite3
from pathlib import Path
import tempfile
import time
import unittest

import httpx

from particraft_agent import anthropic_protocol, gemini_protocol
from particraft_agent.agent import Agent
from particraft_agent.codex_subscription import CodexSubscription, PLAN_SCOPE, RESOURCE
from particraft_agent.desktop import DesktopExtensions
from particraft_agent.model import Model
from particraft_agent.model_protocol import events
from particraft_agent.store import SessionStore


def sse(*items) -> str:
    return "".join(
        "data: " + (item if isinstance(item, str) else json.dumps(item)) + "\n\n"
        for item in items
    )


def codex_event(kind: str, **data) -> str:
    return "data: " + json.dumps({"type": kind, **data}) + "\n\n"


class Hub059ModelSelectionAndResolvedEchoTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.state = self.root / "state"
        self.store = SessionStore(self.state)

    def _seed_codex_session(self, account: CodexSubscription, models: list[dict]) -> None:
        account._save({
            "access_token": "codex-access-token",
            "refresh_token": "codex-refresh-token",
            "scopes": PLAN_SCOPE,
            "expires_at": time.time() + 3600,
            "client_id": "oaiapp_hub059",
            "subject": "sub_hub059",
            "id_token": "id_hub059",
            "models": models,
        })

    async def test_codex_catalog_sorts_flagship_generations_and_filters_retired_levels(self):
        raw_catalog = {
            "models": [
                {"slug": "codex-mini-latest", "display_name": "Codex Mini", "visibility": "list"},
                {"slug": "o3-mini", "display_name": "o3 Mini", "visibility": "list"},
                {
                    "slug": "gpt-5.6-luna",
                    "display_name": "GPT-5.6 Luna",
                    "visibility": "list",
                    "supported_reasoning_levels": [{"effort": "low"}, {"effort": "medium"}, {"effort": "high"}],
                    "default_reasoning_level": "medium",
                },
                {"slug": "gpt-6.3-nano", "display_name": "GPT-6.3 Nano", "visibility": "list"},
                {"slug": "gpt-6.3-terra", "display_name": "GPT-6.3 Terra", "visibility": "list"},
                {"slug": "o3-pro", "display_name": "o3 Pro", "visibility": "list"},
                {"slug": "gpt-6.3-mini", "display_name": "GPT-6.3 Mini", "visibility": "list"},
                {"slug": "gpt-6.3-sol", "display_name": "GPT-6.3 Sol", "visibility": "list"},
                {"slug": "gpt-6.3-codex", "display_name": "GPT-6.3 Codex", "visibility": "list"},
                {"slug": "gpt-6.3-pro", "display_name": "GPT-6.3 Pro", "visibility": "list"},
                {
                    "slug": "gpt-6.3-astra",
                    "display_name": "GPT-6.3 Astra",
                    "visibility": "list",
                    "supported_reasoning_levels": [
                        {"effort": "low"},
                        {"effort": "medium"},
                        {"effort": "high"},
                        {"effort": "xhigh"},
                        {"effort": "ultra"},
                        {"effort": "persistent"},
                        {"effort": "unknown_future_tier"},
                    ],
                    "default_reasoning_level": "ultra",
                },
            ]
        }

        def handler(request: httpx.Request) -> httpx.Response:
            if str(request.url) == f"{RESOURCE}/models":
                return httpx.Response(200, json=raw_catalog)
            raise AssertionError(f"Unexpected URL: {request.url}")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            account = CodexSubscription(client, self.state, lambda data, _enc: data[::-1])
            models = await account._catalog("token-1")

        self.assertEqual(
            [m["id"] for m in models],
            [
                "gpt-6.3-astra",
                "gpt-6.3-pro",
                "gpt-6.3-codex",
                "gpt-6.3-sol",
                "gpt-6.3-terra",
                "gpt-6.3-mini",
                "gpt-6.3-nano",
                "gpt-5.6-luna",
                "o3-pro",
                "o3-mini",
                "codex-mini-latest",
            ],
        )
        astra = models[0]
        self.assertEqual(
            astra["reasoningLevels"],
            ["low", "medium", "high", "xhigh"],
        )
        self.assertEqual(astra["defaultReasoningLevel"], "high")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            desktop = DesktopExtensions(client, self.state, None)
            desktop.registry.codex = CodexSubscription(client, self.state, lambda data, _enc: data[::-1])
            self._seed_codex_session(desktop.registry.codex, models)
            cap = desktop.registry.thinking_capability("chatgpt_codex", "gpt-6.3-astra")
            self.assertEqual(cap["currentValue"], "high")
            self.assertEqual([opt["value"] for opt in cap["options"]], astra["reasoningLevels"])

    async def test_codex_catalog_preserves_synthetic_non_versioned_model_order(self):
        for synthetic_ids in (
            ["primary-model", "alternate-model", "shared-model"],
            ["alternate-model", "primary-model"],
        ):
            def handler(request: httpx.Request, ids=synthetic_ids) -> httpx.Response:
                if str(request.url) == f"{RESOURCE}/models":
                    return httpx.Response(200, json={"data": [{"id": mid, "name": mid} for mid in ids]})
                raise AssertionError(f"Unexpected URL: {request.url}")

            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                account = CodexSubscription(client, self.state, lambda data, _enc: data[::-1])
                models = await account._catalog("token-synthetic")
            self.assertEqual([m["id"] for m in models], synthetic_ids)

    async def test_session_new_meta_atomically_binds_model_and_effort_and_falls_back_safely(self):
        codex_models = [
            {
                "id": "gpt-6.3-astra",
                "name": "GPT-6.3 Astra",
                "reasoning": True,
                "reasoningLevels": ["low", "medium", "high", "ultra", "persistent"],
                "defaultReasoningLevel": "high",
            },
            {
                "id": "gpt-5.6-luna",
                "name": "GPT-5.6 Luna",
                "reasoning": True,
                "reasoningLevels": ["low", "medium", "high"],
                "defaultReasoningLevel": "medium",
            },
        ]

        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(500))) as client:
            desktop = DesktopExtensions(client, self.state, None)
            desktop.registry.codex = CodexSubscription(client, self.state, lambda data, _enc: data[::-1])
            self._seed_codex_session(desktop.registry.codex, codex_models)
            # Explicitly save global defaults to the lower-tier gpt-5.6-luna
            desktop.registry.write({
                "format": 1,
                "providers": {"chatgpt_codex": {"codex_transport": "oauth"}},
                "defaults": {"providerId": "chatgpt_codex", "modelId": "gpt-5.6-luna"},
            })

            sent: list[dict] = []
            agent = Agent(None, sent.append, store=self.store, extensions=desktop)
            self.addAsyncCleanup(agent.shutdown)
            await agent._dispatch("initialize", {"protocolVersion": 1})

            # Top-level and nested metadata both migrate retired depths on the selected model.
            s1 = (await agent._dispatch("session/new", {
                "cwd": str(self.root),
                "mcpServers": [],
                "_meta": {
                    "providerId": "chatgpt_codex",
                    "modelId": "gpt-6.3-astra",
                    "thinkingEffort": "ultra",
                },
            }))["sessionId"]
            info1 = (await agent._dispatch("_particraft/session/info", {"sessionId": s1}))["session"]["_meta"]
            self.assertEqual(info1["providerId"], "chatgpt_codex")
            self.assertEqual(info1["modelId"], "gpt-6.3-astra")
            self.assertEqual(info1["thinkingEffort"], "high")
            # Global defaults remain untouched
            self.assertEqual(desktop.registry.defaults()["modelId"], "gpt-5.6-luna")

            s2 = (await agent._dispatch("session/new", {
                "cwd": str(self.root),
                "mcpServers": [],
                "_meta": {
                    "particraft": {
                        "providerId": "chatgpt_codex",
                        "modelId": "gpt-6.3-astra",
                        "thinkingEffort": "persistent",
                    },
                },
            }))["sessionId"]
            info2 = (await agent._dispatch("_particraft/session/info", {"sessionId": s2}))["session"]["_meta"]
            self.assertEqual(info2["providerId"], "chatgpt_codex")
            self.assertEqual(info2["modelId"], "gpt-6.3-astra")
            self.assertEqual(info2["thinkingEffort"], "high")

            # 3) Stale modelId for a valid provider falls back cleanly to provider catalog[0] (never raises)
            s3 = (await agent._dispatch("session/new", {
                "cwd": str(self.root),
                "mcpServers": [],
                "_meta": {
                    "providerId": "chatgpt_codex",
                    "modelId": "stale-retired-model-id",
                    "thinkingEffort": "high",
                },
            }))["sessionId"]
            info3 = (await agent._dispatch("_particraft/session/info", {"sessionId": s3}))["session"]["_meta"]
            self.assertEqual(info3["providerId"], "chatgpt_codex")
            self.assertEqual(info3["modelId"], "gpt-6.3-astra")
            self.assertEqual(info3["thinkingEffort"], "high")

            # 4) Unknown or unconfigured providerId falls back cleanly to defaults() (never raises)
            s4 = (await agent._dispatch("session/new", {
                "cwd": str(self.root),
                "mcpServers": [],
                "_meta": {
                    "providerId": "unconfigured_stale_provider",
                    "modelId": "ghost-model",
                },
            }))["sessionId"]
            info4 = (await agent._dispatch("_particraft/session/info", {"sessionId": s4}))["session"]["_meta"]
            self.assertEqual(info4["providerId"], "chatgpt_codex")
            self.assertEqual(info4["modelId"], "gpt-5.6-luna")

            # 5) session/fork preserves source metadata rather than falling back to defaults
            forked_id = (await agent._dispatch("session/fork", {
                "sessionId": s1,
                "cwd": str(self.root),
            }))["sessionId"]
            fork_info = (await agent._dispatch("_particraft/session/info", {"sessionId": forked_id}))["session"]["_meta"]
            self.assertEqual(fork_info["providerId"], "chatgpt_codex")
            self.assertEqual(fork_info["modelId"], "gpt-6.3-astra")
            self.assertEqual(fork_info["thinkingEffort"], "high")

    async def test_codex_model_extracts_resolved_model_and_updates_inference_and_ledger(self):
        codex_models = [
            {
                "id": "gpt-6.3-astra",
                "name": "GPT-6.3 Astra",
                "reasoning": True,
                "reasoningLevels": ["low", "medium", "high", "ultra", "persistent"],
                "defaultReasoningLevel": "high",
            },
            {
                "id": "gpt-5.6-luna",
                "name": "GPT-5.6 Luna",
                "reasoning": True,
                "reasoningLevels": ["low", "medium", "high"],
                "defaultReasoningLevel": "medium",
            },
        ]
        captured_payloads: list[dict] = []
        streams = [
            (
                codex_event("response.output_text.delta", delta="Verified Astra reply.")
                + codex_event(
                    "response.completed",
                    response={
                        "status": "completed",
                        "model": "gpt-6.3-astra-2026-04-15",
                        "output": [
                            {"type": "message", "content": [{"type": "output_text", "text": "Verified Astra reply."}]}
                        ],
                        "usage": {"input_tokens": 120, "output_tokens": 45, "total_tokens": 165},
                    },
                )
            ),
            (
                codex_event("response.output_text.delta", delta="Truncated")
                + codex_event(
                    "response.incomplete",
                    response={
                        "status": "incomplete",
                        "model": "gpt-6.3-astra-incomplete-snap",
                        "incomplete_details": {"reason": "max_output_tokens"},
                        "usage": {"input_tokens": 10, "output_tokens": 20, "total_tokens": 30},
                    },
                )
            ),
        ]

        def handler(request: httpx.Request) -> httpx.Response:
            if str(request.url) == f"{RESOURCE}/responses":
                captured_payloads.append(json.loads(request.content))
                return httpx.Response(200, content=streams.pop(0).encode("utf-8"))
            raise AssertionError(f"Unexpected URL: {request.url}")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            desktop = DesktopExtensions(client, self.state, None)
            desktop.registry.codex = CodexSubscription(client, self.state, lambda data, _enc: data[::-1])
            self._seed_codex_session(desktop.registry.codex, codex_models)
            desktop.registry.write({
                "format": 1,
                "providers": {"chatgpt_codex": {"codex_transport": "oauth"}},
                "defaults": {"providerId": "chatgpt_codex", "modelId": "gpt-5.6-luna"},
            })

            sent: list[dict] = []
            agent = Agent(None, sent.append, store=self.store, extensions=desktop)
            self.addAsyncCleanup(agent.shutdown)
            await agent._dispatch("initialize", {"protocolVersion": 1})

            sid = (await agent._dispatch("session/new", {
                "cwd": str(self.root),
                "mcpServers": [],
                "_meta": {
                    "providerId": "chatgpt_codex",
                    "modelId": "gpt-6.3-astra",
                    "thinkingEffort": "ultra",
                },
            }))["sessionId"]
            reply = await agent._dispatch("session/prompt", {
                "sessionId": sid,
                "prompt": [{"type": "text", "text": "Run check"}],
            })
            self.assertEqual(reply["stopReason"], "end_turn")

            # The migrated depth must reach the upstream request and message metadata.
            self.assertEqual(captured_payloads[0]["model"], "gpt-6.3-astra")
            self.assertEqual(captured_payloads[0]["reasoning"], {"effort": "high"})

            # Verify assistant message _inference records both requestedModel and echoed resolvedModel
            session = agent.sessions[sid]
            assistant_msgs = [m for m in session.messages if m.get("role") == "assistant"]
            self.assertEqual(len(assistant_msgs), 1)
            msg_inf = assistant_msgs[0]["_inference"]
            self.assertEqual(msg_inf["requestedModel"], "gpt-6.3-astra")
            self.assertEqual(msg_inf["resolvedModel"], "gpt-6.3-astra-2026-04-15")
            self.assertEqual(msg_inf["thinkingEffort"], "high")

            # Verify tail emit_turn_usage chunk carries echoed resolvedModel and unchanged requestedModel
            updates = [m["params"]["update"] for m in sent if m.get("method") == "session/update"]
            tail_chunks = [
                u for u in updates
                if u.get("sessionUpdate") == "agent_message_chunk"
                and (u.get("_meta", {}).get("particraft", {}).get("usage") is not None)
            ]
            self.assertEqual(len(tail_chunks), 1)
            tail_inf = tail_chunks[0]["_meta"]["particraft"]["inference"]
            self.assertEqual(tail_inf["requestedModel"], "gpt-6.3-astra")
            self.assertEqual(tail_inf["resolvedModel"], "gpt-6.3-astra-2026-04-15")

            # Verify SQLite usage_ledger recorded the real upstream model
            with closing(sqlite3.connect(self.store.path)) as conn:
                rows = conn.execute(
                    "SELECT model, provider, input_tokens, output_tokens, total_tokens FROM usage_ledger WHERE session_id = ?",
                    (sid,),
                ).fetchall()
            self.assertEqual(rows, [("gpt-6.3-astra-2026-04-15", "chatgpt_codex", 120, 45, 165)])

            # Verify CodexModel.complete() also extracts model on response.incomplete
            codex_model = desktop.registry.codex.model("gpt-6.3-astra", "high")

            async def _noop(_t: str) -> None:
                return None

            incomplete_turn = await codex_model.complete([{"role": "user", "content": "hi"}], [], _noop)
            self.assertEqual(incomplete_turn.finish_reason, "length")
            self.assertEqual(incomplete_turn.resolved_model, "gpt-6.3-astra-incomplete-snap")

    async def test_chat_anthropic_and_gemini_extract_resolved_model_and_update_agent(self):
        # 1) OpenAI Chat Completions via Model + Agent (with usage AND without usage)
        chat_replies = [
            sse(
                {"id": "cmpl-1", "model": "gpt-5.4-2026-03-01", "choices": [{"index": 0, "delta": {"content": "Hello"}}]},
                {
                    "id": "cmpl-1",
                    "model": "gpt-5.4-2026-03-01",
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 50, "completion_tokens": 12, "total_tokens": 62},
                },
                "[DONE]",
            ),
            # Second turn: echoes resolved model WITHOUT usage payload
            sse(
                {"id": "cmpl-2", "model": "gpt-5.4-2026-03-19", "choices": [{"index": 0, "delta": {"content": "NoUsage"}, "finish_reason": "stop"}]},
                "[DONE]",
            ),
        ]

        def chat_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text=chat_replies.pop(0), headers={"Content-Type": "text/event-stream"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(chat_handler)) as client:
            model = Model(client, "https://api.openai.com/v1", "gpt-5.4", "sk-fixture", provider_id="openai")
            sent: list[dict] = []
            agent = Agent(model, sent.append, store=self.store)
            self.addAsyncCleanup(agent.shutdown)
            await agent._dispatch("initialize", {"protocolVersion": 1})
            sid = (await agent._dispatch("session/new", {"cwd": str(self.root), "mcpServers": []}))["sessionId"]
            agent.sessions[sid].metadata.update(providerId="openai", modelId="gpt-5.4")

            res1 = await agent._dispatch("session/prompt", {
                "sessionId": sid,
                "prompt": [{"type": "text", "text": "ping 1"}],
            })
            self.assertEqual(res1["stopReason"], "end_turn")
            a1 = [m for m in agent.sessions[sid].messages if m.get("role") == "assistant"][-1]
            self.assertEqual(a1["_inference"]["requestedModel"], "gpt-5.4")
            self.assertEqual(a1["_inference"]["resolvedModel"], "gpt-5.4-2026-03-01")

            with closing(sqlite3.connect(self.store.path)) as conn:
                ledger_models = [
                    row[0]
                    for row in conn.execute("SELECT model FROM usage_ledger WHERE session_id = ?", (sid,)).fetchall()
                ]
            self.assertEqual(ledger_models, ["gpt-5.4-2026-03-01"])

            sent.clear()
            res2 = await agent._dispatch("session/prompt", {
                "sessionId": sid,
                "prompt": [{"type": "text", "text": "ping 2"}],
            })
            self.assertEqual(res2["stopReason"], "end_turn")
            a2 = [m for m in agent.sessions[sid].messages if m.get("role") == "assistant"][-1]
            self.assertEqual(a2["_inference"]["requestedModel"], "gpt-5.4")
            self.assertEqual(a2["_inference"]["resolvedModel"], "gpt-5.4-2026-03-19")
            # Even without usage, tail agent_message_chunk must report updated resolvedModel
            updates2 = [m["params"]["update"] for m in sent if m.get("method") == "session/update"]
            self.assertTrue(any(
                u.get("sessionUpdate") == "agent_message_chunk"
                and u.get("_meta", {}).get("particraft", {}).get("inference", {}).get("resolvedModel") == "gpt-5.4-2026-03-19"
                and u.get("_meta", {}).get("particraft", {}).get("inference", {}).get("requestedModel") == "gpt-5.4"
                for u in updates2
            ))

        # 2) Anthropic read_stream extracts message_start.message.model (and None when absent)
        async def _lines(text: str):
            for line in text.splitlines():
                yield line

        async def _noop(_t: str) -> None:
            return None

        anth_with_model = sse(
            {"type": "message_start", "message": {"model": "claude-sonnet-4-6-20260501", "usage": {"input_tokens": 10}}},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": "OK"}},
            {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 5}},
            {"type": "message_stop"},
        )
        anth_turn = await anthropic_protocol.read_stream(events(_lines(anth_with_model)), _noop)
        self.assertEqual(anth_turn.resolved_model, "claude-sonnet-4-6-20260501")

        anth_without_model = sse(
            {"type": "message_start"},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": "OK"}},
            {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": {"stop_reason": "end_turn"}},
            {"type": "message_stop"},
        )
        anth_none = await anthropic_protocol.read_stream(events(_lines(anth_without_model)), _noop)
        self.assertIsNone(anth_none.resolved_model)

        # 3) Gemini read_stream extracts modelVersion (and None when absent)
        gem_with_model = sse(
            {
                "modelVersion": "gemini-3.1-pro-001",
                "candidates": [{"index": 0, "finishReason": "STOP", "content": {"parts": [{"text": "OK"}]}}],
            }
        )
        gem_turn = await gemini_protocol.read_stream(events(_lines(gem_with_model)), _noop)
        self.assertEqual(gem_turn.resolved_model, "gemini-3.1-pro-001")

        gem_without_model = sse(
            {"candidates": [{"index": 0, "finishReason": "STOP", "content": {"parts": [{"text": "OK"}]}}]}
        )
        gem_none = await gemini_protocol.read_stream(events(_lines(gem_without_model)), _noop)
        self.assertIsNone(gem_none.resolved_model)


if __name__ == "__main__":
    unittest.main()
