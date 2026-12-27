"""HUB-017 / HUB-104 tests: canonical PARTICRAFT_* preferences, _particraft/unstable/* RPC routing, _meta['particraft'], and solver-mcp env vars."""
from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest

import httpx

from particraft_agent.agent import Agent
from particraft_agent.desktop import DesktopExtensions
from particraft_agent.store import SessionStore


class _StubModel:
    name = "stub-model"
    replay_scope = ("stub", "stub-model")
    effort = "medium"

    async def complete(self, messages, tools, emit, replay=None, on_thought=None):
        if on_thought is not None:
            await on_thought("检查边界条件与网格参数。\n")
        await emit("已完成检查。")
        return SimpleNamespace(
            content="已完成检查。",
            calls=[],
            finish_reason="stop",
            replay=None,
            usage={"inputTokens": 120, "outputTokens": 30, "totalTokens": 150},
        )


class Hub017PartiCraftPreferencesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.state_dir = self.root / "state"
        self.store = SessionStore(self.state_dir)
        self.http_client = httpx.AsyncClient(trust_env=False)
        self.addAsyncCleanup(self.http_client.aclose)
        self.extensions = DesktopExtensions(
            self.http_client,
            self.state_dir,
            _StubModel(),  # type: ignore[arg-type]
            lambda k: self.store.preferences().get(k),
        )
        self.outbox: list[dict] = []
        self.agent = Agent(_StubModel(), self.outbox.append, store=self.store, extensions=self.extensions)  # type: ignore[arg-type]
        self.extensions.model_for = lambda session=None: _StubModel()  # type: ignore[method-assign]
        self.addAsyncCleanup(self.agent.shutdown)
        await self._rpc(1, "initialize", protocolVersion=1)

    async def _rpc(self, req_id: int, method: str, **params) -> dict:
        return await self.agent._dispatch(method, params)

    async def test_canonical_preferences_roundtrip_and_unstable_prefix(self) -> None:
        self.store.set_preference("PARTICRAFT_MODE", "approve")
        self.store.set_preference("PARTICRAFT_MAX_TURNS", 42)
        self.store.set_preference("PARTICRAFT_AUTO_COMPACT_THRESHOLD", 0.75)
        self.store.set_preference("PARTICRAFT_TOOL_PAIR_SUMMARIZATION", True)
        self.store.set_preference("PARTICRAFT_SLASH_COMMANDS_ENABLED", False)
        self.store.set_preference("thinking_effort", "low")

        self.assertEqual((await self._rpc(2, "_particraft/config/read", key="PARTICRAFT_MODE"))["value"], "approve")
        self.assertEqual(
            (await self._rpc(3, "_particraft/unstable/config/read", key="PARTICRAFT_MAX_TURNS"))["value"], 42
        )
        self.assertAlmostEqual(
            (await self._rpc(4, "_particraft/config/read", key="PARTICRAFT_AUTO_COMPACT_THRESHOLD"))["value"], 0.75
        )
        self.assertIs(
            (await self._rpc(5, "_particraft/config/read", key="PARTICRAFT_TOOL_PAIR_SUMMARIZATION"))["value"], True
        )
        self.assertIs(
            (await self._rpc(6, "_particraft/config/read", key="PARTICRAFT_SLASH_COMMANDS_ENABLED"))["value"], False
        )
        pref_read = await self._rpc(7, "_particraft/unstable/preferences/read", keys=[])
        self.assertEqual(pref_read["values"], [{"key": "particraftThinkingEffort", "value": "low"}])

        await self._rpc(8, "_particraft/unstable/config/upsert", key="PARTICRAFT_MODE", value="smart_approve", isSecret=False)
        await self._rpc(9, "_particraft/config/upsert", key="PARTICRAFT_MAX_TURNS", value=88, isSecret=False)
        await self._rpc(10, "_particraft/config/upsert", key="PARTICRAFT_AUTO_COMPACT_THRESHOLD", value=0.8, isSecret=False)
        await self._rpc(11, "_particraft/config/upsert", key="PARTICRAFT_TOOL_PAIR_SUMMARIZATION", value=False, isSecret=False)
        await self._rpc(12, "_particraft/config/upsert", key="PARTICRAFT_SLASH_COMMANDS_ENABLED", value=True, isSecret=False)
        await self._rpc(
            13, "_particraft/unstable/preferences/save", values=[{"key": "particraftThinkingEffort", "value": "high"}]
        )

        raw_db_prefs = self.store.preferences()
        self.assertEqual(raw_db_prefs["PARTICRAFT_MODE"], "smart_approve")
        self.assertEqual(raw_db_prefs["PARTICRAFT_MAX_TURNS"], 88)
        self.assertAlmostEqual(raw_db_prefs["PARTICRAFT_AUTO_COMPACT_THRESHOLD"], 0.8)
        self.assertIs(raw_db_prefs["PARTICRAFT_TOOL_PAIR_SUMMARIZATION"], False)
        self.assertIs(raw_db_prefs["PARTICRAFT_SLASH_COMMANDS_ENABLED"], True)
        self.assertEqual(raw_db_prefs["particraftThinkingEffort"], "high")
        self.assertNotIn("thinking_effort", raw_db_prefs)

        self.assertEqual((await self._rpc(15, "_particraft/unstable/config/read", key="PARTICRAFT_MAX_TURNS"))["value"], 88)
        self.assertEqual(
            (await self._rpc(16, "_particraft/preferences/read", keys=["particraftThinkingEffort"]))["values"],
            [{"key": "particraftThinkingEffort", "value": "high"}],
        )

    async def test_acp_meta_particraft_emission_and_usage_backfill(self) -> None:
        sid = (await self._rpc(20, "session/new", cwd=str(self.root), mcpServers=[]))["sessionId"]

        await self._rpc(
            21,
            "session/prompt",
            sessionId=sid,
            prompt=[{"type": "text", "text": "第一轮测试"}],
            _meta={"particraft": {"created": 1700001000, "messageId": "msg-pc-1"}},
        )
        await self._rpc(
            22,
            "session/prompt",
            sessionId=sid,
            prompt=[{"type": "text", "text": "第二轮测试"}],
            _meta={"particraft": {"created": 1700002000, "messageId": "msg-pc-2"}},
        )

        updates = [m["params"]["update"] for m in self.outbox if m.get("method") == "session/update"]
        self.assertTrue(updates)
        for upd in updates:
            meta = upd.get("_meta")
            if isinstance(meta, dict):
                self.assertIn("particraft", meta)

        _, saved_rec = self.store.read(sid)  # type: ignore[misc]
        user_entries = [h for h in saved_rec["history"] if h.get("sessionUpdate") == "user_message_chunk"]
        self.assertEqual([u["messageId"] for u in user_entries], ["msg-pc-1", "msg-pc-2"])
        self.assertTrue(all("particraft" in u["_meta"] for u in user_entries))

        hist_sid = "historical-meta-session"
        hist_payload = {
            "id": hist_sid,
            "cwd": str(self.root),
            "title": "历史会话",
            "created_at": "2026-11-01T00:00:00Z",
            "updated_at": "2026-11-01T00:05:00Z",
            "metadata": {"modelId": "m1", "providerId": "openai"},
            "messages": [
                {"role": "user", "content": "旧问题1"},
                {"role": "assistant", "content": "旧回答1"},
                {"role": "user", "content": "旧问题2"},
                {"role": "assistant", "content": "旧回答2"},
            ],
            "history": [
                {
                    "sessionUpdate": "user_message_chunk",
                    "content": {"type": "text", "text": "旧问题1"},
                    "_meta": {"particraft": {"created": 1700000010, "messageId": "old-u1"}},
                },
                {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": ""},
                    "_meta": {
                        "created": 1700000011,
                        "particraft": {"usage": {"inputTokens": 80, "outputTokens": 20, "totalTokens": 100}},
                    },
                },
                {
                    "sessionUpdate": "user_message_chunk",
                    "content": {"type": "text", "text": "旧问题2"},
                    "_meta": {"particraft": {"created": 1700000020, "messageId": "old-u2"}},
                },
            ],
        }
        self.store.write(hist_sid, 0, hist_payload)
        forked = await self._rpc(
            23,
            "session/fork",
            sessionId=hist_sid,
            cwd=str(self.root),
            _meta={"conversationBefore": 1700000020},
        )
        forked_rec = self.agent.find_record(forked["sessionId"])
        assert forked_rec is not None
        self.assertEqual([m["content"] for m in forked_rec["messages"] if m["role"] == "user"], ["旧问题1"])

        backfill_dir = self.root / "backfill-state"
        backfill_dir.mkdir()
        db_path = backfill_dir / "sessions.sqlite3"
        with closing(sqlite3.connect(db_path)) as conn, conn:
            conn.execute(
                "CREATE TABLE conversations (id TEXT PRIMARY KEY, version INTEGER NOT NULL, updated_at TEXT NOT NULL, payload TEXT NOT NULL)"
            )
            conn.execute(
                "INSERT INTO conversations VALUES (?, 1, ?, ?)",
                ("s-pc", "2026-11-01T00:06:00Z", json.dumps(hist_payload, ensure_ascii=False)),
            )
        _ = SessionStore(backfill_dir)
        with closing(sqlite3.connect(db_path)) as conn:
            totals = dict(conn.execute("SELECT session_id, total_tokens FROM usage_ledger").fetchall())
        self.assertEqual(totals, {"s-pc": 100})

    def test_solver_mcp_env_particraft_root_and_locale(self) -> None:
        import os
        from tianix_solver_mcp import discretization, native_geometry

        old_env = dict(os.environ)
        try:
            os.environ.pop("TIANIX_DATA_DIR", None)
            pc_root = self.root / "pc_profile" / "agent"
            os.environ["PARTICRAFT_PATH_ROOT"] = str(pc_root)
            self.assertEqual(native_geometry.native_data_root(), (pc_root.parent / "native-geometry").resolve())

            os.environ["PARTICRAFT_LOCALE"] = "en-US"
            self.assertTrue(discretization._is_english_locale())
            os.environ["PARTICRAFT_LOCALE"] = "zh-CN"
            self.assertFalse(discretization._is_english_locale())
        finally:
            os.environ.clear()
            os.environ.update(old_env)


if __name__ == "__main__":
    unittest.main()
