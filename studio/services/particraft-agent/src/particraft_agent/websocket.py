"""Authenticated loopback WebSocket transport for the desktop process."""

import asyncio
from hmac import compare_digest
from http import HTTPStatus
import json
import os
from pathlib import Path
import sqlite3
import sys

import httpx
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from .agent import Agent
from .desktop import DesktopExtensions
from .dictation import Dictation
from .model import Model
from .model_protocol import create_resilient_async_client, ensure_loopback_no_proxy, normalize_loopback_url
from .schedules import ScheduleService
from .store import SessionStore
from .telemetry import sanitize_telemetry_env


def resolve_desktop_listen_port(explicit_port: int | None = None, env: dict[str, str] | None = None) -> int:
    """Resolve the loopback TCP port for the desktop WebSocket server (0 = OS ephemeral)."""
    active_env = os.environ if env is None else env
    if explicit_port is not None:
        if isinstance(explicit_port, bool) or not (0 <= int(explicit_port) <= 65535):
            raise ValueError(f"Invalid loopback port: {explicit_port!r}")
        return int(explicit_port)
    for key in ("PARTICRAFT_AGENT_PORT",):
        raw = (active_env.get(key) or "").strip()
        if raw:
            if not raw.isascii() or not raw.isdigit():
                raise ValueError(f"Invalid loopback port in {key}: {raw!r}")
            parsed = int(raw)
            if not (0 <= parsed <= 65535):
                raise ValueError(f"Loopback port out of range in {key}: {parsed}")
            return parsed
    return 0


def resolve_desktop_local_token(env: dict[str, str] | None = None) -> str:
    """Resolve the per-instance desktop WebSocket auth token (min 32 ASCII chars)."""
    active_env = os.environ if env is None else env
    for key in ("PARTICRAFT_AGENT_LOCAL_TOKEN", "PARTICRAFT_SERVER_SECRET_KEY"):
        val = active_env.get(key, "")
        if val:
            if len(val) < 32 or not val.isascii():
                raise ValueError("The desktop must supply an Agent connection token")
            return val
    raise ValueError("The desktop must supply an Agent connection token")


async def serve_desktop(base_url: str | None, model_name: str | None, token: str | None,
                        state_dir: Path, studio_mcp: bool, legacy_session_db: Path | None,
                        *, port: int | None = None):
    sanitize_telemetry_env()
    ensure_loopback_no_proxy()
    local_token = resolve_desktop_local_token()
    listen_port = resolve_desktop_listen_port(port)
    allowed_origin = os.environ.get("PARTICRAFT_AGENT_ORIGIN", "null")
    store = SessionStore(state_dir)
    if legacy_session_db and legacy_session_db.is_file():
        try:
            store.import_text_history(legacy_session_db)
        except (sqlite3.DatabaseError, ValueError, TypeError):
            print("Historical session migration failed. The original database was preserved.", file=sys.stderr)

    def authorize(connection, request):
        if not compare_digest(request.path.encode("utf-8"), f"/acp/{local_token}".encode("ascii")):
            return connection.respond(HTTPStatus.FORBIDDEN, "PartiCraft Agent connection denied")
        return None

    client_timeout = httpx.Timeout(connect=15.0, read=300.0, write=30.0, pool=15.0)
    normalized_base = normalize_loopback_url(base_url) if base_url else None
    async with create_resilient_async_client(timeout=client_timeout, follow_redirects=False, trust_env=True) as client:
        model = Model(client, normalized_base, model_name, token) if normalized_base and model_name else None
        def read_preference(key):
            return store.preferences().get(key)

        extensions = DesktopExtensions(client, state_dir, model, read_preference)
        runtime_root = Path(os.environ.get("PARTICRAFT_RUNTIME_ROOT", str(state_dir / "empty-runtime")))
        extensions.dictation = Dictation(
            runtime_root, extensions.registry.lookup, read_preference,
            active_model=extensions.registry.dictation_model,
        )
        extensions.schedules = ScheduleService(
            state_dir, store, extensions, studio_mcp,
            legacy_dir=legacy_session_db.parent.parent if legacy_session_db else None,
        )

        async def connect(socket):
            queue = asyncio.Queue()
            agent = Agent(model, queue.put_nowait, store=store, studio_mcp=studio_mcp, extensions=extensions)

            async def flush():
                try:
                    while True:
                        value = await queue.get()
                        await socket.send(json.dumps(value, ensure_ascii=False))
                except ConnectionClosed:
                    pass

            sender = asyncio.create_task(flush())
            try:
                async for line in socket:
                    try:
                        message = json.loads(line)
                    except ValueError:
                        agent.send(id=None, error={"code": -32700, "message": "Invalid JSON"})
                        continue
                    agent.receive(message)
            except ConnectionClosed:
                pass
            finally:
                await agent.shutdown()
                sender.cancel()
                await asyncio.gather(sender, return_exceptions=True)

        async with serve(connect, "127.0.0.1", listen_port, origins=[allowed_origin], process_request=authorize,
                         compression=None, server_header=None, close_timeout=2, max_size=16 * 1024 * 1024) as server:
            extensions.schedules.start()
            try:
                print(json.dumps({"port": server.sockets[0].getsockname()[1]}), flush=True)
                await asyncio.to_thread(sys.stdin.buffer.readline)
            finally:
                await extensions.schedules.close()
