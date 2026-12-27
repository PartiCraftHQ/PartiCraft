"""Exercise desktop provider selection, protected credentials and profile migration."""

import asyncio
import base64
import json
import os
from pathlib import Path
import tempfile
import unittest

import httpx

from particraft_agent.agent import Agent
from particraft_agent.desktop import DesktopExtensions, protect
from particraft_agent.providers import COMPATIBLE, PROVIDERS
from particraft_agent.store import SessionStore


def event_stream(*events):
    return "".join(f"data: {event if isinstance(event, str) else json.dumps(event)}\n\n" for event in events)


CHAT = event_stream({"choices": [{"index": 0, "delta": {"content": "OK"}, "finish_reason": "stop"}]}, "[DONE]")
ANTHROPIC = event_stream(
    {"type": "message_start"},
    {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": "OK"}},
    {"type": "content_block_stop", "index": 0},
    {"type": "message_delta", "delta": {"stop_reason": "end_turn"}},
    {"type": "message_stop"},
)
GEMINI = event_stream({"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "OK"}]}}]})


@unittest.skipUnless(os.name == "nt", "Windows Agent profile DPAPI")
class ProviderRegistryTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.state = self.root / "agent"
        self.queue = asyncio.Queue()
        self.events = []
        self.http_requests = []
        self.request_id = 0
        self.client = await self.enterAsyncContext(httpx.AsyncClient(transport=httpx.MockTransport(self.provider_http)))
        self.store = SessionStore(self.state)
        self.desktop = DesktopExtensions(self.client, self.state, None, lambda key: self.store.preferences().get(key))
        self.agent = Agent(None, self.queue.put_nowait, store=self.store, extensions=self.desktop)
        self.addAsyncCleanup(self.agent.shutdown)
        await self.rpc("initialize", protocolVersion=1)

    def provider_http(self, request):
        self.http_requests.append(request)
        if request.method == "GET" and request.url.path == "/v1/models" and request.url.host == "api.anthropic.com":
            return httpx.Response(200, json={"data": [
                {"id": "claude-sonnet-fixture", "display_name": "Sonnet fixture"},
                {"id": "claude-haiku-fixture", "display_name": "Haiku fixture"},
            ]})
        if request.method == "GET" and request.url.path == "/v1beta/models":
            return httpx.Response(200, json={"models": [
                {"name": "models/gemini-2.5-flash", "displayName": "Gemini flash", "inputTokenLimit": 999,
                 "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/gemini-alt", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/embedding-fixture", "supportedGenerationMethods": ["embedContent"]},
            ]})
        if request.url.path == "/v1/messages":
            if request.headers.get("x-api-key") == "bad-fixture-key":
                return httpx.Response(401, json={"error": "bad-fixture-key must not be reflected"})
            return httpx.Response(200, text=ANTHROPIC)
        if request.url.path.endswith(":streamGenerateContent"):
            return httpx.Response(200, text=GEMINI)
        if request.url.host == "api.deepseek.com":
            if request.method == "GET" and request.url.path == "/models":
                return httpx.Response(200, json={"data": [{"id": "deepseek-flash"}]})
            if request.url.path == "/chat/completions":
                return httpx.Response(200, text=CHAT)
        self.fail(f"Unexpected provider request {request.method} {request.url.host}{request.url.path}")

    async def rpc(self, method, *, error=False, **params):
        self.request_id += 1
        self.agent.receive({"jsonrpc": "2.0", "id": self.request_id, "method": method, "params": params})
        while True:
            response = await asyncio.wait_for(self.queue.get(), 8)
            if "id" in response:
                self.assertEqual(response["id"], self.request_id)
                if error:
                    self.assertIn("error", response)
                    return response["error"]
                self.assertNotIn("error", response)
                return response["result"]
            self.events.append(response)

    async def save_profile(self, provider_id, key, model=None, *, error=False):
        fields = [{"key": PROVIDERS[provider_id].api_key, "value": key}]
        if model is not None:
            fields.append({"key": "MODEL", "value": model})
        return await self.rpc("_particraft/providers/config/save", providerId=provider_id, fields=fields, error=error)

    async def open_session(self):
        response = await self.rpc("session/new", cwd=str(self.root), mcpServers=[])
        return response["sessionId"]

    async def prompt(self, session_id):
        response = await self.rpc("session/prompt", sessionId=session_id, prompt=[{"type": "text", "text": "Test"}])
        self.assertEqual(response["stopReason"], "end_turn")

    async def selection(self, session_id):
        reply = await self.rpc("_particraft/session/info", sessionId=session_id)
        meta = reply["session"]["_meta"]
        return meta.get("providerId"), meta.get("modelId")

    async def test_discovery_and_actual_prompts_use_independently_pinned_profiles(self):
        offline_session = await self.open_session()
        self.assertEqual(await self.selection(offline_session), (None, None))
        self.assertEqual(await self.rpc("_particraft/defaults/read"), {"providerId": None, "modelId": None})
        inventory = await self.rpc("_particraft/providers/list")
        self.assertEqual(set(row["providerId"] for row in inventory["entries"]), set(PROVIDERS))
        self.assertTrue(all(not row["available"] and not row["models"] for row in inventory["entries"]))

        self.assertTrue((await self.save_profile("anthropic", "anthropic-fixture-key"))["status"]["isConfigured"])
        original = await self.open_session()
        await self.prompt(offline_session)
        self.assertEqual(await self.selection(offline_session), ("anthropic", "claude-sonnet-fixture"))

        self.assertTrue((await self.save_profile("google", "google-fixture-key"))["status"]["isConfigured"])
        self.assertEqual(await self.rpc("_particraft/providers/supported-models/list", providerId="google"),
                         {"providerId": "google", "models": ["gemini-2.5-flash", "gemini-alt"]})
        selected = await self.rpc("_particraft/defaults/save", providerId="google", modelId="gemini-alt")
        self.assertEqual(selected, {"providerId": "google", "modelId": "gemini-alt"})
        new_session = await self.open_session()
        self.assertEqual(await self.selection(new_session), ("google", "gemini-alt"))
        self.assertEqual(await self.selection(original), ("anthropic", "claude-sonnet-fixture"))
        self.assertEqual(await self.selection(offline_session), ("anthropic", "claude-sonnet-fixture"))

        updated = await self.rpc("session/set_config_option", sessionId=original, configId="model",
                                 value="claude-haiku-fixture")
        self.assertEqual({row["value"] for row in updated["configOptions"][0]["options"]}, {"anthropic", "google"})
        self.assertEqual(updated["configOptions"][1]["currentValue"], "claude-haiku-fixture")
        rejected = await self.rpc("session/set_config_option", sessionId=original, configId="provider", value="xai", error=True)
        self.assertIn("Configure and verify", rejected["message"])
        forked = (await self.rpc("session/fork", sessionId=original, cwd=str(self.root)))["sessionId"]
        self.assertEqual(await self.selection(forked), ("anthropic", "claude-haiku-fixture"))

        await self.prompt(original)
        native = self.http_requests[-1]
        self.assertEqual((native.url.path, json.loads(native.content)["model"]), ("/v1/messages", "claude-haiku-fixture"))
        self.assertEqual(native.headers["x-api-key"], "anthropic-fixture-key")
        await self.prompt(new_session)
        native = self.http_requests[-1]
        self.assertEqual(native.url.path, "/v1beta/models/gemini-alt:streamGenerateContent")
        self.assertEqual(native.headers["x-goog-api-key"], "google-fixture-key")
        await self.rpc("session/close", sessionId=original)
        await self.rpc("session/load", sessionId=original, cwd=str(self.root), mcpServers=[])
        self.assertEqual(await self.selection(original), ("anthropic", "claude-haiku-fixture"))
        self.assertEqual(await self.rpc("_particraft/defaults/read"), selected)

    async def test_credentials_and_failed_verification_stay_private(self):
        credential = "anthropic-fixture-key"
        await self.save_profile("anthropic", credential)
        original = (self.state / "providers-v1.json").read_bytes()
        self.assertNotIn(credential.encode(), original)
        failed = await self.save_profile("anthropic", "bad-fixture-key", "claude-sonnet-fixture", error=True)
        self.assertTrue(failed["message"].startswith("Model endpoint returned HTTP 401"))
        self.assertNotIn("bad-fixture-key", json.dumps(failed))
        self.assertEqual((failed.get("data") or {}).get("statusCode"), 401)
        self.assertEqual((self.state / "providers-v1.json").read_bytes(), original)
        fields = await self.rpc("_particraft/providers/config/read", providerId="anthropic")
        secret = next(item for item in fields["fields"] if item["key"] == "ANTHROPIC_API_KEY")
        self.assertEqual(secret, {"key": "ANTHROPIC_API_KEY", "value": None, "isSet": True,
                                  "isSecret": True, "required": True})
        public = [fields, await self.rpc("_particraft/providers/config/status"),
                  await self.rpc("_particraft/providers/list"), await self.rpc("_particraft/providers/secrets/list")]
        self.assertNotIn(credential, json.dumps(public))
        self.assertNotIn(json.loads(original)["providers"]["anthropic"]["credential"], json.dumps(public))
        deletion = await self.rpc("_particraft/providers/config/delete", providerId="anthropic")
        self.assertFalse(deletion["status"]["isConfigured"])
        self.assertEqual(await self.rpc("_particraft/providers/supported-models/list", providerId="anthropic"),
                         {"providerId": "anthropic", "models": []})

    async def test_thinking_depth_is_pinned_to_the_session_and_sent_to_the_model(self):
        await self.save_profile("custom_deepseek", "deepseek-fixture-key")
        capability = {"provider": "custom_deepseek", "model": "deepseek-flash"}
        method = "_particraft/providers/canonical-model-info"
        initial = (await self.rpc(method, **capability))["thinkingEffort"]
        self.assertEqual(initial["currentValue"], "high")
        self.assertEqual([item["value"] for item in initial["options"]], ["off", "low", "high", "max"])
        active = await self.open_session()
        changed = await self.rpc("session/set_config_option", sessionId=active, configId="thinking_effort", value="max")
        self.assertEqual(changed["configOptions"][-1]["currentValue"], "max")
        await self.rpc("_particraft/preferences/save", values=[{"key": "particraftThinkingEffort", "value": "off"}])
        stored = await self.rpc("_particraft/preferences/read", keys=["particraftThinkingEffort"])
        self.assertEqual(stored["values"], [{"key": "particraftThinkingEffort", "value": "off"}])
        await self.rpc("session/close", sessionId=active)
        await self.rpc("session/load", sessionId=active, cwd=str(self.root), mcpServers=[])
        self.assertEqual((await self.rpc(method, sessionId=active, **capability))["thinkingEffort"]["currentValue"], "max")
        await self.prompt(active)
        high = json.loads(self.http_requests[-1].content)
        self.assertNotIn("reasoning_effort", high)
        self.assertEqual(high["max_tokens"], 32768)
        self.assertEqual(high["thinking"], {"type": "enabled"})
        second = await self.open_session()
        await self.rpc("_particraft/session/system-prompt/set", sessionId=second,
                       key="particraft-modeling-policy", text="Modeling policy")
        await self.prompt(second)
        off = json.loads(self.http_requests[-1].content)
        self.assertEqual(off["thinking"], {"type": "disabled"})
        self.assertNotIn("reasoning_effort", off)
        await self.rpc("_particraft/preferences/save", values=[{"key": "particraftThinkingEffort", "value": "high"}])
        third = await self.open_session()
        await self.rpc("_particraft/session/system-prompt/set", sessionId=third,
                       key="particraft-modeling-policy", text="Modeling policy")
        await self.prompt(third)
        high_pref = json.loads(self.http_requests[-1].content)
        self.assertNotIn("reasoning_effort", high_pref)
        self.assertEqual(high_pref["max_tokens"], 32768)
        self.assertEqual(high_pref["thinking"], {"type": "enabled"})
        unknown = await self.rpc(method, provider="anthropic", model="claude-fixture")
        self.assertEqual(unknown["thinkingEffort"], {"currentValue": "", "options": []})
        response = await self.rpc("session/set_config_option", sessionId=active, configId="thinking_effort",
                                  value="medium", error=True)
        self.assertEqual(response["code"], -32602)

    async def test_old_encrypted_compatible_profile_remains_usable_across_migration(self):
        received = []

        async def answer(reader, writer):
            try:
                head = (await reader.readuntil(b"\r\n\r\n")).decode("ascii")
                headers = dict(line.lower().split(": ", 1) for line in head.splitlines()[1:] if line)
                body = json.loads(await reader.readexactly(int(headers["content-length"])))
                received.append((head.splitlines()[0], headers["authorization"], body["model"]))
                data = CHAT.encode()
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n"
                             + f"Content-Length: {len(data)}\r\n\r\n".encode() + data)
                await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        listener = await asyncio.start_server(answer, "127.0.0.1", 0)
        self.addAsyncCleanup(listener.wait_closed)
        self.addCleanup(listener.close)
        port = listener.sockets[0].getsockname()[1]
        key = b"old-compatible-fixture-key"
        protected = base64.b64encode(protect(key, True)).decode("ascii")
        previous = self.state / "compatible-provider.json"
        previous.write_text(json.dumps({"base_url": f"http://127.0.0.1:{port}/v1", "model": "previous-model",
                                        "credential": protected}), encoding="utf-8")
        original = previous.read_bytes()
        expected = {"providerId": COMPATIBLE, "modelId": "previous-model"}
        self.assertEqual(await self.rpc("_particraft/defaults/read"), expected)
        old_session = await self.open_session()
        await self.prompt(old_session)
        self.assertEqual(received, [("POST /v1/chat/completions HTTP/1.1", "bearer " + key.decode(), "previous-model")])
        self.assertEqual(await self.rpc("_particraft/defaults/save", **expected), expected)
        migrated = (self.state / "providers-v1.json").read_bytes()
        self.assertNotIn(key, migrated)
        self.assertEqual(json.loads(migrated)["providers"][COMPATIBLE]["credential"], protected)
        self.assertEqual(previous.read_bytes(), original)
        await self.rpc("_particraft/providers/config/delete", providerId=COMPATIBLE)
        self.assertEqual(await self.rpc("_particraft/defaults/read"), {"providerId": None, "modelId": None})
