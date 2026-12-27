"""MCP fixture that records real tool dispatches."""

import json
from pathlib import Path
import sys


output = Path(sys.argv[1])
version = sys.argv[2] if len(sys.argv) == 3 else "2025-06-18"
initialized = False
for line in sys.stdin.buffer:
    request = json.loads(line)
    if request["method"] == "notifications/initialized":
        initialized = True
        continue
    if request["method"] == "initialize":
        result = {
            "protocolVersion": version,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "sample-tools", "version": "1"},
        }
    elif request["method"] == "tools/list" and initialized:
        result = {"tools": [{
            "name": "measure_plate",
            "description": "Return the area of a rectangular plate",
            "inputSchema": {
                "type": "object",
                "properties": {"width_mm": {"type": "integer"}, "depth_mm": {"type": "integer"}},
                "required": ["width_mm", "depth_mm"],
            },
        }]}
    elif request["method"] == "tools/call" and initialized:
        arguments = request["params"]["arguments"]
        with output.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(arguments) + "\n")
        if arguments["depth_mm"] == 901:
            sys.exit(1)
        if arguments["depth_mm"] == 902:
            # Leave a real dispatch recorded while the agent waits for a reply.
            sys.stdin.buffer.read()
            break
        area = arguments["width_mm"] * arguments["depth_mm"]
        result = {
            "content": [{"type": "text", "text": f"{area} mm²"}],
            "structuredContent": {"area_mm2": area},
        }
    else:
        raise RuntimeError("Unexpected MCP input")
    response = {"jsonrpc": "2.0", "id": request["id"], "result": result}
    sys.stdout.buffer.write(json.dumps(response).encode("utf-8") + b"\n")
    sys.stdout.buffer.flush()
