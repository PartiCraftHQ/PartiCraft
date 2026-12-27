"""Regression tests for DeepSeek inline <｜DSML｜tool_calls> fallback extraction in Model._chat_stream."""

import asyncio
import json

import httpx

from particraft_agent.agent import Agent
from particraft_agent.model import Model


def test_agent_max_turn_requests_budget_is_generous():
    assert Agent.MAX_TURN_REQUESTS == 0 or Agent.MAX_TURN_REQUESTS >= 120


def test_deepseek_dsml_inline_tool_calls_parsed_and_hidden_from_emitted_text():
    raw_dsml = (
        "已完成网格与资产登记，现在执行求解器预检。\n"
        "<｜｜DSML｜｜tool_calls>\n"
        '<｜｜DSML｜｜invoke name="validate_solver_input">\n'
        '<｜｜DSML｜｜parameter name="assets" string="false">[{"role": "pile_mesh", "artifact_id": "art_1"}]</｜｜DSML｜｜parameter>\n'
        '<｜｜DSML｜｜parameter name="input_yaml" string="true">schema_version: "1.1"\nname: pile_case\n</｜｜DSML｜｜parameter>\n'
        "</｜｜DSML｜｜invoke>\n"
        "</｜｜DSML｜｜tool_calls>"
    )
    # Split mid-marker across chunks to verify streaming holdback buffer
    chunks = [
        raw_dsml[:24],
        raw_dsml[24:31],
        raw_dsml[31:120],
        raw_dsml[120:],
    ]

    async def fake_stream():
        for idx, piece in enumerate(chunks):
            yield json.dumps({"choices": [{"index": 0, "delta": {"content": piece}, "finish_reason": None}]})
        yield json.dumps({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
        yield "[DONE]"

    emitted: list[str] = []

    async def emit(piece: str) -> None:
        emitted.append(piece)

    async def run():
        async with httpx.AsyncClient() as client:
            m = Model(client, "https://api.example.com/v1", "deepseek-v4-pro", "sk-test", thinking="enabled")
            return await m._chat_stream(fake_stream(), emit)

    turn = asyncio.run(run())
    assert turn.finish_reason == "tool_calls"
    assert "DSML" not in "".join(emitted)
    assert "DSML" not in turn.content
    assert "已完成网格与资产登记" in "".join(emitted)
    assert len(turn.calls) == 1
    call = turn.calls[0]
    assert call["function"]["name"] == "validate_solver_input"
    args = json.loads(call["function"]["arguments"])
    assert args["assets"] == [{"role": "pile_mesh", "artifact_id": "art_1"}]
    assert "schema_version" in args["input_yaml"]
    assert isinstance(turn.replay, str)
