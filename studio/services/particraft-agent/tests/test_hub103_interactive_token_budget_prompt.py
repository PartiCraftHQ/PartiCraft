"""HUB-103 tests: interactive token budget confirmation via session/request_permission & preference switch."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from particraft_agent.agent import Agent, Session, _fmt_token_count
from particraft_agent.desktop import DesktopExtensions
from particraft_agent.model import ModelTurn
from particraft_agent.store import SessionStore
from particraft_agent.tools import Tool


class _CountingToolServer:
    def __init__(self) -> None:
        self.dispatched: list[tuple[str, dict]] = []

    async def request(self, method: str, params: dict, timeout: float = 60.0) -> dict:
        self.dispatched.append((str(params.get("name")), dict(params.get("arguments") or {})))
        return {
            "content": [{"type": "text", "text": "step complete"}],
            "structuredContent": {"ok": True, "step": len(self.dispatched)},
            "isError": False,
        }

    async def close(self) -> None:
        pass


def _attach_step_tool(session: Session, server: _CountingToolServer) -> None:
    session.tools["step_tool"] = Tool(
        server=server,
        name="step_tool",
        public_name="step_tool",
        description="Execute one simulation preparation step",
        schema={"type": "object", "properties": {"step": {"type": "integer"}}},
    )


def _assert_resumed_before_tool(outbox, rounds):
    resumed = []
    for index, message in enumerate(outbox):
        if message.get("method") == "session/request_permission":
            update = outbox[index + 1]["params"]["update"]
            assert update["sessionUpdate"] == "session_info_update"
            meta = update["_meta"]["particraft"]
            assert meta["activeRunId"]
            assert meta["turnStatus"]["reason"] == "awaiting_tool"
            resumed.append(meta["turnStatus"]["toolRounds"])
    assert resumed == rounds


async def _run_rpc_call(agent: Agent, req_id: int | str, method: str, params: dict, outbox: list[dict]) -> dict:
    """Send a JSON-RPC request through agent.receive(...) and await its matching response in outbox."""
    start_idx = len(outbox)
    agent.receive({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
    for _ in range(500):
        for idx in range(start_idx, len(outbox)):
            msg = outbox[idx]
            if msg.get("id") == req_id and "method" not in msg:
                assert "error" not in msg, f"Unexpected RPC error: {msg}"
                return msg["result"]
        await asyncio.sleep(0.005)
    raise AssertionError(f"Timed out waiting for RPC response to id={req_id} ({method})")


def test_hub103_token_count_formatting_and_nan_inf_threshold_guards(tmp_path: Path, monkeypatch) -> None:
    assert _fmt_token_count(3_000_000) == "3M"
    assert _fmt_token_count(1_500_000) == "1.5M"
    assert _fmt_token_count(300_000) == "300K"
    assert _fmt_token_count(600_000) == "600K"
    assert _fmt_token_count(110_000) == "110K"
    assert _fmt_token_count(950) == "950"

    store = SessionStore(tmp_path / "state")
    agent = Agent(None, lambda _: None, store=store)
    assert agent._resolve_max_turn_uncached_input_tokens({}) == 300_000

    for bad_val in (float("nan"), float("inf"), float("-inf"), -50):
        assert (
            agent._resolve_max_turn_uncached_input_tokens(
                {"PARTICRAFT_MAX_TURN_UNCACHED_INPUT_TOKENS": bad_val}
            )
            == 300_000
        )

    monkeypatch.setenv("PARTICRAFT_MAX_TURN_UNCACHED_INPUT_TOKENS", "nan")
    assert agent._resolve_max_turn_uncached_input_tokens({}) == 300_000
    monkeypatch.setenv("PARTICRAFT_MAX_TURN_UNCACHED_INPUT_TOKENS", "inf")
    assert agent._resolve_max_turn_uncached_input_tokens({}) == 300_000
    monkeypatch.setenv("PARTICRAFT_MAX_TURN_UNCACHED_INPUT_TOKENS", "0")
    assert agent._resolve_max_turn_uncached_input_tokens({}) == 0


def test_hub103_1_allow_once_continues_seamlessly_and_advances_watermark_to_2x(
    tmp_path: Path, monkeypatch
) -> None:
    """(1) allow_once dispatches current tool batch seamlessly (zero not_dispatched) and advances watermark to 2x."""
    monkeypatch.setenv("PARTICRAFT_MAX_TURN_UNCACHED_INPUT_TOKENS", "100000")

    class FourStepModel:
        name = "gpt-6.3-astra"
        provider_id = "chatgpt_codex"
        protocol = "chat"
        replay_scope = ("codex", "gpt-6.3-astra")
        reports_turn_status = True

        def __init__(self) -> None:
            self.calls_seen = 0

        async def complete(self, messages, tools, emit, **kwargs):
            idx = self.calls_seen
            self.calls_seen += 1
            if idx == 0:
                # +60K uncached (total 60K < 100K) -> no prompt
                return ModelTurn(
                    "",
                    [{"id": "tc_1", "type": "function", "function": {"name": "step_tool", "arguments": '{"step":1}'}}],
                    "tool_calls",
                    usage={"inputTokens": 160_000, "outputTokens": 80, "totalTokens": 160_080, "cacheReadTokens": 100_000},
                )
            if idx == 1:
                # +50K uncached (total 110K >= 100K) -> prompts #1 at 100K! User clicks allow_once -> watermark -> 200K
                return ModelTurn(
                    "",
                    [{"id": "tc_2", "type": "function", "function": {"name": "step_tool", "arguments": '{"step":2}'}}],
                    "tool_calls",
                    usage={"inputTokens": 170_000, "outputTokens": 80, "totalTokens": 170_080, "cacheReadTokens": 120_000},
                )
            if idx == 2:
                # +60K uncached (total 170K < 200K) -> must NOT prompt!
                return ModelTurn(
                    "",
                    [{"id": "tc_3", "type": "function", "function": {"name": "step_tool", "arguments": '{"step":3}'}}],
                    "tool_calls",
                    usage={"inputTokens": 180_000, "outputTokens": 80, "totalTokens": 180_080, "cacheReadTokens": 120_000},
                )
            if idx == 3:
                # +40K uncached (total 210K >= 200K) -> prompts #2 at 200K! User clicks allow_once -> watermark -> 300K
                return ModelTurn(
                    "",
                    [{"id": "tc_4", "type": "function", "function": {"name": "step_tool", "arguments": '{"step":4}'}}],
                    "tool_calls",
                    usage={"inputTokens": 180_000, "outputTokens": 80, "totalTokens": 180_080, "cacheReadTokens": 140_000},
                )
            assert len(tools) > 0
            reply = "四步离散与装配全部顺利执行完成。"
            await emit(reply)
            return ModelTurn(reply, [], "stop", usage={"inputTokens": 150_000, "outputTokens": 60, "cacheReadTokens": 140_000})

    async def scenario() -> None:
        outbox: list[dict] = []
        permission_prompts: list[dict] = []
        model = FourStepModel()
        store = SessionStore(tmp_path / "state")
        agent: Agent

        def on_write(msg: dict) -> None:
            outbox.append(msg)
            if msg.get("method") == "session/request_permission":
                permission_prompts.append(msg["params"])
                asyncio.get_running_loop().call_soon(
                    agent.receive,
                    {
                        "jsonrpc": "2.0",
                        "id": msg["id"],
                        "result": {"outcome": {"outcome": "selected", "optionId": "allow_once"}},
                    },
                )

        agent = Agent(model, on_write, store=store)
        try:
            await _run_rpc_call(agent, 1, "initialize", {"protocolVersion": 1}, outbox)
            new_res = await _run_rpc_call(agent, 2, "session/new", {"cwd": str(tmp_path), "mcpServers": []}, outbox)
            sid = new_res["sessionId"]
            sess = agent.sessions[sid]
            server = _CountingToolServer()
            _attach_step_tool(sess, server)

            prompt_res = await _run_rpc_call(
                agent,
                3,
                "session/prompt",
                {"sessionId": sid, "prompt": [{"type": "text", "text": "执行完整四步建模"}]},
                outbox,
            )
            assert prompt_res["stopReason"] == "end_turn"
            assert len(server.dispatched) == 4
            assert [args["step"] for _, args in server.dispatched] == [1, 2, 3, 4]

            # Prompted at 100K (110K actual) and 200K (210K actual), skipped at 170K!
            assert len(permission_prompts) == 2
            _assert_resumed_before_tool(outbox, [2, 4])
            p1, p2 = permission_prompts
            assert p1["toolCall"]["title"] == "token_budget_confirmation"
            assert p1["toolCall"]["toolCallId"].startswith("token-budget-")
            assert p1["toolCall"]["prompt"] == "当前对话 Token 消耗已超 100K（本轮已消耗 110K），是否继续？"
            assert p1["toolCall"]["rawInput"] == {"thresholdTokens": 100_000, "currentTokens": 110_000}
            assert [o["optionId"] for o in p1["options"]] == ["allow_once", "allow_always", "reject_once"]
            assert [o["name"] for o in p1["options"]] == ["继续", "本对话不再提示", "暂停并汇总"]

            assert p2["toolCall"]["prompt"] == "当前对话 Token 消耗已超 200K（本轮已消耗 210K），是否继续？"
            assert p2["toolCall"]["rawInput"] == {"thresholdTokens": 200_000, "currentTokens": 210_000}

            # Zero not_dispatched tool messages anywhere in session.messages!
            tool_rows = [m for m in sess.messages if m.get("role") == "tool"]
            assert len(tool_rows) == 4
            assert all("not_dispatched" not in m["content"] for m in tool_rows)
        finally:
            await agent.shutdown()

    asyncio.run(scenario())


def test_hub103_2_allow_always_mutes_current_session_across_rounds_and_turns(
    tmp_path: Path, monkeypatch
) -> None:
    """(2) allow_always sets session.metadata['tokenBudgetPromptMuted']=True and mutes subsequent prompts in session."""
    monkeypatch.setenv("PARTICRAFT_MAX_TURN_UNCACHED_INPUT_TOKENS", "100000")

    class MultiTurnHeavyModel:
        name = "gpt-6.3-astra"
        provider_id = "chatgpt_codex"
        protocol = "chat"
        replay_scope = ("codex", "gpt-6.3-astra")
        reports_turn_status = True

        def __init__(self) -> None:
            self.call_idx = 0

        async def complete(self, messages, tools, emit, **kwargs):
            idx = self.call_idx
            self.call_idx += 1
            if idx in (0, 1, 3):
                # Each tool call consumes 120K uncached (>= 100K threshold; idx 1 reaches 240K >= 200K)
                return ModelTurn(
                    "",
                    [{"id": f"tc_{idx}", "type": "function", "function": {"name": "step_tool", "arguments": f'{{"step":{idx}}}'}}],
                    "tool_calls",
                    usage={"inputTokens": 150_000, "outputTokens": 50, "totalTokens": 150_050, "cacheReadTokens": 30_000},
                )
            reply = f"完成阶段 {idx}"
            await emit(reply)
            return ModelTurn(reply, [], "stop", usage={"inputTokens": 50_000, "outputTokens": 40, "cacheReadTokens": 40_000})

    async def scenario() -> None:
        outbox: list[dict] = []
        permission_prompts: list[dict] = []
        model = MultiTurnHeavyModel()
        store = SessionStore(tmp_path / "state")
        agent: Agent

        def on_write(msg: dict) -> None:
            outbox.append(msg)
            if msg.get("method") == "session/request_permission":
                permission_prompts.append(msg["params"])
                asyncio.get_running_loop().call_soon(
                    agent.receive,
                    {
                        "jsonrpc": "2.0",
                        "id": msg["id"],
                        "result": {"outcome": {"outcome": "selected", "optionId": "allow_always"}},
                    },
                )

        agent = Agent(model, on_write, store=store)
        try:
            await _run_rpc_call(agent, 1, "initialize", {"protocolVersion": 1}, outbox)
            sid = (await _run_rpc_call(agent, 2, "session/new", {"cwd": str(tmp_path), "mcpServers": []}, outbox))["sessionId"]
            sess = agent.sessions[sid]
            server = _CountingToolServer()
            _attach_step_tool(sess, server)

            # Turn 1: prompts once on idx=0 (120K), user picks allow_always -> idx=1 (240K) runs with NO prompt
            res1 = await _run_rpc_call(
                agent,
                3,
                "session/prompt",
                {"sessionId": sid, "prompt": [{"type": "text", "text": "第一轮高消耗"}]},
                outbox,
            )
            assert res1["stopReason"] == "end_turn"
            assert sess.metadata.get("tokenBudgetPromptMuted") is True
            assert len(permission_prompts) == 1
            _assert_resumed_before_tool(outbox, [1])

            # Turn 2 in same session: idx=3 consumes another 120K uncached -> still muted, 0 new prompts!
            res2 = await _run_rpc_call(
                agent,
                4,
                "session/prompt",
                {"sessionId": sid, "prompt": [{"type": "text", "text": "第二轮继续高消耗"}]},
                outbox,
            )
            assert res2["stopReason"] == "end_turn"
            assert len(permission_prompts) == 1
            assert len(server.dispatched) == 3

            # Verify muted flag persisted in SQLite store
            saved = store.read(sid)
            assert saved is not None and saved[1]["metadata"].get("tokenBudgetPromptMuted") is True
        finally:
            await agent.shutdown()

    asyncio.run(scenario())


def test_hub103_3_reject_once_pauses_gracefully_with_wrap_up_and_zero_orphan_tool_calls(
    tmp_path: Path, monkeypatch
) -> None:
    """(3) reject_once records not_dispatched for every call in batch and runs tools=[] wrap-up summary."""
    monkeypatch.setenv("PARTICRAFT_MAX_TURN_UNCACHED_INPUT_TOKENS", "300000")
    wrap_tools_seen: list[int] = []

    class BatchPauseModel:
        name = "gpt-6.3-astra"
        provider_id = "chatgpt_codex"
        protocol = "chat"
        replay_scope = ("codex", "gpt-6.3-astra")
        reports_turn_status = True

        def __init__(self) -> None:
            self.call_idx = 0

        async def complete(self, messages, tools, emit, **kwargs):
            idx = self.call_idx
            self.call_idx += 1
            wrap_tools_seen.append(len(tools))
            if idx == 0:
                # Emit 2 parallel tool calls at 350K uncached (>= 300K default)
                return ModelTurn(
                    "",
                    [
                        {"id": "tc_batch_a", "type": "function", "function": {"name": "step_tool", "arguments": '{"step":1}'}},
                        {"id": "tc_batch_b", "type": "function", "function": {"name": "step_tool", "arguments": '{"step":2}'}},
                    ],
                    "tool_calls",
                    usage={"inputTokens": 400_000, "outputTokens": 100, "totalTokens": 400_100, "cacheReadTokens": 50_000},
                )
            assert tools == []
            summary = "已按您的选择暂停后续工具执行，汇总当前已完成进度。"
            await emit(summary)
            return ModelTurn(summary, [], "stop", usage={"inputTokens": 30_000, "outputTokens": 50, "cacheReadTokens": 20_000})

    async def scenario() -> None:
        outbox: list[dict] = []
        permission_prompts: list[dict] = []
        model = BatchPauseModel()
        agent: Agent

        def on_write(msg: dict) -> None:
            outbox.append(msg)
            if msg.get("method") == "session/request_permission":
                permission_prompts.append(msg["params"])
                asyncio.get_running_loop().call_soon(
                    agent.receive,
                    {
                        "jsonrpc": "2.0",
                        "id": msg["id"],
                        "result": {"outcome": {"outcome": "selected", "optionId": "reject_once"}},
                    },
                )

        agent = Agent(model, on_write)
        try:
            await _run_rpc_call(agent, 1, "initialize", {"protocolVersion": 1}, outbox)
            sid = (await _run_rpc_call(agent, 2, "session/new", {"cwd": str(tmp_path), "mcpServers": []}, outbox))["sessionId"]
            sess = agent.sessions[sid]
            server = _CountingToolServer()
            _attach_step_tool(sess, server)

            res = await _run_rpc_call(
                agent,
                3,
                "session/prompt",
                {"sessionId": sid, "prompt": [{"type": "text", "text": "执行批量任务"}]},
                outbox,
            )
            assert res["stopReason"] == "end_turn"
            assert len(permission_prompts) == 1
            assert permission_prompts[0]["toolCall"]["prompt"] == "当前对话 Token 消耗已超 300K（本轮已消耗 350K），是否继续？"
            assert len(server.dispatched) == 0
            assert len(wrap_tools_seen) == 2 and wrap_tools_seen[0] >= 1 and wrap_tools_seen[1] == 0

            # Verify every assistant tool_call has a matching tool response (zero orphans!)
            declared_ids = {
                tc["id"]
                for m in sess.messages
                if m.get("role") == "assistant"
                for tc in (m.get("tool_calls") or ())
            }
            tool_rows = {m["tool_call_id"]: json.loads(m["content"]) for m in sess.messages if m.get("role") == "tool"}
            assert declared_ids == {"tc_batch_a", "tc_batch_b"}
            assert set(tool_rows.keys()) == declared_ids
            for payload in tool_rows.values():
                assert payload["outcome"] == "not_dispatched"
                assert payload["reason"] == "turn_uncached_token_budget_exceeded"
            assert "暂停后续工具执行" in sess.messages[-1]["content"]
        finally:
            await agent.shutdown()

    asyncio.run(scenario())


def test_hub103_4_setting_switch_false_disables_all_prompts_and_interception(
    tmp_path: Path, monkeypatch
) -> None:
    """(4) PARTICRAFT_TOKEN_BUDGET_PROMPT_ENABLED=False (via prefs or env) completely disables prompts & blocking."""
    monkeypatch.setenv("PARTICRAFT_MAX_TURN_UNCACHED_INPUT_TOKENS", "50000")

    class HugeUncachedModel:
        name = "gpt-6.3-astra"
        provider_id = "chatgpt_codex"
        protocol = "chat"
        replay_scope = ("codex", "gpt-6.3-astra")
        reports_turn_status = True

        def __init__(self) -> None:
            self.idx = 0

        async def complete(self, messages, tools, emit, **kwargs):
            step = self.idx
            self.idx += 1
            if step < 2:
                return ModelTurn(
                    "",
                    [{"id": f"tc_{step}", "type": "function", "function": {"name": "step_tool", "arguments": "{}"}}],
                    "tool_calls",
                    usage={"inputTokens": 500_000, "outputTokens": 60, "totalTokens": 500_060, "cacheReadTokens": 0},
                )
            reply = "开关关闭状态下全程无阻断完成。"
            await emit(reply)
            return ModelTurn(reply, [], "stop", usage={"inputTokens": 500_000, "outputTokens": 40, "cacheReadTokens": 0})

    async def run_with_switch(*, use_pref_false: bool, env_val: str | None) -> tuple[int, int]:
        if env_val is not None:
            monkeypatch.setenv("PARTICRAFT_TOKEN_BUDGET_PROMPT_ENABLED", env_val)
        else:
            monkeypatch.delenv("PARTICRAFT_TOKEN_BUDGET_PROMPT_ENABLED", raising=False)

        sub_dir = tmp_path / f"run_{use_pref_false}_{env_val}"
        sub_dir.mkdir(parents=True, exist_ok=True)
        store = SessionStore(sub_dir / "state")
        outbox: list[dict] = []
        prompts: list[dict] = []
        model = HugeUncachedModel()

        def on_write(msg: dict) -> None:
            outbox.append(msg)
            if msg.get("method") == "session/request_permission":
                prompts.append(msg)

        async with httpx.AsyncClient(trust_env=False) as http_client:
            ext = DesktopExtensions(
                http_client,
                sub_dir / "state",
                model,  # type: ignore[arg-type]
                lambda k: store.preferences().get(k),
            )
            ext.model_for = lambda session=None: model  # type: ignore[method-assign]
            agent = Agent(model, on_write, store=store, extensions=ext)  # type: ignore[arg-type]
            try:
                await _run_rpc_call(agent, 1, "initialize", {"protocolVersion": 1}, outbox)
                # Default config/read returns True when unset
                if use_pref_false:
                    default_cfg = await _run_rpc_call(
                        agent, 10, "_particraft/config/read", {"key": "PARTICRAFT_TOKEN_BUDGET_PROMPT_ENABLED"}, outbox
                    )
                    assert default_cfg["value"] is True
                    await _run_rpc_call(
                        agent,
                        11,
                        "_particraft/config/upsert",
                        {"key": "PARTICRAFT_TOKEN_BUDGET_PROMPT_ENABLED", "value": False, "isSecret": False},
                        outbox,
                    )
                    updated_cfg = await _run_rpc_call(
                        agent, 12, "_particraft/config/read", {"key": "PARTICRAFT_TOKEN_BUDGET_PROMPT_ENABLED"}, outbox
                    )
                    assert updated_cfg["value"] is False

                sid = (
                    await _run_rpc_call(agent, 2, "session/new", {"cwd": str(sub_dir), "mcpServers": []}, outbox)
                )["sessionId"]
                server = _CountingToolServer()
                _attach_step_tool(agent.sessions[sid], server)
                res = await _run_rpc_call(
                    agent,
                    3,
                    "session/prompt",
                    {"sessionId": sid, "prompt": [{"type": "text", "text": "长流程执行"}]},
                    outbox,
                )
                assert res["stopReason"] == "end_turn"
                return len(prompts), len(server.dispatched)
            finally:
                await agent.shutdown()

    # Case A: Preference set to False via DesktopExtensions config/upsert
    assert asyncio.run(run_with_switch(use_pref_false=True, env_val=None)) == (0, 2)
    # Case B: Env var PARTICRAFT_TOKEN_BUDGET_PROMPT_ENABLED=0
    assert asyncio.run(run_with_switch(use_pref_false=False, env_val="0")) == (0, 2)
    # Case C: Env var PARTICRAFT_TOKEN_BUDGET_PROMPT_ENABLED=false
    assert asyncio.run(run_with_switch(use_pref_false=False, env_val="false")) == (0, 2)
