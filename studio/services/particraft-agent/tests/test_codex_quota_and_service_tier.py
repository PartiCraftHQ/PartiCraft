"""Subscription quota, speed selection and in-flight inference metadata."""

import asyncio
import base64
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest

import httpx

from particraft_agent.agent import Agent, RpcError
from particraft_agent.codex_subscription import PLAN_SCOPE
from particraft_agent.desktop import DesktopExtensions
from particraft_agent.model import Model, ModelError
from particraft_agent.store import SessionStore


CODEX = "chatgpt_codex"
TIERS = ["default", "priority"]
MODEL = "gpt-5.3-codex"


def claims(plan, subject="account"):
    data = {"sub": subject, "https://api.openai.com/auth": {"chatgpt_plan_type": plan}}
    return "a." + base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=") + ".b"


async def ignore(text):
    pass


class SubscriptionOptionsTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.store = SessionStore(self.root)
        self.responses = []
        self.payloads = []

        def respond(request):
            if request.method == "POST":
                self.payloads.append(json.loads(request.content))
            return self.responses.pop(0)

        self.client = await self.enterAsyncContext(httpx.AsyncClient(transport=httpx.MockTransport(respond)))
        self.desktop = DesktopExtensions(self.client, self.root, None, lambda key: self.store.preferences().get(key))
        self.registry = self.desktop.registry
        self.account = self.registry.codex
        self.account.protect = lambda data, encrypt: data[::-1]
        self.account._save({
            "client_id": "test", "subject": "account", "id_token": "opaque", "access_token": "opaque",
            "refresh_token": "fixture", "expires_at": time.time() + 3600, "scopes": PLAN_SCOPE, "models": [],
        })
        self.agent = Agent(None, lambda message: None, store=self.store, extensions=self.desktop)
        self.addAsyncCleanup(self.agent.shutdown)
        await self.agent._dispatch("initialize", {"protocolVersion": 1})

    async def rpc(self, method, **params):
        return await self.desktop(self.agent, method, params)

    async def test_account_badge_precedence_and_subject(self):
        for plan, badge in (("pro_max", "PRO MAX"), ("promax", "PRO MAX"), ("team", "TEAM"),
                            ("go", "GO"), ("free", "FREE"), ("education", "EDU"), ("ultra_20x", "ULTRA 20X")):
            self.account._save(self.account._load() | {"id_token": claims(plan), "access_token": claims("pro")})
            result = self.account.account_details("PLUS")
            self.assertEqual(result["planBadge"], badge)
            self.assertTrue(result["planDetected"])
        self.account._save(self.account._load() | {"id_token": "opaque", "plan_type": "plus"})
        self.assertEqual(self.account.account_details()["plan"], "ChatGPT Pro")
        self.account._save(self.account._load() | {"access_token": claims("pro", "another")})
        self.assertEqual(self.account.account_details()["planBadge"], "PLUS")
        self.account._save(self.account._load() | {"plan_type": "unknown"})
        self.assertEqual(self.account.account_details("unknown"), {"planBadge": "CODEX", "planDetected": False})
        self.store.set_preference("particraftCodexPlanBadge", "PRO MAX")
        accounts = (await self.rpc("providers/accounts"))["accounts"]
        self.assertEqual(accounts[CODEX], {"plan": "ChatGPT Pro Max", "planBadge": "PRO MAX", "planDetected": False})

    async def test_remote_usage_persists_plan_and_normalizes_windows(self):
        payload = {"plan_type": "plus", "rate_limit": {
            "primary_window": {"limit_window_seconds": 86401, "used_percent": 20},
            "secondary_window": {"limit_window_seconds": 86400, "used_percent": 90},
        }}
        self.responses = [httpx.Response(200, json=payload) for _ in range(2)]
        windows, meta = await self.account.usage_report()
        self.assertEqual(meta, {"configured": True, "status": "ok"})
        self.assertEqual(windows, [{"seconds": 18000, "usedPercent": 90}, {"seconds": 604800, "usedPercent": 20}])
        self.assertEqual(self.account.account_details()["plan"], "ChatGPT Plus")
        summary = await self.rpc("providers/subscription-usage")
        self.assertEqual(summary["windows"], windows)
        self.assertEqual(summary["quotaSource"], "remote")
        self.assertEqual([w["requests"] for w in summary["localWindows"]], [0, 0])

    async def test_scope_restriction_and_local_windows(self):
        now = int(time.time())
        for age, cached, provider in [(1, 12, CODEX), (18000, 2, CODEX), (604800, 1, CODEX),
                                      (604801, 0, CODEX), (1, 0, "openai")]:
            self.store.record_usage("s", model=MODEL, provider=provider, created_timestamp=now-age,
                                    usage={"inputTokens": 10, "cacheReadTokens": cached, "outputTokens": 3})
        self.assertEqual(self.store.summarize_provider_windows(CODEX, (604800, 18000), now_ts=now), [
            {"seconds": 18000, "totalTokens": 26, "uncachedInputTokens": 8, "outputTokens": 6, "requests": 2},
            {"seconds": 604800, "totalTokens": 39, "uncachedInputTokens": 17, "outputTokens": 9, "requests": 3},
        ])
        self.responses = [httpx.Response(code) for code in (401, 403, 403)]
        self.assertEqual(await self.account.usage_report(), ([], {
            "configured": True, "status": "scope_restricted", "unavailableReason": "third_party_oauth_scope",
        }))
        report = await self.rpc("providers/subscription-usage")
        self.assertEqual(report["quotaSource"], "local_ledger")
        self.assertEqual(report["unavailableReason"], "third_party_oauth_scope")
        self.assertTrue(report["localWindows"][0]["requests"])
        self.assertEqual(await self.account.usage_windows(), [])

    async def test_remote_and_cached_catalog_and_old_depths(self):
        self.responses = [httpx.Response(200, json={"models": [
            {"slug": "first", "service_tiers": ["priority"]},
            {"slug": "second", "service_tiers": [{"id": "priority"}]},
        ]})]
        self.assertEqual([m["serviceTiers"] for m in await self.account._catalog("test")], [TIERS, TIERS])
        cached = [
            {"id": MODEL, "reasoningLevels": ["high", "xhigh", "ultra"], "defaultReasoningLevel": "ultra"},
            {"id": "codex-b", "reasoningLevels": ["low", "max", "persistent"], "defaultReasoningLevel": "persistent"},
            {"id": "codex-c", "reasoningLevels": ["ultra", "persistent"], "defaultReasoningLevel": "ultra"},
        ]
        self.account._save(self.account._load() | {"models": cached})
        visible = self.account.catalog()
        self.assertEqual([m["defaultReasoningLevel"] for m in visible], ["high", "max", ""])
        self.assertEqual([m["serviceTiers"] for m in visible], [TIERS] * 3)
        self.assertEqual(visible[2]["reasoningLevels"], [])
        self.assertEqual(self.account._load()["models"], cached)
        for name, old, expected in [(MODEL, "persistent", "xhigh"), ("codex-b", "ultra", "max")]:
            meta = {"providerId": CODEX, "modelId": name, "thinkingEffort": old}
            self.assertEqual(self.registry.thinking_settings(CODEX, name, meta)[1], expected)

    async def test_preferences_speed_capability_and_provider_filter(self):
        values = [{"key": "particraftServiceTier", "value": "priority"},
                  {"key": "particraftThinkingEffort", "value": "high"},
                  {"key": "particraftCodexPlanBadge", "value": ""}]
        with self.assertRaises(RpcError):
            await self.rpc("preferences/save", values=[values[0], {"key": values[2]["key"], "value": "unknown"}])
        self.assertNotIn("particraftServiceTier", self.store.preferences())
        await self.rpc("preferences/save", values=values)
        self.assertEqual((await self.rpc("preferences/read", keys=[v["key"] for v in values]))["values"], values)
        for name in ("GpT-4.1", "gpt-5", "gpt-6.3", "o1", "o3", "O4-mini"):
            settings = self.registry.service_tier_settings("openai", name, {"providerId": CODEX, "serviceTier": "default"})
            self.assertEqual(settings, (tuple(TIERS), "priority"))
        for provider, name in (("openai", "gpt-4o"), ("particraft_compatible", "gpt-5")):
            cap = self.registry.service_tier_capability(provider, name)
            self.assertEqual(cap, {"currentValue": "", "options": []})
        info = await self.rpc("providers/canonical-model-info", provider=CODEX, model=MODEL)
        self.assertEqual(info["serviceTier"], {"currentValue": "priority", "options": [
            {"label": "Standard", "value": "default"}, {"label": "Fast", "value": "priority"},
        ]})

    async def test_config_switch_preserves_active_inference_and_title_usage(self):
        self.registry.write({"format": 1, "providers": {"openai": {"base_url": "https://api.openai.com/v1",
                             "models": [{"id": name, "name": name} for name in ("gpt-5", "gpt-4o")]}}})
        session = await self.agent._new_session({"cwd": str(self.root), "mcpServers": [], "_meta": {
            "providerId": CODEX, "modelId": MODEL, "serviceTier": "priority", "thinkingEffort": "xhigh",
        }})

        async def switch(key, value):
            result = await self.rpc("session/set_config_option", sessionId=session.id, configId=key, value=value)
            return {item["id"]: item for item in result["configOptions"]}

        info = await self.rpc("session/info", sessionId=session.id)
        self.assertEqual(info["session"]["_meta"]["serviceTier"], "priority")
        active = self.registry.model_for(session)
        pending_title = asyncio.get_running_loop().create_future()
        active.summarize_title = lambda text: pending_title
        task = asyncio.create_task(self.agent._summarize_session_title(session, active, "hello"))
        await asyncio.sleep(0)
        speed = (await switch("provider", "openai"))["service_tier"]
        self.assertEqual(speed, {"id": "service_tier", "name": "Speed", "type": "select", "currentValue": "priority",
                                 "options": [{"name": "Standard", "value": "default"}, {"name": "Fast", "value": "priority"}]})
        self.assertEqual(self.registry.model_for(session).service_tier, "priority")
        self.assertEqual((await switch("service_tier", "default"))["service_tier"]["currentValue"], "default")
        self.assertEqual(self.agent._inference_meta(session, active), {
            "provider": CODEX, "requestedModel": MODEL, "resolvedModel": MODEL, "thinkingEffort": "xhigh",
            "serviceTier": "priority",
        })
        pending_title.set_result("Test title")
        await task
        row, = self.store.list_usage_records(session.id)
        self.assertEqual((row["trigger_reason"], row["provider"], row["model"]), ("title", CODEX, MODEL))
        self.assertNotIn("service_tier", await switch("model", "gpt-4o"))
        self.assertNotIn("serviceTier", session.metadata)
        with self.assertRaises(RpcError):
            await switch("service_tier", "priority")

    async def test_codex_title_and_rejection_are_scoped_to_model(self):
        def success():
            message = {"type": "message", "content": [{"type": "output_text", "text": "ok"}]}
            event = {"type": "response.completed", "response": {"output": [message]}}
            return httpx.Response(200, text=f"data: {json.dumps(event)}\n\n")

        self.responses = [success(), httpx.Response(400, text="unsupported service_tier"), success(), success(), success()]
        model = self.account.model(MODEL, service_tier="priority")
        messages = [{"role": "user", "content": "Hello"}]
        await model.complete(messages, [], ignore, cache_scope="title")
        turn = await model.complete(messages, [], ignore)
        self.assertEqual([a["retry_reason"] for a in turn.attempts], [None, "transport_retry"])
        for name in (MODEL, "gpt-5"):
            await self.account.model(name, service_tier="priority").complete(messages, [], ignore)
        self.assertEqual([p.get("service_tier") for p in self.payloads], [None, "priority", None, None, "priority"])

    async def test_chat_tier_retries_only_for_targeted_error(self):
        self.responses = [httpx.Response(400, json={"error": {"param": "service_tier"}}),
                          httpx.Response(200, text='data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'),
                          httpx.Response(400, text="unrelated")]
        url = "https://api.openai.com/v1"
        model = Model(self.client, url, "gpt-5", None, provider_id="openai", service_tier="priority")
        turn = await model.complete([], [], ignore)
        self.assertEqual([a["retry_reason"] for a in turn.attempts], [None, "transport_retry"])
        self.assertIsNone(model.service_tier)
        self.assertEqual([p.get("service_tier") for p in self.payloads], ["priority", None])
        other = Model(self.client, url, "gpt-5", None, provider_id="particraft_compatible", service_tier="priority")
        self.assertNotIn("service_tier", other._chat_payload([], [], {}))
        model.service_tier = "priority"
        with self.assertRaises(ModelError):
            await model.complete([], [], ignore)
        self.assertEqual(len(self.payloads), 3)
        self.responses.append(
            httpx.Response(200, text='data: {"choices":[{"delta":{"content":"测试标题"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')
        )
        model.allow_mock_title_summary = True
        await model.summarize_title("为一个超长工程流固耦合计算需求自动提取简短会话标题")
        self.assertIsNone(self.payloads[-1].get("service_tier"))
