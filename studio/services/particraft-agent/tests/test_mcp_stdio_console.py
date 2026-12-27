import asyncio
import os
import subprocess
import sys
from unittest.mock import patch

import pytest

from particraft_agent.tools import ToolServer


@pytest.mark.skipif(os.name != "nt", reason="Windows console allocation")
def test_mcp_stdio_server_starts_without_a_console_window(tmp_path):
    fixture = tmp_path / "mcp console probe.py"
    fixture.write_text(
        """
import json
import sys

for line in sys.stdin:
    request = json.loads(line)
    if request["method"] == "initialize":
        result = {
            "protocolVersion": request["params"]["protocolVersion"],
            "capabilities": {"tools": {}},
        }
    elif request["method"] == "ping":
        result = {}
    else:
        continue
    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
""",
        encoding="utf-8",
    )

    async def exercise():
        with patch.object(asyncio, "create_subprocess_exec", wraps=asyncio.create_subprocess_exec) as launch:
            server = await ToolServer.connect(
                {"command": sys.executable, "args": ["-I", "-B", str(fixture)]}, tmp_path
            )
        try:
            assert launch.call_args.kwargs.get("creationflags", 0) & subprocess.CREATE_NO_WINDOW
            assert await server.request("ping", {}, timeout=5) == {}
        finally:
            await server.close()
        assert server.process.returncode == 0

    asyncio.run(exercise())
