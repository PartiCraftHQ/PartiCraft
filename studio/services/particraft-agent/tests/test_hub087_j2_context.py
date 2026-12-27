"""J2 regression tests at the host / model boundary."""
import ast
import asyncio
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

from particraft_agent import agent
from particraft_agent.agent import Agent, Session
from particraft_agent.context_compiler import compile_context, definitions
from particraft_agent.state_ledger import HistoryReader, refs
from particraft_agent.store import SessionStore
from particraft_agent.telemetry import measure_request_segments


def batch(key):
    return [
        dict(role="assistant", content="proposal only", tool_calls=[
            dict(id=key, function=dict(name="compute", arguments=json.dumps({"source": "x"*4000})))]),
        dict(role="tool", tool_call_id=key, content=json.dumps(dict(
            stdout="noise"*3000, revision=3, field_corrections=["bad grid"], status="error"))),
    ]


def test_adaptive_complete_pairs_and_replay_identity():
    session = Session("demo", messages=[dict(role="user", content="deny overwrite 2.000 mm"),
                                        *batch("a"), *batch("b")])
    original = deepcopy(session.messages)
    model = SimpleNamespace(context_window=20000)
    assert compile_context(session, model, threshold=.95)[1] is session.messages[1]
    compiled = compile_context(session, model, threshold=.2)
    assert compiled[-2] is session.messages[-2] and compiled[-1]["tool_call_id"] == "b"
    assert "bad grid" in compiled[0]["content"] and "deny overwrite 2.000 mm" in compiled[0]["content"]
    assert "noise" not in compiled[0]["content"]
    assert compiled == compile_context(session, model, threshold=.2)
    usage = measure_request_segments([], [], compiled)
    assert usage["seg3_folded_bytes"] and usage["seg4_snapshot_bytes"]
    assert session.messages == original


def test_scoped_read_after_restart(tmp_path):
    async def exercise():
        session = Session("one", cwd=str(tmp_path), messages=[
            dict(role="user", content="2 mm"), *batch("first"), dict(role="user", content="correct 0.025 mm")])
        handle = refs(session, 1)[0]["handle"]
        store = SessionStore(tmp_path)
        Agent(None, lambda _: None, store=store).save(session)
        restarted = Agent(None, lambda _: None, store=SessionStore(tmp_path))
        await restarted._load(dict(sessionId=session.id, cwd=session.cwd, mcpServers=[]), replay=False)
        restored = restarted.sessions["one"]
        restored.tools["compute"] = SimpleNamespace(model_tool=lambda: {})
        assert definitions(restored, "chat") == []
        assert handle in compile_context(restored)[0]["content"]
        args = dict(handle=handle, start=-10)
        call = dict(id="read", function=dict(name=HistoryReader.name, arguments=json.dumps(args)))
        result = dict(role="tool", tool_call_id="read", content="")
        restored.messages.extend([dict(role="assistant", tool_calls=[call]), result])
        await restarted._call(restored, call, result)
        assert json.loads(result["content"])["structuredContent"]["original"] == "x"*10
        restored.messages[1]["tool_calls"][0]["function"]["arguments"] = "{}"
        assert (await HistoryReader(restored).call(args))["isError"]
        await restarted.shutdown()
    asyncio.run(exercise())


def test_no_unreviewed_completion_or_title_entrypoints():
    package = Path(agent.__file__).parent
    sites = []
    for path in package.glob("*.py"):
        tree = ast.parse(path.read_text("utf-8-sig"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "complete":
                sites.append(path.name)
            if isinstance(node, ast.AsyncFunctionDef) and node.name in {"_model_rounds", "summarize_title"}:
                assert any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                           and n.func.id == "compile_context" for n in ast.walk(node))
    # Provider setup issues only an isolated connectivity probe.
    assert sorted(sites) == ["agent.py"]*3 + ["codex_subscription.py", "providers.py"]


def test_history_filters_before_slice_and_replay(tmp_path):
    async def exercise():
        script = "force = 9.80665  # kN\n" * 500
        raw = json.dumps(dict(password="PRIVATE87", status="failed", op_id="JOB87",
            original=[{"Api_Key": "PRIVATE87"}, json.dumps({"client_secret": "PRIVATE87"})],
            stdout="9.80665 kN", script=script, mesh=[1, 2, 3]))
        rows = batch("a")
        rows[1]["content"] = raw
        session = Session("safe", cwd=str(tmp_path), messages=rows)
        assert "PRIVATE87" not in json.dumps(compile_context(session))
        handle = refs(session, 1)[0]["handle"]
        session.messages.append(dict(role="user", content="inspect"))
        Agent(None, lambda _: None, store=SessionStore(tmp_path)).save(session)
        host = Agent(None, lambda _: None, store=SessionStore(tmp_path))
        await host._load(dict(sessionId="safe", cwd=session.cwd, mcpServers=[]), replay=False)
        restored = host.sessions["safe"]
        assert restored.messages[1]["content"] == raw
        reader = HistoryReader(restored)
        async def read(**kwargs):
            if kwargs:
                reply = await reader.call(dict(handle=handle, **kwargs))
                return reply["structuredContent"]["original"]
            chunks = []
            offset = 0
            while True:
                reply = await reader.call(dict(handle=handle, start=offset))
                sc = reply["structuredContent"]
                chunks.append(sc["original"])
                if not sc.get("truncated") or sc.get("next_offset") is None:
                    break
                offset = sc["next_offset"]
            return "".join(chunks)
        safe = await read()
        assert "PRIVATE87" not in safe
        assert json.loads(safe)["script"] == script and json.loads(safe)["mesh"] == [1, 2, 3]
        assert json.loads(safe)["stdout"] == "9.80665 kN"
        start = raw.index("PRIVATE87")
        assert await read(start=start, end=start+7) == safe[start:start+7]
        assert await read(start=-20) == safe[-20:]
        other = Session("other", cwd=session.cwd, messages=rows)
        assert (await HistoryReader(other).call(dict(handle=handle)))["isError"]
        assert "PRIVATE87" not in json.dumps(compile_context(restored))
        await host.shutdown()
    asyncio.run(exercise())


def test_redact_complete_evidence_before_hash_and_unicode_ranges():
    from particraft_agent.media import PRIVATE_FIELDS, redact_credentials
    from particraft_agent.state_ledger import sanitize

    for field in PRIVATE_FIELDS:
        assert "MARK" not in sanitize({field.upper(): "MARK"})[field.upper()]
        for value in ['"中文 MARK"', "'a b MARK'", r'\"a b MARK\"', r'"a\" b MARK"']:
            assert "MARK" not in redact_credentials(f'log "{field}": {value}; 9.8 mm')
    script = 'path = "工程/Users/样本.py"\nif token == 3:\n    print("9.80665 kN, m/s")\n'
    assert sanitize(script) == script
    row = dict(role="tool", content=json.dumps(dict(
        path=r"C:" r"\Users\中文 MARK\case", note='password="中文 MARK"',
        mirror=json.dumps([r"D:" r"\\Users\\中文 MARK\\case", "C:/" "Users/中文 MARK/case",
                           r"\\server\share\MARK", "log /home/MARK/file"]),
        unit="9.80665 kN")))
    session = Session("synthetic", messages=[row])
    original = deepcopy(row)
    handle = refs(session, 0)[0]["handle"]
    reader = HistoryReader(session)

    async def read(**kwargs):
        result = await reader.call(dict(handle=handle, **kwargs))
        return result["structuredContent"]["original"]

    async def check():
        full = await read()
        assert "MARK" not in full and json.loads(full)["unit"] == "9.80665 kN"
        for i in range(len(full) + 1):
            assert await read(end=i) + await read(start=i) == full

    asyncio.run(check())
    assert row == original
    row["content"] = row["content"].replace("MARK", "OTHER")
    assert refs(session, 0)[0]["handle"] == handle


def test_high_freq_result_tools_preserve_tool_error_mcp_is_error_and_structured_diagnostics(tmp_path):
    """[SR-P0-1] HIGH_FREQ_RESULT_TOOLS must never strip ToolError, MCP isError, or ok:False diagnostics into {}."""
    from particraft_agent.state_ledger import HIGH_FREQ_RESULT_TOOLS, project_model_view, receipt

    ws = tmp_path / "conv_err"
    ws.mkdir()
    secret_path = str(ws / "runs" / "case_a" / "result.json")

    error_payloads = [
        # 1. agent.py:1617-1622 ToolError after started=True ("outcome": "unknown") and before ("not_dispatched")
        {
            "outcome": "unknown",
            "message": f"ToolError reading {secret_path} with api_key=SECRET123",
            "data": {"code": -32001, "field_corrections": [{"wrong": "sigma_eq", "right": "stress_von_mises"}]},
        },
        {
            "outcome": "not_dispatched",
            "message": "Tool execution denied by user",
        },
        {
            "outcome": "error",
            "message": "Invalid frame index -1",
            "data": {"available_frames": 12},
        },
        # 2. MCP isError without structuredContent
        {
            "content": [{"type": "text", "text": f"Unknown field 'foo' in {secret_path}"}],
            "isError": True,
        },
        # 3. Direct ok=False structured diagnostic payload
        {
            "ok": False,
            "error": "字段 foo 不存在",
            "error_code": "UNKNOWN_FIELD",
            "issues": [{"code": "UNKNOWN_FIELD", "pointer": "/field_id", "message": "Use stress_von_mises"}],
            "field_corrections": ["stress_von_mises", "stress_mean"],
            "data": {"available_fields": ["velocity", "stress", "pressure"]},
        },
        # 4. Wrapped structuredContent + isError
        {
            "structuredContent": {
                "ok": False,
                "error": "帧序号 99 越界",
                "error_code": "FRAME_OUT_OF_RANGE",
                "issues": [{"code": "FRAME_OUT_OF_RANGE", "message": "range 0..3"}],
            },
            "content": [{"type": "text", "text": '{"ok":false,"error":"帧序号 99 越界","error_code":"FRAME_OUT_OF_RANGE","issues":[{"code":"FRAME_OUT_OF_RANGE","message":"range 0..3"}]}'}],
            "isError": True,
        },
        # 5. Bare top-level error object
        {
            "error": {"code": "RESULT_NOT_READY", "message": "No snapshots written yet"},
        },
    ]

    for tool_name in sorted(HIGH_FREQ_RESULT_TOOLS):
        for idx, err_obj in enumerate(error_payloads):
            mv = project_model_view(err_obj, tool_name=tool_name, folded=False, workspace_root=ws)
            assert isinstance(mv, dict) and mv != {}, f"{tool_name} wiped error payload #{idx} to empty dict!"
            dumped = json.dumps(mv, ensure_ascii=False)
            assert "SECRET123" not in dumped
            assert str(ws) not in dumped

            if idx == 0:
                assert mv["outcome"] == "unknown"
                assert "ToolError reading" in mv["message"]
                assert mv["data"]["field_corrections"][0]["right"] == "stress_von_mises"
            elif idx == 1:
                assert mv["outcome"] == "not_dispatched" and "denied" in mv["message"]
            elif idx == 2:
                assert mv["outcome"] == "error" and mv["data"]["available_frames"] == 12
            elif idx == 3:
                assert mv["isError"] is True and "Unknown field 'foo'" in mv["content"][0]["text"]
            elif idx == 4:
                assert mv["ok"] is False and mv["error_code"] == "UNKNOWN_FIELD"
                assert mv["issues"][0]["code"] == "UNKNOWN_FIELD"
                assert mv["field_corrections"] == ["stress_von_mises", "stress_mean"]
                assert mv["data"]["available_fields"] == ["velocity", "stress", "pressure"]
            elif idx == 5:
                assert mv["isError"] is True
                sc = mv["structuredContent"]
                assert sc["ok"] is False and sc["error_code"] == "FRAME_OUT_OF_RANGE"
                assert sc["issues"][0]["code"] == "FRAME_OUT_OF_RANGE"
            elif idx == 6:
                assert mv["error"]["code"] == "RESULT_NOT_READY"

    # End-to-end compile_context & receipt check on a failed get_solver_results call
    session = Session(
        "err-e2e",
        cwd=str(ws),
        messages=[
            {"role": "user", "content": "query invalid field"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "call-err", "function": {"name": "get_solver_results", "arguments": "{}"}},
            ]},
            {"role": "tool", "tool_call_id": "call-err", "content": json.dumps(error_payloads[0], ensure_ascii=False)},
        ],
    )
    compiled = compile_context(session, SimpleNamespace(context_window=64000))
    active_obj = json.loads(compiled[-1]["content"])
    assert active_obj["outcome"] == "unknown"
    assert active_obj["data"]["field_corrections"][0]["right"] == "stress_von_mises"
    rec = receipt(session, 2)
    assert rec["model_view"]["outcome"] == "unknown"
    assert rec["model_view"]["data"]["field_corrections"][0]["right"] == "stress_von_mises"


def _build_real_121_spike_run(base_dir: Path) -> str:
    import numpy as np

    run_dir = base_dir / "runs" / "spike121"
    snaps = run_dir / "output" / "snapshots"
    snaps.mkdir(parents=True, exist_ok=True)
    flist: list[str] = []
    coords = np.array([[0.0, 0.0, 0.0], [0.5, 0.0, 0.0]], dtype=np.float64)
    pids = np.array([10, 20], dtype=np.int64)
    for fi in range(121):
        sd = snaps / f"step-{fi:06d}"
        sd.mkdir()
        vals = np.array([999.0, 999.0], dtype=np.float64) if fi == 60 else np.array([1.0, 1.0], dtype=np.float64)
        wp = sd / "water_state.npz"
        np.savez(wp, coordinates=coords, particle_id=pids, pressure=vals, time_s=np.array(fi * 0.01, dtype=np.float64))
        flist.append(wp.relative_to(run_dir).as_posix())
    (run_dir / "result.json").write_text(
        json.dumps({
            "schema_version": "1.1",
            "solver": "coupled",
            "name": "hub092-j2-real",
            "state": "completed",
            "files": {"snapshots": flist},
        }),
        encoding="utf-8",
    )
    return "runs/spike121/result.json"


def _count_dict_key(obj, target_key: str) -> int:
    if isinstance(obj, dict):
        return (1 if target_key in obj else 0) + sum(_count_dict_key(v, target_key) for v in obj.values())
    if isinstance(obj, list):
        return sum(_count_dict_key(v, target_key) for v in obj)
    return 0


def test_hub092_32_rounds_folded_time_series_full_manifest_and_active_readback(tmp_path):
    """HUB-092 #2: 32 folded rounds of real get_solver_results(time_series/full manifest/general heavy) drop series bloat, keep summary/unit/source/extrema/errors/handles, and preserve active queries & readback."""
    from tianix_solver_mcp import integration_tools as solver_tools

    rel_run = _build_real_121_spike_run(tmp_path)
    real_ts = solver_tools.invoke(tmp_path, "get_solver_results", {
        "run_result_path": rel_run,
        "query": "time_series",
        "phase": "water",
        "field_id": "pressure",
        "metric": "all",
    })
    assert real_ts["global_max"]["value"] == 999.0 and real_ts["global_max"]["frame_index"] == 60
    assert len(real_ts["series"]) == 120

    # 1. Exact 32-round counterexample + user "next"
    msgs = []
    for r in range(32):
        cid = f"call_ts_{r}"
        msgs.append({"role": "user", "content": f"分析第 {r} 轮压力时程"})
        msgs.append({
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "id": cid,
                "function": {
                    "name": "get_solver_results",
                    "arguments": json.dumps({
                        "run_result_path": rel_run,
                        "query": "time_series",
                        "phase": "water",
                        "field_id": "pressure",
                        "metric": "all",
                    }, ensure_ascii=False),
                },
            }],
        })
        msgs.append({
            "role": "tool",
            "tool_call_id": cid,
            "content": json.dumps({"structuredContent": real_ts}, ensure_ascii=False),
        })
    msgs.append({"role": "user", "content": "next"})

    session = Session("hub092-32rounds", cwd=str(tmp_path), messages=msgs)
    original_snapshot = deepcopy(session.messages)
    raw_bytes = len(json.dumps(session.messages, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    assert raw_bytes > 170_000

    compiled = compile_context(session, SimpleNamespace(context_window=32000))
    compiled_bytes = len(json.dumps(compiled, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    assert session.messages == original_snapshot, "Persisted session.messages must never be mutated"
    assert compiled[0]["_segment"] == "folded"
    assert compiled[-1] == {"role": "user", "content": "next"}

    folded_json_text = compiled[0]["content"].split("\n", 1)[1]
    folded_history = json.loads(folded_json_text)
    assert _count_dict_key(folded_history, "series") == 0
    assert _count_dict_key(folded_history, "global_max") == 32
    assert '"series":' not in compiled[0]["content"]
    # Quantified byte ceiling: 32 rounds drop from >175 KB to <48 KB (fitting comfortably inside 32k context window).
    assert compiled_bytes < 48_000, f"Expected compact folded context < 48 KB, got {compiled_bytes} B (raw {raw_bytes} B)"

    result_entries = [row for row in folded_history if row[0] == "result"]
    assert len(result_entries) == 32
    reader = HistoryReader(session)
    for idx_check in (0, 15, 31):
        _tag, call_id, view, handles = result_entries[idx_check]
        assert call_id == f"call_ts_{idx_check}"
        sc = view["structuredContent"]
        assert "series" not in sc
        assert sc["summary"] == real_ts["summary"]
        assert sc["unit"] == "Pa"
        assert sc["result_source"]["kind"] == "unified-local-run"
        assert sc["result_source"]["summary_path"] == rel_run
        assert sc["global_max"]["value"] == 999.0 and sc["global_max"]["frame_index"] == 60
        assert sc["global_min"]["value"] == 1.0
        assert sc["folded_series"]["point_count"] == 120
        assert len(handles) == 1 and handles[0].startswith("artifact://history/")
        restored = asyncio.run(reader.call({"handle": handles[0]}))
        restored_obj = json.loads(restored["structuredContent"]["original"])["structuredContent"]
        assert len(restored_obj["series"]) == 120
        assert restored_obj["global_max"]["value"] == 999.0

    # 2. Active (live) query & active read_session_evidence read-back MUST NOT lose series or truncate normal readbacks
    live_cid = "call_live_32"
    session.messages.extend([
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": live_cid, "function": {"name": "get_solver_results", "arguments": "{}"}}],
        },
        {
            "role": "tool",
            "tool_call_id": live_cid,
            "content": json.dumps({"structuredContent": real_ts}, ensure_ascii=False),
        },
    ])
    compiled_live = compile_context(session, SimpleNamespace(context_window=32000))
    live_tool_payload = json.loads(compiled_live[-1]["content"])["structuredContent"]
    assert len(live_tool_payload["series"]) == 120
    assert live_tool_payload["global_max"]["value"] == 999.0

    # Active read_session_evidence of a >20 KB full=True manifest must remain intact in active turn, then fold cleanly
    real_full_manifest = solver_tools.invoke(tmp_path, "get_solver_results", {
        "run_result_path": rel_run,
        "full": True,
    })
    full_manifest_raw = json.dumps({"structuredContent": real_full_manifest}, ensure_ascii=False)
    assert len(full_manifest_raw.encode("utf-8")) > 25_000

    mf_msgs = [
        {"role": "user", "content": "读取完整清单"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "mf_1", "function": {"name": "mcp__solver__get_solver_results", "arguments": '{"full":true}'}}],
        },
        {"role": "tool", "tool_call_id": "mf_1", "content": full_manifest_raw},
        # Include a normal modeling tool with heavy archived script/stdout + exact numeric arrays, plus an error tool result
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "gen_1",
                    "function": {
                        "name": "compose_solver_case",
                        "arguments": json.dumps({
                            "rotation_matrix": [1, 0, 0, 0, 1, 0, 0, 0, 1],
                            "layer_elevations_m": [0.0, -1.5, -3.2, -5.0, -7.8, -10.5, -13.0, -16.4, -20.0, -25.0],
                            "section_profile_2d": [[float(i), float(i) * 0.5] for i in range(8)],
                            "script": "x = 1\n" * 400,
                        }),
                    },
                },
                {"id": "err_1", "function": {"name": "get_solver_results", "arguments": "{}"}},
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "gen_1",
            "content": json.dumps({
                "structuredContent": {
                    "ok": True,
                    "summary": "建模参数校验通过",
                    "rotation_matrix": [1, 0, 0, 0, 1, 0, 0, 0, 1],
                    "layer_elevations_m": [0.0, -1.5, -3.2, -5.0, -7.8, -10.5, -13.0, -16.4, -20.0, -25.0],
                    "section_profile_2d": [[float(i), float(i) * 0.5] for i in range(8)],
                    "stdout": "L" * 8000,
                }
            }, ensure_ascii=False),
        },
        {
            "role": "tool",
            "tool_call_id": "err_1",
            "content": json.dumps({
                "structuredContent": {
                    "ok": False,
                    "error": "字段 bad_field 不存在",
                    "error_code": "UNKNOWN_FIELD",
                    "field_corrections": ["pressure"],
                },
                "isError": True,
            }, ensure_ascii=False),
        },
        {"role": "user", "content": "回读原始清单"},
    ]
    mf_sess = Session("hub092-manifest-and-general", cwd=str(tmp_path), messages=mf_msgs)
    compiled_mf = compile_context(mf_sess, SimpleNamespace(context_window=32000))
    mf_folded_bytes = len(json.dumps(compiled_mf, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    assert mf_folded_bytes < 12_000, f"Folded full manifest + general heavy tool bloated to {mf_folded_bytes} B"

    mf_history = json.loads(compiled_mf[0]["content"].split("\n", 1)[1])
    mf_results = {row[1]: (row[2], row[3]) for row in mf_history if row[0] == "result"}

    # Full manifest folded (even via mcp__*__ prefix): datasets/artifacts bulk stripped, header/counts/source/handle preserved
    mf_view, mf_handles = mf_results["mf_1"]
    mf_sc = mf_view["structuredContent"]
    assert mf_sc["manifest_folded"] is True
    assert "datasets" not in mf_sc["manifest"] and "artifacts" not in mf_sc["manifest"]
    assert mf_sc["counts"]["datasets"] >= 1 and mf_sc["counts"]["artifacts"] >= 121
    assert mf_sc["result_source"]["summary_path"] == rel_run

    # Normal tool folded: heavy stdout/script archived via project(), while numeric matrices/elevations/profiles remain 100% lossless
    expected_rot = [1, 0, 0, 0, 1, 0, 0, 0, 1]
    expected_layers = [0.0, -1.5, -3.2, -5.0, -7.8, -10.5, -13.0, -16.4, -20.0, -25.0]
    expected_profile = [[float(i), float(i) * 0.5] for i in range(8)]

    assistant_calls = [call for row in mf_history if row[0] == "assistant" for call in row[2]]
    gen_call_args = dict((c[0], c[2]) for c in assistant_calls)["gen_1"]
    assert gen_call_args["rotation_matrix"] == expected_rot
    assert gen_call_args["layer_elevations_m"] == expected_layers
    assert gen_call_args["section_profile_2d"] == expected_profile
    assert gen_call_args["script"] == {"archived": True}
    assert "folded_items" not in json.dumps(gen_call_args, ensure_ascii=False)

    gen_view, gen_handles = mf_results["gen_1"]
    gen_sc = gen_view["structuredContent"]
    assert gen_sc["rotation_matrix"] == expected_rot
    assert gen_sc["layer_elevations_m"] == expected_layers
    assert gen_sc["section_profile_2d"] == expected_profile
    assert gen_sc["stdout"] == {"archived": True}
    assert "folded_items" not in json.dumps(gen_sc, ensure_ascii=False)
    assert len(gen_handles) == 1

    # Error tool folded: error & field_corrections preserved
    err_view, _ = mf_results["err_1"]
    assert err_view["isError"] is True
    assert err_view["structuredContent"]["error_code"] == "UNKNOWN_FIELD"
    assert err_view["structuredContent"]["field_corrections"] == ["pressure"]

    # Active read_session_evidence of >25 KB folded manifest succeeds without truncation loss
    read_reply = asyncio.run(HistoryReader(mf_sess).call({"handle": mf_handles[0], "start": 0, "end": 30000}))
    mf_sess.messages.extend([
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "rd_1", "function": {"name": HistoryReader.name, "arguments": json.dumps({"handle": mf_handles[0], "start": 0, "end": 30000})}}],
        },
        {"role": "tool", "tool_call_id": "rd_1", "content": json.dumps(read_reply, ensure_ascii=False)},
    ])
    compiled_after_read = compile_context(mf_sess, SimpleNamespace(context_window=32000))
    active_read_obj = json.loads(compiled_after_read[-1]["content"])
    assert not active_read_obj.get("truncated")
    assert active_read_obj["structuredContent"]["original"] == read_reply["structuredContent"]["original"]
