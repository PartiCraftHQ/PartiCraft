"""MCP stdio tool discovery and dispatch."""

import asyncio
from collections import deque
from contextlib import suppress
import json
import os
import re
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from .media import redact_error_text
from .model_protocol import ensure_loopback_no_proxy
from .telemetry import sanitize_telemetry_env


_SECRET_ENV_NAME = re.compile(r"(?:^|_)(?:TOKEN|KEY|SECRET|PASSWORD|PASSWD|CREDENTIALS?)(?:_|$)", re.IGNORECASE)


class ToolError(Exception):
    """The tool server could not describe or complete the request."""

    def __init__(self, message: str, *, data: dict | None = None):
        super().__init__(message)
        self.data = data


@dataclass(frozen=True)
class Tool:
    public_name: str
    name: str
    description: str
    schema: dict
    server: "ToolServer"

    def model_tool(self) -> dict:
        return {"type": "function", "function": {
            "name": self.public_name,
            "description": self.description,
            "parameters": self.schema,
        }}

    _LONG_RUNNING_TOOLS = frozenset({
        "prepare_precision_cad_solver_assets",
        "discretize_precision_cad_geometry",
        "mesh_precision_cad_geometry",
        "import_precision_cad_geometry",
        "export_precision_cad_geometry",
        "compose_solver_case",
        "import_solver_case",
        "validate_solver_input",
        "submit_solver_job",
        "get_solver_job",
        "download_solver_artifacts",
        "show_solver_result",
        "open_solver_result",
        "show_solver_input_preview",
        "export_result_video",
        "get_result_export",
        "query_solver_contact_forces",
        "run_project_python",
        "configure_compute_environment",
        "get_environment_capabilities",
    })

    async def call(self, arguments: dict, meta: dict | None = None) -> dict:
        params: dict = {"name": self.name, "arguments": arguments}
        if meta:
            params["_meta"] = meta
        timeout = 210.0 if self.name in self._LONG_RUNNING_TOOLS else 60.0
        # One cancellable RPC covers staging, validation, receipt lookup and preview.
        if self.name in {"import_solver_case", "compose_solver_case", "validate_solver_input"}:
            timeout = 1500.0
        if isinstance(self.server, ToolServer):
            reply = await self.server.request("tools/call", params, timeout=timeout)
        else:
            reply = await self.server.request("tools/call", params)
        if not isinstance(reply.get("content"), list) or type(reply.get("isError", False)) is not bool:
            raise ToolError("MCP server returned an invalid tool result")
        return reply


class ToolServer:
    VERSION = "2025-06-18"
    SUPPORTED_VERSIONS = (VERSION, "2024-11-05")
    _INHERITED_ENV_KEYS = frozenset({
        "SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "TEMP", "TMP", "TMPDIR",
        "LOCALAPPDATA", "APPDATA", "PUBLIC", "USERPROFILE", "CUDA_PATH", "CUDA_VISIBLE_DEVICES",
        "TIANIX_DATA_DIR", "TIANIX_PROJECTS_DIR",
        "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
        "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
        "PYTHONUTF8", "PYTHONIOENCODING",
        "PARTICRAFT_SHARED_CUDA_DIR", "PARTICRAFT_CUDA_WHEEL_DIR", "PARTICRAFT_PYPI_MIRROR",
    })

    def __init__(self, process: asyncio.subprocess.Process, *, stderr_secrets: tuple[str, ...] = ()):
        self.process = process
        self.sequence = 0
        self._lock = asyncio.Lock()
        self._close_task: asyncio.Task[int | None] | None = None
        self._stderr_secrets = stderr_secrets
        self._stderr_ring: deque[str] = deque(maxlen=24)
        self._stderr_task: asyncio.Task | None = None
        if getattr(process, "stderr", None) is not None:
            self._stderr_task = asyncio.create_task(self._drain_stderr())

    async def _drain_stderr(self) -> None:
        stream = getattr(self.process, "stderr", None)
        if stream is None:
            return
        with suppress(Exception):
            while raw := await stream.readline():
                line = raw.decode("utf-8", errors="replace").strip()
                if line:
                    self._stderr_ring.append(line)

    def stderr_tail(self, max_chars: int = 360) -> str:
        if not self._stderr_ring:
            return ""
        return redact_error_text(" | ".join(self._stderr_ring),
                                 secrets_to_scrub=self._stderr_secrets, max_chars=max_chars)

    def _transport_error(self, message: str, code: int | None = None) -> ToolError:
        data: dict = {}
        parts: list[str] = []
        if code is not None and code != 0:
            data["exitCode"] = code
            parts.append(f"exit={code} (0x{code & 0xFFFFFFFF:08X})")
        tail = self.stderr_tail()
        if tail:
            data["stderrTail"] = tail
            parts.append(f"stderr: {tail}")
        if parts:
            message += f" [{'; '.join(parts)}]"
        return ToolError(message, data=data or None)

    async def _transport_failure(self, message: str) -> ToolError:
        return self._transport_error(message, await self.close())

    @classmethod
    async def connect(cls, config: dict, cwd: Path) -> "ToolServer":
        command = config.get("command")
        args = config.get("args", [])
        items = config.get("env", [])
        if config.get("type", "stdio") != "stdio" or not isinstance(command, str):
            raise ToolError("This agent supports MCP stdio servers")
        executable = Path(command)
        if not executable.is_absolute() or not executable.is_file():
            raise ToolError("The MCP server command must be an existing absolute executable")
        if not isinstance(args, list) or any(not isinstance(arg, str) for arg in args):
            raise ToolError("MCP arguments must be a list of strings")
        if not isinstance(items, list) or any(
            not isinstance(item, dict) or not all(isinstance(item.get(k), str) for k in ("name", "value"))
            for item in items
        ):
            raise ToolError("MCP environment entries must use name and value strings")
        inherited = {
            key: value for key, value in os.environ.items()
            if key.upper() in cls._INHERITED_ENV_KEYS
        }
        environment = inherited | {entry["name"]: entry["value"] for entry in items}
        sanitize_telemetry_env(environment)
        for blas_key in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
            environment.setdefault(blas_key, "1")
        ensure_loopback_no_proxy(environment)
        stderr_secrets = tuple(value for key, value in environment.items() if _SECRET_ENV_NAME.search(key))
        try:
            process = await asyncio.create_subprocess_exec(
                command, *args, cwd=cwd, env=environment,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, limit=64 * 1024 * 1024,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, ValueError):
            raise ToolError("Could not start the MCP server") from None
        server = cls(process, stderr_secrets=stderr_secrets)
        try:
            result = await server.request("initialize", {
                "protocolVersion": cls.VERSION,
                "capabilities": {},
                "clientInfo": {"name": "particraft-agent", "version": "0.1.0"},
            })
            capabilities = result.get("capabilities")
            if result.get("protocolVersion") not in cls.SUPPORTED_VERSIONS or not isinstance(capabilities, dict):
                raise ToolError("The MCP server did not negotiate a supported protocol version")
            if not isinstance(capabilities.get("tools"), dict):
                raise ToolError("The MCP server did not advertise tools")
            await server.send({"method": "notifications/initialized"})
        except BaseException:
            await server.close()
            raise
        return server

    async def send(self, event: dict):
        try:
            self.process.stdin.write(json.dumps({"jsonrpc": "2.0"} | event).encode("utf-8") + b"\n")
            await self.process.stdin.drain()
        except OSError:
            raise await self._transport_failure("MCP server disconnected") from None

    async def request(self, method: str, params: dict, *, timeout: float = 60.0) -> dict:
        name = params.get("name") if method == "tools/call" else None
        if name in {
            "discretize_precision_cad_geometry", "mesh_precision_cad_geometry",
            "prepare_precision_cad_solver_assets", "import_precision_cad_geometry",
            "export_precision_cad_geometry", "compose_solver_case",
        }:
            return await self._cad_request(params, timeout)
        async with self._lock:
            self.sequence += 1
            try:
                async with asyncio.timeout(timeout):
                    return await self._request(self.sequence, method, params)
            except TimeoutError:
                code = self.process.returncode if self._close_task is None else None
                raise self._transport_error(f"MCP request timed out after {int(timeout)}s", code) from None

    async def _cad_request(self, params: dict, timeout: float) -> dict:
        # The serial stdio server cannot read cancellation while waiting on OCCT.
        # A per-attempt lease disappears even when the coroutine is cancelled.
        arguments = dict(params.get("arguments") or {})
        if params["name"] not in {"export_precision_cad_geometry", "compose_solver_case"}:
            if not arguments.get("operation_id"):
                arguments["operation_id"] = str(uuid.uuid4())
        deadline = time.monotonic() + timeout
        token = uuid.uuid4().hex
        lease = Path(tempfile.gettempdir()) / ("particraft-cad-" + token)
        meta = {**(params.get("_meta") or {}), "cadWait": {"token": token, "deadline": deadline}}
        sent = False
        lease.mkdir(mode=0o700)
        try:
            async with asyncio.timeout(max(0, deadline - time.monotonic())):
                async with self._lock:
                    if time.monotonic() >= deadline:
                        raise TimeoutError
                    self.sequence += 1
                    sent = True
                    return await self._request(self.sequence, "tools/call", {
                        **params, "arguments": arguments, "_meta": meta,
                    })
        except (TimeoutError, asyncio.CancelledError) as exc:
            outcome = "unknown" if sent else "cancelled"
            message = "已停止等待，提交结果未知，请先核对回执" if sent else "已取消，未发送"
            operation = arguments.get("operation_id")
            if operation:
                message += f"。恢复同一操作请沿用 operation_id={operation}"
            if isinstance(exc, asyncio.CancelledError):
                raise asyncio.CancelledError(message) from exc
            error = self._transport_error(f"MCP request timed out after {timeout:g}s. {message}", self.process.returncode)
            error.data = {**(error.data or {}), "outcome": outcome, "operation_id": operation}
            raise error from None
        finally:
            with suppress(OSError):
                lease.rmdir()

    async def _request(self, request_id: int, method: str, params: dict) -> dict:
        try:
            await self.send({"id": request_id, "method": method, "params": params})
            while line := await self.process.stdout.readline():
                message = json.loads(line)
                if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                    break
                if "method" in message:
                    if "id" in message:
                        response = {"id": message["id"]}
                        if message["method"] == "ping":
                            response["result"] = {}
                        else:
                            response["error"] = {"code": -32601, "message": "Method not supported"}
                        await self.send(response)
                    continue
                if message.get("id") != request_id:
                    continue
                if isinstance(message.get("result"), dict):
                    return message["result"]
                if "error" in message:
                    raw_err = message["error"]
                    err_msg = ""
                    if isinstance(raw_err, dict):
                        err_msg = str(raw_err.get("message") or "")
                    elif isinstance(raw_err, str):
                        err_msg = raw_err
                    err_msg = redact_error_text(err_msg, secrets_to_scrub=self._stderr_secrets,
                                                max_chars=320)
                    suffix = f": {err_msg}" if err_msg else ""
                    raise ToolError(f"MCP server rejected the request{suffix}")
                break
        except (OSError, ValueError):
            raise await self._transport_failure("MCP response could not be read") from None
        raise await self._transport_failure("MCP server closed or returned an invalid response")

    async def tools(self, server_index: int) -> list[Tool]:
        entries: list[Tool] = []
        seen: set[str] = set()
        cursors: set[str] = set()
        cursor = None
        while True:
            listing = await self.request("tools/list", {"cursor": cursor} if cursor else {})
            tools = listing.get("tools")
            if not isinstance(tools, list):
                raise ToolError("MCP tools response has no tools list")
            for tool in tools:
                if not isinstance(tool, dict):
                    raise ToolError("MCP tool declaration is malformed")
                name, schema = tool.get("name"), tool.get("inputSchema")
                description = tool.get("description", "")
                if not isinstance(name, str) or not name or name in seen:
                    raise ToolError("MCP tools require distinct nonempty names")
                if not isinstance(schema, dict) or schema.get("type") != "object" or not isinstance(description, str):
                    raise ToolError("MCP tool declaration is malformed")
                seen.add(name)
                identifier = name if re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name) else f"tool_{server_index}_{len(entries) + 1}"
                entries.append(Tool(identifier, name, description, schema, self))
            cursor = listing.get("nextCursor")
            if cursor is None:
                return entries
            if not isinstance(cursor, str) or not cursor or cursor in cursors:
                raise ToolError("MCP tool list pagination did not advance")
            cursors.add(cursor)

    async def close(self) -> int | None:
        """Return the natural exit status, if observed before forced shutdown."""
        if self._close_task is None:
            self._close_task = asyncio.create_task(self._reap())
        # Request deadlines and cancellation can stop waiting without aborting reaping.
        return await asyncio.shield(self._close_task)

    async def _reap(self) -> int | None:
        with suppress(Exception):
            self.process.stdin.close()
        drains = []
        if self.process.stdout is not None:
            drains.append(asyncio.create_task(self._drain_stdout()))
        if self._stderr_task is not None:
            drains.append(self._stderr_task)
        try:
            async with asyncio.timeout(2):
                code = await self.process.wait()
                await asyncio.gather(*drains)
                return code
        except TimeoutError:
            if self.process.returncode is not None:
                return self.process.returncode
            try:
                self.process.kill()
            except ProcessLookupError:
                return await self.process.wait()
            except OSError:
                pass
            await self.process.wait()
            return None
        finally:
            for drain in drains:
                drain.cancel()
            await asyncio.gather(*drains, return_exceptions=True)

    async def _drain_stdout(self) -> None:
        # A pending request may already own the reader during explicit close.
        with suppress(OSError, RuntimeError):
            while await self.process.stdout.read(64 * 1024):
                pass
