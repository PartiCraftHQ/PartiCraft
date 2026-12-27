import asyncio
import json
from types import SimpleNamespace

import pytest

from particraft_agent import gemini_protocol as gemini
from particraft_agent.agent import Agent, Session, ENGINEERING_MODELING_GUARDRAILS
from particraft_agent.context_compiler import _compact_fact_state, _sanitize_unfolded_rows
from particraft_agent.model import Model
from particraft_agent.model_protocol import function_call, sanitize_tool_schema_for_provider
from particraft_agent.store import SessionStore
from particraft_agent.tool_receipt import bounded_tool_json


def test_neutral_policy_and_provenance():
    for token in ("夹爪", "单指法向夹持力", "0.10 ~ 0.30", "RIGID_EXCESSIVE_AIR_CLEARANCE", "螺旋桩", "探测车轮"):
        assert token not in ENGINEERING_MODELING_GUARDRAILS
    state = _compact_fact_state({"document": {"id": "cad", "revision": 3}})
    assert state == {"document_id": "cad", "document_revision": 3}
    meta = Agent._inference_meta(SimpleNamespace(extensions=None), Session("s"), SimpleNamespace(provider_id="custom"))
    assert "custom" in meta.values()


def test_parallel_response_and_replay_across_store(tmp_path):
    names = ["capture_view", "get_workflow"]
    calls = [function_call(n, n, {}) for n in names]
    tools = [{"function": {"name": n, "description": n, "parameters": {}}} for n in names]
    parts = [{"functionCall": {"id": n, "name": n, "args": {}}} for n in names]
    parts[0]["thoughtSignature"] = "opaque"
    store = SessionStore(tmp_path)
    store.write("s", 0, dict(updated_at="now", messages=[
        dict(role="assistant", tool_calls=calls, _gemini_parts=parts),
        dict(role="tool", tool_call_id=names[0], content="{}", _images=[dict(data="abc", mimeType="image/png")]),
        dict(role="tool", tool_call_id=names[1], content="{}"),
        dict(role="user", content="<turn-context>retry</turn-context>"),
    ]))
    rows = _sanitize_unfolded_rows([dict(r) for r in store.read("s")[1]["messages"]], str(tmp_path))
    session = Session("s", messages=[*rows, {"role": "user", "content": "later", "_message_id": "cut"}])
    agent = Agent.__new__(Agent)
    agent.store = None
    agent.truncate(session, 2**32, before_message_id="cut")
    contents = gemini.request(session.messages, tools, {})["contents"]
    assert contents[0]["parts"] == parts
    assert [list(p) for p in contents[1]["parts"]] == [["functionResponse"]] * 2
    assert [list(p) for p in contents[2]["parts"]] == [["inlineData"], ["text"]]
    plain = gemini.request(rows, [], {})["contents"]
    assert all("functionCall" not in p and "functionResponse" not in p for c in plain for p in c["parts"])


@pytest.mark.parametrize("reason", ["MAX_TOKENS", "UNEXPECTED_TOOL_CALL", "MALFORMED_FUNCTION_CALL"])
def test_recovery(reason):
    async def events():
        yield json.dumps({"candidates": [{"finishReason": reason, "finishMessage": "repair",
                          "content": {"parts": [{"functionCall": {"args": "{"}}]}}]})

    async def emit(_):
        pass

    turn = asyncio.run(gemini.read_stream(events(), emit))
    assert not turn.calls and turn.truncation_feedback
    if reason != "MAX_TOKENS":
        assert "repair" in turn.truncation_feedback


def test_gateway_and_schema():
    model = Model(None, "https://example.org", "gemini-3.1-pro-preview", None,
                  provider_id="gateway", protocol="gemini", effort="medium")
    config = model.reasoning_fields["generationConfig"]
    assert config["maxOutputTokens"] == 32768
    assert config["thinkingConfig"] == {"includeThoughts": True, "thinkingLevel": "HIGH"}
    schema = sanitize_tool_schema_for_provider({"properties": {"n": {"const": 1}, "v": {"type": "array"},
        "x": {"exclusiveMinimum": 0}, "obj": {"additionalProperties": True}}}, "gemini")["properties"]
    assert schema["n"] == {"enum": [1], "type": "integer"}
    assert schema["v"]["items"] and schema["x"]["minimum"] == 0
    assert schema["obj"] == {"type": "object", "properties": {}}


def test_compact_receipts():
    issue = dict(code="BAD", pointer="/grid", message="m"*500)
    receipt = dict(structuredContent=dict(error_code="INVALID", issues=[issue]*10))
    body = bounded_tool_json(receipt, json.dumps(receipt), 300)
    result = json.loads(body)["structuredContent"]
    assert len(body) <= 300 and result["error_code"] == "INVALID"
    assert result["issues"][0] == dict(issue, message="m"*96)
    schema = {"required": ["grid"], "properties": {"grid": {"type": "string", "enum": ["a", "b"],
                                                            "description": "x"*10000}}}
    receipt = dict(structuredContent=dict(value=schema))
    body = bounded_tool_json(receipt, json.dumps(receipt), 8192)
    item = json.loads(body)["structuredContent"]["value"]["fields"]["grid"]
    assert len(body.encode()) < 8192 and item["required"] and item["pointer"] == "/properties/grid"
