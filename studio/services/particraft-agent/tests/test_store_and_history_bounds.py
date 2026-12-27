"""HUB-025 WP-H regression tests: SessionStore.list_summaries() zero-payload parse, 32 KiB rawOutput bound & idle LRU."""
from __future__ import annotations

import asyncio
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from particraft_agent.agent import Agent, MAX_HISTORY_RAW_OUTPUT_BYTES, Session
from particraft_agent.store import SessionStore, timestamp


def test_session_store_list_summaries_migrates_legacy_db_and_skips_messages_payload(tmp_path: Path, monkeypatch) -> None:
    db_path = tmp_path / "sessions.sqlite3"
    huge_payload = {
        "id": "sess-legacy-1",
        "cwd": str(tmp_path),
        "title": "大型历史会话",
        "created_at": "2026-10-01T00:00:00.000+00:00",
        "updated_at": "2026-10-02T00:00:00.000+00:00",
        "metadata": {"modelId": "gpt-test", "projectId": "proj-1"},
        "messages": [{"role": "user", "content": "x" * 50_000}, {"role": "assistant", "content": "y" * 50_000}],
        "history": [{"sessionUpdate": "tool_call_update", "rawOutput": {"blob": "z" * 100_000}}],
    }
    # Create legacy 4-column table without summary columns
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute(
            "CREATE TABLE conversations (id TEXT PRIMARY KEY, version INTEGER NOT NULL, updated_at TEXT NOT NULL, payload TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT INTO conversations (id, version, updated_at, payload) VALUES (?, 1, ?, ?)",
            ("sess-legacy-1", huge_payload["updated_at"], json.dumps(huge_payload)),
        )

    store = SessionStore(tmp_path)
    # Write a second session via updated write()
    store.write(
        "sess-new-2",
        0,
        {
            "id": "sess-new-2",
            "cwd": str(tmp_path),
            "title": "新会话",
            "created_at": "2026-10-03T00:00:00.000+00:00",
            "updated_at": "2026-10-04T00:00:00.000+00:00",
            "metadata": {"modelId": "model-2"},
            "messages": [{"role": "user", "content": "hello"}],
            "history": [],
        },
    )

    # Verify list_summaries() NEVER parses huge messages/history strings!
    real_loads = json.loads

    def guarded_loads(s, *args, **kwargs):
        assert len(s) < 2048, f"list_summaries unexpectedly deserialized large JSON ({len(s)} chars)"
        return real_loads(s, *args, **kwargs)

    monkeypatch.setattr("particraft_agent.store.json.loads", guarded_loads)
    summaries = store.list_summaries()
    assert [s["id"] for s in summaries] == ["sess-new-2", "sess-legacy-1"]
    assert summaries[0]["message_count"] == 1
    assert summaries[1]["message_count"] == 2
    assert summaries[1]["title"] == "大型历史会话"
    assert summaries[1]["metadata"]["projectId"] == "proj-1"
    assert "messages" not in summaries[1]
    assert "history" not in summaries[1]

    # Verify Agent._list() uses list_summaries() cleanly
    events: list[dict] = []
    agent = Agent(None, events.append, store=store)
    listed = agent._list({})
    assert len(listed["sessions"]) == 2
    assert listed["sessions"][1]["_meta"]["messageCount"] == 2


def test_bound_raw_output_truncates_to_32kib_and_preserves_diagnostics(tmp_path: Path) -> None:
    events: list[dict] = []
    agent = Agent(None, events.append)
    sess = Session("sess-bound-1", cwd=str(tmp_path))

    oversized = {
        "isError": True,
        "code": "SOLVER_FAILED",
        "exitCode": -1073741819,
        "message": "Native solver crashed",
        "structuredContent": {
            "ok": False,
            "status": "failed",
            "big_array": list(range(50_000)),
            "huge_log": "ERR " * 40_000,
        },
    }
    agent.update(sess, "tool_call_update", toolCallId="call-1", status="failed", rawOutput=oversized)
    stored_raw = sess.history[-1]["rawOutput"]
    encoded = json.dumps(stored_raw, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    assert len(encoded) <= MAX_HISTORY_RAW_OUTPUT_BYTES
    assert stored_raw.get("truncated") is True
    assert stored_raw.get("isError") is True
    assert stored_raw.get("code") == "SOLVER_FAILED"


def test_agent_idle_session_lru_eviction_closes_idle_and_keeps_active(tmp_path: Path) -> None:
    async def _run() -> None:
        events: list[dict] = []
        store = SessionStore(tmp_path / "db")
        work_dir = tmp_path / "ws"
        work_dir.mkdir()
        agent = Agent(None, events.append, store=store, max_idle_sessions=3)

        closed_ids: list[str] = []

        async def _make_session(idx: int) -> Session:
            sess = await agent._new_session({"cwd": str(work_dir), "mcpServers": []})
            orig_close = sess.close

            async def _tracked_close(sid=sess.id, orig=orig_close):
                closed_ids.append(sid)
                await orig()

            sess.close = _tracked_close  # type: ignore[method-assign]
            return sess

        s0 = await _make_session(0)
        # Mark s0 as actively running a prompt so LRU must NOT evict it!
        s0.active_prompt = asyncio.create_task(asyncio.sleep(10))
        try:
            s1 = await _make_session(1)
            s2 = await _make_session(2)
            s3 = await _make_session(3)
            # Touch s1 so s2 becomes the oldest idle session
            agent._touch_session(s1.id)
            s4 = await _make_session(4)

            assert s0.id in agent.sessions  # active prompt never evicted
            assert s2.id not in agent.sessions  # oldest idle evicted
            assert s2.id in closed_ids
            assert s1.id in agent.sessions
            assert s3.id in agent.sessions
            assert s4.id in agent.sessions
        finally:
            s0.active_prompt.cancel()
            await asyncio.gather(s0.active_prompt, return_exceptions=True)
            await agent.shutdown()

    asyncio.run(_run())
