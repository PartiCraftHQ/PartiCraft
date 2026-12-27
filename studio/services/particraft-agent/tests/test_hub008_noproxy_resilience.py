"""HUB-008 regression tests: NO_PROXY/no_proxy sanitization for Clash/v2rayN/Windows proxy syntax."""
from __future__ import annotations

from base64 import b64encode
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import httpx

from particraft_agent.dictation import Dictation
from particraft_agent.model_protocol import (
    ProxyAwareAsyncClient,
    _parse_pac_proxy_string,
    _parse_wininet_proxy_server,
    create_resilient_async_client,
    ensure_loopback_no_proxy,
    read_windows_registry_proxies,
    resolve_effective_proxy_mounts,
)
from particraft_agent.tools import ToolServer
from tianix_solver_mcp.project_python import _environment as build_project_python_env
from tianix_solver_mcp.web_tools import _public_opener
from tianix_solver_sdk.integration import (
    SolverIntegrationClient,
    ensure_loopback_no_proxy as sdk_ensure_loopback_no_proxy,
)

HOSTILE_WINDOWS_CLASH_NO_PROXY = (
    "localhost;127.*;10.*;192.168.*;192.168.0.0/16;10.0.0.0/8;fd00::/8;[fd00::]/8;"
    "[::1];[fe80::1];[::1]:7890;[2001:db8::1]:8080;*.local;*.corp.local;<local>;"
    "http://;example.com/path;  corp.internal:8443 , [0:0:0:0:0:0:0:1] ; 127.0.0.1/32 ; [::1]/128 "
)


class Hub008NoProxyResilienceTest(unittest.IsolatedAsyncioTestCase):
    def test_sanitize_hostile_windows_clash_no_proxy_idempotent_and_httpx_safe(self):
        env: dict[str, str] = {
            "NO_PROXY": HOSTILE_WINDOWS_CLASH_NO_PROXY,
            "no_proxy": "[::1];<local>;*.sub.example.com;bad:[::1",
            "No_Proxy": "[2001:db8::1];172.16.*",
        }
        result = ensure_loopback_no_proxy(env)
        self.assertIs(result, env)
        self.assertNotIn("No_Proxy", env)
        self.assertEqual(env["NO_PROXY"], env["no_proxy"])
        self.assertNotIn("[", env["NO_PROXY"])
        self.assertNotIn("]", env["NO_PROXY"])
        self.assertNotIn(";", env["NO_PROXY"])

        tokens = env["NO_PROXY"].split(",")
        self.assertIn("127.0.0.1", tokens)
        self.assertIn("localhost", tokens)
        self.assertIn("::1", tokens)
        self.assertIn("fe80::1", tokens)
        self.assertIn("2001:db8::1", tokens)
        self.assertIn(".local", tokens)
        self.assertIn(".corp.local", tokens)
        self.assertIn(".sub.example.com", tokens)
        self.assertIn("corp.internal:8443", tokens)

        for forbidden in (
            "[::1]",
            "[fe80::1]",
            "[::1]:7890",
            "[2001:db8::1]:8080",
            "<local>",
            "127.*",
            "10.*",
            "192.168.*",
            "172.16.*",
            "192.168.0.0/16",
            "10.0.0.0/8",
            "fd00::/8",
            "[fd00::]/8",
            "*.local",
            "*.corp.local",
            "http://",
            "example.com/path",
        ):
            self.assertNotIn(forbidden, tokens)

        # Strict idempotency on repeated invocations
        first_pass = env["NO_PROXY"]
        ensure_loopback_no_proxy(env)
        self.assertEqual(env["NO_PROXY"], first_pass)
        self.assertEqual(env["no_proxy"], first_pass)

        # SDK mirror produces exact same normalized output
        sdk_env = {
            "NO_PROXY": HOSTILE_WINDOWS_CLASH_NO_PROXY,
            "no_proxy": "[::1];<local>;*.sub.example.com;bad:[::1",
            "No_Proxy": "[2001:db8::1];172.16.*",
        }
        sdk_ensure_loopback_no_proxy(sdk_env)
        self.assertEqual(sdk_env["NO_PROXY"], first_pass)
        self.assertEqual(sdk_env["no_proxy"], first_pass)

        # Real httpx.Client(trust_env=True) mounts with zero errors and keeps trust_env=True
        with patch.dict(
            os.environ,
            {
                "HTTP_PROXY": "http://127.0.0.1:7890",
                "HTTPS_PROXY": "http://127.0.0.1:7890",
                "ALL_PROXY": "",
                "NO_PROXY": env["NO_PROXY"],
                "no_proxy": env["no_proxy"],
            },
            clear=False,
        ):
            with httpx.Client(trust_env=True) as sync_client:
                self.assertTrue(sync_client._trust_env)

    async def test_httpx_async_client_and_host_packages_under_dirty_no_proxy(self):
        with patch.dict(
            os.environ,
            {
                "HTTP_PROXY": "http://127.0.0.1:9",
                "HTTPS_PROXY": "http://127.0.0.1:9",
                "ALL_PROXY": "",
                "NO_PROXY": HOSTILE_WINDOWS_CLASH_NO_PROXY,
                "no_proxy": HOSTILE_WINDOWS_CLASH_NO_PROXY,
            },
            clear=False,
        ):
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                py_env = build_project_python_env(root, Path(sys.executable))
                self.assertIn("::1", py_env["NO_PROXY"].split(","))
                self.assertNotIn("[::1]", py_env["NO_PROXY"])

                dictation = Dictation(
                    root,
                    lambda provider: ("https://127.0.0.1.invalid:9/v1", "voice-key") if provider == "openai" else None,
                )
                with patch(
                    "particraft_agent.dictation.httpx.AsyncClient.post",
                    return_value=httpx.Response(200, json={"text": "远端语音正常"}),
                ):
                    out = await dictation.dispatch(
                        "dictation/transcribe",
                        {
                            "provider": "openai",
                            "audio": b64encode(b"RIFFfakewav").decode("ascii"),
                            "mimeType": "audio/wav",
                        },
                    )
                    self.assertEqual(out, {"text": "远端语音正常"})

                async with httpx.AsyncClient(trust_env=True) as async_client:
                    self.assertTrue(async_client._trust_env)
                opener = _public_opener()
                self.assertIsNotNone(opener)
                solver_client = SolverIntegrationClient("http://localhost:18888", "key")
                self.assertEqual(solver_client.base_url, "http://127.0.0.1:18888")

                fixture = Path(__file__).with_name("mcp_fixture.py").resolve()
                server = await ToolServer.connect(
                    {
                        "name": "fixture",
                        "command": sys.executable,
                        "args": ["-B", str(fixture), str(root / "dispatches.jsonl"), "2025-06-18"],
                        "env": [{"name": "NO_PROXY", "value": "[::1];<local>;127.*"}],
                    },
                    root,
                )
                await server.close()

    def _assert_websocket_subprocess_starts(self, extra_env: dict[str, str]):
        agent_src = Path(__file__).resolve().parents[1] / "src"
        packages_root = Path(__file__).resolve().parents[3] / "packages"
        python_path_entries = [
            str(agent_src),
            str(packages_root / "solver-sdk" / "src"),
            str(packages_root / "solver-mcp" / "src"),
        ]
        existing_py_path = os.environ.get("PYTHONPATH")
        if existing_py_path:
            python_path_entries.append(existing_py_path)

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "agent-state"
            child_env = dict(os.environ)
            child_env.update(
                PYTHONPATH=os.pathsep.join(python_path_entries),
                PARTICRAFT_AGENT_LOCAL_TOKEN="b" * 64,
                NO_PROXY=HOSTILE_WINDOWS_CLASH_NO_PROXY,
                no_proxy=HOSTILE_WINDOWS_CLASH_NO_PROXY,
            )
            child_env.update(extra_env)
            proc = subprocess.Popen(
                [sys.executable, "-m", "particraft_agent", "--websocket", "--state-dir", str(state_dir)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=child_env,
                text=True,
                encoding="utf-8",
            )
            try:
                assert proc.stdout is not None
                assert proc.stdin is not None
                line = proc.stdout.readline()
                if not line:
                    err_text = proc.stderr.read() if proc.stderr else ""
                    self.fail(f"particraft_agent exited during startup without port receipt: {err_text}")
                receipt = json.loads(line)
                self.assertIn("port", receipt)
                self.assertIsInstance(receipt["port"], int)
                self.assertGreater(receipt["port"], 0)
                proc.stdin.close()
                exit_code = proc.wait(timeout=10)
                self.assertEqual(exit_code, 0)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)
                if proc.stdout:
                    proc.stdout.close()
                if proc.stderr:
                    proc.stderr.close()

    def test_particraft_agent_websocket_subprocess_startup_under_hostile_no_proxy(self):
        self._assert_websocket_subprocess_starts(
            {
                "HTTP_PROXY": "http://127.0.0.1:7890",
                "HTTPS_PROXY": "http://127.0.0.1:7890",
                "ALL_PROXY": "",
            }
        )
        # Also resilient when Clash/v2rayN sets ALL_PROXY=socks5://... without socksio installed
        self._assert_websocket_subprocess_starts(
            {
                "HTTP_PROXY": "http://127.0.0.1:7890",
                "HTTPS_PROXY": "http://127.0.0.1:7890",
                "ALL_PROXY": "socks5://127.0.0.1:7891",
            }
        )

    def test_hub018_windows_registry_proxy_not_short_circuited_by_no_proxy_and_socks_stripped_cleanly(self):
        # 1. WinINET unified & per-protocol parsing (https=host:port must map to http://host:port tunnel!)
        self.assertEqual(
            _parse_wininet_proxy_server("127.0.0.1:7890"),
            {"http": "http://127.0.0.1:7890", "https": "http://127.0.0.1:7890"},
        )
        self.assertEqual(
            _parse_wininet_proxy_server("http=127.0.0.1:7890;https=127.0.0.1:7891"),
            {"http": "http://127.0.0.1:7890", "https": "http://127.0.0.1:7891"},
        )
        self.assertEqual(
            _parse_pac_proxy_string("PROXY 127.0.0.1:7892; DIRECT"),
            {"http": "http://127.0.0.1:7892", "https": "http://127.0.0.1:7892"},
        )

        # 2. P0 reproduction: NO_PROXY injected in env, NO HTTP_PROXY/HTTPS_PROXY in env, Windows registry proxy ON
        env_only_no_proxy = {"NO_PROXY": "127.0.0.1,localhost,::1", "no_proxy": "127.0.0.1,localhost,::1"}
        reg_proxies = {
            "http": "http://127.0.0.1:7890",
            "https": "http://127.0.0.1:7890",
            "no": "localhost;127.*;10.*;<local>;*.corp.internal",
        }
        mounts = resolve_effective_proxy_mounts(
            env_only_no_proxy,
            registry_proxies=reg_proxies,
            socks_available=False,
        )
        self.assertEqual(mounts["http://"], "http://127.0.0.1:7890")
        self.assertEqual(mounts["https://"], "http://127.0.0.1:7890")
        self.assertIsNone(mounts["all://127.0.0.1"])
        self.assertIsNone(mounts["all://localhost"])
        self.assertIsNone(mounts["all://[::1]"])
        self.assertIsNone(mounts["all://*.corp.internal"])
        self.assertFalse(any("<local>" in k for k in mounts))

        # 3. P0 socksio missing: ALL_PROXY=socks5://... must NOT wipe out HTTPS_PROXY or Windows Registry proxy
        env_with_socks = {
            "HTTPS_PROXY": "http://127.0.0.1:7890",
            "ALL_PROXY": "socks5://127.0.0.1:7891",
            "NO_PROXY": "127.0.0.1,localhost,<local>",
        }
        mounts_socks = resolve_effective_proxy_mounts(
            env_with_socks,
            registry_proxies=reg_proxies,
            socks_available=False,
        )
        self.assertEqual(mounts_socks["https://"], "http://127.0.0.1:7890")
        self.assertEqual(mounts_socks["http://"], "http://127.0.0.1:7890")
        self.assertNotIn("all://", mounts_socks)

        # 4. PAC fallback when ProxyEnable=0 and AutoConfigURL is set
        if os.name == "nt":
            fake_values = {
                "ProxyEnable": 0,
                "ProxyServer": "",
                "ProxyOverride": "<local>;localhost",
                "AutoConfigURL": "http://127.0.0.1:7890/pac",
            }

            class _DummyKey:
                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

            with (
                patch("winreg.OpenKey", return_value=_DummyKey()),
                patch("winreg.QueryValueEx", side_effect=lambda _k, name: (fake_values[name], 1)),
                patch(
                    "particraft_agent.model_protocol._resolve_winhttp_pac_proxy",
                    return_value={"http": "http://127.0.0.1:7899", "https": "http://127.0.0.1:7899"},
                ),
            ):
                pac_reg = read_windows_registry_proxies("https://auth.openai.com")
                self.assertEqual(pac_reg["https"], "http://127.0.0.1:7899")
                self.assertEqual(pac_reg["no"], "<local>;localhost")

    async def test_hub018_proxy_aware_async_client_hot_switches_proxy_at_runtime(self):
        import asyncio

        proxied_hits: list[str] = []

        async def handle_http_proxy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
            try:
                head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
                req_line = head.splitlines()[0]
                proxied_hits.append(req_line)
                body = json.dumps({"via": "hot_proxy"}).encode("utf-8")
                writer.write(
                    b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n"
                    + f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
                    + body
                )
                await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        proxy_srv = await asyncio.start_server(handle_http_proxy, "127.0.0.1", 0)
        self.addAsyncCleanup(proxy_srv.wait_closed)
        self.addCleanup(proxy_srv.close)
        proxy_port = proxy_srv.sockets[0].getsockname()[1]

        reg_box: dict[str, dict[str, str]] = {"current": {}}
        with (
            patch.dict(
                os.environ,
                {
                    "HTTP_PROXY": "",
                    "HTTPS_PROXY": "",
                    "http_proxy": "",
                    "https_proxy": "",
                    "ALL_PROXY": "socks5://127.0.0.1:7891",
                    "all_proxy": "",
                    "NO_PROXY": "127.0.0.1,localhost,::1",
                    "no_proxy": "127.0.0.1,localhost,::1",
                },
                clear=False,
            ),
            patch("particraft_agent.model_protocol.is_socksio_available", return_value=False),
            patch(
                "particraft_agent.model_protocol.read_windows_registry_proxies",
                side_effect=lambda *a, **kw: dict(reg_box["current"]),
            ),
        ):
            client = create_resilient_async_client(timeout=5.0, follow_redirects=False, trust_env=True)
            self.assertIsInstance(client, ProxyAwareAsyncClient)
            async with client:
                # Initially started with NO HTTP proxy (and ALL_PROXY=socks5 stripped without socksio)
                initial_sig = client._entry.signature
                # User turns ON Clash/v2rayN system proxy AFTER PartiCraft has already started:
                reg_box["current"] = {
                    "http": f"http://127.0.0.1:{proxy_port}",
                    "https": f"http://127.0.0.1:{proxy_port}",
                    "no": "localhost;127.*;<local>",
                }
                resp = await client.get("http://example.invalid/oauth/check")
                self.assertEqual(resp.status_code, 200)
                self.assertEqual(resp.json(), {"via": "hot_proxy"})
                self.assertNotEqual(client._entry.signature, initial_sig)
                self.assertEqual(len(proxied_hits), 1)
                self.assertIn("http://example.invalid/oauth/check", proxied_hits[0])
