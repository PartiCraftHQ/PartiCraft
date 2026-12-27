"""Local MCP peer for the subprocess diagnostics regression tests."""

import ctypes
import json
import os
from pathlib import Path
import sys
import time


mode = sys.argv[1]
initialize = json.loads(sys.stdin.readline())
hwnd = ctypes.windll.kernel32.GetConsoleWindow() if os.name == "nt" else None
Path(f"probe-{os.getpid()}.json").write_text(json.dumps({"hwnd": hwnd}), encoding="utf-8")

if mode == "exit":
    print("local MCP stderr diagnostic", file=sys.stderr, flush=True)
    sys.exit(23)
if mode in {"late-exit", "native-exit", "hang-eof"}:
    print("local MCP stderr diagnostic", file=sys.stderr, flush=True)
    print(os.environ["SOLVER_API_KEY"], file=sys.stderr, flush=True)
    os.close(sys.stdout.fileno())
    os.close(sys.stderr.fileno())
    if mode == "hang-eof":
        time.sleep(60)
    time.sleep(0.65)
    if mode == "native-exit":
        ctypes.windll.kernel32.ExitProcess(ctypes.c_uint32(0xC0000005))
    sys.exit(23)
if mode in {"cancel", "cancel-eof"}:
    if mode == "cancel-eof":
        os.close(sys.stdout.fileno())
    sys.stdin.read()
    if mode == "cancel-eof":
        time.sleep(0.65)
    sys.exit(0)
if mode == "timeout":
    time.sleep(60)
if mode == "bad-handshake":
    print(json.dumps({"jsonrpc": "2.0", "id": initialize["id"],
                      "error": {"code": -32602, "message": "handshake rejected"}}), flush=True)
    sys.stdin.read()
    sys.exit(0)

result = {"protocolVersion": initialize["params"]["protocolVersion"], "capabilities": {"tools": {}}}
print(json.dumps({"jsonrpc": "2.0", "id": initialize["id"], "result": result}), flush=True)
for line in sys.stdin:
    message = json.loads(line)
    if message["method"] == "tools/list":
        print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": {"tools": []}}), flush=True)
