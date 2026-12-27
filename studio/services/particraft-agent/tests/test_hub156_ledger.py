"""Evidence projection, retrieval and scheduled run receipts."""
import asyncio
from copy import deepcopy
import json
import sys

import pytest

from particraft_agent.agent import Session
from particraft_agent.context_compiler import compile_context
from particraft_agent.schedules import _tool_outcome
from particraft_agent.state_ledger import EVIDENCE_READ_MAX_CHARS, FOLDED_TOOL_MAX_CHARS, HistoryReader, dump
from particraft_agent.tools import ToolServer


def test_large_cad_and_validation_receipts_keep_facts_before_folding(tmp_path):
    messages = []
    for revision in (2, 3):
        cid = f"cad-{revision}"
        document = dict(id="d", revision=revision, parameters=dict(
            features=[dict(id=f"part-{i}", label="实体" * 100) for i in range(50)]))
        result = dict(ok=True, face_ids=[f"face-{i}" for i in range(800)], document=document,
                      measurements=dict(instance_count=5), entities=[{"id": "e1"}])
        messages += [dict(role="assistant", content="", tool_calls=[dict(
            id=cid, function=dict(name="set_precision_cad_parameter", arguments="{}"))]),
            dict(role="tool", tool_call_id=cid, content=dump(dict(structuredContent=result)))]
    messages += [dict(role="assistant", content="", tool_calls=[dict(
        id="job", function=dict(name="submit_solver_job", arguments="{}"))]),
        dict(role="tool", tool_call_id="job", content=dump(dict(structuredContent=dict(
            ok=True, warnings=[{"message": "large" * 300}] * 5,
            job=dict(job_id="job-new", status="queued", validation_id="v-new"))))),
        dict(role="user", content="继续")]
    session = Session("ledger", cwd=str(tmp_path), messages=messages)
    before = deepcopy(messages)
    compiled = compile_context(session)
    history = json.loads(compiled[0]["content"].split("\n", 1)[1])
    views = [r[2] for r in history if r[0] == "result"]
    assert all(len(dump(v)) <= FOLDED_TOOL_MAX_CHARS for v in views)
    assert views[1]["truncated"] and views[1]["structuredContent"]["document_id"] == "d"
    assert views[1]["structuredContent"]["document_revision"] == 3
    assert views[1]["structuredContent"]["revision"] == 3
    assert views[2]["structuredContent"]["job"]["validation_id"] == "v-new"
    facts = json.loads(compiled[1]["content"].split(": ", 1)[1])
    cad, job = facts[-2][1], facts[-1][1]
    assert cad["document_id"] == "d" and cad["document_revision"] == 3
    assert cad["feature_count"] == 50 and cad["feature_ids"][-1] == "part-49"
    assert cad["entity_ids"] == ["e1"] and cad["instance_count"] == 5 and cad["face_count"] == 800
    assert job["job_id"] == "job-new" and job["validation_id"] == "v-new"
    assert messages == before


def test_archived_text_offsets_literal_search_and_session_isolation(tmp_path):
    text = "开头" + "水🌊" * 26500 + "Appendix [Z]. k=3.45" + "尾" * 2000 + " Bearer HIDDEN_SECRET 最终更正"
    messages = [dict(role="user", content=text), dict(role="assistant", content="收到"),
                dict(role="user", content="检查附录")]
    session = Session("evidence", cwd=str(tmp_path), messages=messages)
    compiled = compile_context(session)
    archived = json.loads(compiled[0]["content"].split("\n", 1)[1])[0]
    assert archived[0] == "archived_turn"
    handle, = archived[4]
    meta = archived[5]
    assert len(meta["head"]) == len(meta["tail"]) == 120
    assert meta["head"].startswith("开头") and meta["tail"].endswith("最终更正")
    assert meta["returned_range"] == [0, 120] and meta["next_start"] == 120 and meta["has_more"]
    assert "HIDDEN_SECRET" not in dump(compiled)
    assert len(dump(archived)) < 900
    session.messages.append(dict(role="assistant", content="查询中"))
    assert compiled[:2] == compile_context(session)[:2]

    def read(**options):
        page = asyncio.run(HistoryReader(session).call(dict(handle=handle, **options)))
        assert len(json.dumps(page, ensure_ascii=False)) <= EVIDENCE_READ_MAX_CHARS
        return page["structuredContent"]

    first = read(start=0, end=800)
    assert first["total_chars"] == meta["total_chars"] and first["returned_range"] == [0, 800]
    assert first["has_more"] and first["next_start"] == 800
    assert read(start=first["next_start"])["original"].startswith(text[800:850])
    tail = read(start=first["tail_start_hint"])
    assert "Appendix [Z]" in tail["original"] and "HIDDEN_SECRET" not in tail["original"]
    assert tail["next_start"] is None and not tail["has_more"]
    hit = read(query="aPpEndix [z].")
    assert hit["match_found"] and hit["match_range"][0] == text.index("Appendix")
    assert hit["original"] == text[slice(*hit["returned_range"])]
    assert not read(query="HIDDEN_SECRET")["match_found"]
    assert not read(query="Appendix", end=800)["match_found"]
    other = Session("other", cwd=session.cwd, messages=messages)
    assert asyncio.run(HistoryReader(other).call(dict(handle=handle, query="Appendix")))["isError"]
    assert asyncio.run(HistoryReader(session).call(dict(handle=handle, query=[])))["isError"]


def test_scheduled_status_distinguishes_read_success_from_write_failure():
    history = []
    for i, (name, status) in enumerate([("get_precision_cad_document", "completed"),
                                       ("create_precision_cad_plate", "failed")]):
        history.append(dict(sessionUpdate="tool_call", name=name, toolCallId=str(i), status="pending"))
        for event_status in ("in_progress", status):
            history.append(dict(sessionUpdate="tool_call_update", toolCallId=str(i), status=event_status))
    assert _tool_outcome(history) == dict(tool_calls_count=2, failed_tool_calls_count=1,
                                          outcome_warning="all_write_tools_failed")
    history[-1]["status"] = "completed"
    assert _tool_outcome(history) == dict(tool_calls_count=2, failed_tool_calls_count=0)


@pytest.mark.parametrize("device", ["-1", None])
def test_mcp_child_env_forwards_device_mask_only_when_set(tmp_path, monkeypatch, device):
    if device is None:
        monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)
    else:
        monkeypatch.setenv("CUDA_VISIBLE_DEVICES", device)
    monkeypatch.setenv("PRIVATE_PROVIDER_TOKEN", "secret")

    async def capture(*args, env, **kwargs):
        assert env.get("CUDA_VISIBLE_DEVICES") == device and "PRIVATE_PROVIDER_TOKEN" not in env
        raise RuntimeError("captured")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", capture)
    with pytest.raises(RuntimeError, match="captured"):
        asyncio.run(ToolServer.connect(dict(command=sys.executable), tmp_path))
