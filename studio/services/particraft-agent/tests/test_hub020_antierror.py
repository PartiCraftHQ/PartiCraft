from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import httpx

from particraft_agent.agent import ENGINEERING_MODELING_GUARDRAILS
from particraft_agent.codex_subscription import CodexModel
from particraft_agent.media import extract_http_error_info, redact_error_text
from particraft_agent.model import Model, ModelError
from particraft_agent.model_protocol import (
    parse_tool_arguments,
    sanitize_tool_schema_for_provider,
)
from particraft_agent.tools import Tool, ToolError, ToolServer


def _contains_union_keywords(schema_node: object) -> bool:
    if isinstance(schema_node, dict):
        if any(k in schema_node for k in ("oneOf", "anyOf", "allOf")):
            return True
        if schema_node.get("type") == "object" and "properties" not in schema_node and "additionalProperties" not in schema_node:
            return True
        return any(_contains_union_keywords(v) for v in schema_node.values())
    if isinstance(schema_node, list):
        return any(_contains_union_keywords(item) for item in schema_node)
    return False


class _DummyCodexSubscription:
    def __init__(self, client: httpx.AsyncClient):
        self.client = client

    async def access_token(self, identity: tuple[str, str], *, refresh: bool = False) -> str:
        return "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTYifQ.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"

    async def invalidate_token(self, identity: tuple[str, str]) -> None:
        return None


class Hub020AntiErrorTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(dir=os.environ.get("TEMP"))
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    async def test_full_vendor_401_403_desensitization_and_structured_error_data(self) -> None:
        async def noop(_text: str) -> None:
            return None

        # 1. Gemini list-wrapped 403 region error + secret query param
        gemini_body = json.dumps([
            {
                "error": {
                    "code": 403,
                    "status": "PERMISSION_DENIED",
                    "message": "User location is not supported for the API use with https://generativelanguage.googleapis.com/v1beta?key=AIza" + "SySecretKeyValue1234567890123456",
                }
            }
        ])
        info = extract_http_error_info(gemini_body, "application/json")
        self.assertEqual(info.status, "PERMISSION_DENIED")
        self.assertEqual(info.code, "PERMISSION_DENIED")
        self.assertNotIn("AIza" + "SySecretKeyValue", info.message)
        self.assertIn("User location is not supported", info.message)

        # 2. HTML 403 gateway block
        html_info = extract_http_error_info(
            "<html><head><title>403 Forbidden - Region Restricted</title></head><body>Bearer secret-abc-123456789</body></html>",
            "text/html",
        )
        self.assertIn("403 Forbidden - Region Restricted", html_info.message)
        self.assertNotIn("secret-abc-123456789", redact_error_text("Bearer secret-abc-123456789"))

        # 3. OpenAI 403 model_not_found / not allowed
        def handler_403(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(
                403,
                json={
                    "error": {
                        "code": "model_not_found",
                        "type": "invalid_request_error",
                        "message": "Project does not have access to model gpt-5 with key sk-" + "proj-supersecret1234567890",
                    }
                },
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler_403)) as client:
            m = Model(client, "https://api.openai.com/v1", "gpt-5", "sk-" + "proj-supersecret1234567890", provider_id="openai")
            with self.assertRaises(ModelError) as ctx:
                await m.complete([{"role": "user", "content": "hi"}], [], noop)
            err = ctx.exception
            self.assertNotIn("sk-" + "proj-supersecret1234567890", str(err))
            self.assertIn("does not have access to model", str(err))
            self.assertIsInstance(err.data, dict)
            self.assertEqual(err.data["statusCode"], 403)
            self.assertEqual(err.data["providerId"], "openai")
            self.assertEqual(err.data["transport"], "api_key")
            self.assertEqual(err.data["errorCode"], "model_not_found")

        # 4. OpenAI-compatible SSE in-band {"error": ...} without choices
        def handler_sse_err(_req: httpx.Request) -> httpx.Response:
            body = 'data: {"error": {"code": "insufficient_quota", "message": "Quota exhausted for Bearer tok_live_secret999"}}\n\n'
            return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler_sse_err)) as client:
            m = Model(client, "https://api.deepseek.com/v1", "deepseek-chat", "tok_live_secret999", provider_id="deepseek")
            with self.assertRaises(ModelError) as ctx:
                await m.complete([{"role": "user", "content": "hi"}], [], noop)
            self.assertNotIn("tok_live_secret999", str(ctx.exception))
            self.assertEqual((ctx.exception.data or {}).get("reason"), "credits_exhausted")
            self.assertEqual((ctx.exception.data or {}).get("errorCode"), "insufficient_quota")

        # 5. Codex OAuth 403 subscription_sharing_user_not_eligible
        def handler_codex_403(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(
                403,
                json={
                    "error": {
                        "code": "subscription_sharing_user_not_eligible",
                        "message": "Your account is not eligible for third-party subscription sharing (acct token sk-" + "secret-9999999999).",
                    }
                },
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler_codex_403)) as client:
            sub = _DummyCodexSubscription(client)
            cm = CodexModel(sub, "gpt-5.4", ("cid_1", "sub_1"))
            with self.assertRaises(ModelError) as ctx:
                await cm.complete([{"role": "user", "content": "hi"}], [], noop)
            err = ctx.exception
            self.assertNotIn("sk-" + "secret-9999999999", str(err))
            self.assertIsInstance(err.data, dict)
            self.assertEqual(err.data["statusCode"], 403)
            self.assertEqual(err.data["reason"], "subscription_not_eligible")
            self.assertEqual(err.data["errorCode"], "subscription_sharing_user_not_eligible")
            self.assertEqual(err.data["providerId"], "chatgpt_codex")
            self.assertEqual(err.data["transport"], "oauth")

    async def test_weak_model_function_calling_all_7_fixes_and_schema_flattening(self) -> None:
        # Fix 1: empty / "null" / fenced JSON arguments
        self.assertEqual(parse_tool_arguments(""), {})
        self.assertEqual(parse_tool_arguments("   "), {})
        self.assertEqual(parse_tool_arguments("null"), {})
        self.assertEqual(parse_tool_arguments(None), {})
        self.assertEqual(parse_tool_arguments({"x": 1}), {"x": 1})
        self.assertEqual(parse_tool_arguments("```json\n{\"spacing_mm\": 15}\n```"), {"spacing_mm": 15})

        # Fixes 2..7 in streaming SSE:
        # - missing `index`
        # - repeated identical `id` and `function.name` across chunks
        # - second tool call missing `id` -> auto-generated ID
        # - `delta.reasoning` fallback
        # - `finish_reason: "stop"` with tool_calls -> normalized to "tool_calls"
        # - stream ending cleanly WITHOUT `data: [DONE]`
        sse_events = [
            {"choices": [{"delta": {"reasoning": "思考步骤A", "tool_calls": [{"id": "call_dup_1", "function": {"name": "list_docs", "arguments": ""}}]}}]},
            {"choices": [{"delta": {"tool_calls": [{"id": "call_dup_1", "function": {"name": "list_docs", "arguments": '{"a":'}}]}}]},
            {"choices": [{"delta": {"tool_calls": [{"id": "call_dup_1", "function": {"name": "list_docs", "arguments": "1}"}}]}}]},
            {"choices": [{"delta": {"tool_calls": [{"index": 1, "function": {"name": "empty_arg_tool", "arguments": ""}}]}, "finish_reason": "stop"}]},
        ]
        sse_payload = "\n\n".join("data: " + json.dumps(ev, ensure_ascii=False) for ev in sse_events) + "\n\n"
        captured_requests: list[dict] = []

        def handler(req: httpx.Request) -> httpx.Response:
            captured_requests.append(json.loads(req.content.decode("utf-8")))
            return httpx.Response(200, text=sse_payload, headers={"content-type": "text/event-stream"})

        thoughts: list[str] = []
        emitted: list[str] = []

        async def emit(t: str) -> None:
            emitted.append(t)

        async def on_thought(t: str) -> None:
            thoughts.append(t)

        tool_with_oneof = Tool(
            public_name="list_docs",
            name="list_docs",
            description="desc",
            schema={
                "type": "object",
                "properties": {
                    "frame": {"oneOf": [{"type": "integer", "minimum": 0}, {"type": "string", "enum": ["first", "last"]}]},
                    "meta": {"type": "object"},
                },
                "additionalProperties": False,
            },
            server=None,  # type: ignore[arg-type]
        )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            m = Model(
                client,
                "https://open.bigmodel.cn/api/paas/v4",
                "glm-5",
                "glm-key",
                thinking="enabled",
                provider_id="zhipu",
            )
            history = [
                {"role": "user", "content": "start"},
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{"id": "prev_1", "type": "function", "function": {"name": "list_docs", "arguments": "{}"}}],
                },
                {"role": "tool", "tool_call_id": "prev_1", "content": '{"ok":true}'},
            ]
            turn = await m.complete(
                history,
                [tool_with_oneof.model_tool()],
                emit,
                replay={id(history[1]): "前序思考步骤"},
                on_thought=on_thought,
            )

        # Assistant tool-call message sent upstream must serialize content as "" (never None)
        sent_assistant = next(msg for msg in captured_requests[0]["messages"] if msg["role"] == "assistant")
        self.assertEqual(sent_assistant["content"], "")
        # Sent tool schema for compatible endpoint must have zero oneOf/anyOf and bare object filled with properties:{}
        sent_schema = captured_requests[0]["tools"][0]["function"]["parameters"]
        self.assertFalse(_contains_union_keywords(sent_schema), sent_schema)
        self.assertEqual(sent_schema["properties"]["meta"]["properties"], {})

        self.assertEqual(turn.finish_reason, "tool_calls")
        self.assertEqual(thoughts, ["思考步骤A"])
        self.assertEqual(len(turn.calls), 2)
        self.assertEqual(turn.calls[0]["id"], "call_dup_1")
        self.assertEqual(turn.calls[0]["function"]["name"], "list_docs")
        self.assertEqual(turn.calls[0]["function"]["arguments"], '{"a":1}')
        self.assertTrue(turn.calls[1]["id"].startswith("call_"))
        self.assertEqual(turn.calls[1]["function"]["name"], "empty_arg_tool")

    async def test_long_running_tools_and_sanitized_schemas_match_live_studio_mcp_inventory(self) -> None:
        from jsonschema import Draft202012Validator

        fe_root = Path(__file__).resolve().parents[3]
        cmd = (
            "import os, sys; os.environ['PARTICRAFT_RUNTIME_ROOT']=sys.argv[1]; "
            "sys.path[:0] = sys.argv[2:]; "
            "from tianix_solver_mcp.studio_mcp import main; main()"
        )
        extra_paths = [
            str(fe_root / "packages/solver-mcp/src"),
            str(fe_root / "packages/solver-sdk/src"),
            str(fe_root / "packages/solver-adapter-sdk/src"),
            str(fe_root / "packages/preprocessing/src"),
            str(fe_root / "packages/cad-runtime/src"),
            str(fe_root / "packages/particraft-plot/src"),
        ]
        rt_site = fe_root / ".local/runtime/python/Lib/site-packages"
        if rt_site.is_dir():
            extra_paths.append(str(rt_site))
        proc = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                "-X",
                "utf8",
                "-c",
                cmd,
                str(fe_root / ".local/runtime"),
                *extra_paths,
            ],
            input=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n",
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
            check=True,
        )
        tools_list = json.loads(proc.stdout.splitlines()[0])["result"]["tools"]
        exposed_names = {t["name"] for t in tools_list}
        must_be_long_running = {
            "compose_solver_case",
            "prepare_precision_cad_solver_assets",
            "validate_solver_input",
            "show_solver_result",
            "download_solver_artifacts",
            "get_solver_job",
            "query_solver_contact_forces",
            "run_project_python",
        }
        self.assertTrue(must_be_long_running.issubset(exposed_names))
        self.assertTrue(must_be_long_running.issubset(Tool._LONG_RUNNING_TOOLS))
        self.assertNotIn("prepare_solver_assets", Tool._LONG_RUNNING_TOOLS)
        self.assertIn("compose_solver_case", ENGINEERING_MODELING_GUARDRAILS)
        self.assertNotIn("rebalance_steps", ENGINEERING_MODELING_GUARDRAILS)
        self.assertNotIn('"enabled"', ENGINEERING_MODELING_GUARDRAILS)

        compose_tool = next(t for t in tools_list if t["name"] == "compose_solver_case")
        for proto in ("chat", "anthropic", "gemini"):
            for item in tools_list:
                sanitized = sanitize_tool_schema_for_provider(item["inputSchema"], protocol=proto)
                self.assertFalse(
                    _contains_union_keywords(sanitized),
                    f"Unflattenable schema on {item['name']} for protocol={proto}: {sanitized}",
                )
            sanitized_compose = sanitize_tool_schema_for_provider(compose_tool["inputSchema"], protocol=proto)
            validator = Draft202012Validator(sanitized_compose)
            for ppc_val in (2, [2, 2, 2]):
                sample_args = {
                    "parts": [
                        {
                            "name": "sand_block",
                            "role": "deformable",
                            "particles_per_axis": ppc_val,
                            "initial_velocity_m_s": [0.0, 0.0, -0.1],
                        }
                    ],
                    "particles_per_axis": ppc_val,
                    "grid_mode": "orthogonal",
                    "grid_override": {"cells": [8, 8, 8]},
                }
                self.assertEqual(list(validator.iter_errors(sample_args)), [])

        # Verify ToolServer stderr ring buffer surfaces crash diagnostics
        crash_mcp = self.root / "crash_mcp.py"
        crash_mcp.write_text(
            "import json, sys\n"
            "line = sys.stdin.readline()\n"
            "req = json.loads(line)\n"
            "sys.stdout.write(json.dumps({'jsonrpc':'2.0','id':req['id'],'result':{'protocolVersion':'2025-06-18','capabilities':{'tools':{}}}}) + '\\n')\n"
            "sys.stdout.flush()\n"
            "sys.stdin.readline()\n"
            "line2 = sys.stdin.readline()\n"
            "req2 = json.loads(line2)\n"
            "sys.stdout.write(json.dumps({'jsonrpc':'2.0','id':req2['id'],'result':{'tools':[{'name':'x','description':'d','inputSchema':{'type':'object'}}]}}) + '\\n')\n"
            "sys.stdout.flush()\n"
            "sys.stdin.readline()\n"
            "sys.stderr.write('FATAL_NATIVE_STDERR_MARKER: segmentation fault\\n')\n"
            "sys.stderr.flush()\n"
            "sys.exit(139)\n",
            encoding="utf-8",
        )
        server = await ToolServer.connect(
            {"name": "crash_fixture", "command": sys.executable, "args": ["-B", str(crash_mcp)], "env": []},
            self.root,
        )
        self.addAsyncCleanup(server.close)
        await server.tools(1)
        with self.assertRaises(ToolError) as err_ctx:
            await server.request("tools/call", {"name": "x", "arguments": {}})
        self.assertIn("FATAL_NATIVE_STDERR_MARKER", str(err_ctx.exception))
