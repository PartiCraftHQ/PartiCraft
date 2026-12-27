"""Persistent desktop transport and historical text migration tests."""

import asyncio
from contextlib import closing
import json
import os
from pathlib import Path
import secrets
import sqlite3
import sys
import tempfile
import unittest

from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus

from particraft_agent.desktop import protect
from particraft_agent.store import SessionStore


class DesktopTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        handle = tempfile.TemporaryDirectory()
        self.addCleanup(handle.cleanup)
        self.directory = Path(handle.name)
        self.state_dir = self.directory / "state"
        self.token = secrets.token_hex(32)

    async def start(self):
        root = Path(__file__).resolve().parents[1]
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-B", "-m", "particraft_agent", "--websocket", "--state-dir", str(self.state_dir),
            cwd=self.directory,
            env=dict(os.environ, PYTHONPATH=str(root / "src"), PARTICRAFT_AGENT_LOCAL_TOKEN=self.token,
                     PARTICRAFT_AGENT_ORIGIN="null", PARTICRAFT_AGENT_BASE_URL="", PARTICRAFT_AGENT_MODEL="",
                     PARTICRAFT_RUNTIME_ROOT=str(self.directory / "empty-runtime")),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        )
        self.addAsyncCleanup(self.stop, process)
        address = json.loads(await asyncio.wait_for(process.stdout.readline(), 8))
        return f"ws://127.0.0.1:{address['port']}/acp/{self.token}", process

    async def stop(self, process):
        if process.returncode is None:
            process.stdin.close()
            try:
                await asyncio.wait_for(process.communicate(), 8)
            except TimeoutError:
                process.kill()
                await process.communicate()
            self.assertEqual(process.returncode, 0)

    async def request(self, socket, identity, method, **params):
        await socket.send(json.dumps({"jsonrpc": "2.0", "id": identity, "method": method, "params": params}))
        response = json.loads(await asyncio.wait_for(socket.recv(), 8))
        self.assertEqual(response["id"], identity)
        self.assertNotIn("error", response)
        return response["result"]

    def test_image_page_snapshot(self):
        from unittest.mock import patch
        from particraft_agent.agent import Session
        from particraft_agent import state_ledger as ledger

        image = dict(mimeType="image/png", data="abcd" * 300000)
        session = Session("A", cwd=str(self.directory), messages=[dict(role="tool", content="", _images=[image])])
        params = dict(handle=ledger.refs(session, 0)[1]["handle"], limit=8192)
        cache = {}
        with patch.object(ledger, "evidence", wraps=ledger.evidence) as build:
            parts = []
            while True:
                page = ledger.evidence_page(session, params, cache)
                parts.append(page["text"])
                if page["next"] is None:
                    break
                params["start"] = page["next"]
            self.assertEqual(json.loads("".join(parts)), image)
            self.assertEqual(build.call_count, 1)
            self.assertFalse(cache)
        params["start"] = 0
        ledger.evidence_page(session, params, cache)
        image["data"] = "changed"
        self.assertEqual(ledger.evidence_page(session, params, cache), {"error": "evidence_unavailable"})
        self.assertFalse(cache)

    async def test_evidence_lease(self):
        from particraft_agent.agent import Agent, Session
        from particraft_agent.state_ledger import refs

        store = SessionStore(self.state_dir)
        raw = "????" * 3000 + " Bearer abcdefghijklmnopqrstuvwxyz"
        for sid in ("A", "B"):
            session = Session(sid, cwd=str(self.directory), messages=[dict(role="tool", content=raw)])
            store.write(sid, 0, Agent.record(session))
        before = store.read("A")
        handle = refs(Session(**before[1]), 0)[0]["handle"]
        method = "_particraft/session/read-evidence"
        old = None
        for _ in range(2):
            url, process = await self.start()
            async with connect(url, origin="null") as socket:
                await self.request(socket, 1, "initialize", protocolVersion=1)

                async def bind(sid):
                    reply = await self.request(socket, 2, "session/resume", sessionId=sid,
                                               cwd=str(self.directory), mcpServers=[], _meta={"evidenceLease": True})
                    return reply["_meta"]["evidenceLease"]

                async def read(token, **kwargs):
                    return await self.request(socket, 3, method, lease=token, **{"handle": handle, **kwargs})

                lease = await bind("A")
                if old:
                    self.assertEqual(await read(old), {"error": "lease_expired"})
                first = await read(lease, limit=2)
                self.assertEqual(first["text"], "??")
                second = await read(lease, start=first["next"], limit=8192)
                last = await read(lease, start=second["next"])
                self.assertIsNone(last["next"])
                self.assertEqual(first["text"] + second["text"] + last["text"],
                                 "????" * 3000 + " Bearer [REDACTED]")
                for extra in (dict(root="x"), dict(sessionId="B"), dict(limit=8193), dict(start=True)):
                    self.assertEqual(await read(lease, **extra), {"error": "invalid_request"})
                self.assertEqual(await read(lease, handle=handle[:-2] + "xx"), {"error": "evidence_unavailable"})
                stale = handle[:-1] + ("0" if handle[-1] != "0" else "1")
                self.assertEqual(await read(lease, handle=stale), {"error": "evidence_unavailable"})
                await self.request(socket, 4, "session/close", sessionId="A")
                self.assertEqual(await read(lease), {"error": "lease_expired"})
                lease = await bind("A")
                old = await bind("B")
                self.assertEqual(await read(lease), {"error": "lease_expired"})
                self.assertEqual(await read(old), {"error": "evidence_unavailable"})
                self.assertEqual(store.read("A"), before)
            await self.stop(process)

    async def test_origin_and_token_are_required(self):
        url, _ = await self.start()
        with self.assertRaises(InvalidStatus):
            async with connect(url, origin="https://unrelated.test"):
                self.fail("A foreign origin connected.")
        with self.assertRaises(InvalidStatus):
            async with connect(url + "incorrect", origin="null"):
                self.fail("An incorrect token connected.")
        async with connect(url, origin="null") as socket:
            info = await self.request(socket, 1, "initialize", protocolVersion=1)
            self.assertEqual(info["agentInfo"]["name"], "particraft-agent")

    async def test_session_is_restored_after_process_restart(self):
        url, process = await self.start()
        async with connect(url, origin="null") as socket:
            await self.request(socket, 1, "initialize", protocolVersion=1)
            await self.request(socket, 12, "_particraft/config/upsert", key="telemetry_enabled", value=True)
            created = await self.request(socket, 2, "session/new", cwd=str(self.directory), mcpServers=[])
            session = created["sessionId"]
            await self.request(socket, 3, "_particraft/session/rename", sessionId=session, title="Saved test")
        await self.stop(process)
        url, _ = await self.start()
        async with connect(url, origin="null") as socket:
            initialize = await self.request(socket, 1, "initialize", protocolVersion=1)
            self.assertTrue(initialize["agentCapabilities"]["loadSession"])
            config = await self.request(socket, 12, "_particraft/config/read-all")
            self.assertTrue(config["config"]["telemetry_enabled"])
            dictation = await self.request(socket, 13, "_particraft/dictation/config")
            self.assertEqual(set(dictation["providers"]), {"openai", "groq", "elevenlabs", "model"})
            self.assertFalse(any(item["configured"] for item in dictation["providers"].values()))
            scheduled = await self.request(socket, 14, "_particraft/schedules/list")
            self.assertEqual(scheduled["jobs"], [])
            loaded = await self.request(socket, 2, "session/load", sessionId=session, cwd=str(self.directory), mcpServers=[])
            self.assertEqual(loaded["_meta"]["workingDir"], str(self.directory))
            listing = await self.request(socket, 3, "session/list")
            self.assertEqual([(row["sessionId"], row["title"]) for row in listing["sessions"]], [(session, "Saved test")])
            duplicate = await self.request(socket, 10, "session/fork", sessionId=session, cwd=str(self.directory))
            self.assertNotEqual(duplicate["sessionId"], session)
            await self.request(socket, 11, "session/delete", sessionId=duplicate["sessionId"])
            await self.request(socket, 4, "session/delete", sessionId=session)
            self.assertEqual((await self.request(socket, 5, "session/list"))["sessions"], [])


class ImportTest(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows desktop credential storage")
    def test_credentials_can_be_protected_under_the_windows_profile(self):
        original = b"fixture-key"
        encoded = protect(original, True)
        self.assertNotIn(original, encoded)
        self.assertEqual(protect(encoded, False), original)

    def test_migration_preserves_public_text_and_ids_once(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            previous = root / "previous.db"
            with closing(sqlite3.connect(previous)) as connection, connection:
                connection.executescript("""
                    CREATE TABLE sessions (
                        id TEXT, name TEXT, working_dir TEXT, created_at TEXT, updated_at TEXT, project_id TEXT, user_set_name INTEGER
                    );
                    CREATE TABLE messages (
                        id INTEGER, message_id TEXT, session_id TEXT, role TEXT,
                        content_json TEXT, metadata_json TEXT, created_timestamp INTEGER
                    );
                """)
                connection.execute(
                    "INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?)",
                    ("old-session", "Saved title", str(root), "2026-01-01", "2026-01-02", "project-1", 1),
                )
                messages = [
                    ("m-1", "user", [{"type": "text", "text": "公开问题"}], {}),
                    ("m-2", "assistant", [
                        {"type": "thinking", "thinking": "discard original private reasoning"},
                        {"type": "text", "text": "assistant-only", "annotations": {"audience": ["assistant"]}},
                        {"type": "text", "text": "公开回答"},
                    ], {}),
                    ("m-3", "assistant", [{"type": "text", "text": "not user-visible"}], {"userVisible": False}),
                ]
                for index, (identity, role, content, metadata) in enumerate(messages):
                    connection.execute("INSERT INTO messages VALUES (?, ?, ?, ?, ?, ?, ?)", (
                        index, identity, "old-session", role, json.dumps(content), json.dumps(metadata), index,
                    ))
            original = previous.read_bytes()
            store = SessionStore(root / "agent")
            self.assertEqual(store.import_text_history(previous), 1)
            version, record = store.read("old-session")
            self.assertEqual(record["title"], "Saved title")
            self.assertEqual([event["messageId"] for event in record["history"]], ["m-1", "m-2"])
            self.assertEqual([message["content"] for message in record["messages"]], ["公开问题", "公开回答"])
            store.delete("old-session", version)
            self.assertEqual(store.import_text_history(previous), 0)
            self.assertEqual(store.list(), [])
            self.assertEqual(previous.read_bytes(), original)
