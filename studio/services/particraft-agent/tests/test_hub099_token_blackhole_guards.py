"""HUB-099 regression guards: prevent the 4 token-blackhole mechanisms in long multi-step sessions."""
from __future__ import annotations

import asyncio
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from particraft_agent.agent import Agent, Session
from particraft_agent.context_compiler import (
    ACTIVE_TOOL_MAX_CHARS,
    MAX_FOLDED_HISTORY_CHARS,
    MAX_STABLE_ACTIVE_CHARS,
    SUPERSEDED_ACTIVE_TOOL_MAX_CHARS,
    compile_context,
)
from particraft_agent.model import ModelTurn
from particraft_agent.state_ledger import (
    EVIDENCE_READ_MAX_CHARS,
    FOLDED_TOOL_MAX_CHARS,
    HistoryReader,
    dump,
    folded_tool_projection,
    project_model_view,
)
from particraft_agent.telemetry import measure_request_segments
from particraft_agent.tools import Tool


def test_hub099_1_universal_folded_tool_slimming_and_48kb_sliding_window(tmp_path: Path, monkeypatch) -> None:
    """Fix 1: All 80+ tools obey FOLDED_TOOL_MAX_CHARS=1800 in seg3_folded and total history stays <= 48 KB."""
    ws = tmp_path / "ws_fold"
    ws.mkdir()

    # Build a realistic 140 KB get_solver_profile payload like msg[170]
    huge_profile = {
        "content": [
            {"type": "text", "text": "已读取并保存求解器发布的完整参数规则。"},
            {"type": "text", "text": "placeholder"},
        ],
        "structuredContent": {
            "ok": True,
            "summary": "已读取并保存求解器发布的完整参数规则。",
            "path": str(ws / ".solver-integration" / "schema-abc.json"),
            "sha256": "a" * 64,
            "selection": {"section": "solid", "pointers": ["/solver/v1/profile?section=solid"]},
            "published_rules": {"pointer": "/$comment", "value": {"blob": "R" * 16500}},
            "quick_reference": {"guide": "Q" * 13000},
            "starter_templates": {"tpl": "T" * 4000},
            "engineering_guardrails": {"g": "G" * 1400},
            "value": {
                "section": "solid",
                "canonical_section": "mpm",
                "level": "L1",
                "parameters": [{"path": f"mpm.field_{i}", "desc": "D" * 200} for i in range(250)],
                "schema": {"type": "object", "properties": {f"k_{i}": {"type": "number", "desc": "S" * 160} for i in range(250)}},
            },
        },
        "isError": False,
    }
    huge_profile["content"][1]["text"] = json.dumps(huge_profile["structuredContent"], ensure_ascii=False)

    # Also build a heavy CAD document tool output & validation output with echoed frozen_input/parameters
    huge_cad = {
        "structuredContent": {
            "ok": True,
            "status": "ready",
            "summary": "CAD 文档读取成功",
            "document_id": "doc-ring-4",
            "revision": 17,
            "features": [{"id": f"bolt_{i}", "bbox": [0, 0, 0, 10, 10, 50], "meta": "M" * 180} for i in range(120)],
        }
    }
    huge_val = {
        "structuredContent": {
            "ok": True,
            "status": "valid",
            "validation_id": "val-" + "b" * 28,
            "summary": "校验通过",
            "issues": [],
            "frozen_input": {"parameters": {"huge": "F" * 15000}},
            "parameters": {"huge": "P" * 15000},
        }
    }

    for tool_name, payload in (
        ("get_solver_profile", huge_profile),
        ("get_precision_cad_document", huge_cad),
        ("validate_solver_input", huge_val),
    ):
        mv = project_model_view(payload, tool_name=tool_name, folded=True, workspace_root=ws)
        mv_text = dump(mv)
        assert len(mv_text) <= FOLDED_TOOL_MAX_CHARS, (
            f"{tool_name} folded model_view exceeded {FOLDED_TOOL_MAX_CHARS}: {len(mv_text)}"
        )
        assert "published_rules" not in mv_text
        assert "quick_reference" not in mv_text
        assert "starter_templates" not in mv_text

    # Build a 65-turn session (~196 messages) whose folded history would exceed 48 KB without sliding-window archiving
    msgs: list[dict] = []
    expected_handles_count = 0
    for turn_i in range(65):
        cid = f"call_{turn_i}"
        tname = ("get_solver_profile", "get_precision_cad_document", "validate_solver_input")[turn_i % 3]
        tpayload = (huge_profile, huge_cad, huge_val)[turn_i % 3]
        msgs.append({"role": "user", "content": f"第 {turn_i} 轮建模检查：" + ("细节说明" * 30)})
        msgs.append({
            "role": "assistant",
            "content": "正在检查" * 20,
            "tool_calls": [{
                "id": cid,
                "function": {"name": tname, "arguments": json.dumps({"source": f"x={turn_i}\n" * 60})},
            }],
        })
        msgs.append({
            "role": "tool",
            "tool_call_id": cid,
            "content": json.dumps(tpayload, ensure_ascii=False),
        })
        expected_handles_count += 2  # 1 script_source on assistant + 1 result on tool

    msgs.append({"role": "user", "content": "开始试算，看看能不能收敛"})
    sess = Session("hub099-long", cwd=str(ws), messages=msgs)

    # Check folded_tool_projection directly on msg[2] (huge_profile)
    f_view, f_handles = folded_tool_projection(sess, 2)
    assert len(dump(f_view)) <= FOLDED_TOOL_MAX_CHARS
    assert f_view["structuredContent"]["sha256"] == "a" * 64
    assert f_view["structuredContent"]["path"] == ".solver-integration/schema-abc.json"
    assert len(f_handles) == 1 and f_handles[0].startswith("artifact://history/2/result/")

    compiled = compile_context(sess, SimpleNamespace(name="gpt-6.3-astra", provider_id="chatgpt_codex"))
    assert compiled[0]["_segment"] == "folded"
    segs = measure_request_segments([], [], compiled)
    assert segs["seg3_folded_bytes"] <= MAX_FOLDED_HISTORY_CHARS
    assert segs["seg3_folded_bytes"] + segs["seg4_snapshot_bytes"] <= MAX_FOLDED_HISTORY_CHARS
    folded_body = compiled[0]["content"].split("\n", 1)[1]

    folded_entries = json.loads(folded_body)
    archived_entries = [e for e in folded_entries if e[0] == "archived_turn"]
    recent_results = [e for e in folded_entries if e[0] == "result"]
    assert archived_entries, "Expected older turns to compress into archived_turn entries"
    assert recent_results, "Expected recent turns to retain full <=1.8 KB folded receipts"

    # Keep all 130 script/result handles as well as each user text revision.
    all_folded_handles = [
        h
        for entry in folded_entries
        for h in (entry[4] if entry[0] == "archived_turn" else entry[3])
    ]
    assert len([h for h in all_folded_handles if "/text/" not in h]) == expected_handles_count
    assert len([h for h in all_folded_handles if "/text/" in h]) == 65
    reader = HistoryReader(sess)
    first_archived_tool = next(e for e in archived_entries if e[2] == "tool")
    read_back = asyncio.run(reader.call({"handle": first_archived_tool[4][0]}))
    assert not read_back.get("isError")
    assert len(json.dumps(read_back, ensure_ascii=False)) <= EVIDENCE_READ_MAX_CHARS
    assert read_back["structuredContent"]["truncated"] is True
    ptr_read = asyncio.run(
        reader.call({"handle": first_archived_tool[4][0], "json_pointer": "/structuredContent/sha256"})
    )
    assert json.loads(ptr_read["structuredContent"]["original"]) == "a" * 64

    # Custom env budget PARTICRAFT_MAX_FOLDED_HISTORY_CHARS is respected strictly
    monkeypatch.setenv("PARTICRAFT_MAX_FOLDED_HISTORY_CHARS", "12000")
    compiled_tight = compile_context(sess, SimpleNamespace(name="gpt-6.3-astra", provider_id="chatgpt_codex"))
    tight_folded = compiled_tight[0]["content"].split("\n", 1)[1]
    tight_snap = compiled_tight[1]["content"].split(": ", 1)[1]
    assert len(tight_folded) + len(tight_snap) <= 12000


def test_hub099_2_single_turn_prefix_freeze_and_superseded_active_compaction(tmp_path: Path) -> None:
    """Fix 2: Within a user turn's tool_loop, seg1..seg4 stay 100% byte-identical and messages[:-new] do not drift."""
    prior_msgs: list[dict] = []
    for idx in range(12):
        cid = f"hist_{idx}"
        prior_msgs.extend([
            {"role": "user", "content": f"历史问题 {idx}"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": cid, "function": {"name": "run_project_python", "arguments": '{"source":"print(1)"}'}}
            ]},
            {"role": "tool", "tool_call_id": cid, "content": json.dumps({
                "structuredContent": {"ok": True, "summary": f"完成 {idx}", "revision": idx + 1}
            })},
        ])

    turn_msgs = list(prior_msgs) + [{"role": "user", "content": "开始多步试算循环"}]
    instructions = [{"role": "system", "content": "System prompt " * 200}]
    tools_def = [{"type": "function", "function": {"name": "t", "description": "d" * 500, "parameters": {"type": "object"}}}]
    model = SimpleNamespace(name="gpt-6.3-astra", provider_id="chatgpt_codex")

    prev_compiled_bytes: list[bytes] | None = None
    base_seg3: str | None = None
    base_seg4: str | None = None

    # Simulate 9 tool_loop steps in the same turn (including an oversized 120 KB tool result at step 1)
    for step in range(9):
        sess = Session("hub099-freeze", cwd=str(tmp_path), messages=deepcopy(turn_msgs))
        compiled = compile_context(sess, model, prefix=(instructions, tools_def))
        assert compiled[0]["_segment"] == "folded"
        assert compiled[1]["_segment"] == "snapshot"
        if base_seg3 is None:
            base_seg3 = compiled[0]["content"]
            base_seg4 = compiled[1]["content"]
        else:
            assert compiled[0]["content"] == base_seg3, f"seg3_folded mutated at tool_loop step {step}!"
            assert compiled[1]["content"] == base_seg4, f"seg4_snapshot mutated at tool_loop step {step}!"

        cur_bytes = [dump(m).encode("utf-8") for m in compiled]
        if prev_compiled_bytes is not None:
            # Every preceding message in compiled[:len(prev_compiled_bytes)] must be 100% byte-identical!
            assert cur_bytes[: len(prev_compiled_bytes)] == prev_compiled_bytes, (
                f"Active prefix mutated at step {step}, breaking automatic Prompt Cache!"
            )
        prev_compiled_bytes = cur_bytes

        # Append next tool batch (staying below MAX_STABLE_ACTIVE_CHARS=28000 in Tier 0 loop)
        cid = f"step_call_{step}"
        payload_blob = "X" * (120_000 if step == 0 else 1_800)
        turn_msgs.extend([
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": cid, "function": {"name": "get_solver_profile" if step == 0 else "run_project_python", "arguments": "{}"}}
            ]},
            {"role": "tool", "tool_call_id": cid, "content": json.dumps({
                "structuredContent": {"ok": True, "summary": f"step {step}", "blob": payload_blob}
            })},
        ])

    # Tier 1 check: when in-turn active exceeds MAX_STABLE_ACTIVE_CHARS (e.g. 6 x ~12 KB tool outputs > 56 KB),
    # superseded active tools compact in-place to <= SUPERSEDED_ACTIVE_TOOL_MAX_CHARS while seg3..seg4 STILL stay frozen!
    heavy_turn = list(prior_msgs) + [{"role": "user", "content": "大批量内联工具输出"}]
    for step in range(6):
        cid = f"heavy_{step}"
        heavy_turn.extend([
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": cid, "function": {"name": "custom_probe", "arguments": "{}"}}
            ]},
            {"role": "tool", "tool_call_id": cid, "content": json.dumps({
                "structuredContent": {"ok": True, "summary": f"probe {step}", "data": "Y" * 12_000}
            })},
        ])
    sess_heavy = Session("hub099-freeze", cwd=str(tmp_path), messages=heavy_turn)
    compiled_heavy = compile_context(sess_heavy, model, prefix=(instructions, tools_def))
    assert compiled_heavy[0]["content"] == base_seg3, "Tier 1 active compaction must NOT mutate seg3_folded!"
    assert compiled_heavy[1]["content"] == base_seg4, "Tier 1 active compaction must NOT mutate seg4_snapshot!"
    tool_rows = [m for m in compiled_heavy if m.get("role") == "tool"]
    assert len(tool_rows) == 6
    # First 5 are superseded (<= SUPERSEDED_ACTIVE_TOOL_MAX_CHARS + evidence_refs), last 1 is latest (full ~12 KB <= ACTIVE_TOOL_MAX_CHARS)
    for sup_row in tool_rows[:-1]:
        assert len(sup_row["content"]) <= SUPERSEDED_ACTIVE_TOOL_MAX_CHARS + 300
        assert json.loads(sup_row["content"])["truncated"] is True
    assert len(tool_rows[-1]["content"]) > 11_800 and len(tool_rows[-1]["content"]) <= ACTIVE_TOOL_MAX_CHARS


def test_hub099_3_get_solver_profile_section_plus_pointer_under_3kb(tmp_path: Path, monkeypatch) -> None:
    """Fix 3: get_solver_profile(section='solid', pointer='/properties/loads/properties/geostatic') honors pointer (< 3 KB)."""
    from tianix_solver_mcp import integration_tools

    studio_root = Path(__file__).resolve().parents[3]
    raw_schema = (studio_root / "contracts" / "solver_public" / "case.schema.json").read_bytes()
    schema_obj = json.loads(raw_schema)
    sha = hashlib.sha256(raw_schema).hexdigest()

    class UnifiedStubClient:
        workspace_id = "f" * 32

        def protocol(self):
            return {"protocol_version": "1.0.0"}

        def solvers(self):
            ref = {"artifact_id": "schema-u", "sha256": sha}
            return {
                "solvers": [{
                    "solver": {"id": "mpm.unified.implicit", "version": "1.9.1", "build": "dev"},
                    "revision": "r1",
                    "input_profiles": [{"id": "mpm.unified.case", "version": "1.1.0", "schema": ref}],
                    "discovery": {"native_parameter_schema": ref},
                }]
            }

        def artifact_content(self, aid):
            return raw_schema

        def profile(self, *, section=None, sections=None, view=None):
            return {
                "level": "L1",
                "section": section,
                "canonical_section": "mpm",
                "required": False,
                "parameters": [{"path": f"mpm.p_{i}", "desc": "X" * 200} for i in range(260)],
                "schema": schema_obj["properties"]["mpm"],
            }

    monkeypatch.setenv("PARTICRAFT_UNIFIED_SOLVER", "1")
    monkeypatch.setattr(integration_tools, "_client", lambda root: (UnifiedStubClient(), {"workspace_id": "f" * 32}))

    # 1) Exact bug repro from msg[168]: section="solid" + top-level pointer "/properties/loads/properties/geostatic"
    res = integration_tools.invoke(
        tmp_path,
        "get_solver_profile",
        {"section": "solid", "pointer": "/properties/loads/properties/geostatic"},
    )
    encoded_bytes = len(json.dumps(res, ensure_ascii=False).encode("utf-8"))
    assert res["ok"] is True
    assert res["value"] == schema_obj["properties"]["loads"]["properties"]["geostatic"]
    assert "published_rules" not in res
    assert "quick_reference" not in res
    assert "starter_templates" not in res
    assert encoded_bytes < 3000, f"Expected targeted pointer payload < 3000 B, got {encoded_bytes} B"

    # 2) Wrapped pointer "/properties/parameters/properties/loads/properties/geostatic" also resolves cleanly
    res_wrapped = integration_tools.invoke(
        tmp_path,
        "get_solver_profile",
        {"section": "solid", "pointer": "/properties/parameters/properties/loads/properties/geostatic"},
    )
    assert res_wrapped["value"] == schema_obj["properties"]["loads"]["properties"]["geostatic"]

    # 3) Subtree pointer relative to solid/mpm slice ("/properties/material" and "/schema/properties/material")
    for sub_ptr in ("/properties/material", "/schema/properties/material"):
        res_sub = integration_tools.invoke(
            tmp_path,
            "get_solver_profile",
            {"section": "solid", "pointer": sub_ptr},
        )
        assert res_sub["value"] == schema_obj["properties"]["mpm"]["properties"]["material"]

    # 4) Section without pointer returns lean L1 slice without redundant 30 KB global published_rules/quick_reference
    res_sec_only = integration_tools.invoke(tmp_path, "get_solver_profile", {"section": "solid"})
    assert res_sec_only["value"]["canonical_section"] == "mpm"
    assert "published_rules" not in res_sec_only
    assert "quick_reference" not in res_sec_only
    assert "starter_templates" not in res_sec_only
    assert "starter_templates_available" in res_sec_only


def test_hub099_4_persisted_content_dedup_and_uncached_token_circuit_breaker(tmp_path: Path, monkeypatch) -> None:
    """Fix 4: Deduplicate redundant JSON mirror in persisted session.messages & halt tool loop on uncached token budget."""
    events: list[dict] = []
    agent = Agent(None, events.append)
    session = Session("hub099-dedup", cwd=str(tmp_path))

    big_sc = {"ok": True, "summary": "规则读取完成", "items": [f"entry_{i}" for i in range(400)]}
    big_sc_text = json.dumps(big_sc, ensure_ascii=False)

    class MirrorServer:
        async def request(self, method, params, timeout=60.0):
            return {
                "content": [
                    {"type": "text", "text": "规则读取完成"},
                    {"type": "text", "text": big_sc_text},
                ],
                "structuredContent": deepcopy(big_sc),
                "isError": False,
            }

    session.tools["mirror_tool"] = Tool(
        server=MirrorServer(),
        name="mirror_tool",
        public_name="mirror_tool",
        description="mirror",
        schema={"type": "object", "properties": {}},
    )
    call_obj = {"id": "m1", "function": {"name": "mirror_tool", "arguments": "{}"}}
    resp_row = {"role": "tool", "tool_call_id": "m1", "content": ""}
    session.messages.extend([
        {"role": "user", "content": "test"},
        {"role": "assistant", "tool_calls": [call_obj]},
        resp_row,
    ])
    asyncio.run(agent._call(session, call_obj, resp_row))

    persisted = json.loads(resp_row["content"])
    assert persisted["structuredContent"] == big_sc
    # Duplicate JSON string block removed; human-readable summary block retained!
    assert persisted["content"] == [{"type": "text", "text": "规则读取完成"}]
    raw_double_len = len(json.dumps({
        "content": [{"type": "text", "text": "规则读取完成"}, {"type": "text", "text": big_sc_text}],
        "structuredContent": big_sc,
        "isError": False,
    }, ensure_ascii=False).encode("utf-8"))
    persisted_len = len(resp_row["content"].encode("utf-8"))
    assert persisted_len < raw_double_len * 0.52

    # Evidence reader works 100% consistently on deduplicated persisted row
    completed_ev = [e["params"]["update"] for e in events if e["params"]["update"].get("status") == "completed"][-1]
    handle = completed_ev["rawOutput"]["refs"][0]["handle"]
    read_res = asyncio.run(HistoryReader(session).call({"handle": handle}))
    assert json.loads(read_res["structuredContent"]["original"])["structuredContent"] == big_sc

    # Part B: Single-turn cumulative uncached input token circuit breaker
    monkeypatch.setenv("PARTICRAFT_MAX_TURN_UNCACHED_INPUT_TOKENS", "100000")
    tool_dispatches = 0

    class CountingServer:
        async def request(self, method, params, timeout=60.0):
            nonlocal tool_dispatches
            tool_dispatches += 1
            return {"content": [{"type": "text", "text": "ok"}], "structuredContent": {"ok": True}, "isError": False}

    model_calls: list[dict] = []

    class HighUncachedModel:
        name = "gpt-6.3-astra"
        provider_id = "chatgpt_codex"
        protocol = "chat"
        replay_scope = ("codex", "gpt-6.3-astra")
        reports_turn_status = True

        async def complete(self, messages, tools, emit, **kwargs):
            idx = len(model_calls)
            model_calls.append({"tools_count": len(tools), "messages_count": len(messages)})
            if idx == 0:
                # Call 1: 180k input, 130k cached -> only 50k uncached (< 100k limit) -> dispatches tool_1!
                return ModelTurn(
                    "",
                    [{"id": "tc_1", "type": "function", "function": {"name": "step_tool", "arguments": "{}"}}],
                    "tool_calls",
                    usage={"inputTokens": 180_000, "outputTokens": 100, "totalTokens": 180_100, "cacheReadTokens": 130_000},
                )
            if idx == 1:
                # Call 2: 180k input, 120k cached -> +60k uncached (total 110k >= 100k limit) with pending tc_2!
                # Must NOT dispatch tc_2; must immediately invoke wrap-up with tools=[]!
                return ModelTurn(
                    "",
                    [{"id": "tc_2", "type": "function", "function": {"name": "step_tool", "arguments": "{}"}}],
                    "tool_calls",
                    usage={"inputTokens": 180_000, "outputTokens": 100, "totalTokens": 180_100, "cacheReadTokens": 120_000},
                )
            # Call 3: wrap-up call with tools == []
            assert tools == []
            summary = "已完成第一阶段离散检查，因单轮未缓存 Token 达到保护阈值暂停后续脚本，请确认后继续。"
            await emit(summary)
            return ModelTurn(
                summary,
                [],
                "stop",
                usage={"inputTokens": 20_000, "outputTokens": 80, "totalTokens": 20_080, "cacheReadTokens": 0},
            )

    cb_events: list[dict] = []
    cb_agent = Agent(HighUncachedModel(), cb_events.append)
    cb_sess = Session("hub099-cb", cwd=str(tmp_path), metadata={"providerId": "chatgpt_codex"})
    cb_sess.tools["step_tool"] = Tool(
        server=CountingServer(),
        name="step_tool",
        public_name="step_tool",
        description="step",
        schema={"type": "object", "properties": {}},
    )
    cb_sess.messages.append({"role": "user", "content": "开始多步试算", "_created": 1700000010, "_message_id": "u_cb"})
    stop_reason = asyncio.run(cb_agent._run_model(cb_sess, cb_agent.model, turn_created=1700000010))

    assert stop_reason == "end_turn"
    # tc_1 dispatched (50k uncached < 100k), tc_2 halted before dispatch (110k >= 100k)!
    assert tool_dispatches == 1
    assert len(model_calls) == 3
    assert model_calls[2]["tools_count"] == 0

    # Verify zero orphan tool_calls in persisted session.messages
    tc2_tool_rows = [m for m in cb_sess.messages if m.get("role") == "tool" and m.get("tool_call_id") == "tc_2"]
    assert len(tc2_tool_rows) == 1
    tc2_payload = json.loads(tc2_tool_rows[0]["content"])
    assert tc2_payload["outcome"] == "not_dispatched"
    assert tc2_payload["reason"] == "turn_uncached_token_budget_exceeded"
    assert "确认后继续" in cb_sess.messages[-1]["content"]
