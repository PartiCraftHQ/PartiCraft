"""Exercise Studio MCP failures through the public RPC and local scheduler."""

import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import pytest

from particraft_agent.agent import Agent, RpcError
from particraft_agent.model import ModelTurn
from particraft_agent.schedules import ScheduleService
from particraft_agent.store import SessionStore
from particraft_agent.tools import ToolError, ToolServer


FIXTURE = str(Path(__file__).with_name("mcp_stdio_exit_fixture.py"))
SECRET = "local-fixture-secret-value"
DIAGNOSTIC = "local MCP stderr diagnostic"
EXIT_CODES = {"exit": 23, "late-exit": 23, "native-exit": 0xC0000005, "hang-eof": None}


class LocalModel:
    name = "local-fixture"
    replay_scope = None

    async def complete(self, messages, tools, emit, *, replay):
        return ModelTurn("Local reply", [], "stop")

    def model_for(self, session):
        return self


async def exercise_paths(root, mode):
    launches = []
    start_process = asyncio.create_subprocess_exec

    async def launch(command, *args, **kwargs):
        assert args[-1] == "tianix_solver_mcp.studio_mcp"
        process = await start_process(command, "-I", "-B", FIXTURE, mode, **kwargs)
        report = Path(kwargs["cwd"]) / f"probe-{process.pid}.json"
        launches.append((process, report, kwargs["creationflags"]))
        return process

    async def wait_until(predicate):
        async with asyncio.timeout(8):
            while not predicate():
                await asyncio.sleep(0.01)

    events = []
    store = SessionStore(root / "state")
    model = LocalModel()
    agent = Agent(model, events.append, store=store, studio_mcp=True)
    schedules = ScheduleService(root / "state", store, model, True)
    project = root / "project"
    project.mkdir()
    (project / "conversation.json").write_text("{}", encoding="utf-8")

    def send(method, params, **fields):
        agent.receive({"jsonrpc": "2.0", "method": method, "params": params, **fields})

    async def response(request_id):
        await wait_until(lambda: any(event.get("id") == request_id for event in events))
        return next(event for event in events if event.get("id") == request_id)

    manual_error = None
    with patch.object(asyncio, "create_subprocess_exec", new=launch), patch.dict(os.environ, SOLVER_API_KEY=SECRET):
        try:
            send("initialize", {"protocolVersion": 1}, id=1)
            assert "result" in await response(1)
            send("session/new", {"cwd": str(project), "mcpServers": []}, id=2)
            session_id = (await response(2))["result"]["sessionId"]
            send("session/prompt", {"sessionId": session_id,
                                    "prompt": [{"type": "text", "text": "Generate a report."}]}, id=3)
            if mode == "cancel":
                await wait_until(lambda: launches and launches[0][1].exists())
                send("session/cancel", {"sessionId": session_id})
            ordinary = await response(3)

            async def schedule_rpc(method, **params):
                return await schedules.dispatch(agent, f"schedules/{method}", params)

            now = datetime.now(timezone.utc)
            recipe = {"title": "Report", "prompt": "Generate a report."}
            await schedule_rpc("create", id="timer", cron=f"@once {(now + timedelta(seconds=0.2)).isoformat()}",
                               recipe=recipe)
            schedules.start()
            if mode == "cancel":
                await wait_until(lambda: len(launches) >= 2 and launches[1][1].exists())
                await schedule_rpc("running-job/kill", scheduleId="timer")
            await wait_until(lambda: schedules.items["timer"].get("status") in {"failed", "completed", "cancelled"})
            listed, = (await schedule_rpc("list"))["jobs"]
            persisted = json.loads(schedules.path.read_text(encoding="utf-8"))["jobs"]["timer"]

            if mode in EXIT_CODES:
                await schedule_rpc("create", id="manual", cron="0 0 0 1 JAN *", recipe=recipe)
                try:
                    await schedule_rpc("run-now", scheduleId="manual")
                except RpcError as failure:
                    manual_error = {"code": failure.code, "message": str(failure), "data": failure.data}
        finally:
            await schedules.close()
            await agent.shutdown()

    return {
        "ordinary_rpc": ordinary,
        "timer": {k: v for k, v in listed.items() if k in {"status", "lastError", "lastErrorData"}},
        "persisted": {k: v for k, v in persisted.items() if k in {"status", "lastError", "lastErrorData"}},
        "manual_error": manual_error,
        "launches": [
            {"pid": process.pid, "returncode": process.returncode, "flags": flags,
             **json.loads(report.read_text(encoding="utf-8"))}
            for process, report, flags in launches
        ],
    }


@pytest.mark.parametrize("mode", ["exit", "late-exit", pytest.param(
    "native-exit", marks=pytest.mark.skipif(os.name != "nt", reason="Windows native exit status")
), "hang-eof", "normal", "bad-handshake", "cancel"])
def test_mcp_diagnostics_across_ordinary_and_scheduled_sessions(tmp_path, mode):
    outcome = asyncio.run(exercise_paths(tmp_path, mode))
    reply, timer = outcome["ordinary_rpc"], outcome["timer"]
    assert outcome["persisted"] == timer
    assert len(outcome["launches"]) == (3 if mode in EXIT_CODES else 2)
    for launch in outcome["launches"]:
        assert launch["returncode"] is not None
        if os.name == "nt":
            assert launch["flags"] & subprocess.CREATE_NO_WINDOW
            assert launch["hwnd"] == 0

    if mode in EXIT_CODES:
        error = reply["error"]
        manual = outcome["manual_error"]
        exit_code = EXIT_CODES[mode]
        assert error["code"] == -32603
        assert manual["code"] == -32000
        assert error["message"].startswith("MCP server closed or returned an invalid response")
        assert DIAGNOSTIC in error["message"]
        assert timer["status"] == "failed"
        assert timer["lastError"] == manual["message"] == error["message"]
        assert error["data"] == timer["lastErrorData"] == manual["data"]
        assert DIAGNOSTIC in error["data"]["stderrTail"]
        assert SECRET not in json.dumps(outcome)
        if mode != "exit":
            assert "[REDACTED]" in error["data"]["stderrTail"]
        if exit_code is None:
            assert "exitCode" not in error["data"]
            assert all(launch["returncode"] != 0 for launch in outcome["launches"])
        else:
            assert error["data"]["exitCode"] == exit_code
            assert all(launch["returncode"] == exit_code for launch in outcome["launches"])
    elif mode == "bad-handshake":
        message = "MCP server rejected the request: handshake rejected"
        assert reply["error"] == {"code": -32603, "message": message}
        assert timer == {"status": "failed", "lastError": message}
    elif mode == "cancel":
        assert reply["result"] == {"stopReason": "cancelled"}
        assert timer == {"status": "cancelled"}
    else:
        assert reply["result"] == {"stopReason": "end_turn"}
        assert timer == {"status": "completed"}
        assert all(launch["returncode"] == 0 for launch in outcome["launches"])


@pytest.mark.parametrize("mode, timeout", [("timeout", 0.15), ("hang-eof", 1)])
def test_mcp_timeout_does_not_report_the_cleanup_exit_code(tmp_path, mode, timeout):
    async def exercise():
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-I", "-B", FIXTURE, mode, cwd=tmp_path,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            env=os.environ | {"SOLVER_API_KEY": SECRET},
        )
        server = ToolServer(process, stderr_secrets=(SECRET,))
        try:
            with pytest.raises(ToolError, match=f"^MCP request timed out after {int(timeout)}s") as failure:
                await server.request("initialize", {}, timeout=timeout)
            assert process.returncode is None
        finally:
            assert await server.close() is None
        assert process.returncode not in (None, 0)
        if mode == "hang-eof":
            assert failure.value.data == {"stderrTail": f"{DIAGNOSTIC} | [REDACTED]"}
        else:
            assert failure.value.data is None

    asyncio.run(exercise())


def test_cancel_during_eof_diagnostic_wait_reaps_the_process(tmp_path):
    async def exercise():
        eof = asyncio.Event()
        processes = []
        start = asyncio.create_subprocess_exec
        observe_failure = ToolServer._transport_failure

        async def launch(*args, **kwargs):
            proc = await start(*args, **kwargs)
            processes.append(proc)
            return proc

        async def failure(server, message):
            eof.set()
            return await observe_failure(server, message)

        with (
            patch.object(asyncio, "create_subprocess_exec", new=launch),
            patch.object(ToolServer, "_transport_failure", new=failure),
        ):
            task = asyncio.create_task(ToolServer.connect(
                {"command": sys.executable, "args": ["-I", "-B", FIXTURE, "cancel-eof"]}, tmp_path))
            try:
                await asyncio.wait_for(eof.wait(), 5)
            finally:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 5)
        process, = processes
        assert process.returncode == 0

    asyncio.run(exercise())
