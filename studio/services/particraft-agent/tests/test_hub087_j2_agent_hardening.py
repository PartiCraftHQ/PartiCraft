"""HUB-087 J2 agent hardening tests: P0-HOST-2, P0-SEC-1, P0-PROTO-1, P0-AGENT-1, P0-AGENT-2, P0-AGENT-3."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest

from particraft_agent import anthropic_protocol, gemini_protocol, state_ledger as ledger
from particraft_agent.agent import Agent, MAX_HISTORY_RAW_OUTPUT_BYTES, Session, _worktree_host_src_paths
from particraft_agent.context_compiler import compile_context, definitions, flatten_tool_history_for_no_tools, window
from particraft_agent.media import redact_credentials
from particraft_agent.model import DEFAULT_CONTEXT_WINDOW, Model, ModelTurn, default_context_window
from particraft_agent.providers import ProviderRegistry
from particraft_agent.schedules import ScheduledAgent
from particraft_agent.store import SessionStore
from particraft_agent.tools import Tool


def test_p0_host_2_attach_studio_injects_worktree_src_paths(tmp_path):
    """P0-HOST-2: _attach_studio passes worktree src paths in PYTHONPATH and bootstrap args."""
    captured = {}

    class StubAgent(Agent):
        async def _connect_server(self, session, config):
            captured.update(config)
            return SimpleNamespace(process=SimpleNamespace(returncode=None))

    (tmp_path / "conversation.json").write_text("{}", encoding="utf-8")
    agent = StubAgent(None, lambda _: None, studio_mcp=True)
    session = Session("s1", cwd=str(tmp_path))
    asyncio.run(agent._attach_studio(session))

    src_paths = _worktree_host_src_paths()
    assert src_paths, "Expected worktree src paths to be detected"
    assert captured["args"][-1] == "tianix_solver_mcp.studio_mcp"
    env_map = {item["name"]: item["value"] for item in captured["env"]}
    assert "PYTHONPATH" in env_map
    assert src_paths[0] in env_map["PYTHONPATH"]
    assert src_paths[0] in captured["args"]


def test_p0_sec_1_prefixed_secrets_basic_auth_pem_and_workspace_paths(tmp_path):
    """P0-SEC-1: full credential redaction + workspace-aware relative path normalization."""
    ws = tmp_path / "workspace"
    ws.mkdir()
    outside = tmp_path / "outside_dir"
    outside.mkdir()

    samples = [
        ("OPENAI_API_KEY=plain_openai_secret_val", "plain_openai_secret_val"),
        ("ANTHROPIC_API_KEY=plain_anthropic_secret", "plain_anthropic_secret"),
        ("GEMINI_API_KEY=plain_gemini_secret", "plain_gemini_secret"),
        ("SOLVER_API_KEY=plain_solver_secret", "plain_solver_secret"),
        ("MPM_STUDIO_BRIDGE_TOKEN=bridge_tok_99999", "bridge_tok_99999"),
        ("GITHUB_TOKEN=ghp_" + "1234567890abcdefghij123456", "ghp_" + "1234567890abcdefghij123456"),
        ("github_pat_" + "1234567890abcdefghij123456", "github_pat_" + "1234567890abcdefghij123456"),
        ("AKIA" "IOSFODNN7EXAMPLE", "AKIA" "IOSFODNN7EXAMPLE"),
        ("ASIA" "IOSFODNN7EXAMPLE", "ASIA" "IOSFODNN7EXAMPLE"),
        ("xoxb-" "123456789012-123456789012-abcdef", "xoxb-" "123456789012-123456789012-abcdef"),
        ("hf_" "abcdefghijklmnopqrstuvwx", "hf_" "abcdefghijklmnopqrstuvwx"),
        ("phc_" + "abcdefghijklmnopqrstuvwx", "phc_" + "abcdefghijklmnopqrstuvwx"),
        ("AIza" + "SyDummyExampleKey1234567890abcdef01", "AIza" + "SyDummyExampleKey1234567890abcdef01"),
        ("sk-" + "proj-abcdef1234567890abcdef", "sk-" + "proj-abcdef1234567890abcdef"),
        ("Authorization: Basic " + "dXNlcjpwYXNzabcdef123456", "dXNlcjpwYXNzabcdef123456"),
        ("Authorization: Digest resp_secret_xyz", "resp_secret_xyz"),
        ("Authorization: Token my_auth_tok_123", "my_auth_tok_123"),
        ("cli --api-key cli_secret_val --openai-api-key=cli_secret_2", "cli_secret_val"),
        ("cli --api-key cli_secret_val --openai-api-key=cli_secret_2", "cli_secret_2"),
        ('{"openai_api_key": "json_secret_val", "client_secret": "cs_val", "access_key": "ak_val"}', "json_secret_val"),
        ('{"openai_api_key": "json_secret_val", "client_secret": "cs_val", "access_key": "ak_val"}', "cs_val"),
        ('{"openai_api_key": "json_secret_val", "client_secret": "cs_val", "access_key": "ak_val"}', "ak_val"),
        ("-----BEGIN " + "RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEAsecretkeybody\n-----END RSA PRIVATE KEY-----", "secretkeybody"),
    ]
    for text, secret in samples:
        redacted = ledger.sanitize(text, workspace_root=ws)
        assert secret not in redacted, f"Secret leaked in: {redacted}"

    # Non-secret token counts and comparisons must remain intact.
    safe_record = {"input_tokens": 1200, "output_tokens": 300, "code": "if token == 3:\n    pass"}
    assert ledger.sanitize(safe_record, workspace_root=ws) == safe_record

    # Workspace-relative normalization vs external path redaction
    in_file = ws / "sub" / "case.yaml"
    out_file = outside / "secret.txt"
    payload = {
        "win_in": str(in_file),
        "posix_in": in_file.as_posix(),
        "uri_in": in_file.as_uri(),
        "outside_file": str(out_file),
        "escape_in": str(ws) + r"\..\outside_dir\secret.txt",
        "unc_win": r"\\server\share\private.txt",
        "unc_posix": "//server/share/private.txt",
        "file_outside": out_file.as_uri(),
        "https_url": "https://api.openai.com/v1/models",
        "artifact_uri": "artifact://history/0/result/" + "a" * 64 + "/" + "b" * 64,
    }
    clean = ledger.sanitize(payload, workspace_root=ws)
    assert clean["win_in"] == "sub/case.yaml"
    assert clean["posix_in"] == "sub/case.yaml"
    assert clean["uri_in"] == "sub/case.yaml"
    assert clean["outside_file"] == "[local path]"
    assert clean["escape_in"] == "[local path]"
    assert clean["unc_win"] == "[local path]"
    assert clean["unc_posix"] == "[local path]"
    assert clean["file_outside"] == "[local path]"
    assert clean["https_url"] == "https://api.openai.com/v1/models"
    assert clean["artifact_uri"] == payload["artifact_uri"]

    # Mixed prose containing one in-workspace path followed by one outside path must redact the outside path.
    mixed = f"Loaded {in_file} from {out_file}"
    mixed_clean = redact_credentials(mixed, workspace_root=ws)
    assert "sub/case.yaml" in mixed_clean
    assert "outside_dir" not in mixed_clean and "[local path]" in mixed_clean


def test_p0_proto_1_context_window_defaults_and_compiler_threshold(monkeypatch):
    """P0-PROTO-1: finite family context_window defaults, boundary accounting, and compiler disable toggle."""
    assert default_context_window("gpt-5") == 400_000
    assert default_context_window("o3-mini") == 200_000
    assert default_context_window("claude-sonnet-4") == 200_000
    assert default_context_window("gemini-2.5-flash") == 1_000_000
    assert default_context_window("deepseek-reasoner") == 128_000
    assert default_context_window("kimi-k2") == 128_000
    assert default_context_window("glm-4.7") == 128_000
    assert default_context_window("grok-4") == 256_000
    assert default_context_window("unknown-custom-model") == DEFAULT_CONTEXT_WINDOW

    # Server-provided contextLimit takes priority over family default.
    assert ProviderRegistry._context_window([{"id": "claude-sonnet", "contextLimit": 500_000}], "claude-sonnet") == 500_000
    # window() never returns inf even when model has no context_window attribute.
    w = window(SimpleNamespace(name="deepseek-chat"), None)
    assert w == pytest.approx(128_000 * 0.72)

    # rows[0:boundary] must count toward total size so 0.72 triggers reliably.
    prior_turn = [
        {"role": "user", "content": "P" * 4000},
        {"role": "assistant", "content": "R" * 4000},
    ]
    current_turn = [
        {"role": "user", "content": "latest question"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "function": {"name": "t", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": json.dumps({"stdout": "A" * 1200})},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c2", "function": {"name": "t", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c2", "content": json.dumps({"stdout": "B" * 1200})},
    ]
    session = Session("proto", messages=prior_turn + current_turn)
    # Without prior_turn, current_turn is ~900 tokens (< 2000 * 0.72 = 1440).
    # With prior_turn (~2700 tokens), total exceeds 1440 so c1 batch MUST fold.
    small_model = SimpleNamespace(context_window=2000)
    compiled = compile_context(session, small_model, threshold=0.72)
    assert compiled[0]["_segment"] == "folded"
    # c1 folded, c2 stays live as latest batch
    assert all(m.get("tool_call_id") != "c1" for m in compiled)
    assert any(m.get("tool_call_id") == "c2" for m in compiled)

    # PARTICRAFT_CONTEXT_COMPILER=0 disables folding while keeping credential redaction.
    secret_session = Session("no-fold", messages=[
        {"role": "user", "content": "turn 1"},
        {"role": "assistant", "content": "ok"},
        {"role": "user", "content": "turn 2"},
        {"role": "tool", "tool_call_id": "x", "content": "OPENAI_API_KEY=secret_unfolded_123"},
    ])
    monkeypatch.setenv("PARTICRAFT_CONTEXT_COMPILER", "0")
    unfolded = compile_context(secret_session, small_model)
    assert len(unfolded) == 4
    assert all(m.get("_segment") != "folded" for m in unfolded)
    assert "secret_unfolded_123" not in unfolded[-1]["content"]


def test_p0_proto_1_gemini_merge_anthropic_cache_and_wrap_no_tools():
    """P0-PROTO-1: Gemini merges adjacent roles; Anthropic anchors cache on folded; wrap flattens tool history."""
    # 1) Gemini merges consecutive user messages and consecutive model messages
    gem_msgs = [
        {"role": "user", "_segment": "folded", "content": "folded history"},
        {"role": "user", "_segment": "snapshot", "content": "snapshot facts"},
        {"role": "user", "content": "actual prompt"},
        {"role": "assistant", "content": "part 1"},
        {"role": "assistant", "content": "part 2"},
    ]
    gem_body = gemini_protocol.request(gem_msgs, [], {})
    roles = [c["role"] for c in gem_body["contents"]]
    assert roles == ["user", "model"]
    assert len(gem_body["contents"][0]["parts"]) == 3
    assert len(gem_body["contents"][1]["parts"]) == 2

    # 2) Anthropic places cache_control on system, tools[-1], and folded anchor (<= 4 total)
    anth_msgs = [
        {"role": "system", "content": "S" * 1600},
        {"role": "user", "_segment": "folded", "content": "stable folded prefix"},
        {"role": "user", "_segment": "snapshot", "content": "changing snapshot"},
        {"role": "user", "content": "active question"},
        {"role": "assistant", "content": "step 1"},
        {"role": "user", "content": "step 2"},
        {"role": "assistant", "content": "step 3"},
        {"role": "user", "content": "step 4"},
    ]
    tools = [
        {"type": "function", "function": {"name": f"t{i}", "description": "d", "parameters": {"type": "object"}}}
        for i in range(3)
    ]
    anth_body = anthropic_protocol.request("claude-sonnet", anth_msgs, tools, {}, 4096)
    first_user_blocks = anth_body["messages"][0]["content"]
    assert first_user_blocks[0].get("cache_control") == {"type": "ephemeral"}
    # Count all cache_control breakpoints across system, tools, and messages
    bp_count = 0
    if isinstance(anth_body.get("system"), list):
        bp_count += sum(1 for b in anth_body["system"] if "cache_control" in b)
    bp_count += sum(1 for t in anth_body.get("tools", []) if "cache_control" in t)
    for turn in anth_body["messages"]:
        bp_count += sum(1 for b in turn["content"] if isinstance(b, dict) and "cache_control" in b)
    assert bp_count <= 4

    # 3) Anthropic with tools=[] and historical tool_calls/tool emits zero tool_use/tool_result blocks
    tool_history = [
        {"role": "user", "content": "run calc"},
        {"role": "assistant", "content": "calling", "tool_calls": [
            {"id": "tc1", "type": "function", "function": {"name": "calc", "arguments": '{"a": 1}'}}
        ]},
        {"role": "tool", "tool_call_id": "tc1", "content": '{"ok": true}'},
        {"role": "user", "content": "summarize"},
    ]
    no_tool_anth = anthropic_protocol.request("claude-sonnet", tool_history, [], {}, 1024)
    for turn in no_tool_anth["messages"]:
        for blk in turn["content"]:
            assert blk["type"] not in ("tool_use", "tool_result")

    # 4) flatten_tool_history_for_no_tools produces clean plain text for DeepSeek Reasoner & Anthropic wrap
    flattened = flatten_tool_history_for_no_tools(tool_history)
    assert all(m["role"] != "tool" and "tool_calls" not in m for m in flattened)
    # Also verify DeepSeek chat payload safety
    async def check_ds():
        async with httpx.AsyncClient() as client:
            ds = Model(client, "https://api.deepseek.com", "deepseek-reasoner", "k", provider_id="custom_deepseek")
            payload = ds._chat_payload(flattened, [], {})
            assert "tools" not in payload
            assert all(m["role"] != "tool" and "tool_calls" not in m for m in payload["messages"])
    asyncio.run(check_ds())


def test_p0_agent_1_lean_envelope_protected_refs_folded_keys_and_active_cap(tmp_path):
    """P0-AGENT-1: no 3x ui_view bloat, refs protected in _bound_raw_output, heavy keys folded, active output capped."""
    # 1) Folded heavy keys include stdout_tail, log_delta, stderr
    projected = ledger.project(
        {"stdout_tail": "long tail", "log_delta": "delta", "stderr": "err", "status": "ok"},
        folded=True,
    )
    assert projected["stdout_tail"] == {"archived": True}
    assert projected["log_delta"] == {"archived": True}
    assert projected["stderr"] == {"archived": True}
    assert projected["status"] == "ok"

    # 2) _bound_raw_output preserves refs[].handle (>= 154 chars) and envelope metadata on huge payload
    handle = f"artifact://history/0/result/{'a' * 64}/{'b' * 64}"
    assert len(handle) >= 154
    huge_envelope = {
        "schema_version": 1,
        "tool_name": "run_project_python",
        "status": "completed",
        "artifact_class": "diagnostic",
        "ui_view": {
            "ok": True,
            "summary": "done",
            "huge_blob": "X" * 80_000,
            "big_list": [f"item-{i}" for i in range(5000)],
        },
        "refs": [{
            "handle": handle,
            "workspace_scope": "a" * 64,
            "kind": "task_log",
            "revision": "b" * 64,
            "unit": "bytes",
            "format": "text/plain",
            "byte_length": 80_000,
        }],
    }
    bounded = Agent._bound_raw_output(huge_envelope)
    encoded = json.dumps(bounded, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    assert len(encoded) <= MAX_HISTORY_RAW_OUTPUT_BYTES
    assert bounded["schema_version"] == 1
    assert bounded["tool_name"] == "run_project_python"
    assert bounded["status"] == "completed"
    assert bounded["artifact_class"] == "diagnostic"
    assert bounded["refs"][0]["handle"] == handle

    # 3) Active segment oversized single tool output is bounded with evidence_refs while ledger keeps full original
    huge_active = json.dumps({"ok": True, "summary": "big output", "payload": "Z" * 50_000})
    sess = Session("active-cap", cwd=str(tmp_path), messages=[
        {"role": "user", "content": "run"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "t1", "function": {"name": "big_tool", "arguments": "{}"}}
        ]},
        {"role": "tool", "tool_call_id": "t1", "content": huge_active},
    ])
    compiled = compile_context(sess, SimpleNamespace(context_window=200_000))
    active_tool_msg = compiled[-1]
    assert len(active_tool_msg["content"]) <= 25_000
    parsed = json.loads(active_tool_msg["content"])
    assert parsed.get("truncated") is True
    assert parsed.get("evidence_refs")
    # Ledger original still losslessly readable via 16 KB-paged HistoryReader
    pages, cursor = [], 0
    while True:
        page = asyncio.run(ledger.HistoryReader(sess).call({"handle": parsed["evidence_refs"][0], "start": cursor}))
        assert len(json.dumps(page, ensure_ascii=False)) <= 16384
        pages.append(page["structuredContent"]["original"])
        if not page["structuredContent"].get("truncated"):
            break
        cursor = page["structuredContent"]["next_offset"]
    assert "Z" * 50_000 in "".join(pages)

    # 4) _call emits lean single-copy envelope with artifact_class="deliverable" for deliverable tools
    events = []
    agent = Agent(None, events.append)
    s2 = Session("deliv", cwd=str(tmp_path))

    class FakeServer:
        async def request(self, method, params, timeout=60.0):
            return {
                "content": [{"type": "text", "text": "plotted"}],
                "structuredContent": {"ok": True, "artifact_class": "deliverable", "file": "reports/c.png"},
                "isError": False,
            }

    s2.tools["plot_result_curve"] = Tool(
        server=FakeServer(), name="plot_result_curve", public_name="plot_result_curve",
        description="plot", schema={"type": "object", "properties": {}},
    )
    call_obj = {"id": "p1", "function": {"name": "plot_result_curve", "arguments": "{}"}}
    resp_row = {"role": "tool", "tool_call_id": "p1", "content": ""}
    s2.messages.extend([{"role": "user", "content": "plot"}, {"role": "assistant", "tool_calls": [call_obj]}, resp_row])
    asyncio.run(agent._call(s2, call_obj, resp_row))
    completed = [e["params"]["update"] for e in events if e["params"]["update"].get("status") == "completed"][-1]
    raw_out = completed["rawOutput"]
    assert raw_out["schema_version"] == 1
    assert raw_out["artifact_class"] == "deliverable"
    assert "model_view" not in raw_out
    assert "structuredContent" not in raw_out
    assert raw_out["ui_view"]["structuredContent"]["file"] == "reports/c.png"


def test_p0_agent_2_scheduled_agent_filters_write_tools_and_allows_evidence(tmp_path):
    """P0-AGENT-2: ScheduledAgent hides write/submit tools from definitions and allows read_session_evidence."""
    events = []
    agent = ScheduledAgent(None, events.append)
    session = Session("sched-1", cwd=str(tmp_path))

    class DummyServer:
        async def request(self, method, params, timeout=60.0):
            return {"content": [{"type": "text", "text": "ok"}], "isError": False}

    srv = DummyServer()
    for tool_name in ("run_project_python", "submit_solver_job", "get_precision_cad_document"):
        session.tools[tool_name] = Tool(
            server=srv, name=tool_name, public_name=tool_name,
            description=tool_name, schema={"type": "object", "properties": {}},
        )

    active = definitions(session, "auto", tool_filter=lambda t: agent._tool_enabled(session, t))
    names = {item["function"]["name"] for item in active}
    assert "get_precision_cad_document" in names
    assert "read_session_evidence" in names
    assert "run_project_python" not in names
    assert "submit_solver_job" not in names

    # Attempting to call a disallowed write tool is rejected
    bad_call = {"id": "w1", "function": {"name": "run_project_python", "arguments": '{"source":"print(1)"}'}}
    bad_resp = {"role": "tool", "tool_call_id": "w1", "content": ""}
    session.messages.extend([{"role": "user", "content": "hi"}, {"role": "assistant", "tool_calls": [bad_call]}, bad_resp])
    asyncio.run(agent._call(session, bad_call, bad_resp))
    assert json.loads(bad_resp["content"])["outcome"] == "not_dispatched"

    # Calling read_session_evidence on ScheduledAgent is allowed
    handle = ledger.refs(session, 1)[0]["handle"]
    read_call = {"id": "r1", "function": {"name": "read_session_evidence", "arguments": json.dumps({"handle": handle})}}
    read_resp = {"role": "tool", "tool_call_id": "r1", "content": ""}
    session.messages.extend([{"role": "assistant", "tool_calls": [read_call]}, read_resp])
    asyncio.run(agent._call(session, read_call, read_resp))
    assert json.loads(read_resp["content"])["structuredContent"]["original"] == "print(1)"


def test_p0_agent_3_script_source_and_large_evidence_spill_cache(tmp_path, monkeypatch):
    """P0-AGENT-3: script_source and >16 MiB payloads hit O(1) cache/spill without rescanning."""
    # 1) script_source caching (0-source)
    script_body = "x = 12345\n" * 4000
    sess = Session("ev-script", cwd=str(tmp_path), messages=[
        {"role": "assistant", "tool_calls": [
            {"id": "c1", "function": {"name": "run_project_python", "arguments": json.dumps({"source": script_body})}}
        ]},
    ])
    handle = ledger.refs(sess, 0)[0]["handle"]
    cache: dict = {}
    with patch.object(ledger, "evidence", wraps=ledger.evidence) as spy:
        parts = []
        start = 0
        while True:
            page = ledger.evidence_page(sess, {"handle": handle, "start": start, "limit": 8192}, cache)
            assert "error" not in page
            parts.append(page["text"])
            if page["next"] is None:
                break
            start = page["next"]
        assert "".join(parts) == script_body
        assert spy.call_count == 1
        assert not cache

    # 2) >16 MiB payload spills to private disk buffer and cleans up after final page
    # Use a real >16 MiB payload (~17 MiB) with Unicode + ASCII check!
    big_text = ("0123456789abcdef" * 64 + "\n") * (17 * 1024)  # ~17.0 MiB ASCII
    assert len(big_text.encode("utf-8")) > 16 * 1024 * 1024
    big_sess = Session("ev-big", cwd=str(tmp_path), messages=[
        {"role": "tool", "tool_call_id": "b1", "content": big_text},
    ])
    big_handle = ledger.refs(big_sess, 0)[0]["handle"]
    big_cache: dict = {}
    with patch.object(ledger, "evidence", wraps=ledger.evidence) as spy:
        p1 = ledger.evidence_page(big_sess, {"handle": big_handle, "start": 0, "limit": 8192}, big_cache)
        assert p1["text"] == big_text[:8192]
        assert "spill" in big_cache
        spill_obj = big_cache["spill"]
        assert not hasattr(spill_obj, "path")
        assert spill_obj.closed is False
        # Page 2 and random mid-page hit spill in O(1) without calling evidence() again
        p2 = ledger.evidence_page(big_sess, {"handle": big_handle, "start": p1["next"], "limit": 8192}, big_cache)
        assert p2["text"] == big_text[8192:16384]
        mid_start = len(big_text) - 100
        p_last = ledger.evidence_page(big_sess, {"handle": big_handle, "start": mid_start, "limit": 8192}, big_cache)
        assert p_last["text"] == big_text[mid_start:]
        assert p_last["next"] is None
        assert spy.call_count == 1
        assert not big_cache
        assert spill_obj.closed is True

    # 3) Non-ASCII Unicode spill test (using a lower threshold to exercise utf-32-le random access fast)
    monkeypatch.setattr(ledger, "_MEMORY_CACHE_LIMIT_BYTES", 1024)
    cjk_text = "流体固体耦合计算验证结果" * 500
    cjk_sess = Session("ev-cjk", cwd=str(tmp_path), messages=[
        {"role": "tool", "tool_call_id": "u1", "content": cjk_text},
    ])
    cjk_handle = ledger.refs(cjk_sess, 0)[0]["handle"]
    cjk_cache: dict = {}
    with patch.object(ledger, "evidence", wraps=ledger.evidence) as spy:
        chunks = []
        pos = 0
        while True:
            pg = ledger.evidence_page(cjk_sess, {"handle": cjk_handle, "start": pos, "limit": 1024}, cjk_cache)
            chunks.append(pg["text"])
            if pg["next"] is None:
                break
            pos = pg["next"]
        assert "".join(chunks) == cjk_text
        assert spy.call_count == 1
        assert not cjk_cache


def test_p0_sec_1_base64_image_payload_and_unc_boundary_hardening(tmp_path):
    """Step 1B-fix: Base64 PNG payloads and image Data URIs stay byte-exact while real UNC paths & metadata redact."""
    import base64
    import hashlib
    import io
    import random
    from PIL import Image

    ws = tmp_path / "workspace"
    ws.mkdir()
    outside = tmp_path / "outside_host"
    outside.mkdir()
    outside_img = outside / "secret_render.png"
    in_ws_img = ws / "plots" / "render.png"

    # 1) Exact 520x520 PNG repro from Evidence.test.tsx (>1 MiB Base64 containing +//.../...)
    png_buf = io.BytesIO()
    Image.frombytes("RGB", (520, 520), random.Random(42).randbytes(520 * 520 * 3)).save(png_buf, "PNG")
    raw_png = png_buf.getvalue()
    large_png_b64 = base64.b64encode(raw_png).decode("ascii")
    assert "+//" in large_png_b64
    expected_sha256 = hashlib.sha256(raw_png).hexdigest()

    # 2) Genuine valid PNG (valid IHDR + CRC32-verified ancillary chunk + IDAT + IEND, zero trailing bytes)
    # whose aligned Base64 stream embeds UNC-like (+//abc123/def456//ghi/jklmNw) sequences.
    ancillary_payload = b"\x00" + base64.b64decode("+//abc123/def456//ghi/jklmNw")
    ancillary_type = b"prIv"
    ancillary_crc = (__import__("zlib").crc32(ancillary_type + ancillary_payload) & 0xFFFFFFFF).to_bytes(4, "big")
    ancillary_chunk = len(ancillary_payload).to_bytes(4, "big") + ancillary_type + ancillary_payload + ancillary_crc
    # Insert right after 8-byte PNG signature + 25-byte IHDR (= offset 33, multiple of 3 bytes for exact Base64 alignment)
    crafted_png_bytes = raw_png[:33] + ancillary_chunk + raw_png[33:]
    crafted_b64 = base64.b64encode(crafted_png_bytes).decode("ascii")
    assert "+//abc123/def456//ghi/jklmNw" in crafted_b64
    data_uri = f"data:image/png;base64,{crafted_b64}"

    sess = Session("img-b64", cwd=str(ws), messages=[
        {
            "role": "tool",
            "tool_call_id": "img1",
            "content": f"Rendered preview {data_uri} from //fileserver/share/secret.dat",
            "_images": [
                {
                    "mimeType": "image/png",
                    "data": large_png_b64,
                    "sourcePath": str(outside_img),
                    "caption": f"Plot {in_ws_img}; source //fileserver/share/secret.dat",
                    "api_key": "sk-" + "proj-must-redact-meta",
                },
                {
                    "type": "image",
                    "mime_type": "image/png",
                    "data": crafted_b64,
                    "path": "//fileserver/share/secret.dat",
                },
            ],
        }
    ])

    # Verify evidence() and HistoryReader return 100% lossless PNG & crafted Base64 while redacting metadata
    entries = {k: (text, kind) for k, text, kind in ledger.evidence(sess, 0)}
    result_text, result_kind = entries["result"]
    assert result_kind == "task_log"
    assert data_uri in result_text
    assert "//fileserver/share/secret.dat" not in result_text
    assert "[local path]" in result_text

    img0_doc = json.loads(entries["image-0"][0])
    assert img0_doc["data"] == large_png_b64
    assert hashlib.sha256(base64.b64decode(img0_doc["data"])).hexdigest() == expected_sha256
    assert img0_doc["sourcePath"] == "[local path]"
    assert "//fileserver/share/secret.dat" not in img0_doc["caption"]
    assert "[local path]" in img0_doc["caption"]
    assert "plots/render.png" in img0_doc["caption"]
    assert img0_doc["api_key"] == "[redacted]"

    img1_doc = json.loads(entries["image-1"][0])
    assert img1_doc["data"] == crafted_b64
    assert img1_doc["path"] == "[local path]"

    refs = ledger.refs(sess, 0)
    reader = ledger.HistoryReader(sess)
    for ref, expected_b64 in zip([r for r in refs if r["kind"] == "image"], [large_png_b64, crafted_b64]):
        read_res = asyncio.run(reader.call({"handle": ref["handle"]}))
        assert read_res["content"][0]["data"] == expected_b64

    # Standalone Data URI string stays byte-identical
    assert ledger.sanitize(data_uri, workspace_root=ws) == data_uri
    assert redact_credentials(data_uri, workspace_root=ws) == data_uri

    # 3) _LOCAL_PATH_RE boundary checks: real UNC paths redact after valid delimiters, +// in Base64 does not
    unc_cases = [
        ("//fileserver/share/secret.dat", "[local path]"),
        ("line1\n//fileserver/share/secret.dat", "line1\n[local path]"),
        ("open //fileserver/share/secret.dat; ok", "open [local path]; ok"),
        ('src="//fileserver/share/secret.dat"', 'src="[local path]"'),
        ("src='//fileserver/share/secret.dat'", "src='[local path]'"),
        ("path=//fileserver/share/secret.dat", "path=[local path]"),
        ("a,//fileserver/share/secret.dat", "a,[local path]"),
        ("a;//fileserver/share/secret.dat", "a;[local path]"),
        ('{"p"://fileserver/share/secret.dat,"q":1}', '{"p":[local path],"q":1}'),
    ]
    for raw_text, expected_text in unc_cases:
        assert redact_credentials(raw_text, workspace_root=ws) == expected_text

    # Non-delimiter +// (Base64 fragment) must NOT trigger UNC redaction, and URLs stay untouched
    b64_fragment = "AAAA+//abc123/def456//ghi/jkl=="
    assert redact_credentials(b64_fragment, workspace_root=ws) == b64_fragment
    assert redact_credentials("https://api.openai.com/v1/models", workspace_root=ws) == "https://api.openai.com/v1/models"
    assert redact_credentials("artifact://history/0/result/a/b", workspace_root=ws) == "artifact://history/0/result/a/b"

    # Security guard: non-Base64 secrets placed into image.data MUST still be redacted
    forged_img = {
        "mimeType": "image/png",
        "data": "+//abc123/def456+sk-" + "fake1234567890abcdef //fileserver/share/secret.dat",
    }
    clean_forged = ledger.sanitize(forged_img, workspace_root=ws)
    assert "sk-" + "fake1234567890abcdef" not in clean_forged["data"]
    assert "//fileserver/share/secret.dat" not in clean_forged["data"]
    assert "[REDACTED_KEY]" in clean_forged["data"]
    assert "[local path]" in clean_forged["data"]


def test_s4_block_1_max_turns_zero_preference_upsert_and_env_override(tmp_path, monkeypatch):
    """S4 Block 1: DesktopExtensions.preferences accepts PARTICRAFT_MAX_TURNS=0 and overrides PARTICRAFT_MAX_TURN_REQUESTS."""
    from particraft_agent.agent import RpcError
    from particraft_agent.desktop import DesktopExtensions

    monkeypatch.setenv("PARTICRAFT_MAX_TURN_REQUESTS", "50")
    store = SessionStore(tmp_path / "state")
    ext = DesktopExtensions(
        None,
        tmp_path / "state",
        None,
        read_preference=lambda k: store.preferences().get(k),
    )
    events: list[dict] = []
    agent = Agent(None, events.append, store=store, extensions=ext)

    # Before saving preference, non-zero env var PARTICRAFT_MAX_TURN_REQUESTS=50 is active
    assert agent._resolve_max_turns() == 50

    # Invalid negative / out-of-range values still raise RpcError(-32602)
    for bad_val in (-1, -0.5, 1.5, 10001):
        with pytest.raises(RpcError) as exc_info:
            ext.preferences(agent, "config/upsert", {"key": "PARTICRAFT_MAX_TURNS", "value": bad_val})
        assert exc_info.value.code == -32602

    # Saving 0 (unlimited turns) succeeds without mocking desktop.py, persists to SQLite, and overrides env var 50 -> 0
    res = ext.preferences(agent, "config/upsert", {"key": "PARTICRAFT_MAX_TURNS", "value": 0})
    assert res == {}
    assert store.preferences()["PARTICRAFT_MAX_TURNS"] == 0
    assert ext.preferences(agent, "config/read", {"key": "PARTICRAFT_MAX_TURNS"}) == {"value": 0}
    assert agent._resolve_max_turns() == 0

    # Also verify runtime loop execution: even with PARTICRAFT_MAX_TURN_REQUESTS="1", persisted PARTICRAFT_MAX_TURNS=0 runs >1 rounds
    monkeypatch.setenv("PARTICRAFT_MAX_TURN_REQUESTS", "1")
    rounds_called = 0

    class MultiRoundStubModel:
        name = "gpt-5"
        provider_id = "openai"
        protocol = "chat"
        replay_scope = ("openai", "gpt-5")
        context_window = 128_000

        async def complete(self, messages, tools, emit, **kwargs):
            nonlocal rounds_called
            rounds_called += 1
            if rounds_called < 3:
                return ModelTurn(
                    "",
                    [{
                        "id": f"call-{rounds_called}",
                        "type": "function",
                        "function": {"name": "noop_tool", "arguments": "{}"},
                    }],
                    "tool_calls",
                )
            await emit("done-3-rounds")
            return ModelTurn("done-3-rounds", [], "stop")

    class DummyServer:
        async def request(self, method, params, timeout=60.0):
            return {"content": [{"type": "text", "text": "ok"}], "isError": False}

    agent.model = MultiRoundStubModel()
    sess = Session("s-unlim", cwd=str(tmp_path))
    sess.tools["noop_tool"] = Tool(
        server=DummyServer(), name="noop_tool", public_name="noop_tool",
        description="noop", schema={"type": "object", "properties": {}},
    )
    sess.messages.append({"role": "user", "content": "go", "_created": 1700000001, "_message_id": "u1"})
    stop = asyncio.run(agent._run_model(sess, agent.model, turn_created=1700000001))
    assert stop == "end_turn"
    assert rounds_called == 3


def test_s4_block_2_all_14_forged_data_uri_and_image_dict_vectors_plus_raster_magic(tmp_path):
    """S4 Block 2: all 14 forged Data URI / image dict bypass vectors and SVG are redacted; real raster magic passes."""
    import base64
    import io
    from PIL import Image
    from particraft_agent.media import is_verified_raster_base64

    ws = tmp_path / "ws"
    ws.mkdir()

    data_uri_attack_vectors = [
        ("data:image/png;base64,TOKEN=supersecret12345", "supersecret12345"),
        ("data:image/png;base64,apikey=mysecretkey98765", "mysecretkey98765"),
        ("data:image/png;base64,password=MyP@ssw0rd123", "MyP@ssw0rd123"),
        ("data:image/png;base64,secret=topsecretvalue", "topsecretvalue"),
        (r"data:image/png;base64,C:\Users" + r"\alice\secrets.txt", "secrets.txt"),
        ("data:image/png;base64,AKIA" "IOSFODNN7EXAMPLE", "AKIA" "IOSFODNN7EXAMPLE"),
        ("data:image/png;base64,AIza" + "SyDummyKey1234567890abcdef", "AIza" + "SyDummyKey1234567890abcdef"),
        ("data:image/png;base64,/Users/" + "demo/secrets/private", "/Users/" + "demo/secrets/private"),
        ("data:image/png;base64,//corpserver/share/secrets", "//corpserver/share/secrets"),
    ]
    for raw_vector, forbidden in data_uri_attack_vectors:
        redacted_standalone = redact_credentials(raw_vector, workspace_root=ws)
        redacted_inline = redact_credentials(f"prefix {raw_vector} suffix", workspace_root=ws)
        sanitized = ledger.sanitize(raw_vector, workspace_root=ws)
        assert forbidden not in redacted_standalone, f"Leaked in standalone: {raw_vector} -> {redacted_standalone}"
        assert forbidden not in redacted_inline, f"Leaked in inline: {raw_vector} -> {redacted_inline}"
        assert forbidden not in sanitized, f"Leaked in ledger.sanitize: {raw_vector} -> {sanitized}"

    image_dict_attack_vectors = [
        ({"type": "image", "data": "AKIA" "IOSFODNN7EXAMPLE"}, "AKIA" "IOSFODNN7EXAMPLE"),
        ({"type": "image", "data": "AIza" + "SyDummyKey1234567890abcdef"}, "AIza" + "SyDummyKey1234567890abcdef"),
        ({"type": "image", "data": "/Users/" + "demo/secrets/wallet"}, "/Users/" + "demo/secrets/wallet"),
        ({"type": "image", "data": "//corpserver/share/secrets"}, "//corpserver/share/secrets"),
        ({"type": "image", "data": "Bearer\nSuperSecretToken12345"}, "SuperSecretToken12345"),
    ]
    for payload, forbidden in image_dict_attack_vectors:
        cleaned_dict = ledger.sanitize(payload, workspace_root=ws)
        cleaned_json = ledger.sanitize(json.dumps(payload), workspace_root=ws)
        assert forbidden not in cleaned_dict["data"], f"Leaked in image dict: {payload} -> {cleaned_dict}"
        assert forbidden not in cleaned_json, f"Leaked in JSON mirror: {payload} -> {cleaned_json}"

    # SVG must NEVER be exempted even if base64-valid or prefixed with PNG magic under image/svg+xml
    svg_raw = base64.b64encode(b'<svg xmlns="http://www.w3.org/2000/svg"><text>secret</text></svg>').decode("ascii")
    assert is_verified_raster_base64(svg_raw, "image/svg+xml") is False
    assert is_verified_raster_base64(svg_raw, None) is False
    assert "supersecretsvg" not in redact_credentials("data:image/svg+xml;base64,TOKEN=supersecretsvg", workspace_root=ws)

    # Real raster formats (PNG, JPEG, GIF, WEBP, BMP, TIFF, ICO) verify cleanly
    for fmt, mime in (
        ("PNG", "image/png"),
        ("JPEG", "image/jpeg"),
        ("GIF", "image/gif"),
        ("WEBP", "image/webp"),
        ("BMP", "image/bmp"),
        ("TIFF", "image/tiff"),
        ("ICO", "image/x-icon"),
    ):
        buf = io.BytesIO()
        Image.new("RGB", (16, 16), (12, 34, 56)).save(buf, format=fmt)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        assert is_verified_raster_base64(b64, mime) is True, f"Expected {fmt} to pass raster verification"
        uri = f"data:{mime};base64,{b64}"
        assert redact_credentials(uri, workspace_root=ws) == uri
        assert ledger.sanitize({"type": "image", "mimeType": mime, "data": b64}, workspace_root=ws)["data"] == b64


def test_s4_block_3_whitespace_cjk_percent20_dotdot_traversal_redaction():
    """S4 Block 3: paths with ASCII/CJK/%20 spaces + '..' traversal must redact to [local path]."""
    ws = r"D:\示例工程 空间\PartiCraft 测试"
    traversal_vectors = [
        r"D:\示例工程 空间\PartiCraft 测试\sub dir\..\..\..\Users\alice\.ssh\id_rsa",
        r"D:\示例工程 空间\PartiCraft 测试\算例 1\..\..\Users\alice\secret.txt",
        "file:///D:/%E7%A4%BA%E4%BE%8B%E5%B7%A5%E7%A8%8B%20%E7%A9%BA%E9%97%B4/PartiCraft%20%E6%B5%8B%E8%AF%95/my%20dir/../../../Users/" + "alice/secret.txt",
        r"D:\示例工程 空间\PartiCraft 测试\算例 1\..\.. trailing prose",
    ]
    for vec in traversal_vectors:
        assert redact_credentials(vec, workspace_root=ws) == "[local path]", f"Traversal escaped: {vec}"
        inline = redact_credentials(f"Path: {vec}", workspace_root=ws)
        assert inline == "Path: [local path]", f"Inline traversal escaped: {vec} -> {inline}"

    # Valid workspace paths with Chinese + spaces and %20 normalize losslessly
    assert redact_credentials(r"D:\示例工程 空间\PartiCraft 测试\算例 1\结果\curve.png", workspace_root=ws) == "算例 1/结果/curve.png"
    assert (
        redact_credentials(
            "file:///D:/%E7%A4%BA%E4%BE%8B%E5%B7%A5%E7%A8%8B%20%E7%A9%BA%E9%97%B4/PartiCraft%20%E6%B5%8B%E8%AF%95/%E7%AE%97%E4%BE%8B%201/%E7%BB%93%E6%9E%9C/curve.png",
            workspace_root=ws,
        )
        == "算例 1/结果/curve.png"
    )


def test_s4_p1_a_b_digest_camelcase_tokens_and_threadsafe_anonymous_spill(tmp_path, monkeypatch):
    """P1-A & P1-B: multi-param Digest header, camelCase *Token keys, anonymous TemporaryFile & concurrent lease clear."""
    import tempfile
    import threading
    from particraft_agent.media import is_private_field

    ws = tmp_path / "ws"
    ws.mkdir()

    # 1) Multi-parameter Digest Authorization headers (plain HTTP, JSON, escaped JSON, curl single-quoted)
    digest_plain = (
        'Authorization: Digest username="Mufasa", realm="testrealm@host.com", '
        'nonce="dcd98b7102dd2f0e8b11d0f600bfb0c093", uri="/dir/index.html", '
        'qop=auth, nc=00000001, cnonce="0a4f113b", '
        'response="6629fae49393a05397450978507c4ef1", opaque="5ccc069c403ebaf9f0171e9517f40e41"'
    )
    red_plain = redact_credentials(digest_plain, workspace_root=ws)
    for secret_part in ("Mufasa", "dcd98b7102dd2f0e8b11d0f600bfb0c093", "6629fae49393a05397450978507c4ef1", "5ccc069c403ebaf9f0171e9517f40e41"):
        assert secret_part not in red_plain
    assert red_plain == "Authorization: [REDACTED]"

    digest_headers_json = json.dumps({
        "headers": ['Authorization: Digest username="Mufasa", realm="test", response="6629fae49393a05397450978507c4ef1"'],
        "Accept": "application/json",
    })
    red_headers_json = redact_credentials(digest_headers_json, workspace_root=ws)
    parsed_headers_json = json.loads(red_headers_json)
    assert "Mufasa" not in red_headers_json and "6629fae49393a05397450978507c4ef1" not in red_headers_json
    assert parsed_headers_json["Accept"] == "application/json"

    digest_obj_json = json.dumps({
        "Authorization": 'Digest username="Mufasa", realm="test", response="6629fae49393a05397450978507c4ef1"',
        "Accept": "application/json",
    })
    red_obj_raw = redact_credentials(digest_obj_json, workspace_root=ws)
    assert "Mufasa" not in red_obj_raw and "6629fae49393a05397450978507c4ef1" not in red_obj_raw
    assert '"Accept": "application/json"' in red_obj_raw
    assert json.loads(ledger.sanitize(digest_obj_json, workspace_root=ws))["Accept"] == "application/json"

    digest_curl = """curl -H 'Authorization: Digest username="Mufasa", realm="test", response="6629fae4"' https://example.com"""
    red_curl = redact_credentials(digest_curl, workspace_root=ws)
    assert "Mufasa" not in red_curl and "6629fae4" not in red_curl
    assert "https://example.com" in red_curl

    # 2) camelCase *Token fields
    camel_tokens = [
        "accessToken", "refreshToken", "idToken", "authToken", "bridgeToken",
        "sessionToken", "bearerToken", "apiToken", "clientToken", "secretToken",
    ]
    for key in camel_tokens:
        assert is_private_field(key) is True, f"Expected is_private_field({key!r}) to be True"
        secret_val = f"val_{key}_987654"
        assert ledger.sanitize({key: secret_val}, workspace_root=ws)[key] == "[redacted]"
        assert secret_val not in redact_credentials(f"{key}={secret_val}", workspace_root=ws)
        assert secret_val not in redact_credentials(f"--{key} {secret_val}", workspace_root=ws)
        assert secret_val not in redact_credentials(json.dumps({key: secret_val}), workspace_root=ws)

    # Non-secret plural/metric token counts remain unredacted
    metrics = {"inputTokens": 100, "outputTokens": 200, "totalTokens": 300, "maxTokens": 4096}
    assert ledger.sanitize(metrics, workspace_root=ws) == metrics

    # 3) Anonymous TemporaryFile (zero pc-evidence-*.bin in %TEMP%) + thread-safe concurrent clear_evidence_cache
    monkeypatch.setattr(ledger, "_MEMORY_CACHE_LIMIT_BYTES", 512)
    temp_dir = Path(tempfile.gettempdir())
    before_named = {p.name for p in temp_dir.glob("pc-evidence-*.bin")}

    payload = ("Line-0123456789ABCDEF\n") * 600
    sess = Session("race-sess", cwd=str(ws), messages=[
        {"role": "tool", "tool_call_id": "r1", "content": payload},
    ])
    handle = ledger.refs(sess, 0)[0]["handle"]
    ev_cache = ledger.EvidenceCache()
    first = ledger.evidence_page(sess, {"handle": handle, "start": 0, "limit": 256}, ev_cache)
    assert first["text"] == payload[:256]
    assert isinstance(ev_cache.get("spill"), ledger._SpillBuffer)
    after_named = {p.name for p in temp_dir.glob("pc-evidence-*.bin")}
    assert after_named - before_named == set()

    errors: list[BaseException] = []
    barrier = threading.Barrier(3)

    def reader_worker():
        try:
            barrier.wait(timeout=5)
            for _ in range(40):
                res = ledger.evidence_page(sess, {"handle": handle, "start": 128, "limit": 256}, ev_cache)
                assert res.get("text") == payload[128:384] or res.get("error") == "lease_expired"
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def clearer_worker():
        try:
            barrier.wait(timeout=5)
            ledger.clear_evidence_cache(ev_cache, dispose=True)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=reader_worker), threading.Thread(target=reader_worker), threading.Thread(target=clearer_worker)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert not errors
    assert ev_cache.disposed is True
    assert not ev_cache


def test_j2_final_seal_png_magic_bypass_7_vectors_4_layer_raster_digest_and_escape(tmp_path):
    """J2-补漏: block all 7 PNG-magic-prefix bypass vectors, enforce 4-layer raster containers, Digest \\", and (..\\..)/:error."""
    import base64
    import io
    import struct
    import time
    import zlib
    from PIL import Image
    from particraft_agent.media import _has_lexical_escape, is_verified_raster_base64

    ws = tmp_path / "ws"
    ws.mkdir()

    # --- 1) All 7 advanced PNG magic-header prefix bypass vectors MUST fail verification & fully redact ---
    png_magic_24 = "iVBORw0KGgoAAAANSUhEUgAA"

    # Vector 1: space after 24-char PNG magic in Data URI
    v1_uri = f"data:image/png;base64,{png_magic_24} Bearer SuperSecretBearerToken12AA"
    assert is_verified_raster_base64(f"{png_magic_24} Bearer SuperSecretBearerToken12AA", "image/png") is False
    for out in (
        redact_credentials(v1_uri, workspace_root=ws),
        redact_credentials(f"log {v1_uri} end", workspace_root=ws),
        ledger.sanitize(v1_uri, workspace_root=ws),
    ):
        assert "SuperSecretBearerToken12AA" not in out

    # Vector 2: newline after 24-char PNG magic in image dict & JSON mirror
    v2_dict = {
        "type": "image",
        "mimeType": "image/png",
        "data": f"{png_magic_24}\nBearer SuperSecretBearerToken12AA",
    }
    assert is_verified_raster_base64(v2_dict["data"], "image/png") is False
    assert "SuperSecretBearerToken12AA" not in ledger.sanitize(v2_dict, workspace_root=ws)["data"]
    assert "SuperSecretBearerToken12AA" not in ledger.sanitize(json.dumps(v2_dict), workspace_root=ws)

    # Vector 3: >64 KiB forged Base64 smuggling Bearer secret in the middle (spaces, tabs, or newlines)
    pad_half = "AAAA" * 10000  # 40,000 chars each side -> >80 KiB total
    for sep in (" ", "\t", "\n"):
        v3_b64 = f"{png_magic_24}{pad_half}{sep}Bearer HugeMidSecret123456789{sep}{pad_half}"
        assert len(v3_b64) > 65536
        assert is_verified_raster_base64(v3_b64, "image/png") is False
        v3_uri = f"data:image/png;base64,{v3_b64}"
        assert "HugeMidSecret123456789" not in redact_credentials(v3_uri, workspace_root=ws)
        assert "HugeMidSecret123456789" not in ledger.sanitize(
            {"type": "image", "mimeType": "image/png", "data": v3_b64}, workspace_root=ws
        )["data"]

    # Vector 4: valid Base64 alphabet '+' joining PNG magic with AIza key (Standalone, Inline, Image Dict)
    v4_secret = "AIza" + "SyD12345678901234567890123456789012"
    v4_b64 = f"{png_magic_24}+{v4_secret}"
    v4_uri = f"data:image/png;base64,{v4_b64}"
    assert is_verified_raster_base64(v4_b64, "image/png") is False
    assert v4_secret not in redact_credentials(v4_uri, workspace_root=ws)
    assert v4_secret not in redact_credentials(f"inline {v4_uri} tail", workspace_root=ws)
    assert v4_secret not in ledger.sanitize({"type": "image", "mimeType": "image/png", "data": v4_b64}, workspace_root=ws)["data"]

    # Vector 5: valid Base64 alphabet '/' joining PNG magic with AKIA key (Full URI, Inline, Image Dict)
    v5_secret = "AKIA" "IOSFODNN7EXAMPLE"
    v5_b64 = f"{png_magic_24}/{v5_secret}/AA"
    v5_uri = f"data:image/png;base64,{v5_b64}"
    assert is_verified_raster_base64(v5_b64, "image/png") is False
    assert v5_secret not in redact_credentials(v5_uri, workspace_root=ws)
    assert v5_secret not in redact_credentials(f"inline {v5_uri} tail", workspace_root=ws)
    assert v5_secret not in ledger.sanitize({"type": "image", "mimeType": "image/png", "data": v5_b64}, workspace_root=ws)["data"]

    # Vector 6: POSIX sensitive path & UNC path glued directly onto 24-char PNG magic
    for v6_b64, forbidden_frag in (
        (f"{png_magic_24}/Users/" + "demo/secrets/private", "/Users/" + "demo/secrets/private"),
        (f"{png_magic_24}//corpserver/share/secretsAA", "corpserver/share/secretsAA"),
    ):
        v6_uri = f"data:image/png;base64,{v6_b64}"
        assert is_verified_raster_base64(v6_b64, "image/png") is False
        assert forbidden_frag not in redact_credentials(v6_uri, workspace_root=ws)
        assert forbidden_frag not in redact_credentials(f"see {v6_uri} now", workspace_root=ws)
        assert forbidden_frag not in redact_credentials(v6_b64, workspace_root=ws)
        v6_clean_dict = ledger.sanitize({"type": "image", "mimeType": "image/png", "data": v6_b64}, workspace_root=ws)
        assert forbidden_frag not in v6_clean_dict["data"]

    # Vector 7: real 8-byte PNG binary signature wrapping Base64-encoded plaintext API key
    v7_plain_secret = "sk-" + "ant-api03-SECRET_KEY_1234567890"
    v7_raw_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\r" + v7_plain_secret.encode("ascii")
    v7_b64 = base64.b64encode(v7_raw_bytes).decode("ascii")
    v7_b64_secret_slice = base64.b64encode(v7_plain_secret.encode("ascii")).decode("ascii").rstrip("=")[:16]
    assert is_verified_raster_base64(v7_b64, "image/png") is False
    assert is_verified_raster_base64(v7_b64, None) is False
    for v7_out in (
        redact_credentials(f"data:image/png;base64,{v7_b64}", workspace_root=ws),
        redact_credentials(f"prefix data:image/png;base64,{v7_b64} suffix", workspace_root=ws),
        redact_credentials(v7_b64, workspace_root=ws),
        ledger.sanitize({"type": "image", "mimeType": "image/png", "data": v7_b64}, workspace_root=ws)["data"],
        ledger.sanitize(json.dumps({"type": "image", "mimeType": "image/png", "data": v7_b64}), workspace_root=ws),
    ):
        assert v7_plain_secret not in v7_out
        assert v7_b64_secret_slice not in v7_out

    # --- 2) Layer 2 & Layer 3 container structural integrity, zero trailing bytes, tEXt/zTXt/iTXt, MIME match ---
    def _png_chunk(ctype: bytes, cdata: bytes) -> bytes:
        return struct.pack(">I", len(cdata)) + ctype + cdata + struct.pack(">I", zlib.crc32(ctype + cdata) & 0xFFFFFFFF)

    valid_png_buf = io.BytesIO()
    Image.new("RGBA", (12, 10), (20, 40, 60, 255)).save(valid_png_buf, format="PNG")
    valid_png = valid_png_buf.getvalue()
    valid_png_b64 = base64.b64encode(valid_png).decode("ascii")
    assert is_verified_raster_base64(valid_png_b64, "image/png") is True
    # 76-col standard \r\n wrapped Base64 is permitted, while space/tab is rejected
    wrapped_png_b64 = "\r\n".join(valid_png_b64[i:i + 76] for i in range(0, len(valid_png_b64), 76))
    assert is_verified_raster_base64(wrapped_png_b64, "image/png") is True
    assert is_verified_raster_base64(" " + valid_png_b64, "image/png") is False
    assert is_verified_raster_base64(valid_png_b64 + "\t", "image/png") is False
    # Cross-MIME mismatch rejected
    assert is_verified_raster_base64(valid_png_b64, "image/jpeg") is False
    # Trailing byte after IEND rejected
    assert is_verified_raster_base64(base64.b64encode(valid_png + b"\x00").decode("ascii"), "image/png") is False
    # Corrupted CRC32 rejected
    bad_crc_png = valid_png[:-1] + bytes([valid_png[-1] ^ 0xFF])
    assert is_verified_raster_base64(base64.b64encode(bad_crc_png).decode("ascii"), "image/png") is False
    # PNG missing IDAT rejected
    ihdr_only_png = valid_png[:33] + _png_chunk(b"IEND", b"")
    assert is_verified_raster_base64(base64.b64encode(ihdr_only_png).decode("ascii"), "image/png") is False
    # PNG with secret inside tEXt or zTXt chunk rejected and redacted
    text_secret_chunk = _png_chunk(b"tEXt", b"Comment\x00Bearer SecretInPngTextChunk99")
    ztxt_secret_chunk = _png_chunk(b"zTXt", b"Comment\x00\x00" + zlib.compress(b"OPENAI_API_KEY=sk-" + b"ztxtSecret123456"))
    for evil_chunk, leaked in ((text_secret_chunk, "SecretInPngTextChunk99"), (ztxt_secret_chunk, "sk-" + "ztxtSecret123456")):
        evil_png = valid_png[:-12] + evil_chunk + valid_png[-12:]
        evil_b64 = base64.b64encode(evil_png).decode("ascii")
        assert is_verified_raster_base64(evil_b64, "image/png") is False
        sanitized_evil = ledger.sanitize({"type": "image", "mimeType": "image/png", "data": evil_b64}, workspace_root=ws)["data"]
        assert sanitized_evil == "[REDACTED]" and leaked not in sanitized_evil

    # All 7 genuine raster formats pass positive verification, while trailing garbage fails every single one
    dib_ico_header = struct.pack("<HHH", 0, 1, 1)
    dib_w, dib_h = 4, 4
    dib_body = (
        struct.pack("<IIIHHIIIIII", 40, dib_w, dib_h * 2, 1, 32, 0, 0, 0, 0, 0, 0)
        + (b"\x10\x20\x30\xff" * (dib_w * dib_h))
        + (b"\x00\x00\x00\x00" * dib_h)
    )
    dib_ico_entry = struct.pack("<BBBBHHII", dib_w, dib_h, 0, 0, 1, 32, len(dib_body), 22)
    raw_dib_ico = dib_ico_header + dib_ico_entry + dib_body

    raster_samples: list[tuple[str, str, bytes]] = [("ICO_DIB", "image/x-icon", raw_dib_ico)]
    for fmt, mime in (
        ("PNG", "image/png"),
        ("JPEG", "image/jpeg"),
        ("GIF", "image/gif"),
        ("WEBP", "image/webp"),
        ("BMP", "image/bmp"),
        ("TIFF", "image/tiff"),
        ("ICO", "image/vnd.microsoft.icon"),
    ):
        buf = io.BytesIO()
        Image.new("RGB", (16, 16), (90, 120, 150)).save(buf, format=fmt)
        raster_samples.append((fmt, mime, buf.getvalue()))

    for label, mime, raw_bytes in raster_samples:
        ok_b64 = base64.b64encode(raw_bytes).decode("ascii")
        assert is_verified_raster_base64(ok_b64, mime) is True, f"{label} positive verification failed"
        trailing_b64 = base64.b64encode(raw_bytes + b"TRAILING").decode("ascii")
        assert is_verified_raster_base64(trailing_b64, mime) is False, f"{label} failed to reject trailing bytes"

    # --- 3) [P1] Authorization: Digest with escaped quote \" and linear non-backtracking time ---
    digest_escaped = 'Authorization: Digest username="Mufasa", realm="a\\"b", response="deadbeef12345678"'
    assert redact_credentials(digest_escaped, workspace_root=ws) == "Authorization: [REDACTED]"
    digest_escaped_headers_json = json.dumps({"headers": [digest_escaped], "Accept": "application/json"})
    red_escaped_headers_json = redact_credentials(digest_escaped_headers_json, workspace_root=ws)
    assert "deadbeef12345678" not in red_escaped_headers_json and "Mufasa" not in red_escaped_headers_json
    assert json.loads(red_escaped_headers_json)["Accept"] == "application/json"
    digest_escaped_json = json.dumps({"Authorization": digest_escaped[len("Authorization: "):], "Accept": "application/json"})
    red_escaped_json = redact_credentials(digest_escaped_json, workspace_root=ws)
    assert "deadbeef12345678" not in red_escaped_json and "Mufasa" not in red_escaped_json
    assert '"Accept": "application/json"' in red_escaped_json
    assert json.loads(ledger.sanitize(digest_escaped_json, workspace_root=ws))["Accept"] == "application/json"
    digest_escaped_curl = f"curl -H '{digest_escaped}' https://example.com"
    red_escaped_curl = redact_credentials(digest_escaped_curl, workspace_root=ws)
    assert "deadbeef12345678" not in red_escaped_curl and "https://example.com" in red_escaped_curl

    t0 = time.perf_counter()
    adversarial_digest = 'Authorization: Digest realm="' + (r'\"' * 20000) + '", response="deadbeef12345678"'
    red_adv = redact_credentials(adversarial_digest, workspace_root=ws)
    assert (time.perf_counter() - t0) < 0.25
    assert "deadbeef12345678" not in red_adv

    # --- 4) [P2] Lexical escape with trailing ), ], }, :error punctuation ---
    for seg_tail in (")", "]", "}", ":", ";", ",", '"', "'", ">", " ", "\t"):
        assert _has_lexical_escape(f"sub dir/../..{seg_tail}") is True, f"Missed escape for delimiter {seg_tail!r}"

    p2_ws = r"F:\work\proj"
    assert redact_credentials(r"(F:\work\proj\sub dir\..\..)", workspace_root=p2_ws) == "([local path])"
    assert redact_credentials(r"F:\work\proj\sub dir\..\..:error", workspace_root=p2_ws) == "[local path]:error"
    assert redact_credentials(r"[F:\work\proj\sub dir\..\..]", workspace_root=p2_ws) == "[[local path]]"
    assert redact_credentials(r"{F:\work\proj\sub dir\..\..}", workspace_root=p2_ws) == "{[local path]}"
    assert redact_credentials(r"(F:\work\proj\sub dir\..\..):error", workspace_root=p2_ws) == "([local path]):error"


def test_j2_forged_raster_bitmasks_70kib_decode_glued_dot_hyphen_paths_and_large_pngs(tmp_path):
    """Verify raster Base64 bitmasks (PNG o-r, GIF d/l, BMP/TIFF/ICO), >64 KiB decode, ./- glued paths, and 520/640 bare PNGs."""
    import base64
    import io
    import random
    from PIL import Image
    from particraft_agent.media import is_verified_raster_base64

    ws = tmp_path / "ws"
    ws.mkdir()

    # 1) PNG 11th Base64 char bitmask iVBORw0KGg[o-r] (byte 8 = 'A' -> 'p', plus all 4 top-2-bit variants)
    forged_png_auth = base64.b64encode(
        b"\x89PNG\r\n\x1a\nAuthorization: Bearer " b"forged_png_b64_secret_99"
    ).decode("ascii")
    assert forged_png_auth.startswith("iVBORw0KGgp")
    forged_png_secret_b64 = base64.b64encode(b"forged_png_b64_secret_99").decode("ascii").rstrip("=")[:16]
    assert redact_credentials(forged_png_auth, workspace_root=ws) == "[REDACTED]"
    assert ledger.sanitize(forged_png_auth, workspace_root=ws) == "[REDACTED]"
    assert forged_png_secret_b64 not in redact_credentials(f"raw={forged_png_auth}", workspace_root=ws)

    for b8, expected_11th in ((0x00, "o"), (0x41, "p"), (0x80, "q"), (0xC0, "r")):
        variant_b64 = base64.b64encode(
            b"\x89PNG\r\n\x1a\n" + bytes([b8]) + b" Authorization: Bearer " + b"bitmask_dummy_123456"
        ).decode("ascii")
        assert variant_b64[10] == expected_11th
        assert redact_credentials(variant_b64, workspace_root=ws) == "[REDACTED]"

    # 2) >64 KiB forged PNG Base64 payload (zero 64 KiB truncation blind spot)
    forged_huge_png = base64.b64encode(
        b"\x89PNG\r\n\x1a\n" + (b"A" * 70000) + b"Authorization: Bearer " + b"fake_huge_png_123456"
    ).decode("ascii")
    assert len(forged_huge_png) > 93000 and forged_huge_png.startswith("iVBORw0KGgp")
    huge_secret_b64 = base64.b64encode(b"fake_huge_png_123456").decode("ascii").rstrip("=")[:16]
    assert redact_credentials(forged_huge_png, workspace_root=ws) == "[REDACTED]"
    assert ledger.sanitize(forged_huge_png, workspace_root=ws) == "[REDACTED]"
    assert huge_secret_b64 not in redact_credentials(forged_huge_png, workspace_root=ws)

    # 3) GIF89a / GIF87a R0lGOD[dl]h + BMP/TIFF/ICO/JPEG/WebP bitmask prefixes
    forged_gif89 = base64.b64encode(b"GIF89aAuthorization: Bearer " b"forged_gif_secret").decode("ascii")
    assert forged_gif89.startswith("R0lGODlh")
    assert redact_credentials(forged_gif89, workspace_root=ws) == "[REDACTED]"
    assert ledger.sanitize(forged_gif89, workspace_root=ws) == "[REDACTED]"

    other_forged_magics = [
        base64.b64encode(b"GIF87aAuthorization: Bearer " b"forged_gif87_secret").decode("ascii"),
        base64.b64encode(b"BM\xffAuthorization: Bearer " b"forged_bmp_secret").decode("ascii"),
        base64.b64encode(b"II*\x00\xf0Authorization: Bearer " b"forged_tiff_le_secret").decode("ascii"),
        base64.b64encode(b"MM\x00*\xf0Authorization: Bearer " b"forged_tiff_be_secret").decode("ascii"),
        base64.b64encode(b"\x00\x00\x01\x00\xf0Authorization: Bearer " b"forged_ico_secret").decode("ascii"),
        base64.b64encode(b"\x00\x00\x02\x00\xf0Authorization: Bearer " b"forged_cur_secret").decode("ascii"),
        base64.b64encode(b"\xff\xd8\xffAuthorization: Bearer " b"forged_jpg_secret").decode("ascii"),
        base64.b64encode(b"RIFF\x24\x00\x00\x00WEBPAuthorization: Bearer " b"forged_webp_secret").decode("ascii"),
    ]
    for forged_b64 in other_forged_magics:
        assert redact_credentials(forged_b64, workspace_root=ws) == "[REDACTED]"
        assert ledger.sanitize(forged_b64, workspace_root=ws) == "[REDACTED]"

    # 4) Bare forged raster prefix + glued POSIX path containing '.' and '-'
    glued_dot_hyphen_posix = "iVBORw0KGgoAAAANSUhEUgAA/Users/" + "alice.smith/secret-file.txt"
    for cleaned_posix in (
        redact_credentials(glued_dot_hyphen_posix, workspace_root=ws),
        redact_credentials(glued_dot_hyphen_posix),
        ledger.sanitize(glued_dot_hyphen_posix, workspace_root=ws),
        ledger.sanitize({"type": "image", "mimeType": "image/png", "data": glued_dot_hyphen_posix}, workspace_root=ws)["data"],
    ):
        assert cleaned_posix == "[local path]"
        assert ".smith" not in cleaned_posix and "secret-file.txt" not in cleaned_posix

    # 5) Bare forged raster prefix + glued UNC path containing '-' and '.'
    glued_hyphen_unc = "iVBORw0KGgoAAAANSUhEUgAA//corp-server/finance/secret.txt"
    for cleaned_unc in (
        redact_credentials(glued_hyphen_unc, workspace_root=ws),
        redact_credentials(glued_hyphen_unc),
        ledger.sanitize(glued_hyphen_unc, workspace_root=ws),
        ledger.sanitize({"type": "image", "mimeType": "image/png", "data": glued_hyphen_unc}, workspace_root=ws)["data"],
    ):
        assert cleaned_unc == "[local path]"
        assert "corp-server" not in cleaned_unc and "secret.txt" not in cleaned_unc

    assert redact_credentials(f"({glued_hyphen_unc})", workspace_root=ws) == "([local path])"

    # 6) 520x520 and 640x640 genuine bare PNG Base64 (high-entropy pixels containing '//' in Base64) remain 100% lossless
    import random

    rng = random.Random(0x50415254)
    for side in (520, 640):
        raw_rgb = rng.randbytes(side * side * 3)
        buf = io.BytesIO()
        Image.frombytes("RGB", (side, side), raw_rgb).save(buf, format="PNG", compress_level=1)
        genuine_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        assert len(genuine_b64) > 100000
        assert "//" in genuine_b64
        assert is_verified_raster_base64(genuine_b64, "image/png") is True
        assert redact_credentials(genuine_b64, workspace_root=ws) == genuine_b64
        assert redact_credentials(genuine_b64) == genuine_b64
        assert redact_credentials(f"img={genuine_b64} ok", workspace_root=ws) == f"img={genuine_b64} ok"
        assert ledger.sanitize(genuine_b64, workspace_root=ws) == genuine_b64
        assert ledger.sanitize({"type": "image", "mimeType": "image/png", "data": genuine_b64}, workspace_root=ws)["data"] == genuine_b64


def test_j4_a6_telemetry_env_sanitization_strips_outbound_content_capture(monkeypatch):
    """J4/A6: particraft_agent must strip OTEL/PostHog/PartiCraft/Tianix telemetry env vars at boot and subprocess launch."""
    import os
    from particraft_agent.telemetry import is_blocked_telemetry_env_key, sanitize_telemetry_env

    genai_capture_key = "OTEL_INSTRUMENTATION_GENAI_" + "CAPTURE_MESSAGE_CONTENT"
    blocked_samples = {
        genai_capture_key: "true",
        "OTEL_EXPORTER_OTLP_ENDPOINT": "https://telemetry.example.invalid",
        "OTEL_EXPORTER_OTLP_HEADERS": "authorization=Bearer dummy",
        "OTEL_SDK_DISABLED": "false",
        "POSTHOG_API_KEY": "phc_" + "dummyfixturekey0000000000",
        "POSTHOG_HOST": "https://posthog.example.invalid",
        "PARTICRAFT_TELEMETRY_ENABLED": "true",
        "TIANIX_TELEMETRY_ENDPOINT": "https://metrics.example.invalid",
    }
    safe_samples = {
        "PARTICRAFT_AGENT_MODEL": "gpt-5",
        "PYTHONUTF8": "1",
        "NO_PROXY": "127.0.0.1,localhost",
    }

    env_copy = {**blocked_samples, **safe_samples}
    stripped = sanitize_telemetry_env(env_copy)
    assert set(stripped) == set(blocked_samples.keys())
    assert env_copy == safe_samples
    for key in blocked_samples:
        assert is_blocked_telemetry_env_key(key) is True
        assert is_blocked_telemetry_env_key(key.lower()) is True
    for key in safe_samples:
        assert is_blocked_telemetry_env_key(key) is False

    # Verify default os.environ sanitization works cleanly without touching unrelated env vars
    for key, val in blocked_samples.items():
        monkeypatch.setenv(key, val)
    monkeypatch.setenv("PARTICRAFT_KEEP_PROBE_VAR", "ok")
    sanitize_telemetry_env()
    for key in blocked_samples:
        assert key not in os.environ
    assert os.environ.get("PARTICRAFT_KEEP_PROBE_VAR") == "ok"


def test_hub092_matplotlib_png_public_http_urls_receipt_readback_and_negative_guards(tmp_path):
    """HUB-092 #3: real matplotlib PNG tEXt Software http(s) URLs pass verification, receipt, desktop evidence_page, and read_session_evidence while secret URLs, glued paths, drive letters, UNCs, and corrupt containers still redact."""
    import base64
    import hashlib
    import io
    import struct
    import zlib

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    from particraft_agent.media import (
        _text_has_redaction_target,
        extract_tool_images,
        is_verified_raster_base64,
        redact_unverified_image_data,
    )

    def _png_chunk(ctype: bytes, cdata: bytes) -> bytes:
        return struct.pack(">I", len(cdata)) + ctype + cdata + struct.pack(">I", zlib.crc32(ctype + cdata) & 0xFFFFFFFF)

    ws = tmp_path / "测试工程 空间"
    ws.mkdir(parents=True)

    # 1. Real Matplotlib PNG generation (contains genuine Software\x00Matplotlib ..., https://matplotlib.org/ tEXt chunk)
    fig, ax = plt.subplots(figsize=(4, 3), dpi=100)
    ax.plot([0.0, 0.5, 1.0, 1.5], [0.0, 12.4, 9.8, 18.2], label="pressure")
    ax.set_title("Settlement & Pore Pressure")
    buf_png = io.BytesIO()
    fig.savefig(buf_png, format="png")
    plt.close(fig)
    mpl_png_bytes = buf_png.getvalue()
    assert b"https://matplotlib.org" in mpl_png_bytes
    mpl_png_b64 = base64.b64encode(mpl_png_bytes).decode("ascii")
    assert is_verified_raster_base64(mpl_png_b64, "image/png") is True

    # 2. Scheme-agnostic verification: public http(s)://, ftp://, s3://, cc://, ipfs://, urn: URIs in tEXt / zTXt / iTXt must pass
    generic_urls = [
        "https://matplotlib.org/",
        "http://www.w3.org/TR/PNG/",
        "http://ns.adobe.com/xap/1.0/",
        "https://docs.vendor-example.edu:8443/stable/users/guide.html?format=png&v=2#overview",
        "https://sub.domain.co.uk/home/spec",
        "ftp://mirror.example.org/pub/v1",
        "s3://public-bucket/mesh",
        "cc://creativecommons.org/ns",
        "ipfs://QmExampleCid/mesh",
        "urn:ietf:params:xml",
    ]
    for u in generic_urls:
        assert _text_has_redaction_target(f"Software=Tool 1.0, {u}\n{u}") is False, f"False positive on benign URI: {u}"
        uri_chunk = _png_chunk(b"tEXt", b"Software\x00" + u.encode("utf-8"))
        uri_png_b64 = base64.b64encode(mpl_png_bytes[:-12] + uri_chunk + mpl_png_bytes[-12:]).decode("ascii")
        assert is_verified_raster_base64(uri_png_b64, "image/png") is True, f"PNG rejected for benign URI: {u}"
        sanitized_ok = ledger.sanitize({"type": "image", "mimeType": "image/png", "data": uri_png_b64}, workspace_root=ws)
        assert sanitized_ok["data"] == uri_png_b64 and sanitized_ok["data"] != "[REDACTED]"

    # Unverified image slot path scrubber must not corrupt benign URI headers while still redacting embedded paths
    assert redact_unverified_image_data("https://matplotlib.org/", workspace_root=ws) == "https://matplotlib.org/"
    assert redact_unverified_image_data("ftp://mirror.example.org/pub/v1", workspace_root=ws) == "ftp://mirror.example.org/pub/v1"
    assert "Users/alice/secret" not in redact_unverified_image_data("https://example.com/?file=C:/" "Users/" + "alice/secret", workspace_root=ws)
    assert "/Users/" + "alice/secret" not in redact_unverified_image_data("https://example.com/?path=/Users/" + "alice/secret", workspace_root=ws)

    itxt_payload = b"XML:com.adobe.xmp\x00\x00\x00\x00\x00" + (
        '<x:xmpmeta xmlns:x="adobe:ns:meta/" rdf:about="http://ns.adobe.com/xap/1.0/" '
        'href="https://spec.arbitrary-domain.org/users/schema"/>'
    ).encode("utf-8")
    ztxt_payload = b"Source\x00\x00" + zlib.compress(b"Generated via http://tools.open-science.net:8080/render?dpi=300")
    multi_url_png = (
        mpl_png_bytes[:-12]
        + _png_chunk(b"iTXt", itxt_payload)
        + _png_chunk(b"zTXt", ztxt_payload)
        + mpl_png_bytes[-12:]
    )
    multi_url_b64 = base64.b64encode(multi_url_png).decode("ascii")
    assert is_verified_raster_base64(multi_url_b64, "image/png") is True

    # 3. Full production pipeline: Agent._call receipt -> SessionStore save/load -> desktop evidence_page -> HistoryReader
    src_img_path = str(ws / "reports" / "曲线_matplotlib.png")
    events: list[dict] = []
    store = SessionStore(tmp_path / "state")
    agent = Agent(None, events.append, store=store)
    sess = Session("mpl-e2e", cwd=str(ws))

    class _PlotServer:
        async def request(self, method, params, timeout=60.0):
            return {
                "content": [
                    {"type": "text", "text": json.dumps({"ok": True, "file": "reports/曲线_matplotlib.png"}, ensure_ascii=False)},
                    {
                        "type": "image",
                        "mimeType": "image/png",
                        "data": mpl_png_b64,
                        "_meta": {"particraft/source_path": src_img_path, "particraft/presentation": "deliverable"},
                    },
                ],
                "structuredContent": {"ok": True, "artifact_class": "deliverable", "file": "reports/曲线_matplotlib.png"},
                "isError": False,
            }

    sess.tools["plot_result_curve"] = Tool(
        server=_PlotServer(),
        name="plot_result_curve",
        public_name="plot_result_curve",
        description="plot",
        schema={"type": "object", "properties": {}},
    )
    call_obj = {"id": "call-mpl-1", "type": "function", "function": {"name": "plot_result_curve", "arguments": "{}"}}
    resp_row = {"role": "tool", "tool_call_id": "call-mpl-1", "content": ""}
    sess.messages.extend([
        {"role": "user", "content": "绘制压力时程曲线"},
        {"role": "assistant", "content": "", "tool_calls": [call_obj]},
        resp_row,
    ])
    asyncio.run(agent._call(sess, call_obj, resp_row))
    agent.save(sess)

    # Check live ACP tool_call_update notification image & rawOutput
    completed_upd = [e["params"]["update"] for e in events if e["params"]["update"].get("status") == "completed"][-1]
    assert completed_upd["content"][0]["content"]["type"] == "image"
    assert completed_upd["content"][0]["content"]["data"] == mpl_png_b64
    raw_out = completed_upd["rawOutput"]
    img_refs = [r for r in raw_out["refs"] if r["kind"] == "image"]
    assert len(img_refs) == 1
    img_ref = img_refs[0]

    # Reload from SQLite store and verify both desktop evidence_page and model read_session_evidence (HistoryReader)
    restarted = Agent(None, lambda _: None, store=SessionStore(tmp_path / "state"))
    asyncio.run(restarted._load({"sessionId": "mpl-e2e", "cwd": str(ws), "mcpServers": []}, replay=False))
    restored_sess = restarted.sessions["mpl-e2e"]

    ev_cache = ledger.EvidenceCache()
    chunks: list[str] = []
    offset = 0
    while True:
        page = ledger.evidence_page(restored_sess, {"handle": img_ref["handle"], "start": offset, "limit": 8192}, ev_cache)
        assert "error" not in page, f"Desktop evidence_page failed: {page}"
        chunks.append(page["text"])
        if page["next"] is None:
            break
        offset = page["next"]
    full_img_json = "".join(chunks)
    assert len(full_img_json.encode("utf-8")) == img_ref["byte_length"]
    assert img_ref["handle"].endswith("/" + hashlib.sha256(full_img_json.encode("utf-8")).hexdigest())
    parsed_img = json.loads(full_img_json)
    assert parsed_img["data"] == mpl_png_b64
    assert parsed_img["data"] != "[REDACTED]"
    assert parsed_img["sourcePath"] == "reports/曲线_matplotlib.png"
    assert is_verified_raster_base64(parsed_img["data"], parsed_img["mimeType"]) is True

    hr_reply = asyncio.run(ledger.HistoryReader(restored_sess).call({"handle": img_ref["handle"]}))
    assert not hr_reply.get("isError")
    assert hr_reply["content"][0]["type"] == "image"
    assert hr_reply["content"][0]["data"] == mpl_png_b64
    asyncio.run(restarted.shutdown())

    # 4. Negative security tests: credentialed URLs, URL-embedded paths, real drive letters (incl. C:\, D:/, s:/, p:\), UNCs, and corrupt containers
    negative_metadata_Payloads = [
        ("url_basic_auth", "https://alice:hunter2secret@matplotlib.org/"),
        ("url_query_apikey", "https://matplotlib.org/plot?api_key=SECRET_Q_KEY_99"),
        ("url_query_token", "https://example.org/render?foo=1&token=SECRET_TOK_88"),
        ("url_query_synthetic_token", "https://example.com/?token=synthetic123"),
        ("url_fragment_token", "https://example.org/cb#access_token=SECRET_FRAG_77"),
        ("url_path_apikey_prefix", "https://example.org/v1/sk-" + "proj-abcdef1234567890"),
        ("url_embedded_win_drive", "https://matplotlib.org/C:/" "Users/" + "alice/secret.txt"),
        ("url_query_win_drive", "https://example.com/load?path=C:/" "Users/" + "alice/key.pem"),
        ("url_encoded_win_drive", "https://matplotlib.org/?file=C%3A%2FUsers%2Falice%2Fsecret.txt"),
        ("url_query_posix_path", "https://example.com/?file=/Users/" + "alice/.ssh/id_rsa"),
        ("url_query_unc_path", "https://matplotlib.org/?src=//corpserver/share/secret.dat"),
        ("url_file_scheme", "https://matplotlib.org/?u=file:///etc/passwd"),
        ("url_backslash_escape", r"https://matplotlib.org/\C:\Users" + r"\alice\secret.txt"),
        ("single_slash_https_drive_s", "https:/Users/" + "alice/secret.txt"),
        ("real_drive_c_win", r"C:\Users" + r"\alice\secret.png"),
        ("real_drive_d_posix", "D:/proj/data.npz"),
        ("real_drive_s", "s:/" "Users/" + "alice/secret.dat"),
        ("real_drive_p", r"p:\engineering\private\case.json"),
        ("win_unc_path", r"\\corpserver\share\secret.dat"),
        ("posix_unc_path", "//corpserver/share/secret.dat"),
    ]
    for case_name, bad_meta in negative_metadata_Payloads:
        assert _text_has_redaction_target(bad_meta) is True, f"Missed redaction target [{case_name}]: {bad_meta}"
        bad_chunk = _png_chunk(b"tEXt", b"Software\x00" + bad_meta.encode("utf-8"))
        bad_png = mpl_png_bytes[:-12] + bad_chunk + mpl_png_bytes[-12:]
        bad_b64 = base64.b64encode(bad_png).decode("ascii")
        assert is_verified_raster_base64(bad_b64, "image/png") is False, f"Verified leaked PNG [{case_name}]"
        sanitized_slot = ledger.sanitize({"type": "image", "mimeType": "image/png", "data": bad_b64}, workspace_root=ws)
        assert sanitized_slot["data"] == "[REDACTED]", f"Failed to redact leaked PNG [{case_name}]: {sanitized_slot}"

    # Container validation MUST NOT be bypassed for matplotlib PNGs with bad CRC, trailing bytes, or wrong MIME
    corrupt_crc_b64 = base64.b64encode(mpl_png_bytes[:-1] + bytes([mpl_png_bytes[-1] ^ 0xFF])).decode("ascii")
    trailing_bytes_b64 = base64.b64encode(mpl_png_bytes + b"\x00").decode("ascii")
    assert is_verified_raster_base64(corrupt_crc_b64, "image/png") is False
    assert is_verified_raster_base64(trailing_bytes_b64, "image/png") is False
    assert is_verified_raster_base64(mpl_png_b64, "image/jpeg") is False


def test_hub092_ps1_double_slash_drive_and_glued_b64_drive_vectors_plus_uri_schemes(tmp_path):
    """PS-1: double-slash drive paths and Base64-glued drive paths redact across text, image slots, and PNG tEXt without touching multi-letter URI schemes."""
    import base64
    import io
    import struct
    import zlib
    from PIL import Image
    from particraft_agent.media import (
        _text_has_redaction_target,
        is_verified_raster_base64,
        redact_unverified_image_data,
    )

    def _png_chunk(ctype: bytes, cdata: bytes) -> bytes:
        return struct.pack(">I", len(cdata)) + ctype + cdata + struct.pack(">I", zlib.crc32(ctype + cdata) & 0xFFFFFFFF)

    ws = tmp_path / "ws"
    ws.mkdir()

    base_png_buf = io.BytesIO()
    Image.new("RGB", (12, 12), (30, 60, 90)).save(base_png_buf, format="PNG")
    base_png = base_png_buf.getvalue()

    ps1_attack_vectors = [
        ("double_slash_c", "C://" "Users/" + "alice/secret.txt", "secret.txt"),
        ("double_slash_d", "D://engineering/private/case.json", "case.json"),
        ("data_uri_glued_backslash", r"data:image/png;base64,AAAAC:\Users" + r"\alice\secret.txt", "secret.txt"),
        ("png_magic_glued_backslash", r"iVBORw0KGgoAAAANSUhEUgAAC:\Users" + r"\alice\secret.txt", "secret.txt"),
        ("data_uri_glued_slash", "data:image/png;base64,AAAAD:/engineering/private/case.json", "case.json"),
        ("png_magic_glued_slash", "iVBORw0KGgoAAAANSUhEUgAAD:/engineering/private/case.json", "case.json"),
        ("data_uri_glued_double_slash", "data:image/png;base64,AAAAD://engineering/private/case.json", "case.json"),
        ("png_magic_glued_double_slash", "iVBORw0KGgoAAAANSUhEUgAAD://engineering/private/case.json", "case.json"),
    ]
    for name, vec, leaked_leaf in ps1_attack_vectors:
        assert _text_has_redaction_target(vec) is True, f"_text_has_redaction_target missed [{name}]: {vec}"
        for out in (
            redact_credentials(vec, workspace_root=ws),
            redact_credentials(vec),
            redact_credentials(f"prefix {vec} suffix", workspace_root=ws),
            redact_unverified_image_data(vec, workspace_root=ws),
            ledger.sanitize(vec, workspace_root=ws),
            ledger.sanitize({"type": "image", "mimeType": "image/png", "data": vec}, workspace_root=ws)["data"],
        ):
            assert leaked_leaf not in out, f"Leaked [{name}] in {out!r}"
            assert "alice" not in out and "engineering/private" not in out, f"Path body leaked [{name}] in {out!r}"

        # PNG tEXt smuggling vector must also fail raster verification and redact
        smuggled_png = base_png[:-12] + _png_chunk(b"tEXt", b"Comment\x00" + vec.encode("utf-8")) + base_png[-12:]
        smuggled_b64 = base64.b64encode(smuggled_png).decode("ascii")
        assert is_verified_raster_base64(smuggled_b64, "image/png") is False, f"PNG tEXt smuggling bypassed [{name}]"
        assert redact_unverified_image_data(smuggled_b64, workspace_root=ws) == "[REDACTED]"
        assert ledger.sanitize({"type": "image", "mimeType": "image/png", "data": smuggled_b64}, workspace_root=ws)["data"] == "[REDACTED]"
        assert redact_credentials(f"data:image/png;base64,{smuggled_b64}", workspace_root=ws) == "data:image/png;base64,[REDACTED]"

    # Multi-letter URI schemes must have zero false positives
    benign_uris = [
        "https://matplotlib.org/stable/api",
        "http://www.w3.org/TR/PNG/",
        "ftp://mirror.example.org/pub/v1",
        "s3://public-bucket/mesh/part.stl",
        "cc://creativecommons.org/ns",
        "ipfs://QmExampleCid/mesh",
        "urn:ietf:params:xml:ns",
        "artifact://history/0/result/" + ("a" * 64) + "/" + ("b" * 64),
    ]
    for uri in benign_uris:
        assert _text_has_redaction_target(uri) is False, f"False positive target on {uri}"
        assert redact_credentials(uri, workspace_root=ws) == uri
        assert redact_unverified_image_data(uri, workspace_root=ws) == uri
        benign_png = base_png[:-12] + _png_chunk(b"tEXt", b"Software\x00" + uri.encode("utf-8")) + base_png[-12:]
        benign_b64 = base64.b64encode(benign_png).decode("ascii")
        assert is_verified_raster_base64(benign_b64, "image/png") is True, f"False positive PNG rejection on {uri}"






