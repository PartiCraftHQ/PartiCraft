"""Offline tests for HUB-087 J0 local itemized metering and trigger-reason attribution."""
from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path

import httpx
import pytest

from particraft_agent.agent import Agent, Session
from particraft_agent.model import Model
from particraft_agent.model_protocol import ModelTurn
from particraft_agent.store import SessionStore
from particraft_agent.telemetry import (
    TRIGGER_REASONS,
    classify_trigger_reason,
    measure_request_segments,
    replay_offline_trajectory,
)
from tianix_solver_mcp.host_public_contracts import validate_telemetry_record


def test_legacy_usage_ledger_migrates_without_losing_rows(tmp_path: Path):
    db_path = tmp_path / "sessions.sqlite3"
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE conversations (
            id TEXT PRIMARY KEY,
            version INTEGER NOT NULL,
            updated_at TEXT NOT NULL,
            payload TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE usage_ledger (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            model TEXT,
            provider TEXT,
            created_timestamp INTEGER NOT NULL,
            input_tokens INTEGER NOT NULL DEFAULT 0,
            output_tokens INTEGER NOT NULL DEFAULT 0,
            total_tokens INTEGER NOT NULL DEFAULT 0,
            cost_source TEXT
        )
    """)
    conn.execute(
        "INSERT INTO usage_ledger (session_id, model, provider, created_timestamp, input_tokens, output_tokens, total_tokens, cost_source) "
        "VALUES ('legacy-s1', 'gpt-old', 'openai', 1766000000, 1000, 200, 1200, 'live')"
    )
    conn.commit()
    conn.close()

    store = SessionStore(tmp_path)
    # Legacy call signature remains 100% compatible
    store.record_usage(
        "legacy-s1",
        model="gpt-old",
        provider="openai",
        created_timestamp=1766000010,
        usage={"inputTokens": 500, "outputTokens": 100, "totalTokens": 600, "cacheReadTokens": 120},
    )
    records = store.list_usage_records("legacy-s1")
    assert len(records) == 2
    assert records[0]["input_tokens"] == 1000
    assert records[1]["cache_read_tokens"] == 120
    for rec in records:
        assert validate_telemetry_record(rec) == []


def test_metering_distinguishes_logical_turns_and_physical_retries(tmp_path: Path):
    calls: list[dict] = []

    class _FakeModel:
        replay_scope = ("fake", "test-model")
        reports_turn_status = True
        supports_thought_callback = True
        allow_mock_title_summary = True

        def __init__(self):
            self._step = 0
            self._last_title_usage = None
            self._last_title_messages = None

        async def summarize_title(self, user_text: str) -> str | None:
            self._last_title_usage = {"inputTokens": 120, "outputTokens": 12, "totalTokens": 132}
            self._last_title_messages = [
                {"role": "system", "content": "title"},
                {"role": "user", "content": user_text[:50]},
            ]
            return "Synthetic Title"

        async def complete(self, messages, tools, emit, *, replay=None, on_thought=None):
            calls.append({"messages": messages, "tools": tools})
            self._step += 1
            if self._step == 1:
                return ModelTurn(
                    "",
                    [{"id": "c1", "type": "function", "function": {"name": "validate_solver_input", "arguments": "{}"}}],
                    "tool_calls",
                    usage={"inputTokens": 400, "outputTokens": 20, "totalTokens": 420, "cacheReadTokens": 100},
                    attempts=[
                        {"attempt_id": "att-1a", "attempt_index": 0, "retry_reason": None, "status_code": 503},
                        {"attempt_id": "att-1b", "attempt_index": 1, "retry_reason": "transport_retry", "status_code": 200},
                    ],
                )
            if self._step == 2:
                return ModelTurn(
                    "",
                    [{"id": "c2", "type": "function", "function": {"name": "validate_solver_input", "arguments": "{}"}}],
                    "tool_calls",
                    usage={"inputTokens": 500, "outputTokens": 20, "totalTokens": 520},
                )
            if self._step == 3:
                return ModelTurn(
                    "partial",
                    [],
                    "length",
                    usage={"inputTokens": 600, "outputTokens": 20, "totalTokens": 620},
                    truncation_feedback="truncated tool call",
                )
            await emit("Final synthetic answer")
            return ModelTurn(
                "Final synthetic answer",
                [],
                "stop",
                usage={"inputTokens": 700, "outputTokens": 40, "totalTokens": 740, "cacheReadTokens": 300},
            )

    async def _run():
        store = SessionStore(tmp_path)
        fake_model = _FakeModel()
        agent = Agent(fake_model, lambda _: None, store=store)
        session = Session("sess-j0-1", str(tmp_path))
        class OfflineValidation:
            name = "validate_solver_input"

            def model_tool(self):
                return {"type": "function", "function": {"name": self.name, "parameters": {"type": "object"}}}

            async def call(self, args, **kwargs):
                return {"structuredContent": {"ok": False, "code": "INVALID_INPUT"}}

        session.tools[OfflineValidation.name] = OfflineValidation()
        session.always_allowed_tools.add(OfflineValidation.name)
        agent.sessions[session.id] = session
        session.system_prompts["base"] = "offline fixture"
        session.metadata["modelId"] = "test-model"
        session.metadata["providerId"] = "openai"
        stop = await agent._prompt(session, [{"type": "text", "text": "Please run synthetic diagnosis check for J0"}])
        assert stop == "end_turn"
        if session.title_task is not None:
            await session.title_task
        return store, session

    store, session = asyncio.run(_run())
    records = store.list_usage_records(session.id)
    reasons = [r["trigger_reason"] for r in records]
    assert "new_turn" in reasons
    assert "transport_retry" in reasons
    assert "tool_loop" in reasons
    assert "correction" in reasons
    assert "truncation_continue" in reasons
    assert "title" in reasons
    # Distinct attempt IDs on retry sharing the same model_turn_id
    retry_row = next(r for r in records if r["trigger_reason"] == "transport_retry")
    first_row = next(r for r in records if r["trigger_reason"] == "new_turn")
    assert first_row["model_turn_id"] == retry_row["model_turn_id"]
    assert first_row["attempt_id"] != retry_row["attempt_id"]
    assert first_row["user_action_id"] == retry_row["user_action_id"]
    # Zero raw prompt text stored anywhere in serialized telemetry records
    raw_dump = json.dumps(records, ensure_ascii=False)
    assert "Please run synthetic diagnosis check" not in raw_dump
    assert "Final synthetic answer" not in raw_dump
    for rec in records:
        assert validate_telemetry_record(rec) == []
        if rec["trigger_reason"] != "title":
            assert rec["seg1_system_bytes"] > 0
            assert rec["seg5_active_bytes"] > 0
            assert rec["est_input_tokens"] > 0


def test_model_complete_records_image_fallback_and_transport_retry():
    attempt_num = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempt_num
        attempt_num += 1
        if attempt_num == 1:
            return httpx.Response(
                400,
                json={"error": {"message": "This model does not support image_url inputs"}},
            )
        if attempt_num == 2:
            return httpx.Response(
                503,
                headers={"Retry-After": "0"},
                json={"error": {"message": "temporarily unavailable"}},
            )
        sse = (
            'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":null}]}\n\n'
            'data: {"choices":[{"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":100,"completion_tokens":10,"total_tokens":110}}\n\n'
            'data: [DONE]\n\n'
        )
        return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})

    async def _run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            model = Model(
                client,
                "https://api.openai.com/v1",
                "gpt-4o",
                "sk-test",
                provider_id="openai",
            )
            model.supports_vision = True
            messages = [
                {
                    "role": "user",
                    "content": "inspect",
                    "_images": [{"mimeType": "image/png", "data": "AAAA"}],
                }
            ]
            chunks: list[str] = []

            async def emit(text: str):
                chunks.append(text)

            return await model.complete(messages, [], emit)

    turn = asyncio.run(_run())
    assert turn.content == "ok"
    assert isinstance(turn.attempts, list) and len(turn.attempts) == 3
    assert turn.attempts[0]["retry_reason"] is None
    assert turn.attempts[0]["status_code"] == 400
    assert turn.attempts[1]["retry_reason"] == "image_fallback_retry"
    assert turn.attempts[1]["include_images"] is False
    assert turn.attempts[1]["status_code"] == 503
    assert turn.attempts[2]["retry_reason"] == "transport_retry"
    assert turn.attempts[2]["status_code"] == 200


def test_offline_trajectory_replay_and_trigger_classifier():
    assert classify_trigger_reason(round_index=0, is_schedule=True) == "schedule"
    assert classify_trigger_reason(round_index=0, is_await_resume=True) == "await_resume"
    assert classify_trigger_reason(round_index=5, is_wrap=True) == "wrap"
    assert set(TRIGGER_REASONS) >= {
        "new_turn",
        "await_resume",
        "tool_loop",
        "correction",
        "truncation_continue",
        "wrap",
        "title",
        "schedule",
        "transport_retry",
        "image_fallback_retry",
    }

    # Synthetic 20-round structure mirroring DIAG_20261219 (6 silent wait polls out of 20 rounds)
    synthetic_rounds = []
    for i in range(20):
        is_wait = i in {5, 7, 9, 11, 13, 16}
        synthetic_rounds.append({
            "trigger_reason": "new_turn" if i == 0 else "tool_loop",
            "active_bytes": 180000 + i * 2500,
            "image_count": 0,
            "is_silent_wait_poll": is_wait,
            "input_tokens": 102000 + i * 950,
            "cache_read_tokens": 12000 if i > 0 else 0,
        })
    report = replay_offline_trajectory(synthetic_rounds, system_bytes=12000, tools_bytes=28000)
    assert report["round_count"] == 20
    assert report["silent_wait_rounds"] == 6
    assert report["silent_wait_est_input_tokens"] > 0
    assert report["total_est_input_tokens"] > report["silent_wait_est_input_tokens"]
    assert "new_turn" in report["by_trigger_reason"]
    assert "tool_loop" in report["by_trigger_reason"]

    segs = measure_request_segments(
        [{"role": "system", "content": "sys"}],
        [{"type": "function", "function": {"name": "t1"}}],
        [{"role": "user", "content": "hi", "_images": [{"mimeType": "image/png", "data": "AA=="}]}],
    )
    assert segs["image_count"] == 1
    assert segs["seg1_system_bytes"] > 0
    assert segs["seg2_tools_bytes"] > 0
    assert segs["seg5_active_bytes"] > 0


def test_host_event_detection():
    from particraft_agent.telemetry import detect_await_resume_prompt
    for kind in ("authorized_job_follow_up", "authorized_project_python_follow_up"):
        assert detect_await_resume_prompt("<turn-context>" + json.dumps({"type": kind}) + "</turn-context>")
    assert not detect_await_resume_prompt("Explain <turn-context> task follow_up")


def test_wrap_uses_same_prefix_without_old_images():
    calls = []

    class Offline:
        replay_scope = "offline"
        async def complete(self, messages, tools, emit, **kwargs):
            calls.append(messages)
            if len(calls) == 1:
                return ModelTurn("", [{"id": "x", "function": {"name": "absent", "arguments": "{}"}}], "tool_calls")
            return ModelTurn("done", [], "stop")

    model = Offline()
    agent = Agent(model, lambda _: None)
    agent.MAX_TURN_REQUESTS = 1
    session = Session("wrap", system_prompts={"base": "stable"})
    session.messages = [{"role": "user", "content": str(i)} for i in range(5)]
    session.messages[0]["_images"] = [{"data": "old-image"}]
    asyncio.run(agent._run_model(session, model))
    assert len(calls) == 2
    assert calls[0][0] == calls[1][0] and calls[0][0]["content"].startswith("stable")
    assert "old-image" not in json.dumps(calls)
    assert session.messages[0]["_images"]


def test_silent_wait_runs_no_extra_model_rounds():
    name = "get_project_python_task"
    queries = []
    requests = []

    class Reader:
        def model_tool(self):
            return {"type": "function", "function": {"name": name, "parameters": {"type": "object"}}}

        async def call(self, args, **kwargs):
            queries.append(args)
            return {"structuredContent": {"ok": True, "task": {"task_id": "python-a",
                    "status": "running" if len(queries) < 3 else "completed"}}}

    class Offline:
        replay_scope = "offline"

        async def complete(self, messages, tools, emit, **kwargs):
            requests.append(len(queries))
            if len(requests) == 1:
                return ModelTurn("", [{"id": "c", "function": {"name": name,
                    "arguments": json.dumps({"wait_seconds": 1})}}], "tool_calls")
            return ModelTurn("done", [], "stop")

    model = Offline()
    session = Session("wait", messages=[{"role": "user", "content": "wait"}])
    session.tools[name] = Reader()
    session.tools[name].name = name
    session.always_allowed_tools.add(name)
    asyncio.run(Agent(model, lambda _: None)._run_model(session, model))
    assert requests == [0, 3]


def test_rejected_model_request_is_metered(tmp_path):
    from particraft_agent.model_protocol import ModelError

    async def run():
        store = SessionStore(tmp_path)
        transport = httpx.MockTransport(lambda _: httpx.Response(403, json={"error": {"message": "denied"}}))
        async with httpx.AsyncClient(transport=transport) as client:
            model = Model(client, "https://api.openai.com/v1", "gpt-4o", "sk-test", provider_id="openai")
            agent = Agent(model, lambda _: None, store=store)
            session = Session("denied", messages=[{"role": "user", "content": "hello"}])
            try:
                await agent._run_model(session, model)
            except ModelError:
                pass
            else:
                raise AssertionError("expected model failure")
            records = store.list_usage_records(session.id)
            assert [r["trigger_reason"] for r in records] == ["new_turn"]

    asyncio.run(run())


def test_resume_message_id_is_consumed_once_but_new_action_runs(tmp_path):
    calls = []

    class Offline:
        replay_scope = "offline"

        async def complete(self, messages, tools, emit, **kwargs):
            calls.append(messages)
            return ModelTurn("done", [], "stop")

    async def run():
        agent = Agent(Offline(), lambda _: None)
        session = Session("resume", str(tmp_path))
        prompt = [{"type": "text", "text": '<turn-context>{"type":"authorized_project_python_follow_up"}</turn-context>'}]
        for key in ("event-1", "event-1", "event-2"):
            await agent._prompt(session, prompt, meta={"particraft": {"messageId": key}})
        assert len(calls) == 2

    asyncio.run(run())


def test_nonblocking_queries_and_parallel_work_are_not_intercepted():
    class Reader:
        async def call(self, *args, **kwargs):
            raise AssertionError("unexpected wait")

    async def run():
        session = Session("nonblocking")
        name = "get_project_python_task"
        session.tools[name] = Reader()
        agent = Agent(None, lambda _: None)
        outcome = {"ok": True, "task": {"status": "running", "task_id": "a", "unchanged": True}}
        for args, seen in [({"wait_seconds": 0}, {}), ({"wait_seconds": 1}, None)]:
            assert await agent._wait_python(session, name, args, outcome, "id", seen, {}) is outcome

    asyncio.run(run())


@pytest.mark.parametrize("authorized", [False, True])
def test_live_dispatch_check(authorized):
    class Reader:
        async def call(self, args, meta):
            assert meta["python-dispatch-seq"] == 2 and meta["python-wait-revision"] == 1
            assert args == {"task_id": "a", "wait_seconds": 0}
            return {"continuation_claimed": authorized}

    session = Session("live")
    name = "get_project_python_task"
    session.tools[name] = Reader()
    outcome = {"ok": True, "continuation_claimed": True, "intent_revision": 1,
               "task": {"status": "completed", "task_id": "a", "seq": 2}}
    result = asyncio.run(Agent(None, lambda _: None)._wait_python(
        session, name, {}, outcome, "id", {}, {"python-wait-owner": "id"}))
    assert result["continuation_claimed"] is authorized
