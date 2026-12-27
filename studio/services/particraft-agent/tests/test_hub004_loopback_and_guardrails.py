"""Regression tests for HUB-004 in particraft-agent: localhost/proxy loopback bypass and modeling guardrails."""
from __future__ import annotations

import asyncio
from base64 import b64encode
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import httpx

from particraft_agent.agent import ENGINEERING_MODELING_GUARDRAILS, Session, build_system_instructions
from particraft_agent.dictation import Dictation
from particraft_agent.model import Model
from particraft_agent.model_protocol import ensure_loopback_no_proxy, is_loopback_url, normalize_loopback_url
from particraft_agent.tools import ToolServer


class AgentLoopbackAndGuardrailsTest(unittest.IsolatedAsyncioTestCase):
    def test_loopback_normalization_and_no_proxy_merge(self):
        self.assertEqual(normalize_loopback_url("http://localhost:11434/v1"), "http://127.0.0.1:11434/v1")
        self.assertEqual(normalize_loopback_url("https://api.deepseek.com/v1"), "https://api.deepseek.com/v1")
        self.assertTrue(is_loopback_url("http://localhost:18788"))
        self.assertTrue(is_loopback_url("http://127.0.0.1:18788"))
        self.assertFalse(is_loopback_url("https://api.openai.com/v1"))

        env = {"NO_PROXY": "example.internal"}
        ensure_loopback_no_proxy(env)
        self.assertEqual(env["NO_PROXY"], "example.internal,127.0.0.1,localhost,::1")
        self.assertEqual(env["no_proxy"], "example.internal,127.0.0.1,localhost,::1")

    def test_engineering_guardrails_injection_preserves_empty_sessions_and_chat_mode(self):
        self.assertIn("loads.geostatic", ENGINEERING_MODELING_GUARDRAILS)
        self.assertIn("reset_displacement", ENGINEERING_MODELING_GUARDRAILS)
        self.assertIn("mpm.split", ENGINEERING_MODELING_GUARDRAILS)
        self.assertNotIn("单指法向夹持力", ENGINEERING_MODELING_GUARDRAILS)
        self.assertIn("save_gif", ENGINEERING_MODELING_GUARDRAILS)

        empty_session = Session(id="s-empty")
        self.assertEqual(build_system_instructions(empty_session, "auto"), [])

        studio_session = Session(id="s-studio", system_prompts={"studio": "你是 PartiCraft 仿真助手。"})
        auto_instructions = build_system_instructions(studio_session, "auto")
        self.assertEqual(len(auto_instructions), 1)
        self.assertIn("你是 PartiCraft 仿真助手。", auto_instructions[0]["content"])
        self.assertIn(ENGINEERING_MODELING_GUARDRAILS, auto_instructions[0]["content"])

        chat_instructions = build_system_instructions(studio_session, "chat")
        self.assertEqual(len(chat_instructions), 2)
        self.assertNotIn(ENGINEERING_MODELING_GUARDRAILS, chat_instructions[0]["content"])

    async def test_localhost_model_and_dictation_bypass_broken_system_proxy_on_ipv4_only_listener(self):
        async def handle_http(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
            try:
                head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
                req_line = head.splitlines()[0]
                headers = dict(
                    line.lower().split(": ", 1) for line in head.splitlines()[1:] if ": " in line
                )
                length = int(headers.get("content-length", "0"))
                if length:
                    await reader.readexactly(length)
                if "/audio/transcriptions" in req_line:
                    payload = json.dumps({"text": "语音转写成功"}).encode("utf-8")
                    writer.write(
                        b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n"
                        + f"Content-Length: {len(payload)}\r\n\r\n".encode("ascii")
                        + payload
                    )
                else:
                    sse = (
                        'data: {"choices":[{"index":0,"delta":{"content":"连通正常"},"finish_reason":"stop"}]}\n\n'
                        "data: [DONE]\n\n"
                    ).encode("utf-8")
                    writer.write(
                        b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n"
                        + f"Content-Length: {len(sse)}\r\n\r\n".encode("ascii")
                        + sse
                    )
                await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        server = await asyncio.start_server(handle_http, "127.0.0.1", 0)
        self.addAsyncCleanup(server.wait_closed)
        self.addCleanup(server.close)
        port = server.sockets[0].getsockname()[1]

        with patch.dict(
            os.environ,
            {
                "HTTP_PROXY": "http://127.0.0.1:9",
                "HTTPS_PROXY": "http://127.0.0.1:9",
                "ALL_PROXY": "http://127.0.0.1:9",
                "NO_PROXY": "",
                "no_proxy": "",
            },
            clear=False,
        ):
            async with httpx.AsyncClient(timeout=10.0) as default_client:
                # Pass localhost URL; listener only binds IPv4 127.0.0.1 and system proxy points to dead port 9!
                model = Model(default_client, f"http://localhost:{port}/v1", "local-llm", "token-1")
                self.assertIn("127.0.0.1", model.url)
                emitted: list[str] = []

                async def emit(chunk: str):
                    emitted.append(chunk)

                turn = await model.complete([{"role": "user", "content": "ping"}], [], emit)
                self.assertEqual(turn.content, "连通正常")

            with tempfile.TemporaryDirectory() as tmp:
                dictation = Dictation(
                    Path(tmp),
                    lambda provider: (f"http://localhost:{port}/v1", "voice-key") if provider == "openai" else None,
                )
                result = await dictation.dispatch(
                    "dictation/transcribe",
                    {
                        "provider": "openai",
                        "audio": b64encode(b"RIFFfakewav").decode("ascii"),
                        "mimeType": "audio/wav",
                    },
                )
                self.assertEqual(result, {"text": "语音转写成功"})

    async def test_tool_server_connect_injects_no_proxy_into_subprocess(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            dispatches = cwd / "dispatches.jsonl"
            fixture = Path(__file__).with_name("mcp_fixture.py").resolve()
            with patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:9", "NO_PROXY": ""}, clear=False):
                server = await ToolServer.connect(
                    {
                        "name": "fixture",
                        "command": sys.executable,
                        "args": ["-B", str(fixture), str(dispatches), "2025-06-18"],
                        "env": [],
                    },
                    cwd,
                )
                await server.close()

    async def test_serve_desktop_loopback_base_url_keeps_shared_client_trust_env_true_while_loopback_bypasses_proxy(self):
        """P0-1 regression: startup loopback base_url must NOT disable trust_env on shared ProviderRegistry client."""
        from particraft_agent import websocket as ws_mod
        from particraft_agent.desktop import DesktopExtensions

        async def handle_ollama(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
            try:
                head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
                headers = dict(
                    line.lower().split(": ", 1) for line in head.splitlines()[1:] if ": " in line
                )
                length = int(headers.get("content-length", "0"))
                if length:
                    await reader.readexactly(length)
                sse = (
                    'data: {"choices":[{"index":0,"delta":{"content":"本地直连成功"},"finish_reason":"stop"}]}\n\n'
                    "data: [DONE]\n\n"
                ).encode("utf-8")
                writer.write(
                    b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n"
                    + f"Content-Length: {len(sse)}\r\n\r\n".encode("ascii")
                    + sse
                )
                await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        ollama_srv = await asyncio.start_server(handle_ollama, "127.0.0.1", 0)
        self.addAsyncCleanup(ollama_srv.wait_closed)
        self.addCleanup(ollama_srv.close)
        port = ollama_srv.sockets[0].getsockname()[1]

        captured: dict[str, object] = {}
        orig_extensions_cls = DesktopExtensions

        class CapturingExtensions(orig_extensions_cls):
            def __init__(self, client, state_dir, model, read_preference=None):
                super().__init__(client, state_dir, model, read_preference)
                captured["client"] = client
                captured["registry_client"] = self.registry.client
                captured["model"] = model
                captured["trust_env"] = client._trust_env

        async def immediate_eof(_fn, *args):
            return b""

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "agent-state"
            with (
                patch.dict(
                    os.environ,
                    {
                        "PARTICRAFT_AGENT_LOCAL_TOKEN": "a" * 64,
                        "HTTP_PROXY": "http://127.0.0.1:9",
                        "HTTPS_PROXY": "http://127.0.0.1:9",
                        "NO_PROXY": "",
                        "no_proxy": "",
                    },
                    clear=False,
                ),
                patch.object(ws_mod, "DesktopExtensions", CapturingExtensions),
                patch.object(ws_mod.asyncio, "to_thread", side_effect=immediate_eof),
            ):
                await ws_mod.serve_desktop(
                    f"http://127.0.0.1:{port}/v1",
                    "qwen2.5-coder",
                    None,
                    state_dir,
                    False,
                    None,
                )
                # Shared client injected into ProviderRegistry/CodexSubscription MUST retain trust_env=True for cloud VPN
                self.assertIs(captured["trust_env"], True)
                self.assertIs(captured["client"], captured["registry_client"])

                # Meanwhile, calling a loopback model URL STILL isolates trust_env=False and bypasses dead proxy :9
                async with httpx.AsyncClient(timeout=10.0, follow_redirects=False, trust_env=True) as shared_client:
                    self.assertIs(shared_client._trust_env, True)
                    local_model = Model(shared_client, f"http://127.0.0.1:{port}/v1", "qwen2.5-coder", None)
                    chunks_out: list[str] = []

                    async def collect(c: str):
                        chunks_out.append(c)

                    turn = await local_model.complete([{"role": "user", "content": "hi"}], [], collect)
                    self.assertEqual(turn.content, "本地直连成功")
