"""HUB-101 regression guards: eliminate the 4 live token black holes end-to-end."""
from __future__ import annotations

import asyncio
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from particraft_agent.agent import (
    ENGINEERING_MODELING_GUARDRAILS,
    Agent,
    Session,
    build_system_instructions,
)
from particraft_agent.codex_subscription import CodexSubscription, _payload
from particraft_agent.context_compiler import (
    ACTIVE_EVIDENCE_READ_MAX_CHARS,
    ACTIVE_TOOL_MAX_CHARS,
    MAX_ACTIVE_TOOL_IMAGES,
    MAX_STABLE_ACTIVE_CHARS,
    SUPERSEDED_ACTIVE_TOOL_MAX_CHARS,
    compile_context,
)
from particraft_agent.model import ModelTurn
from particraft_agent.model_protocol import sanitize_tool_schema_for_provider
from particraft_agent.providers import ProviderRegistry
from particraft_agent.skills import SkillLoader
from particraft_agent.state_ledger import (
    EVIDENCE_READ_MAX_CHARS,
    HistoryReader,
    dump,
    refs,
)
from particraft_agent.store import SessionStore
from particraft_agent.telemetry import measure_request_segments
from particraft_agent.tools import Tool


def _build_independent_studio_model_tools() -> list[dict]:
    """Build the exact independent-edition Studio MCP + HistoryReader tool list sent to models."""
    import tianix_solver_mcp.studio_mcp as smcp
    from tianix_solver_mcp import (
        engineering,
        integration_tools,
        native_import,
        precision_cad,
        server as shared,
    )
    from tianix_solver_mcp.compute_tools import COMPUTE_TOOLS
    from tianix_solver_mcp.studio_tool_contracts import (
        DISCRETIZATION_TOOLS,
        DISCRETIZATION_TOOL_NAMES,
        ENVIRONMENT_TOOLS,
        EXTRA_TOOLS,
        NATIVE_GEOMETRY_TOOLS,
        NATIVE_GEOMETRY_TOOL_NAMES,
        NUMERIC_TOOLS,
        PROJECT_PYTHON_TOOLS,
        RETIRED_GEOMETRY_TOOLS,
        WEB_TOOLS,
    )

    overridden = {"run_geometry_simulation", *(name for name, _, _ in COMPUTE_TOOLS)}
    tools = [
        (name, description, deepcopy(contract))
        for name, description, contract in shared.TOOLS
        if name not in overridden
    ]
    tools += [
        (name, desc, deepcopy(contract))
        for name, desc, contract in EXTRA_TOOLS
        if name not in RETIRED_GEOMETRY_TOOLS
    ]
    tools += [
        (name, desc, deepcopy(contract))
        for name, desc, contract in (
            COMPUTE_TOOLS
            + NATIVE_GEOMETRY_TOOLS
            + PROJECT_PYTHON_TOOLS
            + DISCRETIZATION_TOOLS
            + NUMERIC_TOOLS
        )
    ]
    tools = integration_tools.tool_definitions(tools)
    tools += [(name, desc, deepcopy(contract)) for name, desc, contract in engineering.TOOLS]
    unavailable = (
        NATIVE_GEOMETRY_TOOL_NAMES
        | (DISCRETIZATION_TOOL_NAMES - {"show_discretization"})
        | smcp.ABAQUS_FEM_TOOL_NAMES
        | native_import.NAMES
        | smcp.INDEPENDENT_PRUNED_TOOL_NAMES
    )
    tools = [item for item in tools if item[0] not in unavailable]
    for idx, (tool_name, _tool_desc, tool_schema) in enumerate(tools):
        if tool_name == "run_project_python":
            updated_schema = {
                **tool_schema,
                "properties": {
                    **tool_schema["properties"],
                    "wait_seconds": {**tool_schema["properties"]["wait_seconds"], "default": 15},
                },
            }
            tools[idx] = (
                tool_name,
                "在项目目录运行完整 Python（内置 OCP、particraft_cad.sdk、particraft_plot、numpy/scipy/matplotlib/PIL，无文件沙箱）；建模可用 Scene.publish() 或 publish_parts(...) 发布，绘图用 particraft_plot 输出至 reports/；source/source_path 二选一。",
                updated_schema,
            )
            break
    tools += [
        (name, desc, deepcopy(contract))
        for name, desc, contract in (
            WEB_TOOLS + list(precision_cad.TOOL_DEFINITIONS) + ENVIRONMENT_TOOLS
        )
    ]
    tools = [item for item in tools if item[0] not in RETIRED_GEOMETRY_TOOLS]
    model_tools = [
        {"type": "function", "function": {"name": n, "description": d, "parameters": s}}
        for n, d, s in tools
    ]
    model_tools.append(HistoryReader(None).model_tool())
    model_tools.append(SkillLoader(None).model_tool())
    model_tools.sort(key=lambda item: item["function"]["name"])
    return model_tools


def test_hub101_1_cohesive_host_python_wait_eliminates_busy_poll_rounds(tmp_path: Path, monkeypatch) -> None:
    """(1) run_project_python returning 'running' waits cohesively inside host (1 LLM turn, 0 poll turns)."""
    monkeypatch.setenv("PARTICRAFT_PY_HOST_WAIT_MAX_SECONDS", "5")

    poll_waits: list[float] = []
    task_polls = 0

    class SharedStudioServer:
        pass

    studio_srv = SharedStudioServer()

    class RunPythonTool:
        name = "run_project_python"
        public_name = "run_project_python"
        server = studio_srv

        def model_tool(self):
            return {
                "type": "function",
                "function": {"name": self.name, "description": "run py", "parameters": {"type": "object"}},
            }

        async def call(self, arguments, **kwargs):
            return {
                "structuredContent": {
                    "ok": True,
                    "task": {
                        "task_id": "py-cad-build-1",
                        "status": "running",
                        "seq": 1,
                        "log_bytes": 128,
                    },
                }
            }

    class GetPythonTaskTool:
        name = "get_project_python_task"
        public_name = "get_project_python_task"
        server = studio_srv

        def model_tool(self):
            return {
                "type": "function",
                "function": {"name": self.name, "description": "get py", "parameters": {"type": "object"}},
            }

        async def call(self, arguments, **kwargs):
            nonlocal task_polls
            task_polls += 1
            poll_waits.append(arguments.get("wait_seconds", 0))
            if task_polls < 3:
                return {
                    "structuredContent": {
                        "ok": True,
                        "task": {
                            "task_id": "py-cad-build-1",
                            "status": "running",
                            "seq": 1 + task_polls,
                            "log_bytes": 256 * task_polls,
                        },
                    }
                }
            return {
                "structuredContent": {
                    "ok": True,
                    "summary": "CAD assembly published",
                    "task": {
                        "task_id": "py-cad-build-1",
                        "status": "succeeded",
                        "exit_code": 0,
                        "seq": 4,
                        "log_bytes": 1024,
                    },
                }
            }

    llm_rounds: list[list[dict]] = []

    class SingleRoundCheckingModel:
        name = "gpt-6.3-astra"
        provider_id = "chatgpt_codex"
        replay_scope = ("codex", "gpt-6.3-astra")
        reports_turn_status = True

        async def complete(self, messages, tools, emit, **kwargs):
            llm_rounds.append(deepcopy(messages))
            if len(llm_rounds) == 1:
                # Model calls run_project_python WITHOUT follow_up and WITHOUT explicit wait_seconds
                return ModelTurn(
                    "正在构建三维几何装配体。",
                    [
                        {
                            "id": "call_py_1",
                            "type": "function",
                            "function": {
                                "name": "run_project_python",
                                "arguments": json.dumps({"title": "构建几何", "source": "print('done')"}),
                            },
                        }
                    ],
                    "tool_calls",
                    usage={"inputTokens": 3200, "outputTokens": 45, "totalTokens": 3245, "cacheReadTokens": 2800},
                )
            # Round 2 must already see terminal status == 'succeeded' (NOT 'running'!)
            tool_msgs = [m for m in messages if m.get("role") == "tool"]
            assert len(tool_msgs) == 1
            payload = json.loads(tool_msgs[0]["content"])["structuredContent"]
            assert payload["task"]["status"] == "succeeded"
            reply = "几何模型已一步构建完成。"
            await emit(reply)
            return ModelTurn(
                reply,
                [],
                "stop",
                usage={"inputTokens": 3400, "outputTokens": 30, "totalTokens": 3430, "cacheReadTokens": 3100},
            )

    updates: list[dict] = []
    model = SingleRoundCheckingModel()
    agent = Agent(model, updates.append)
    sess = Session("sess-py-cohesive", cwd=str(tmp_path), metadata={"providerId": "chatgpt_codex"})
    sess.studio_server = studio_srv
    sess.tools["run_project_python"] = RunPythonTool()
    sess.tools["get_project_python_task"] = GetPythonTaskTool()
    sess.always_allowed_tools.update({"run_project_python", "get_project_python_task"})
    sess.messages.append({"role": "user", "content": "构建装配体", "_created": 1700000100, "_message_id": "u1"})

    stop = asyncio.run(agent._run_model(sess, model, turn_created=1700000100))
    assert stop == "end_turn"
    # 1 dispatch round + 1 final answer round = 2 total model calls (0 busy-polling LLM rounds!)
    assert len(llm_rounds) == 2
    assert task_polls == 3
    assert poll_waits[0] == 2 and poll_waits[1] >= 2

    # Verify in_progress UI updates and host usageBreakdown transparency (uncachedInputTokens vs cacheReadTokens)
    in_prog = [
        u["params"]["update"]
        for u in updates
        if u.get("method") == "session/update"
        and u["params"]["update"].get("sessionUpdate") == "tool_call_update"
        and u["params"]["update"].get("status") == "in_progress"
    ]
    assert len(in_prog) >= 2
    usage_Breakdowns = [
        u["params"]["update"]["_meta"]["particraft"]["usageBreakdown"]
        for u in updates
        if u.get("method") == "session/update"
        and "usageBreakdown" in (u["params"]["update"].get("_meta", {}).get("particraft", {}))
    ]
    assert usage_Breakdowns
    assert usage_Breakdowns[-1] == {
        "inputTokens": 6600,
        "uncachedInputTokens": 700,
        "cacheReadTokens": 5900,
        "outputTokens": 75,
        "totalTokens": 6675,
    }

    # Explicit wait_seconds=0 opt-out must NOT block in _wait_python
    no_wait_calls = 0

    class FailIfPolledTool:
        name = "get_project_python_task"
        server = studio_srv

        async def call(self, *a, **kw):
            nonlocal no_wait_calls
            no_wait_calls += 1
            raise AssertionError("wait_seconds=0 must bypass host wait")

    sess.tools["get_project_python_task"] = FailIfPolledTool()
    running_out = {"structuredContent": {"ok": True, "task": {"task_id": "t0", "status": "running"}}}
    ret = asyncio.run(
        agent._wait_python(sess, "run_project_python", {"wait_seconds": 0}, running_out, "tc0", {}, {})
    )
    assert ret is running_out and no_wait_calls == 0

    # Timeout cap check: when script exceeds PARTICRAFT_PY_HOST_WAIT_MAX_SECONDS, host returns cleanly
    monkeypatch.setenv("PARTICRAFT_PY_HOST_WAIT_MAX_SECONDS", "0.18")

    class AlwaysRunningTool:
        name = "get_project_python_task"
        server = studio_srv

        async def call(self, arguments, **kwargs):
            await asyncio.sleep(0.06)
            return {"structuredContent": {"ok": True, "task": {"task_id": "t_long", "status": "running", "seq": 2}}}

    sess.tools["get_project_python_task"] = AlwaysRunningTool()
    capped_ret = asyncio.run(
        agent._wait_python(sess, "run_project_python", {}, running_out, "tc_long", {}, {})
    )
    assert capped_ret["structuredContent"]["task"]["status"] == "running"


def test_hub101_2_fixed_per_step_noise_under_52kb_and_schema_contracts_intact() -> None:
    """(2) seg1_system_bytes + seg2_tools_bytes <= 52,000 B (rich capability map + load_skill) with 0 combinator leak."""
    model_tools = _build_independent_studio_model_tools()
    assert len(model_tools) >= 50

    # Simulate the full 13.5 KB builtin Studio modeling policy + ENGINEERING_MODELING_GUARDRAILS
    simulated_studio_policy = (
        "你是 PartiCraft 工程建模助手（当前日期：2026-12-21）。\n"
        "【联网检索与资料准备】" + ("参数检索说明" * 750)
        + "\n【离散化与流固耦合仿真提交】" + ("建模求解说明" * 750)
    )
    sess = Session("sess-noise-gate", system_prompts={"particraft-modeling-policy": simulated_studio_policy})
    instructions = build_system_instructions(sess, mode="auto")
    # Persisted session.system_prompts must never be mutated in-place
    assert sess.system_prompts["particraft-modeling-policy"] == simulated_studio_policy
    assert ENGINEERING_MODELING_GUARDRAILS in instructions[-1]["content"]

    segs = measure_request_segments(instructions, model_tools, [{"role": "user", "content": "继续"}])
    fixed_noise_bytes = segs["seg1_system_bytes"] + segs["seg2_tools_bytes"]
    assert 5_000 <= segs["seg1_system_bytes"] <= 9_000, (
        f"Expected rich yet compact seg1_system_bytes in 5..9 KB, got {segs['seg1_system_bytes']} B"
    )
    assert fixed_noise_bytes <= 52_000, (
        f"Fixed per-step noise {fixed_noise_bytes} B exceeded 52,000 B ceiling "
        f"(seg1={segs['seg1_system_bytes']}, seg2={segs['seg2_tools_bytes']})"
    )

    # Every tool schema must sanitize with 0 bare oneOf/anyOf/allOf across chat/anthropic/gemini
    def _has_combinator(node: object) -> bool:
        if isinstance(node, dict):
            if {"oneOf", "anyOf", "allOf"} & set(node.keys()):
                return True
            return any(_has_combinator(v) for v in node.values())
        if isinstance(node, list):
            return any(_has_combinator(v) for v in node)
        return False

    for dialect in ("chat", "anthropic", "gemini"):
        for tool in model_tools:
            cleaned = sanitize_tool_schema_for_provider(tool["function"]["parameters"], dialect)
            assert not _has_combinator(cleaned), f"{tool['function']['name']} leaked combinator in {dialect}"


def test_hub101_3_evidence_reader_16kb_hard_cap_pagination_json_pointer_and_active_24kb_diagnostics(tmp_path: Path) -> None:
    """(3) read_session_evidence strictly <= 16,384 chars with lossless pagination/json_pointer, and active 24 KB preserves diagnostics."""
    assert ACTIVE_EVIDENCE_READ_MAX_CHARS == 16384
    assert EVIDENCE_READ_MAX_CHARS == 16384
    assert ACTIVE_TOOL_MAX_CHARS == 24576
    assert SUPERSEDED_ACTIVE_TOOL_MAX_CHARS == 1800
    assert MAX_STABLE_ACTIVE_CHARS == 56000

    # Create a 72 KB tool payload containing nested JSON diagnostics and long arrays
    large_evidence = {
        "structuredContent": {
            "ok": False,
            "status": "invalid",
            "validation_id": "val-check-8kb",
            "summary": "输入参数存在字段命名错误",
            "issues": [
                {"code": "SCHEMA_UNKNOWN_KEY", "pointer": "/solid", "severity": "error", "message": "未知顶层字段 solid"}
            ],
            "field_corrections": [
                {
                    "wrong_path": "solid",
                    "canonical_path": "mpm",
                    "reason": "可变形固相顶层键为 mpm",
                    "example": {"material": {"model": "mohr_coulomb", "density_kg_m3": 1600.0}},
                }
            ],
            "discretization_guide": {
                "origin_m": [0.0, 0.0, 0.0],
                "lengths_m": [4.0, 2.0, 3.0],
                "particle_spacing_m": 0.05,
                "phase_particle_counts": {"deformable": 12000, "fluid": 8000, "total": 20000},
                "recommended_octree_grid": {
                    "kind": "octree",
                    "origin_m": [0.0, 0.0, 0.0],
                    "lengths_m": [4.0, 2.0, 3.0],
                    "cells": [20, 10, 15],
                    "max_level": 2,
                },
            },
            "input_preview": {
                "view_links": {"grid": "[查看网格](particraft://view/grid)", "particles": "[查看粒子](particraft://view/particles)"}
            },
            "heavy_echo": ["block_" + ("Z" * 180) for _ in range(380)],
        },
        "isError": True,
    }
    raw_large = json.dumps(large_evidence, ensure_ascii=False)
    assert len(raw_large) > 70_000

    sess = Session(
        "sess-8kb-gate",
        cwd=str(tmp_path),
        messages=[
            {"role": "user", "content": "开始校验"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"id": "c_val", "function": {"name": "compose_solver_case", "arguments": "{}"}}],
            },
            {"role": "tool", "tool_call_id": "c_val", "content": raw_large},
        ],
    )

    # Check active projection of >70 KB compose_solver_case output: strictly <= 8,192 chars while keeping ALL key fields!
    compiled_active = compile_context(sess, SimpleNamespace(name="gpt-6.3-astra", provider_id="chatgpt_codex"))
    active_tool_content = compiled_active[-1]["content"]
    assert len(active_tool_content) <= ACTIVE_TOOL_MAX_CHARS
    projected_sc = json.loads(active_tool_content)["structuredContent"]
    assert projected_sc["validation_id"] == "val-check-8kb"
    assert projected_sc["issues"][0]["code"] == "SCHEMA_UNKNOWN_KEY"
    assert projected_sc["field_corrections"][0]["canonical_path"] == "mpm"
    assert "example" in projected_sc["field_corrections"][0]
    assert projected_sc["discretization_guide"]["recommended_octree_grid"]["cells"] == [20, 10, 15]
    assert projected_sc["discretization_guide"]["origin_m"] == [0.0, 0.0, 0.0]
    assert "grid" in projected_sc["input_preview"]["view_links"]

    # Check HistoryReader (read_session_evidence): every single call strictly <= 16,384 chars, lossless pagination & json_pointer!
    handle = refs(sess, 2)[0]["handle"]
    reader = HistoryReader(sess)

    first_page = asyncio.run(reader.call({"handle": handle}))
    first_serialized = json.dumps(first_page, ensure_ascii=False)
    assert len(first_serialized) <= EVIDENCE_READ_MAX_CHARS
    sc1 = first_page["structuredContent"]
    assert sc1["truncated"] is True
    assert isinstance(sc1["next_offset"], int) and sc1["next_offset"] > 0
    assert "/structuredContent/field_corrections" in sc1["available_keys"]

    # Even if caller requests an oversized range start=0, end=60000, response stays strictly <= 16,384 chars
    wide_req = asyncio.run(reader.call({"handle": handle, "start": 0, "end": 60000}))
    assert len(json.dumps(wide_req, ensure_ascii=False)) <= EVIDENCE_READ_MAX_CHARS

    # Reassemble full 72 KB payload across pages without losing a single character
    assembled: list[str] = []
    cursor = 0
    pages = 0
    while True:
        page = asyncio.run(reader.call({"handle": handle, "start": cursor}))
        assert len(json.dumps(page, ensure_ascii=False)) <= EVIDENCE_READ_MAX_CHARS
        psc = page["structuredContent"]
        assembled.append(psc["original"])
        pages += 1
        if not psc.get("truncated"):
            break
        cursor = psc["next_offset"]
    assert pages >= 5
    assert "".join(assembled) == raw_large

    # Targeted RFC 6901 json_pointer extraction in 1 small call
    ptr_res = asyncio.run(
        reader.call({"handle": handle, "json_pointer": "/structuredContent/discretization_guide/recommended_octree_grid"})
    )
    assert len(json.dumps(ptr_res, ensure_ascii=False)) < 600
    assert json.loads(ptr_res["structuredContent"]["original"])["max_level"] == 2


def test_hub101_4_active_turn_retains_at_most_two_latest_tool_images(tmp_path: Path) -> None:
    """(4) 4 tool calls with screenshots in the same turn keep only the latest 2 tool images in active."""
    assert MAX_ACTIVE_TOOL_IMAGES == 2

    msgs: list[dict] = [
        {
            "role": "user",
            "content": "连续检查四个视角截图",
            "_images": [{"mimeType": "image/png", "data": "USER_ATTACHED_IMG"}],
        }
    ]
    for idx in range(4):
        cid = f"cap_{idx}"
        msgs.extend([
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"id": cid, "function": {"name": "capture_view", "arguments": '{"kind":"model"}'}}],
            },
            {
                "role": "tool",
                "tool_call_id": cid,
                "content": json.dumps({"structuredContent": {"ok": True, "view": idx}}),
                "_images": [{"mimeType": "image/png", "data": f"TOOL_SHOT_B64_{idx}"}],
            },
        ])

    sess = Session("sess-4-shots", cwd=str(tmp_path), messages=msgs)
    compiled = compile_context(sess, SimpleNamespace(name="gpt-6.3-astra", provider_id="chatgpt_codex"))
    tool_rows = [m for m in compiled if m.get("role") == "tool"]
    assert len(tool_rows) == 4

    # Earlier 2 tool screenshots stripped and annotated; latest 2 tool screenshots preserved; user attachment untouched!
    assert tool_rows[0].get("_images") == []
    assert "[image omitted from earlier step in turn]" in tool_rows[0]["content"]
    assert tool_rows[1].get("_images") == []
    assert "[image omitted from earlier step in turn]" in tool_rows[1]["content"]
    assert [img["data"] for img in tool_rows[2]["_images"]] == ["TOOL_SHOT_B64_2"]
    assert [img["data"] for img in tool_rows[3]["_images"]] == ["TOOL_SHOT_B64_3"]
    assert [img["data"] for img in compiled[0]["_images"]] == ["USER_ATTACHED_IMG"]

    # Persisted session.messages must retain all 4 original images unmutated
    for idx in range(4):
        orig_tool = sess.messages[2 + idx * 2]
        assert orig_tool["_images"][0]["data"] == f"TOOL_SHOT_B64_{idx}"


def test_hub101_5_codex_sticky_session_cache_key_header_and_prefix_byte_identity(tmp_path: Path) -> None:
    """(5) CodexModel binds sticky pc:<32hex> across turns + session-id header + 100% byte-identical 3-step prefix."""
    captured_requests: list[tuple[dict, dict]] = []

    def _sse_completed(output_items: list[dict], *, in_tok: int, cached_tok: int) -> bytes:
        ev = {
            "type": "response.completed",
            "response": {
                "id": "resp_test",
                "model": "gpt-6.3-astra",
                "status": "completed",
                "output": output_items,
                "usage": {
                    "input_tokens": in_tok,
                    "output_tokens": 32,
                    "total_tokens": in_tok + 32,
                    "input_tokens_details": {"cached_tokens": cached_tok},
                },
            },
        }
        return f"data: {json.dumps(ev)}\n\n".encode("utf-8")

    step_streams = [
        _sse_completed(
            [
                {"type": "reasoning", "id": "rs_step1", "summary": [], "encrypted_content": "ENC_STEP_1"},
                {"type": "function_call", "namespace": "particraft", "call_id": "call_s1", "name": "probe", "arguments": '{"step":1}'},
            ],
            in_tok=2400,
            cached_tok=0,
        ),
        _sse_completed(
            [
                {"type": "reasoning", "id": "rs_step2", "summary": [], "encrypted_content": "ENC_STEP_2"},
                {"type": "function_call", "namespace": "particraft", "call_id": "call_s2", "name": "probe", "arguments": '{"step":2}'},
            ],
            in_tok=2650,
            cached_tok=2304,
        ),
        _sse_completed(
            [{"type": "message", "content": [{"type": "output_text", "text": "3步验证完成"}]}],
            in_tok=2900,
            cached_tok=2560,
        ),
        # 4th stream for summarize_title (must NOT overwrite task sticky cache key or self.effort!)
        _sse_completed(
            [{"type": "message", "content": [{"type": "output_text", "text": "螺旋桩贯入分析"}]}],
            in_tok=280,
            cached_tok=0,
        ),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured_requests.append((dict(request.headers), body))
        stream_bytes = step_streams[len(captured_requests) - 1]
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=stream_bytes)

    def fake_protect(data: bytes, _encrypt: bool) -> bytes:
        return data

    state_dir = tmp_path / "agent_state"
    state_dir.mkdir()

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            reg = ProviderRegistry(client, state_dir, None, fake_protect)
            reg.codex._save({
                "client_id": "client_synth",
                "subject": "subj_synth",
                "access_token": "tok_synth_placeholder",
                "refresh_token": "ref_synth_placeholder",
                "id_token": "id_synth_placeholder",
                "scopes": "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct",
                "expires_at": 4102444800.0,
                "models": [{"id": "gpt-6.3-astra", "name": "GPT-6.3 Astra", "reasoning": True, "reasoningLevels": ["low", "medium", "high"], "defaultReasoningLevel": "high"}],
            })

            sess_a = Session("sess-alpha", metadata={"providerId": "chatgpt_codex", "modelId": "gpt-6.3-astra", "thinkingEffort": "high"})
            sess_b = Session("sess-beta", metadata={"providerId": "chatgpt_codex", "modelId": "gpt-6.3-astra", "thinkingEffort": "high"})

            # Recreating CodexModel across turns via ProviderRegistry.model_for(session) must preserve identical session_id & sticky key
            model_a1 = reg.model_for(sess_a)
            model_a2 = reg.model_for(sess_a)
            model_b1 = reg.model_for(sess_b)
            assert model_a1.session_id == "sess-alpha" and model_a2.session_id == "sess-alpha"
            assert model_b1.session_id == "sess-beta"

            tools = [{"type": "function", "function": {"name": "probe", "description": "probe", "parameters": {"type": "object", "properties": {"step": {"type": "integer"}}}}}]
            messages = [
                {"role": "system", "content": "Engineering instructions."},
                {"role": "user", "content": "Run 2 probe steps."},
            ]
            replay: dict[int, object] = {}

            async def noop(_t: str) -> None:
                pass

            # Step 1 -> Step 2 -> Step 3 across fresh model_for(sess_a) instances
            t1 = await model_a1.complete(messages, tools, noop, replay=replay)
            a1 = {"role": "assistant", "content": t1.content or "", "tool_calls": t1.calls}
            messages.append(a1)
            replay[id(a1)] = t1.replay
            messages.append({"role": "tool", "tool_call_id": "call_s1", "content": '{"ok":true,"step":1}'})

            t2 = await model_a2.complete(messages, tools, noop, replay=replay)
            a2 = {"role": "assistant", "content": t2.content or "", "tool_calls": t2.calls}
            messages.append(a2)
            replay[id(a2)] = t2.replay
            messages.append({"role": "tool", "tool_call_id": "call_s2", "content": '{"ok":true,"step":2}'})

            t3 = await model_a2.complete(messages, tools, noop, replay=replay)
            assert t3.content == "3步验证完成"
            assert t2.usage["cacheReadTokens"] == 2304
            assert t3.usage["cacheReadTokens"] == 2560

            # Title summary on same model instance must use isolated cache key, omit session-id sticky override, and keep effort == 'high'
            model_a2.allow_mock_title_summary = True
            title = await model_a2.summarize_title("分析海上风电单桩与螺旋桩在波流荷载下的耦合响应")
            assert title == "螺旋桩贯入分析"
            assert model_a2.effort == "high"

    asyncio.run(exercise())

    assert len(captured_requests) == 4
    (h1, b1), (h2, b2), (h3, b3), (h_title, b_title) = captured_requests

    key1 = b1["prompt_cache_key"]
    assert key1.startswith("pc:") and len(key1) == 35 <= 64
    assert b2["prompt_cache_key"] == key1 and b3["prompt_cache_key"] == key1
    assert h1["session-id"] == key1 and h2["session-id"] == key1 and h3["session-id"] == key1

    # Title summary uses low effort and distinct prompt_cache_key without touching task session-id
    assert b1["reasoning"] == {"effort": "high"} and b3["reasoning"] == {"effort": "high"}
    assert b_title["reasoning"] == {"effort": "low"}
    assert b_title["prompt_cache_key"] != key1
    assert "session-id" not in h_title

    # Prefix byte-identity across Step 1 -> Step 2 -> Step 3
    assert b1["instructions"] == b2["instructions"] == b3["instructions"]
    assert json.dumps(b1["tools"], sort_keys=True) == json.dumps(b2["tools"], sort_keys=True) == json.dumps(b3["tools"], sort_keys=True)
    in1 = [json.dumps(x, sort_keys=True, ensure_ascii=False) for x in b1["input"]]
    in2 = [json.dumps(x, sort_keys=True, ensure_ascii=False) for x in b2["input"]]
    in3 = [json.dumps(x, sort_keys=True, ensure_ascii=False) for x in b3["input"]]
    assert in2[: len(in1)] == in1
    assert in3[: len(in2)] == in2
