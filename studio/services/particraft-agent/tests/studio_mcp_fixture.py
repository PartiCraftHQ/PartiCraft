"""Stdio MCP server with a durable write and a controllable lost reply."""

import json
import os
from pathlib import Path
import sys


STATE = Path(sys.argv[1])
INTERRUPTION = sys.argv[2]
TOOLS = [
    {"name": "get_document", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "move_face", "inputSchema": {"type": "object", "properties": {
        "operation_id": {"type": "string"},
        "expected_revision": {"type": "integer"},
        "distance_mm": {"type": "number"},
    }, "required": ["operation_id", "expected_revision", "distance_mm"]}},
]


def call_tool(params):
    state = json.loads(STATE.read_text("utf-8")) if STATE.exists() else {
        "revision": 0, "offset_mm": 0, "operations": [],
    }
    arguments = params["arguments"]
    if params["name"] == "move_face":
        if arguments["expected_revision"] != state["revision"]:
            return {"isError": True, "content": [{"type": "text", "text": "Stale revision"}]}
        state["revision"] += 1
        state["offset_mm"] += arguments["distance_mm"]
        state["operations"].append(arguments["operation_id"])
        pending = STATE.with_suffix(".pending")
        pending.write_text(json.dumps(state), encoding="utf-8")
        pending.replace(STATE)
        if arguments["operation_id"] == "first":
            if INTERRUPTION == "stop":
                sys.stdin.buffer.read()
            sys.exit(0)
    return {"content": [], "structuredContent": {**state, "process_id": os.getpid()}}


initialized = False
for line in sys.stdin.buffer:
    request = json.loads(line)
    method = request["method"]
    if method == "notifications/initialized":
        initialized = True
        continue
    if method == "initialize":
        result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                  "serverInfo": {"name": "studio-recovery-fixture", "version": "1"}}
    elif method == "tools/list" and initialized:
        result = {"tools": TOOLS}
    elif method == "tools/call" and initialized:
        result = call_tool(request["params"])
    else:
        raise RuntimeError("Unexpected MCP request")
    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
