"""Offline OAuth stream + real ACP persistence, with no account or process."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from particraft_agent.agent import Agent
from particraft_agent.codex_subscription import CodexModel
from particraft_agent.model_protocol import ModelError, ModelTurn
from particraft_agent.store import SessionStore


class Tool:
    name = "import_solver_case"

    def __init__(self, outcomes):
        self.outcomes = iter(outcomes)
        self.calls = 0

    def model_tool(self):
        return {"type": "function", "function": {"name": self.name, "description": "test",
                                                 "parameters": {"type": "object", "properties": {}}}}

    async def call(self, args, **kwargs):
        self.calls += 1
        return {"structuredContent": next(self.outcomes)}


def event(kind, **kw):
    return "data: " + json.dumps({"type": kind, **kw}) + "\n\n"


def complete(*items):
    return event("response.completed", response={"status": "completed", "output": items})


def call(index, name=Tool.name):
    return complete(dict(type="function_call", name=name, arguments="{}", call_id=str(index)))


def status(history):
    return [h["_meta"]["particraft"]["turnStatus"] for h in history if h["sessionUpdate"] == "session_info_update"]


@pytest.mark.parametrize(("tail", "reason"), [
    (complete(), "empty_output"),
    (complete(dict(type="message", phase="commentary", content=[dict(type="output_text", text="progress")])), "empty_output"),
    (event("response.output_text.delta", delta="partial"), "stream_disconnected"),
    (event("response.incomplete", response={"incomplete_details": {"reason": "max_output_tokens"}}), "stream_incomplete"),
    (httpx.ReadTimeout("fixture"), "stream_timeout"),
    ("data: bad\n\n", "stream_incomplete"),
])
def test_recovered_validation_then_missing_reply_is_durable(tmp_path, tail, reason):
    async def run():
        replies = iter([call(0, "compose_solver_case"), call(1, "validate_solver_input"), call(2), call(3), tail,
                        complete(dict(type="message", content=[dict(type="output_text", text="done")]))])

        def transport(request):
            reply = next(replies)
            if isinstance(reply, Exception):
                raise reply
            return httpx.Response(200, text=reply)

        async with httpx.AsyncClient(transport=httpx.MockTransport(transport), trust_env=False) as client:
            subscription = SimpleNamespace(client=client, access_token=AsyncMock(return_value="fixture"))
            model = CodexModel(subscription, "local", ("mock", "fixture"))
            store = SessionStore(tmp_path / "state")
            notifications = []
            agent = Agent(model, notifications.append, store=store)
            params = dict(cwd=str(tmp_path), mcpServers=[])
            session = await agent._new_session(params)
            for name in ("compose_solver_case", "validate_solver_input"):
                failed = Tool([{"ok": False, "code": name}])
                failed.name = name
                session.tools[name] = failed
            tool = Tool([{"ok": False, "code": "invalid"}, {"ok": True, "validation_id": "frozen"}])
            session.tools[tool.name] = tool
            prompt = [{"type": "text", "text": "validate"}]
            with pytest.raises(ModelError) as error:
                await agent._prompt(session, prompt)
            snapshot = store.read(session.id)[1]
            final, = status(snapshot["history"])
            assert error.value.data["turnStatus"] == final
            assert final["state"] == "missing_reply" and final["reason"] == reason
            assert final["toolFailures"] == final["recoveredToolErrors"] == 3
            assert final["modelRound"] == 5 and final["toolRounds"] == 4
            assert final["validationId"] == "frozen" and final["submissionState"] == "not_submitted"
            assert final["recoverable"] and not final["hasFinalReply"]
            assert notifications[-1]["params"]["update"]["_meta"]["particraft"]["activeRunId"] is None
            await agent.shutdown()
            reopened = Agent(model, notifications.append, store=store)
            await reopened._load(dict(params, sessionId=session.id), replay=True)
            loaded = reopened.sessions[session.id]
            assert status(loaded.history) == [final]
            assert await reopened._prompt(loaded, prompt) == "end_turn"
            previous, current = status(store.read(session.id)[1]["history"])
            assert previous == final and current["state"] == "completed" and current["hasFinalReply"]
            assert current["toolRounds"] == 0 and current["userMessageId"] != previous["userMessageId"]
            assert tool.calls == 2
            await reopened.shutdown()
    asyncio.run(run())


def test_unknown_write_with_new_call_id_never_dispatched_twice(tmp_path):
    async def run():
        tool = Tool([{"outcome": "unknown"}])
        tool.name = "submit_solver_job"
        calls = [ModelTurn("", [{"id": ident, "function": {"name": tool.name, "arguments": "{}"}}], "tool_calls")
                 for ident in ("one", "two")]
        calls.append(ModelTurn("", [{"id": "three", "function": {"name": tool.name, "arguments":
            json.dumps({"title": "changed", "idempotency_key": "never-use"})}}], "tool_calls"))
        model = SimpleNamespace(reports_turn_status=True, replay_scope=("mock",),
                                complete=AsyncMock(side_effect=[*calls, ModelTurn("verify first", [], "stop")]))
        agent = Agent(model, lambda _: None)
        session = await agent._new_session(dict(cwd=str(tmp_path), mcpServers=[]))
        session.tools[tool.name] = tool
        await agent._prompt(session, [{"type": "text", "text": "run"}])
        assert tool.calls == 1
        assert status(session.history)[0]["submissionState"] == "unknown"
    asyncio.run(run())


@pytest.mark.parametrize("cancel", [True, False])
def test_cancel_and_host_disconnect_are_distinct(tmp_path, cancel):
    async def run():
        entered = asyncio.Event()

        async def block(*args, **kwargs):
            entered.set()
            await asyncio.Future()

        model = SimpleNamespace(reports_turn_status=True, replay_scope=("mock",), complete=block)
        store = SessionStore(tmp_path / "state")
        agent = Agent(model, lambda _: None, store=store)
        session = await agent._new_session(dict(cwd=str(tmp_path), mcpServers=[]))
        agent.initialized = True
        req = dict(sessionId=session.id, prompt=[{"type": "text", "text": "hello"}])
        task = asyncio.create_task(agent._dispatch("session/prompt", req))
        await asyncio.wait_for(entered.wait(), 2)
        assert status(store.read(session.id)[1]["history"])[0]["state"] == "waiting"
        if cancel:
            agent.receive(dict(jsonrpc="2.0", method="session/cancel", params=dict(sessionId=session.id)))
        else:
            task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        final, = status(store.read(session.id)[1]["history"])
        assert final["state"] == ("cancelled" if cancel else "missing_reply")
        assert final["reason"] == ("user_cancelled" if cancel else "host_interrupted")
    asyncio.run(run())

def test_approval_and_tool_limit_never_marked_success(tmp_path, monkeypatch):
    async def run():
        tool = Tool([{"ok": True, "validation_id": "v"}])
        requested = ModelTurn("", [{"id": "t", "function": {"name": tool.name, "arguments": "{}"}}], "tool_calls")
        model = SimpleNamespace(reports_turn_status=True, replay_scope=("mock",),
                                complete=AsyncMock(side_effect=[requested, ModelTurn("limit", [], "stop")]))
        store = SessionStore(tmp_path / "state")
        agent = Agent(model, lambda _: None, store=store)
        agent.MAX_TURN_REQUESTS = 1
        session = await agent._new_session(dict(cwd=str(tmp_path), mcpServers=[]))
        session.tools[tool.name] = tool

        async def approve(*_):
            pending, = status(store.read(session.id)[1]["history"])
            assert pending["reason"] == "awaiting_approval" and tool.calls == 0
            return True, ""

        monkeypatch.setattr(agent, "_tool_requires_approval", lambda *_: True)
        monkeypatch.setattr(agent, "_request_tool_permission", approve)
        await agent._prompt(session, [{"type": "text", "text": "validate"}])
        final, = status(store.read(session.id)[1]["history"])
        assert final["state"] == "failed" and final["reason"] == "tool_limit"
        assert final["endedAt"] and final["submissionState"] == "not_submitted"
        assert tool.calls == 1
        await agent.shutdown()
    asyncio.run(run())
