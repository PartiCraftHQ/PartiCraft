"""Run the independent PartiCraft ACP agent over stdio."""

import argparse
import asyncio
import json
import os
from pathlib import Path
import sys

import httpx

from .agent import Agent
from .model import Model
from .model_protocol import create_resilient_async_client, ensure_loopback_no_proxy, normalize_loopback_url
from .store import SessionStore
from .telemetry import sanitize_telemetry_env


def write(message: dict):
    sys.stdout.buffer.write(json.dumps(message, ensure_ascii=False).encode("utf-8") + b"\n")
    sys.stdout.buffer.flush()


async def serve(base_url: str, model_name: str, token: str | None, state_dir: Path | None):
    sanitize_telemetry_env()
    ensure_loopback_no_proxy()
    normalized_base = normalize_loopback_url(base_url)
    async with create_resilient_async_client(timeout=90, follow_redirects=False, trust_env=True) as client:
        store = SessionStore(state_dir) if state_dir else None
        agent = Agent(Model(client, normalized_base, model_name, token), write, store=store)
        try:
            while line := await asyncio.to_thread(sys.stdin.buffer.readline):
                try:
                    message = json.loads(line)
                except (ValueError, UnicodeError):
                    agent.send(id=None, error={"code": -32700, "message": "Invalid JSON"})
                    continue
                agent.receive(message)
        finally:
            await agent.shutdown()


def main():
    sanitize_telemetry_env()
    ensure_loopback_no_proxy()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default=os.environ.get("PARTICRAFT_AGENT_BASE_URL"), help="Chat Completions base URL")
    parser.add_argument("--model", default=os.environ.get("PARTICRAFT_AGENT_MODEL"), help="Model name")
    parser.add_argument("--state-dir", type=Path, help="Directory for private application state")
    parser.add_argument("--websocket", action="store_true", help="Listen on a private desktop WebSocket")
    parser.add_argument("--port", type=int, default=None, help="Loopback TCP port to bind (0 for ephemeral)")
    parser.add_argument("--studio-mcp", action="store_true", help="Connect the built-in project tools")
    parser.add_argument("--legacy-session-db", type=Path, help="Read historic session text from a previous installation")
    args = parser.parse_args()
    try:
        token = os.environ.get("PARTICRAFT_AGENT_API_KEY")
        if args.websocket:
            if not args.state_dir:
                parser.error("--websocket requires --state-dir")
            from .websocket import serve_desktop
            asyncio.run(serve_desktop(args.base_url, args.model, token, args.state_dir, args.studio_mcp,
                                      args.legacy_session_db, port=args.port))
        else:
            if not args.base_url or not args.model:
                parser.error("--base-url and --model are required for stdio")
            asyncio.run(serve(args.base_url, args.model, token, args.state_dir))
    except ValueError as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
