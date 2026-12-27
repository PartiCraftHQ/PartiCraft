import asyncio
from pathlib import Path
import tempfile
from types import SimpleNamespace

import pytest

from particraft_agent.tools import ToolError, ToolServer


def test_cad_attempt_lease_and_queue_deadline():
    async def exercise():
        server = ToolServer(SimpleNamespace(returncode=None))
        calls = []
        started = asyncio.Event()

        async def pending(identity, method, params):
            token = params["_meta"]["cadWait"]["token"]
            lease = Path(tempfile.gettempdir()) / ("particraft-cad-" + token)
            assert lease.is_dir()
            calls.append((params["arguments"]["operation_id"], lease))
            started.set()
            await asyncio.Event().wait()

        server._request = pending
        params = {"name": "discretize_precision_cad_geometry", "arguments": {}}
        active = asyncio.create_task(server.request("tools/call", params))
        await asyncio.wait_for(started.wait(), 2)
        with pytest.raises(ToolError) as queued:
            await server.request("tools/call", params, timeout=.01)
        assert queued.value.data["outcome"] == "cancelled"
        assert len(calls) == 1
        active.cancel()
        with pytest.raises(asyncio.CancelledError, match=calls[0][0]):
            await active
        assert not calls[0][1].exists()
        with pytest.raises(ToolError) as expired:
            await server.request("tools/call", params, timeout=.01)
        assert expired.value.data == {"outcome": "unknown", "operation_id": calls[1][0]}
        assert calls[0][0] != calls[1][0]
        assert not calls[1][1].exists()
        assert params["arguments"] == {}

    asyncio.run(exercise())
