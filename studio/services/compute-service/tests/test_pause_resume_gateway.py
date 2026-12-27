"""Tests for pause and resume routes and available_actions in ProtocolGateway and tianix-compute."""

from __future__ import annotations

import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from types import SimpleNamespace
import threading
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from tianix_compute.server import handler
from tianix_solver_sdk.integration import SolverIntegrationClient


def _reply(req_handler: BaseHTTPRequestHandler, payload: dict | bytes, code: int = 200) -> None:
    is_bin = isinstance(payload, bytes)
    raw = payload if is_bin else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req_handler.send_response(code)
    req_handler.send_header("Content-Type", "application/octet-stream" if is_bin else "application/json")
    req_handler.send_header("Content-Length", str(len(raw)))
    req_handler.end_headers()
    req_handler.wfile.write(raw)


def test_gateway_pause_and_resume_lifecycle_and_actions(tmp_path: Path):
    commands_received: list[str] = []
    job_id = "job-" + "a" * 32
    ws_id = "b" * 32
    val_id = "c" * 32
    effective_bytes = json.dumps({"parameters": {"grid": {"nx": 4, "ny": 4, "nz": 4}}}).encode("utf-8")
    current_status = {"value": "running", "step": 14, "fraction": 0.35}

    def job_payload() -> dict:
        return {
            "job_id": job_id,
            "workspace_id": ws_id,
            "validation_id": val_id,
            "solver": {"id": "mpm.unified.implicit", "version": "1.0.0", "build": "d" * 64, "descriptor_revision": "f" * 64},
            "operation_id": "solve",
            "status": current_status["value"],
            "progress": {
                "fraction": current_status["fraction"],
                "phase": current_status["value"],
                "diagnostics": {"step": current_status["step"], "time_s": 0.035, "end_time_s": 0.1},
            },
            "input_digest": "e" * 64,
            "created_at": "2026-11-28T00:00:00Z",
            "started_at": "2026-11-28T00:00:01Z",
        }

    class UpstreamHandler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            return

        def do_GET(self):
            route = urlsplit(self.path).path
            if route == f"/solver/v1/jobs/{job_id}":
                return _reply(self, job_payload())
            if route.endswith("/content"):
                return _reply(self, effective_bytes)
            return _reply(self, {"code": "OBJECT_NOT_FOUND", "message": "not found", "retryable": False}, 404)

        def do_POST(self):
            route = urlsplit(self.path).path
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length)) if length else {}
            if route == "/solver/v1/workspaces":
                return _reply(self, {"workspace_id": ws_id, "display_name": body.get("display_name", "proj")}, 201)
            if route == "/solver/v1/validations":
                return _reply(
                    self,
                    {
                        "validation_id": val_id,
                        "status": "valid",
                        "issues": [],
                        "resolved_input": {"artifact_id": "resolved", "sha256": "1" * 64},
                        "effective_parameters": {
                            "artifact_id": "effective",
                            "sha256": hashlib.sha256(effective_bytes).hexdigest(),
                        },
                    },
                    201,
                )
            if route == "/solver/v1/jobs":
                return _reply(self, job_payload(), 202)
            if route == f"/solver/v1/jobs/{job_id}/commands":
                cmd = body["command"]
                commands_received.append(cmd)
                if cmd == "pause":
                    current_status["value"] = "paused"
                elif cmd == "resume":
                    current_status["value"] = "running"
                    current_status["step"] = 15
                elif cmd == "cancel":
                    current_status["value"] = "cancelled"
                return _reply(self, job_payload())
            return _reply(self, {"code": "NOT_FOUND", "message": "unknown", "retryable": False}, 404)

    upstream = ThreadingHTTPServer(("127.0.0.1", 0), UpstreamHandler)
    up_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    up_thread.start()
    host_token = "fixture-host-token"
    up_token = "fixture-upstream-token"
    root = tmp_path / "service"
    root.mkdir()
    store = SimpleNamespace(root=root, installations=lambda: [])
    gateway_srv = ThreadingHTTPServer(
        ("127.0.0.1", 0),
        handler(store, host_token, f"http://127.0.0.1:{upstream.server_port}", up_token),
    )
    gw_thread = threading.Thread(target=gateway_srv.serve_forever, daemon=True)
    gw_thread.start()

    gw_url = f"http://127.0.0.1:{gateway_srv.server_port}"
    client = SolverIntegrationClient(gw_url, host_token)
    opener = build_opener(ProxyHandler({}))

    def call_gateway(method: str, path: str, body: dict | None = None) -> dict:
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = Request(
            f"{gw_url}{path}",
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {host_token}",
                "Content-Type": "application/json",
            },
        )
        with opener.open(req, timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8"))

    try:
        proj_dir = tmp_path / "proj" / "conversations" / "conv1"
        proj_dir.mkdir(parents=True)
        client.register_workspace(proj_dir)
        client.validate(
            {
                "workspace_id": client.workspace_id,
                "protocol_version": "1.0.0",
                "solver": {"id": "mpm.unified.implicit", "version": "1.0.0", "build": "d" * 64, "descriptor_revision": "f" * 64},
                "profile": {"id": "mpm.implicit", "version": "1.0.0", "schema_sha256": "2" * 64},
                "operation_id": "solve",
                "required_features": [],
                "document": {"parameters": {"grid": {"nx": 4, "ny": 4, "nz": 4}}, "assets": []},
            }
        )
        client.submit(val_id, "idem-pause-resume-1", title="船体波浪冲击模拟")

        active_list = call_gateway("GET", "/v1/jobs?status=active")
        assert active_list["active_count"] == 1
        assert active_list["jobs"][0]["available_actions"] == ["metadata", "pause", "cancel"]

        paused_job = call_gateway("POST", f"/v1/jobs/{job_id}/pause", {})
        assert paused_job["status"] == "paused"
        assert paused_job["available_actions"] == ["metadata", "resume", "cancel"]

        still_active = call_gateway("GET", "/v1/jobs?status=active")
        assert still_active["active_count"] == 1
        assert still_active["jobs"][0]["status"] == "paused"

        resumed_job = call_gateway("POST", f"/v1/jobs/{job_id}/resume", {})
        assert resumed_job["status"] == "running"
        assert resumed_job["available_actions"] == ["metadata", "pause", "cancel"]
        assert resumed_job["progress_diagnostics"]["step"] == 15
        assert commands_received == ["pause", "resume"]
    finally:
        gateway_srv.shutdown()
        gateway_srv.server_close()
        gw_thread.join()
        upstream.shutdown()
        upstream.server_close()
        up_thread.join()


def test_mcp_integration_tools_pause_and_resume_aliases(tmp_path: Path, monkeypatch):
    from tianix_solver_mcp import integration_tools

    calls: list[tuple[str, str]] = []
    state = {"jobs": {"job-1": {}, "job-2": {}}}

    class FakeClient:
        workspace_id = "w" * 32

        def command(self, job_id: str, command: str) -> dict:
            calls.append((job_id, command))
            return {
                "job_id": job_id,
                "status": "paused" if command == "pause" else "running",
                "progress": {"fraction": 0.5, "diagnostics": {"step": 20}},
            }

    fake = FakeClient()
    monkeypatch.setattr(integration_tools, "_client", lambda _root: (fake, state))

    r1 = integration_tools.invoke(tmp_path, "pause_solver_job", {"job_id": "job-1"})
    assert r1["ok"] is True and r1["job"]["status"] == "paused"

    r2 = integration_tools.invoke(tmp_path, "resume_solver_job", {"job_id": "job-1"})
    assert r2["ok"] is True and r2["job"]["status"] == "running"

    r3 = integration_tools.invoke(tmp_path, "pause_job", {"job_id": "job-2"})
    assert r3["ok"] is True and r3["job"]["status"] == "paused"

    r4 = integration_tools.invoke(tmp_path, "resume_job", {"job_id": "job-2"})
    assert r4["ok"] is True and r4["job"]["status"] == "running"

    assert calls == [("job-1", "pause"), ("job-1", "resume"), ("job-2", "pause"), ("job-2", "resume")]
