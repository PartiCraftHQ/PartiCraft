"""Offline integration checks for the Studio independent ACP display/activation split."""

import asyncio
import json
import sqlite3
import time
from unittest.mock import patch

import pytest

from particraft_agent.agent import Agent, RpcError
from particraft_agent.desktop import DesktopExtensions
from particraft_agent.store import SessionStore, timestamp

INFO = "_particraft/unstable/session/info"


def fixture(path, count=10000):
    now = timestamp()
    messages = []
    history = []
    for i in range(count):
        role = "agent" if i % 2 else "user"
        text = f'{i} escaped \\" ] [ {{ }} 中文'
        messages.append(dict(role="assistant" if i % 2 else "user", content=text))
        history.append(dict(sessionUpdate=role + "_message_chunk", content=dict(type="text", text=text),
                            _meta=dict(particraft=dict(messageId=str(i), created=1700000000 + i))))
    return dict(id="s", cwd=str(path.resolve()), created_at=now, updated_at=now, title="needle",
                metadata={}, messages=messages, history=history, system_prompts={"private": "secret ] }"})


def test_window_activation(tmp_path):
    async def run():
        store = SessionStore(tmp_path)
        original = fixture(tmp_path)
        store.write("s", 0, original)
        sent = []
        start = time.perf_counter()
        store = SessionStore(tmp_path)
        agent = Agent(None, sent.append, store, extensions=DesktopExtensions(None, tmp_path, None))
        rpc = agent._dispatch
        await rpc("initialize", {"protocolVersion": 1})
        print("restart ms", (time.perf_counter() - start) * 1000)
        with patch.object(store, "read", wraps=store.read) as read:
            assert (await rpc("session/list", {"_meta": {"query": "needle"}}))["sessions"][0]["sessionId"] == "s"
            before = None
            for label, first in [("cold", 9960), ("warm", 9960), ("older", 9920)]:
                start = time.perf_counter()
                result = await rpc(INFO, dict(sessionId="s", _meta=dict(historyWindow=dict(before=before))))
                print(label, (time.perf_counter()-start)*1000, "ms", len(json.dumps(result, ensure_ascii=False).encode()), "bytes")
                page = result["session"]["_meta"]["historyPage"]
                assert page["updates"] == original["history"][first:first+40]
                if label == "cold":
                    initial = page
                if label != "cold":
                    before = page["nextCursor"]
            assert not agent.sessions and not sent
            start = time.perf_counter()
            info = (await rpc(INFO, dict(sessionId="s")))["session"]
            assert "historyPage" not in info["_meta"]
            read.assert_not_called()
            params = dict(sessionId="s", cwd=info["cwd"], mcpServers=[], _meta=dict(replayTail=1, evidenceLease=True))
            activation = await rpc("session/load", params)
            print("activate", (time.perf_counter()-start)*1000, "ms", len(json.dumps([activation, *sent]).encode()), "bytes")
            assert activation["_meta"]["evidenceLease"]
            assert len(sent) == 1 and sent[0]["params"]["update"] == original["history"][-1]
            assert len(agent.sessions["s"].messages) == 10000
            await rpc("session/load", params)
            read.assert_called_once_with("s")
            session = agent.sessions["s"]

            async def older(cursor):
                started = time.perf_counter()
                result = await rpc(INFO, dict(sessionId="s", _meta=dict(historyWindow=dict(before=cursor))))
                print("saved page ms", (time.perf_counter() - started) * 1000)
                return result["session"]["_meta"]["historyPage"]

            first_cursor = initial["nextCursor"]
            session.metadata["nested"] = {"history": [{"sessionUpdate": "private"}] * 80}
            agent.save(session)
            assert (await older(first_cursor))["updates"] == original["history"][9920:9960]
            session.metadata.clear()
            extra = fixture(tmp_path, 2)
            for message, update in zip(extra["messages"], extra["history"]):
                session.messages.append(dict(message, content="private model context 中文"))
                session.history.append(update)
                agent.save(session)
            for chunk in ("流", "式", "追加"):
                session.history[-1]["content"]["text"] += chunk
                agent.save(session)
            page = await older(first_cursor)
            assert page == await older(first_cursor)
            assert page["updates"] == original["history"][9920:9960]
            combined = page["updates"] + initial["updates"]
            for start in (9880, 9840, 9800):
                session.title += "更新"
                agent.save(session)
                page = await older(page["nextCursor"])
                combined = page["updates"] + combined
                assert combined == original["history"][start:]
            # Explicit search walks the same cursor chain back to the first turn.
            end = 9800
            while page["nextCursor"]:
                page = await older(page["nextCursor"])
                assert page["updates"] == original["history"][end-40:end]
                end -= 40
            assert end == 0
            read.assert_called_once_with("s")
            session.history[0]["content"]["text"] = "rewritten"
            agent.save(session)
            with pytest.raises(RpcError, match="History changed"):
                await older(first_cursor)
            SessionStore(tmp_path).write("s", session.version, fixture(tmp_path, 4))
            await rpc("session/load", params)
            assert len(agent.sessions["s"].messages) == 4
    asyncio.run(run())


def test_legacy_turns_and_cursor(tmp_path):
    async def run():
        row = fixture(tmp_path, 8)
        row["history"].insert(1, dict(sessionUpdate="tool_call", toolCallId="t"))
        row["history"].insert(2, dict(sessionUpdate="tool_call_update", toolCallId="t", status="in_progress"))
        row["history"].insert(3, dict(sessionUpdate="tool_call_update", toolCallId="t", status="completed"))
        row["history"][5]["content"]["text"] = '\\"][' * 20000
        row["history"].append(dict(sessionUpdate="session_info_update", _meta=dict(particraft=dict(turnStatus=dict(state="waiting")))))
        with sqlite3.connect(tmp_path / "sessions.sqlite3") as db:
            db.execute("CREATE TABLE conversations(id TEXT PRIMARY KEY,version INTEGER,updated_at TEXT,payload TEXT)")
            db.execute("INSERT INTO conversations VALUES('s',1,?,?)", (row["updated_at"], json.dumps(row)))
        db.close()
        store = SessionStore(tmp_path)
        agent = Agent(None, lambda _: None, store, extensions=DesktopExtensions(None, tmp_path, None))
        await agent._dispatch("initialize", {"protocolVersion": 1})

        async def page(before=None, sid="s"):
            reply = await agent._dispatch(INFO, dict(sessionId=sid, _meta=dict(historyWindow=dict(messages=2, before=before))))
            return reply["session"]["_meta"]["historyPage"]

        head = await page()
        assert head["updates"][-1]["_meta"]["particraft"]["turnStatus"]["state"] == "missing_reply"
        first = head["nextCursor"]
        history = head["updates"]
        while head["nextCursor"]:
            head = await page(head["nextCursor"])
            history = head["updates"] + history
        expected = json.loads(json.dumps(row["history"]))
        agent._ensure_timestamps([], expected, row["created_at"])
        assert history[:-1] == expected[:-1]
        assert head["oversized"]
        assert store.read("s")[1] == row
        other = SessionStore(tmp_path)
        other.write("b", 0, dict(row, id="b"))
        with pytest.raises(RpcError):
            await page(first, "b")
        with pytest.raises(RpcError):
            await page(dict(first, rowId=1))
        for version, count in [(1, 10), (2, 6)]:
            other.write("s", version, fixture(tmp_path, count))
            with pytest.raises(RpcError):
                await page(first)
            first = (await page())["nextCursor"]
        other.delete("s", 3)
        with pytest.raises(RpcError):
            await page(first)
    asyncio.run(run())


def test_tail_reads_bounded_and_legacy_time(tmp_path):
    from particraft_agent.history_window import _entries, session_preview

    row = fixture(tmp_path, 100)
    row["history"][0]["content"]["text"] = "x" * 2000000
    for update in row["history"]:
        update["_meta"]["particraft"].pop("created")

    class Meter:
        data = json.dumps(row).encode()
        total = 0

        def __len__(self):
            return len(self.data)

        def __getitem__(self, key):
            part = self.data[key]
            self.total += len(part)
            return part

    blob = Meter()
    entries = _entries(blob, None)
    for _ in range(40):
        next(entries)
    assert blob.total < 32768
    store = SessionStore(tmp_path)
    store.write("s", 0, row)
    agent = Agent(None, lambda _: None, store)
    agent._ensure_timestamps([], row["history"], row["created_at"])
    before = None
    for end in (100, 60, 20):
        _, page = session_preview(agent, "s", dict(before=before))
        if end == 20:
            assert page["updates"] == row["history"][2:20]
        else:
            assert page["updates"] == row["history"][end-40:end]
        before = page["nextCursor"]
    _, page = session_preview(agent, "s", dict(before=before))
    assert page["oversized"] and page["nextCursor"] is None
    assert page["updates"] == row["history"][:2]


def test_pre_anchor_save_and_invalidation(tmp_path):
    from particraft_agent.history_window import session_preview

    store = SessionStore(tmp_path)
    row = fixture(tmp_path, 100)
    with sqlite3.connect(store.path) as db:
        db.execute("INSERT INTO conversations(id,version,updated_at,payload) VALUES('s',1,?,?)",
                   (row["updated_at"], json.dumps(row, ensure_ascii=False)))
    db.close()
    agent = Agent(None, lambda _: None, SessionStore(tmp_path))

    def page(cursor=None):
        return session_preview(agent, "s", dict(before=cursor))[1]

    first = page()["nextCursor"]
    row["history"][-1]["content"]["text"] += " streamed"
    row["metadata"]["nested"] = {"history": ["private"]}
    store.write("s", 1, row)
    assert page(first)["updates"] == row["history"][20:60]
    for key in first:
        with pytest.raises(RpcError):
            page(dict(first, **{key: first[key] + 1}))
    row["history"].pop()
    store.write("s", 2, row)
    with pytest.raises(RpcError):
        page(first)
    fresh = page()["nextCursor"]
    store.delete("s", 3)
    store.write("s", 0, row)
    with pytest.raises(RpcError):
        page(fresh)


def test_anchor_and_payload_commit_together(tmp_path):
    store = SessionStore(tmp_path)
    row = fixture(tmp_path, 100)
    store.write("s", 0, row)
    with sqlite3.connect(store.path) as db:
        assert db.execute("SELECT typeof(payload) FROM conversations").fetchone() == ("text",)
        db.execute("CREATE TRIGGER fail_anchor BEFORE INSERT ON history_anchors "
                   "BEGIN SELECT RAISE(ABORT, 'anchor failure'); END")
    db.close()
    with pytest.raises(sqlite3.IntegrityError, match="anchor failure"):
        store.write("s", 1, dict(row, title="changed"))
    assert store.read("s") == (1, row)
    store.delete("s", 1)
    with sqlite3.connect(store.path) as db:
        assert db.execute("SELECT * FROM history_anchors").fetchall() == []
    db.close()


def test_turn_window_saved_cursor_and_tools(tmp_path):
    async def run():
        row = fixture(tmp_path, 15)  # Eight turns, last user still awaiting a reply.
        history = row["history"]
        user, reply = history[10:12]
        chunks = [dict(user, content=dict(type="image", data=data)) for data in ("YQ==", "Yg==")]
        for i in range(22):
            chunks.extend([dict(sessionUpdate="tool_call", toolCallId=str(i)),
                           dict(sessionUpdate="tool_call_update", toolCallId=str(i), status="completed")])
        chunks.extend(dict(reply, content=dict(type="text", text=t)) for t in ("one", "two"))
        history[11:11] = chunks
        store = SessionStore(tmp_path)
        agent = Agent(None, lambda _: None, store, extensions=DesktopExtensions(None, tmp_path, None))
        rpc = agent._dispatch
        await rpc("initialize", {"protocolVersion": 1})

        async def page(before=None, **window):
            result = await rpc(INFO, dict(sessionId="s", _meta=dict(historyWindow=dict(before=before, **window))))
            return result["session"]["_meta"]["historyPage"]

        agent._ensure_timestamps([], history, row["created_at"])
        store.write("s", 0, row)
        expected = json.loads(json.dumps(history))
        with patch.object(store, "read", side_effect=AssertionError):
            head = await page(turns=3)
            assert head["updates"] == expected[10:] and not head["oversized"]
            assert head == await page(turns=9)
            assert (await page(messages=40))["updates"] == expected[-3:]
            assert (await page(turns=1))["updates"] == expected[-1:]
            for bad in (True, 0, -1, 1.5, "3"):
                with pytest.raises(RpcError):
                    await page(turns=bad)
        await rpc("session/load", dict(sessionId="s", cwd=row["cwd"], mcpServers=[]))
        session = agent.sessions["s"]
        assert len(session.messages) == 15
        session.messages.append(dict(role="assistant", content="continued"))
        session.history.append(dict(reply, content=dict(type="text", text="continued")))
        agent.save(session)
        middle = await page(head["nextCursor"], turns=3)
        tail = await page(middle["nextCursor"], turns=3)
        assert middle["updates"] == expected[4:10]
        assert tail["nextCursor"] is None
        assert tail["updates"] + middle["updates"] + head["updates"] == expected

    asyncio.run(run())


def test_short_turn_window_and_bytes(tmp_path):
    from particraft_agent.history_window import session_preview

    row = fixture(tmp_path, 4)
    store = SessionStore(tmp_path)
    store.write("s", 0, row)
    agent = Agent(None, lambda _: None, store)
    history = row["history"]
    short = session_preview(agent, "s", dict(turns=3))[1]
    assert short["updates"] == history and short["nextCursor"] is None
    one = session_preview(agent, "s", dict(turns=1))[1]
    bounded = session_preview(agent, "s", dict(turns=3, bytes=one["bytes"]))[1]
    assert bounded == one
    older = session_preview(agent, "s", dict(turns=3, bytes=1, before=bounded["nextCursor"]))[1]
    assert older["oversized"] and older["updates"] == history[:2]
    assert older["nextCursor"] is None


@pytest.mark.parametrize("pre_anchor", [False, True])
def test_legacy_cursor_across_activation_and_stream_saves(tmp_path, pre_anchor):
    async def run():
        row = fixture(tmp_path, 20)
        for entry in row["history"]:
            del entry["_meta"]["particraft"]["created"]
        store = SessionStore(tmp_path)
        if pre_anchor:
            with sqlite3.connect(store.path) as db:
                db.execute("INSERT INTO conversations(id,version,updated_at,payload) VALUES('s',1,?,?)",
                           (row["updated_at"], json.dumps(row, ensure_ascii=False)))
            db.close()
            store = SessionStore(tmp_path)
        else:
            store.write("s", 0, row)
        sent = []
        agent = Agent(None, sent.append, store, extensions=DesktopExtensions(None, tmp_path, None))
        rpc = agent._dispatch
        await rpc("initialize", {"protocolVersion": 1})

        async def page(before=None):
            result = await rpc(INFO, dict(sessionId="s", _meta=dict(historyWindow=dict(turns=3, before=before))))
            return result["session"]["_meta"]["historyPage"]

        head = await page()
        for tail in (1, 0):
            await rpc("session/load", dict(sessionId="s", cwd=row["cwd"], mcpServers=[],
                                           _meta=dict(replayTail=tail, evidenceLease=True)))
            assert sent[-1]["params"]["update"] == head["updates"][-1]
        session = agent.sessions["s"]
        agent.save(session)
        middle = await page(head["nextCursor"])
        assert store.read("s")[1]["history"] == row["history"]
        created = agent._next_created(session)
        meta = dict(particraft=dict(created=created, messageId="new"))
        session.messages.append(dict(role="user", content="next", _created=created))
        session.history.append(dict(sessionUpdate="user_message_chunk", content=dict(type="text", text="next"),
                                    _meta=meta))
        for tid in ("a", "b"):
            agent.update(session, "tool_call", toolCallId=tid, _meta=meta, checkpoint=True)
            agent.update(session, "tool_call_update", toolCallId=tid, status="completed", _meta=meta, checkpoint=True)
        agent.update(session, "agent_message_chunk", content=dict(type="text", text="part"),
                     _meta=meta, checkpoint=True)
        older = await page(middle["nextCursor"])
        session.history[-1]["content"]["text"] += " two"
        session.messages.append(dict(role="assistant", content="part two", _created=created))
        agent.save(session)
        first = await page(older["nextCursor"])
        assert first["nextCursor"] is None
        expected = json.loads(json.dumps(row["history"]))
        agent._ensure_timestamps([], expected, row["created_at"])
        assert first["updates"] + older["updates"] + middle["updates"] + head["updates"] == expected
        assert await page(head["nextCursor"]) == middle
        assert (await page())["updates"] == expected[-4:] + session.history[20:]
        saved = store.read("s")[1]
        assert saved["messages"] == session.messages and len(session.messages) == 22
        assert saved["history"] == row["history"] + session.history[20:]

    asyncio.run(run())
