"""Offline coverage for the session, streaming, and receipt boundaries."""
import asyncio
from copy import deepcopy
import json

import pytest

from particraft_agent import state_ledger as ledger
from particraft_agent.agent import Agent, Session, _compact_builtin_modeling_policy
from particraft_agent.context_compiler import compile_context
from particraft_agent.media import redact_credentials
from particraft_agent.model import ModelTurn
from particraft_agent.store import SessionStore
from particraft_agent.thinking_summary import ThinkingSummarizer
from particraft_agent.tools import ToolError
from tianix_solver_sdk.solver_discovery import build_cuda_runtime_missing_payload


def call(name, index="c"):
    return {"id": index, "type": "function", "function": {"name": name, "arguments": '{ "scale": 1.25 }'}}


def exchange(name, payload, index="c"):
    return [
        {"role": "assistant", "content": "", "tool_calls": [call(name, index)]},
        {"role": "tool", "tool_call_id": index, "content": ledger.dump(payload)},
    ]


@pytest.mark.parametrize("credential", [
    "Bearer " + "FIXTURE_145",
    "sk-" + "proj-FIXTURE_145",
    "AIza" + "FIXTURE_145abcdef01234",
    "x-api-key: FIXTURE_145",
    "Authorization: Basic FIXTURE_145",
    "https://example.invalid/?api_key=FIXTURE_145&token=FIXTURE_145&key=FIXTURE_145&secret=FIXTURE_145",
])
def test_tool_errors_scrubbed_before_sqlite_checkpoint_and_replay(tmp_path, credential):
    fact = "PC-ERR-A12B34CD /mpm/material/E_pa 1.25e8 Pa"

    class DiagnosticTool:
        name = "validate_solver_input"

        async def call(self, arguments, **kwargs):
            assert arguments == {"scale": 1.25}
            nested = {"message": credential + "，" + fact, "details": [{"x-api-key": "FIXTURE_145"}]}
            if credential.startswith("Bearer"):
                raise ToolError(credential, data=nested)
            return {"isError": True, "structuredContent": nested,
                    "content": [{"type": "text", "text": json.dumps({"mirror": nested})}]}

    tool = DiagnosticTool()
    session = Session("hub145", cwd=str(tmp_path), tools={tool.name: tool},
                      messages=[{"role": "user", "content": "检查输入"}, *exchange(tool.name, {})])
    events = []
    agent = Agent(None, events.append, store=SessionStore(tmp_path))
    request = session.messages[1]["tool_calls"][0]
    receipt = asyncio.run(agent._call(session, request, session.messages[2]))
    restored = SessionStore(tmp_path).read(session.id)[1]
    assert restored["messages"][1]["tool_calls"] == [call(tool.name)]
    assert fact in restored["messages"][2]["content"]
    for data in (restored["messages"], restored["history"], events, compile_context(session), receipt.failure):
        assert "FIXTURE_145" not in str(data)


def test_streaming_secrets_split_at_labels_and_inside_long_tokens():
    stream = ThinkingSummarizer(min_step_interval=0)
    parts = ["正在检查计算材料参数与计算网格中的错误信息以及进程状态 Bear",
             "er FIXTURE_" + "x" * 105, "_MARKER，保留材料参数。", "正在核对请求 x-api-",
             "key: FIXTURE_MARKER 及边界压力条件。\n"]
    updates = [stream.feed(part, now=i) for i, part in enumerate(parts)]
    assert any(update and update.current for update in updates)
    assert "FIXTURE" not in str(updates) and "MARKER" not in str(updates)


def test_old_user_text_is_scoped_paged_and_revision_checked(tmp_path):
    original = "只许校验，长度使用毫米。\n" + ("甲乙丙🌊\t" * 10240) + "末尾更正 2.5 mm"
    rows = [{"role": "user", "content": original, "_message_id": "u0"},
            {"role": "assistant", "content": "收到"}, {"role": "user", "content": "继续"}]
    session = Session("scope", cwd=str(tmp_path), messages=rows)
    before = deepcopy(rows)
    compiled = compile_context(session)
    archived = json.loads(compiled[0]["content"].split("\n", 1)[1])[0]
    assert archived[:4] == ["archived_turn", 0, "user", "u0"]
    handle, = archived[4]
    assert compiled[-1] is rows[-1] and session.messages == before
    store = SessionStore(tmp_path)
    Agent(None, lambda _: None, store=store).save(session)
    restored = Session(**store.read(session.id)[1])
    reader = ledger.HistoryReader(restored)
    parts = []
    start = 0
    while True:
        page = asyncio.run(reader.call({"handle": handle, "start": start}))["structuredContent"]
        parts.append(page["original"])
        if "next_offset" not in page:
            break
        assert page["next_offset"] > start
        start = page["next_offset"]
    assert len(parts) > 1 and "".join(parts) == original
    assert asyncio.run(ledger.HistoryReader(Session("other", messages=rows)).call({"handle": handle}))["isError"]
    cache = {}
    assert ledger.evidence_page(restored, {"handle": handle}, cache)["text"] == original[:4096]
    restored.messages[0]["content"] += "更正"
    assert asyncio.run(reader.call({"handle": handle}))["isError"]
    assert ledger.evidence_page(restored, {"handle": handle}, cache)["error"] == "evidence_unavailable"


@pytest.mark.parametrize("text", ["使用毫米", "使用毫米" + "说明" * 26000], ids=["inline", "archived"])
def test_long_tool_history_keeps_the_user_evidence(text):
    rows = [{"role": "user", "content": text, "_message_id": "origin"}]
    for i in range(320):
        rows.extend(exchange("get_solver_job", {"job": {"status": "running", "step": i}}, str(i)))
    rows.append({"role": "user", "content": "继续"})
    session = Session("history", messages=rows)
    folded = compile_context(session)[0]["content"]
    assert text in folded or ledger.refs(session, 0)[0]["handle"] in folded
    assert ledger.refs(session, len(rows) - 2)[0]["handle"] in folded


def test_wrap_does_not_resend_folded_image_and_carries_run_id(monkeypatch):
    monkeypatch.setenv("PARTICRAFT_AUTO_COMPACT_THRESHOLD", "0.05")
    monkeypatch.setattr("particraft_agent.media.compress_image_b64",
                        lambda data, mime, **kwargs: {"data": data, "mimeType": mime})
    image = "A" * 34136
    requests = []

    class Step:
        name = "capture_view"
        count = 0

        def model_tool(self):
            return {"type": "function", "function": {"name": self.name, "description": "d" * 12000}}

        async def call(self, args, **kwargs):
            self.count += 1
            blocks = [{"type": "image", "mimeType": "image/png", "data": image}] if self.count == 1 else []
            return {"content": blocks, "structuredContent": {"ok": True}}

    class Model:
        name = "fixture"
        replay_scope = ("fixture",)
        reports_turn_status = True
        context_window = 270000

        async def complete(self, messages, tools, emit, **kwargs):
            requests.append((image in str(messages), tools))
            if tools:
                return ModelTurn("", [call(Step.name, str(len(requests)))], "tool_calls")
            await emit("已核实。")
            return ModelTurn("已核实。", [], "stop")

    events = []
    agent = Agent(None, events.append)
    agent.MAX_TURN_REQUESTS = 3
    session = Session("wrap", tools={Step.name: Step()}, messages=[{"role": "user", "content": "检查"}])
    asyncio.run(agent._run_model(session, Model()))
    assert [seen for seen, _ in requests] == [False, True, False, False]
    assert requests[0][1] == requests[1][1] == requests[2][1] and requests[3][1] == []
    assert session.messages[2]["_images"][0]["data"] == image
    updates = [event["params"]["update"] for event in events]
    chunks = [u["_meta"]["particraft"] for u in updates if u["sessionUpdate"] == "agent_message_chunk"]
    final = updates[-1]["_meta"]["particraft"]
    run_id = final["turnStatus"]["runId"]
    assert chunks and all(m["activeRunId"] == m["runId"] == run_id for m in chunks)
    assert final["activeRunId"] is None and final["completedRunId"] == final["runId"] == run_id
    assert session.history[-1]["_meta"]["particraft"] == final


def test_compact_policy_keeps_rewind_verbatim_and_drops_date():
    template = "当前日期：2026-12-25\n【联网检索与资料准备】" + "资料" * 1500 + "\n【离散化与流固耦合仿真提交】"
    tail = "\n【历史消息编辑回退核查】\n 原始说明 \n工程修订 7\n"
    static = _compact_builtin_modeling_policy(template)
    assert "2026-12" not in static and "input_preview.ok=true" in static
    assert _compact_builtin_modeling_policy(template.replace("12-25", "12-26") + tail) == static + tail
    assert _compact_builtin_modeling_policy("用户自定义" + tail) == "用户自定义" + tail


def views(tool, data):
    session = Session("view", messages=[{"role": "user", "content": "检查"},
                                        *exchange(tool, {"structuredContent": data})])
    active = json.loads(compile_context(session)[-1]["content"])
    receipt = ledger.receipt(session, 2)
    assert len(ledger.dump(receipt["model_view"])) <= ledger.FOLDED_TOOL_MAX_CHARS
    return [view["structuredContent"] for view in (active, receipt["model_view"], receipt["ui_view"])]


def test_cuda_path_token_only_and_setup_action_survives_folding():
    path = r"C:\虚拟用户\工作 目录（共享）\CUDA"
    tail = "），下载约 1.57 GB，用户明确同意后执行 setup_cuda。无需重启。"
    for token in (path, "/home/private/目录", "file:///C:/private/path", r"\\host\share\目录"):
        assert redact_credentials("目录（" + token + tail) == "目录（[local path]" + tail
        suffix = " 预计下载约 1.57 GB，确认后执行 setup_cuda。"
        assert redact_credentials(token + suffix) == "[local path]" + suffix
    data = build_cuda_runtime_missing_payload({"shared_cuda_dir": path})
    data.update(extra="x" * 30000, error=data["message"])
    for view in views("submit_solver_job", data):
        assert path not in str(view)
        assert view["requires_user_confirmation"] is True and view["restart_required"] is False
        assert view["action_tool"] == "configure_compute_environment"
        assert view["action_args"] == {"action": "setup_cuda"}
        assert all(token in view["message"] for token in ("1.57 GB", "明确同意", "setup_cuda", "无需重启"))


@pytest.mark.parametrize("nested", [True, False])
def test_large_receipts_preserve_preview_failures(nested):
    previews = {"input_preview": {"ok": False, "reason": "网格预览超时", "preview_requested": True},
                "discretization_preview": {"generated": False, "active_cad_revision": 8, "reason": "尚未生成"}}
    data = {"ok": True, "summary": "已读取工程状态", "extra": "x" * 30000}
    data.update({"vision_context": previews} if nested else previews)
    for view in views("capture_view" if nested else "get_engineering_context", data):
        body = view["vision_context"] if nested else view
        for key in previews:
            assert body[key] == previews[key]


def test_warning_groups_keep_first_worst_and_exact_source_offsets():
    rows = [dict(code="INFO", severity="info", message=str(i)) for i in range(40)]
    rows[7] = dict(code="THIN_PART_UNDER_RESOLVED", severity="warning", particle_count=0, part_id="thin")
    rows[9] = dict(code="CHECK", severity="warning", particle_count=5)
    rows[15] = dict(code="CHECK", severity="info", particle_count=2)
    rows[21] = dict(code="CHECK", severity="warning", particle_count=0)
    data = {"ok": True, "warnings": rows, "extra": "z" * 30000}
    for view in views("compose_solver_case", data):
        selected = view["warnings"]
        assert all(rows[i] in selected for i in (0, 7, 9, 15, 21))
        if len(selected) < len(rows):
            detail = view["warnings_detail"]
            assert detail["json_pointer"] == "/structuredContent/warnings"
            assert detail["total"] == 40 and [rows[i] for i in detail["indices"]] == selected


def test_large_job_warnings_survive_acp_and_model_limits():
    warnings = [{"severity": "info", "code": "INFO", "message": "x" * 2000} for _ in range(40)]
    for i, count in ((17, 4), (31, 0)):
        warnings[i] = {"severity": "warning", "code": "THIN_PART_UNDER_RESOLVED",
                       "particle_count": count, "part_id": str(i)}
    data = {"ok": True, "job": {"status": "running", "stage": "equilibrating", "warnings": warnings}}
    acp = Agent._bound_raw_output({"schema_version": 1, "refs": [], "ui_view": {"structuredContent": data}})
    for view in [*views("get_solver_job", data), acp["ui_view"]["structuredContent"]]:
        selected = view["job"]["warnings"]
        assert warnings[17] in selected and warnings[31] in selected
        if "warnings_detail" in view["job"]:
            assert view["job"]["warnings_detail"]["json_pointer"] == "/structuredContent/job/warnings"


def test_distinct_warning_codes_outnumbering_default_list_limit_keep_source_indices():
    warnings = [{"severity": "warning", "code": f"CODE_{i % 16}"} for i in range(40)]
    payload = {"ok": False, "warnings": warnings}
    view = ledger.project_model_view(payload, tool_name="compose_solver_case", folded=True)
    assert view["warnings"] == warnings[:16]
    assert view["warnings_detail"]["indices"] == list(range(16))


def test_job_stage_exit_and_codes_survive_both_projection_limits():
    job = {"status": "failed", "returncode": -1073741819, "stage": "solve",
           "error": {"code": "WORKER_CRASHED", "message": "x" * 30000}}
    for view in views("get_solver_job", {"ok": True, "job": job}):
        assert view["job"]["returncode"] == job["returncode"]
        assert view["job"]["stage"] == "solve"
        assert view["job"]["error"]["code"] == "WORKER_CRASHED"
    for view in views("get_solver_job", {"ok": True, "job": {"status": "running", "stage": "equilibrating",
                                                            "progress_phase": "equilibrating"}}):
        assert view["job"]["progress_phase"] == view["job"]["stage"] == "equilibrating"
    for script in ("x = 3", "print(1)", "a\nb", "x" * 65):
        assert ledger.project({"code": script}, True)["code"] == {"archived": True}
