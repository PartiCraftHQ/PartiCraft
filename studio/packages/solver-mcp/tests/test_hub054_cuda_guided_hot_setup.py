"""Regression tests for HUB-054: guided CUDA missing diagnosis, user confirmation etiquette, and zero-restart hot activation."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import threading
from unittest import mock

import pytest

from cuda_pe_fixture import dll_image

from particraft_agent.agent import ENGINEERING_MODELING_GUARDRAILS
from particraft_agent.model_protocol import sanitize_tool_schema_for_provider
from particraft_agent.tool_receipt import bounded_tool_json
from tianix_compute.protocol_gateway import ProtocolGateway
from tianix_compute.server import ComputeHTTPServer, handler
from tianix_compute.store import ComputeStore
from tianix_solver_mcp import cuda_setup, environment_tools, integration_tools, studio_mcp
from tianix_solver_sdk import solver_discovery
from tianix_solver_sdk.integration import SolverIntegrationClient, SolverIntegrationError


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(('127.0.0.1', 0))
        return int(sock.getsockname()[1])


def _write_fake_shared_cuda(shared_root: Path, runtime_name: str = 'cuda12-' + ('b' * 32)) -> Path:
    runtime_dir = shared_root / runtime_name
    cuda_bin = runtime_dir / 'cuda' / 'bin'
    site_pkg = runtime_dir / 'site-packages'
    cuda_bin.mkdir(parents=True, exist_ok=True)
    site_pkg.mkdir(parents=True, exist_ok=True)
    (cuda_bin / 'cudart64_12.dll').write_bytes(dll_image())
    (cuda_bin / 'nvrtc64_120_0.dll').write_bytes(dll_image())
    (shared_root / 'active').write_text(runtime_name, encoding='ascii')
    return runtime_dir


class _MockUpstreamSolver:
    def __init__(self, port: int, token: str, *, mode: str = 'ready'):
        self.port = port
        self.token = token
        self.mode = mode
        self.requests: list[tuple[str, str]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def _send(self, payload: dict, status: int = 200):
                raw = json.dumps(payload, ensure_ascii=False).encode('utf-8')
                self.send_response(status)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                outer.requests.append(('GET', self.path))
                if outer.mode == 'dependency_missing':
                    return self._send({'code': 'INTERNAL_ERROR', 'message': "dependency-missing: No module named 'cupy'"}, 500)
                if self.path == '/solver/v1/protocol':
                    return self._send({'name': 'tianix-solver-integration', 'version': '1.0.0', 'protocol_version': '1.0.0'})
                if self.path == '/solver/v1/solvers':
                    return self._send({
                        'solvers': [{
                            'solver': {'id': 'mpm.unified.implicit', 'version': '1.9.13', 'build': 'test'},
                            'display_name': 'Unified MPM',
                            'availability': {'state': 'ready'},
                        }]
                    })
                return self._send({'ok': True})

            def do_POST(self):
                length = int(self.headers.get('Content-Length') or '0')
                body = json.loads(self.rfile.read(length).decode('utf-8') or '{}') if length else {}
                outer.requests.append(('POST', self.path))
                if outer.mode == 'dependency_missing':
                    return self._send({'code': 'DEPENDENCY_MISSING', 'message': 'Missing cudart64_12.dll (dependency-missing)'}, 500)
                if self.path == '/solver/v1/jobs':
                    return self._send({
                        'job_id': 'job-hot-001',
                        'status': 'queued',
                        'validation_id': body.get('validation_id', 'val-hot-1'),
                        'workspace_id': body.get('workspace_id', 'ws-hot-1'),
                    }, 202)
                return self._send({'ok': True})

        self.server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_args):
        self.server.shutdown()
        self.server.server_close()


def _start_gateway(tmp_path: Path, upstream_port: int, token: str):
    state_dir = tmp_path / 'compute-state'
    state_dir.mkdir(parents=True, exist_ok=True)
    upstream_url = f'http://127.0.0.1:{upstream_port}'
    store = ComputeStore(state_dir, upstream_url, token, [])
    srv = ComputeHTTPServer(('127.0.0.1', 0), handler(store, token, upstream_url, token))
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    return srv, thread, store, f'http://127.0.0.1:{srv.server_port}'


def _has_combinator(node) -> bool:
    if isinstance(node, dict):
        if any(k in node for k in ('oneOf', 'anyOf', 'allOf')):
            return True
        return any(_has_combinator(v) for v in node.values())
    if isinstance(node, list):
        return any(_has_combinator(item) for item in node)
    return False


def test_gateway_distinguishes_cuda_runtime_missing_from_generic_solver_unavailable(monkeypatch, tmp_path):
    shared_dir = tmp_path / '中文目录' / 'shared-cuda'
    shared_dir.mkdir(parents=True)
    fake_solver_exe = tmp_path / 'mpm-solver.exe'
    fake_solver_exe.write_bytes(b'MZ')
    dead_upstream_port = _free_port()
    token = 'hub054-gateway-secret-token'

    monkeypatch.setenv('PARTICRAFT_UNIFIED_SOLVER_ENTRY', str(fake_solver_exe))
    monkeypatch.setenv('PARTICRAFT_SHARED_CUDA_DIR', str(shared_dir))
    monkeypatch.setenv('TIANIX_DISABLE_UPSTREAM_AUTOSTART', '1')
    monkeypatch.setenv('CUDA_PATH', '')
    monkeypatch.setenv('UNIFIED_CUDA_BIN', '')
    monkeypatch.setenv('PATH', '')
    monkeypatch.delenv('TIANIX_SOLVER_URL', raising=False)
    monkeypatch.delenv('PARTICRAFT_RUNTIME_ROOT', raising=False)
    monkeypatch.setattr(solver_discovery, 'detect_nvidia_driver_status', lambda: 'supported')

    srv, _thread, store, gateway_url = _start_gateway(tmp_path, dead_upstream_port, token)
    try:
        client = SolverIntegrationClient(gateway_url, token, workspace_id='ws-1', retry_delays=[])
        with pytest.raises(SolverIntegrationError) as exc_info:
            client.solvers()

        err = exc_info.value
        assert err.status == 503
        assert err.code == 'CUDA_RUNTIME_MISSING'
        assert err.payload['error_code'] == 'cuda_runtime_missing'
        assert err.payload['status'] == 'cuda_setup_required'
        assert err.payload['requires_user_confirmation'] is True
        assert err.payload['restart_required'] is False
        assert err.payload['action_tool'] == 'configure_compute_environment'
        assert err.payload['action_args'] == {'action': 'setup_cuda'}
        assert 'cudart64_12.dll' in err.payload['missing_components']
        assert 'nvrtc64_120_0.dll' in err.payload['missing_components']
        assert '询问' in err.payload['message']

        # StudioAdapter must preserve structured cuda_setup_required instead of folding into generic tool_error.
        adapter = studio_mcp.StudioAdapter.__new__(studio_mcp.StudioAdapter)
        receipt = adapter.tool_failure_result('get_solver_capabilities', {}, err)
        assert receipt['ok'] is False
        assert receipt['status'] == 'cuda_setup_required'
        assert receipt['code'] == 'CUDA_RUNTIME_MISSING'
        assert receipt['error_code'] == 'cuda_runtime_missing'
        assert receipt['requires_user_confirmation'] is True
        assert receipt['restart_required'] is False
        assert receipt['action_tool'] == 'configure_compute_environment'
    finally:
        srv.shutdown()
        srv.server_close()
        store.close()


def test_gateway_promotes_upstream_dependency_missing_http_500_to_cuda_runtime_missing(monkeypatch, tmp_path):
    shared_dir = tmp_path / 'empty-shared-cuda'
    shared_dir.mkdir()
    upstream_port = _free_port()
    token = 'hub054-dep-missing-token'

    monkeypatch.setenv('PARTICRAFT_SHARED_CUDA_DIR', str(shared_dir))
    monkeypatch.setenv('TIANIX_DISABLE_UPSTREAM_AUTOSTART', '1')
    monkeypatch.setenv('CUDA_PATH', '')
    monkeypatch.setenv('UNIFIED_CUDA_BIN', '')
    monkeypatch.setenv('PATH', '')
    monkeypatch.delenv('TIANIX_SOLVER_URL', raising=False)
    monkeypatch.setattr(solver_discovery, 'detect_nvidia_driver_status', lambda: 'supported')

    with _MockUpstreamSolver(upstream_port, token, mode='dependency_missing'):
        srv, _thread, store, gateway_url = _start_gateway(tmp_path, upstream_port, token)
        try:
            client = SolverIntegrationClient(gateway_url, token, workspace_id='ws-1', retry_delays=[])
            with pytest.raises(SolverIntegrationError) as exc_info:
                client.submit('val-1', 'idem-1', title='dam-break')
            err = exc_info.value
            assert err.status == 503
            assert err.code == 'CUDA_RUNTIME_MISSING'
            assert err.payload['error_code'] == 'cuda_runtime_missing'
            assert err.payload['requires_user_confirmation'] is True
            assert err.payload['restart_required'] is False
        finally:
            srv.shutdown()
            srv.server_close()
            store.close()


def test_same_process_no_restart_hot_activation_from_missing_to_ready_and_submit(monkeypatch, tmp_path):
    """Single gateway + single StudioAdapter lifecycle: missing CUDA -> user confirms setup -> zero-restart submit succeeds."""
    shared_dir = tmp_path / '中文用户 空间' / 'shared-cuda'
    shared_dir.mkdir(parents=True)
    project_dir = tmp_path / 'project'
    project_dir.mkdir()
    upstream_port = _free_port()
    token = 'hub054-hot-activate-token'

    monkeypatch.setenv('PARTICRAFT_SHARED_CUDA_DIR', str(shared_dir))
    monkeypatch.setenv('PARTICRAFT_LOCAL_SOLVER', 'mpm.unified.implicit')
    monkeypatch.setenv('TIANIX_DISABLE_UPSTREAM_AUTOSTART', '1')
    monkeypatch.setenv('CUDA_PATH', '')
    monkeypatch.setenv('UNIFIED_CUDA_BIN', '')
    monkeypatch.setenv('PARTICRAFT_CUDA_ROOT', '')
    monkeypatch.setenv('PATH', '')
    monkeypatch.delenv('MPM_STUDIO_BRIDGE_URL', raising=False)
    monkeypatch.delenv('MPM_STUDIO_BRIDGE_TOKEN', raising=False)
    monkeypatch.delenv('TIANIX_SOLVER_URL', raising=False)
    monkeypatch.delenv('PARTICRAFT_RUNTIME_ROOT', raising=False)
    monkeypatch.setattr(solver_discovery, 'detect_nvidia_driver_status', lambda: 'supported')
    monkeypatch.setattr(cuda_setup, 'device_status', lambda: 'supported')
    monkeypatch.setattr(cuda_setup, 'list_windows_gpu_adapters', lambda: [
        {'name': 'NVIDIA GeForce RTX 4090', 'vendorName': 'NVIDIA', 'isSoftware': False, 'memoryMB': 24576}
    ])
    monkeypatch.setattr(cuda_setup, '_bundled_cuda_versions', lambda: None)
    monkeypatch.setattr(cuda_setup, 'probe', lambda _runtime, _cp=None: None)

    srv, _thread, store, gateway_url = _start_gateway(tmp_path, upstream_port, token)
    try:
        monkeypatch.setenv('SOLVER_API_URL', gateway_url)
        monkeypatch.setenv('SOLVER_API_KEY', token)

        # Prepare a validated local case in the project directory.
        case_file = project_dir / 'case.json'
        case_file.write_text('{}', encoding='utf-8')
        integration_tools._save(project_dir, {
            'workspace_id': 'ws-hot-1',
            'validation_id': 'val-hot-1',
            'validations': {
                'val-hot-1': {
                    'input_path': str(case_file),
                    'solver': {'id': 'mpm.unified.implicit'},
                }
            },
        })
        monkeypatch.setattr(
            integration_tools,
            '_client',
            lambda root: (
                SolverIntegrationClient(gateway_url, token, workspace_id='ws-hot-1', retry_delays=[]),
                integration_tools._load(root),
            ),
        )
        monkeypatch.setattr(
            integration_tools.engineering,
            'capture_submission',
            lambda *_a, **_k: {'snapshot_sha256': 'a' * 64},
        )
        monkeypatch.setattr(integration_tools.engineering, 'bind_job', lambda *_a, **_k: None)
        monkeypatch.setattr(integration_tools.engineering, 'reconcile', lambda *_a, **_k: None)

        # Phase 1: Initial state has NO CUDA -> structured cuda_runtime_missing everywhere.
        caps_before = environment_tools.get_environment_capabilities()
        assert caps_before['compute_environment']['cuda_status'] == 'missing'
        assert caps_before['compute_environment']['error_code'] == 'cuda_runtime_missing'
        assert caps_before['compute_environment']['requires_user_confirmation'] is True
        assert caps_before['compute_environment']['restart_required'] is False

        submit_before = integration_tools.invoke(
            project_dir, 'submit_solver_job', {'validation_id': 'val-hot-1', 'title': '溃坝算例'}
        )
        assert submit_before['ok'] is False
        assert submit_before['status'] == 'cuda_setup_required'
        assert submit_before['code'] == 'CUDA_RUNTIME_MISSING'
        assert submit_before['error_code'] == 'cuda_runtime_missing'
        assert submit_before['requires_user_confirmation'] is True
        assert submit_before['restart_required'] is False

        # Phase 2: User agrees -> Agent triggers setup_cuda (simulate downloading shared-cuda + upstream becoming live).
        def fake_install(root: Path, *_args, **_kwargs):
            _write_fake_shared_cuda(root)
            cuda_setup.activate_runtime(root, update_os_environ=True)
            return 'ready'

        monkeypatch.setattr(cuda_setup, 'install', fake_install)

        with _MockUpstreamSolver(upstream_port, token, mode='ready') as upstream:
            setup_res = environment_tools.configure_compute_environment({'action': 'setup_cuda'})
            assert setup_res['ok'] is True
            assert setup_res['status'] == 'ready'
            assert setup_res['cuda_status'] == 'ready'
            assert setup_res['hot_activated'] is True
            assert setup_res['gateway_refreshed'] is True
            assert setup_res['restart_required'] is False

            # Current process env & child solver subprocess env immediately receive ASCII-safe CUDA_PATH & PATH.
            assert os.environ['CUDA_PATH']
            if os.name == 'nt':
                assert os.environ['CUDA_PATH'].isascii()
                assert os.environ['UNIFIED_CUDA_BIN'].isascii()
            child_env = solver_discovery.build_solver_subprocess_env({'PARTICRAFT_SHARED_CUDA_DIR': str(shared_dir)})
            assert Path(child_env['UNIFIED_CUDA_BIN']).is_dir()
            assert child_env['UNIFIED_CUDA_BIN'] in child_env['PATH']

            # Phase 3: ZERO restart of gateway or Agent -> environment check & job submit immediately succeed!
            caps_after = environment_tools.get_environment_capabilities()
            assert caps_after['compute_environment']['cuda_status'] == 'ready'
            assert caps_after['compute_environment']['local_cuda_ready'] is True
            assert caps_after['compute_environment']['restart_required'] is False

            submit_after = integration_tools.invoke(
                project_dir, 'submit_solver_job', {'validation_id': 'val-hot-1', 'title': '溃坝算例'}
            )
            assert submit_after['ok'] is True
            assert submit_after['job_id'] == 'job-hot-001'
            assert submit_after['status'] == 'queued'
            assert ('POST', '/solver/v1/jobs') in upstream.requests
    finally:
        srv.shutdown()
        srv.server_close()
        store.close()


def test_bridge_mode_status_wait_and_hot_activation_refreshes_gateway(monkeypatch, tmp_path):
    shared_dir = tmp_path / 'bridge-shared-cuda'
    shared_dir.mkdir()
    upstream_port = _free_port()
    token = 'hub054-bridge-hot-token'

    monkeypatch.setenv('PARTICRAFT_SHARED_CUDA_DIR', str(shared_dir))
    monkeypatch.setenv('TIANIX_DISABLE_UPSTREAM_AUTOSTART', '1')
    monkeypatch.setenv('CUDA_PATH', '')
    monkeypatch.setenv('UNIFIED_CUDA_BIN', '')
    monkeypatch.setenv('PATH', '')

    poll_count = 0

    class BridgeHandler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            nonlocal poll_count
            length = int(self.headers.get('Content-Length') or '0')
            _ = self.rfile.read(length)
            poll_count += 1
            if poll_count == 1:
                payload = {
                    'ok': True,
                    'status': 'running',
                    'report': {'cuda': 'missing', 'solver': 'dependency-missing', 'gpuAdapters': []},
                    'cudaSetup': {'id': 'task-bridge-1', 'state': 'running', 'phase': 'downloading', 'downloaded': 800, 'total': 1600},
                }
            else:
                _write_fake_shared_cuda(shared_dir)
                payload = {
                    'ok': True,
                    'status': 'ready',
                    'report': {'cuda': 'ready', 'solver': 'ready', 'gpuAdapters': []},
                    'cudaSetup': {'id': 'task-bridge-1', 'state': 'completed', 'phase': 'verifying', 'downloaded': 1600, 'total': 1600},
                }
            raw = json.dumps(payload).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    bridge_srv = ThreadingHTTPServer(('127.0.0.1', 0), BridgeHandler)
    threading.Thread(target=bridge_srv.serve_forever, daemon=True).start()
    gw_srv, _gw_thread, store, gateway_url = _start_gateway(tmp_path, upstream_port, token)
    try:
        monkeypatch.setenv('MPM_STUDIO_BRIDGE_URL', f'http://127.0.0.1:{bridge_srv.server_port}')
        monkeypatch.setenv('MPM_STUDIO_BRIDGE_TOKEN', 'bridge-secret')
        monkeypatch.setenv('SOLVER_API_URL', gateway_url)
        monkeypatch.setenv('SOLVER_API_KEY', token)
        monkeypatch.setattr(environment_tools.time, 'sleep', lambda _s: None)

        with _MockUpstreamSolver(upstream_port, token, mode='ready'):
            res = environment_tools.configure_compute_environment({'action': 'status', 'wait_seconds': 5})
            assert poll_count == 2
            assert res['ok'] is True
            assert res['status'] == 'ready'
            assert res['cuda_status'] == 'ready'
            assert res['hot_activated'] is True
            assert res['gateway_refreshed'] is True
            assert res['restart_required'] is False
            assert os.environ['CUDA_PATH']
    finally:
        bridge_srv.shutdown()
        bridge_srv.server_close()
        gw_srv.shutdown()
        gw_srv.server_close()
        store.close()


def test_protocol_gateway_bypasses_cooldown_and_restarts_stale_autostart_child_on_cuda_install(monkeypatch, tmp_path):
    shared_dir = tmp_path / 'autostart-shared-cuda'
    shared_dir.mkdir()
    monkeypatch.setenv('PARTICRAFT_SHARED_CUDA_DIR', str(shared_dir))
    monkeypatch.setenv('CUDA_PATH', '')
    monkeypatch.setenv('UNIFIED_CUDA_BIN', '')
    monkeypatch.setenv('PATH', '')

    gw = ProtocolGateway(tmp_path / 'gw', f'http://127.0.0.1:{_free_port()}', 'secret-token-123456')

    class StaleProc:
        def __init__(self):
            self.terminated = False
            self.alive = True

        def poll(self):
            return None if self.alive else 0

        def terminate(self):
            self.terminated = True
            self.alive = False

        def wait(self, timeout=None):
            return 0

    stale = StaleProc()
    gw._autostart_process = stale
    gw._last_autostart_monotonic = 1e12  # Simulate active 8s cooldown from pre-CUDA failure
    gw._last_autostart_cuda_signature = None

    # Now shared-cuda finishes installing on disk!
    _write_fake_shared_cuda(shared_dir)
    monkeypatch.setattr(gw, '_recover_upstream_locked', lambda: True)

    # First check _sync_shared_cuda_env resets cooldown immediately.
    layout = gw._sync_shared_cuda_env()
    assert layout is not None
    assert gw._last_autostart_monotonic == 0.0

    # Reset stale process and verify refresh_runtime_environment stops the pre-CUDA child.
    gw._autostart_process = stale
    stale.alive = True
    stale.terminated = False
    gw._last_autostart_cuda_signature = None
    refreshed = gw.refresh_runtime_environment(restart_upstream=False)
    assert refreshed['ok'] is True
    assert refreshed['cuda_active'] is True
    assert refreshed['restarted_upstream'] is True
    assert refreshed['restart_required'] is False
    assert stale.terminated is True


def test_agent_guardrails_receipt_and_all_mcp_tools_three_dialect_schemas():
    # 1. Agent system guardrails enforce explicit diagnosis, user confirmation etiquette, and zero-restart hot activation.
    assert 'CUDA_RUNTIME_MISSING' in ENGINEERING_MODELING_GUARDRAILS
    assert 'cuda_runtime_missing' in ENGINEERING_MODELING_GUARDRAILS
    assert '严禁未经用户明确同意' in ENGINEERING_MODELING_GUARDRAILS
    assert 'configure_compute_environment' in ENGINEERING_MODELING_GUARDRAILS
    assert '无需重启' in ENGINEERING_MODELING_GUARDRAILS

    # 2. Tool receipt compaction preserves all CUDA diagnosis & hot-activation metadata.
    sample_receipt = {
        'ok': False,
        'status': 'cuda_setup_required',
        'code': 'CUDA_RUNTIME_MISSING',
        'error_code': 'cuda_runtime_missing',
        'cuda_status': 'missing',
        'requires_user_confirmation': True,
        'restart_required': False,
        'action_tool': 'configure_compute_environment',
        'download_size_mb': 1571,
        'shared_cuda_dir': 'C:/' + 'Users/demo/AppData/Roaming/Tianix/shared-cuda',
        'message': '检测到 NVIDIA GPU，缺少 CUDA 12 运行时',
    }
    compacted = json.loads(bounded_tool_json(sample_receipt, json.dumps(sample_receipt, ensure_ascii=False), 900))
    assert compacted['error_code'] == 'cuda_runtime_missing'
    assert compacted['code'] == 'CUDA_RUNTIME_MISSING'
    assert compacted['cuda_status'] == 'missing'
    assert compacted['requires_user_confirmation'] is True
    assert compacted['restart_required'] is False
    assert compacted['action_tool'] == 'configure_compute_environment'
    assert compacted['download_size_mb'] == 1571

    # 3. Every Studio MCP tool schema flattens to 0 oneOf/anyOf/allOf across chat/anthropic/gemini.
    import sys
    tests_dir = Path(__file__).resolve().parent
    if str(tests_dir) not in sys.path:
        sys.path.insert(0, str(tests_dir))
    import test_studio_tool_inventory as inv

    tools = inv.studio_tool_inventory()
    env_names = {t['name'] for t in tools}
    assert 'get_environment_capabilities' in env_names
    assert 'configure_compute_environment' in env_names

    cfg_tool = next(t for t in tools if t['name'] == 'configure_compute_environment')
    assert '严禁未经用户同意' in cfg_tool['description']
    assert '无需重启' in cfg_tool['description']
    assert 'wait_seconds' in cfg_tool['inputSchema']['properties']

    for dialect in ('chat', 'anthropic', 'gemini'):
        for tool in tools:
            flattened = sanitize_tool_schema_for_provider(tool['inputSchema'], dialect)
            assert not _has_combinator(flattened), f'{tool["name"]} retained combinator in {dialect}'


def test_negative_boundary_no_nvidia_gpu_unsupported_never_prompts_cuda_download(monkeypatch, tmp_path):
    shared_dir = tmp_path / 'unsupported-shared-cuda'
    shared_dir.mkdir()
    upstream_port = _free_port()
    token = 'hub054-no-nvidia-token'

    monkeypatch.setenv('PARTICRAFT_SHARED_CUDA_DIR', str(shared_dir))
    monkeypatch.setenv('TIANIX_DISABLE_UPSTREAM_AUTOSTART', '1')
    monkeypatch.setenv('CUDA_PATH', '')
    monkeypatch.setenv('UNIFIED_CUDA_BIN', '')
    monkeypatch.setenv('PATH', '')
    monkeypatch.delenv('TIANIX_SOLVER_URL', raising=False)
    monkeypatch.delenv('TIANIX_MPM_UPSTREAM', raising=False)
    monkeypatch.delenv('PARTICRAFT_RUNTIME_ROOT', raising=False)
    monkeypatch.setattr(solver_discovery, 'detect_nvidia_driver_status', lambda: 'unsupported')
    monkeypatch.setattr(cuda_setup, 'device_status', lambda: 'unsupported')

    diag = solver_discovery.diagnose_local_cuda_runtime()
    assert diag['ready'] is False
    assert diag['status'] == 'unsupported'
    assert diag['cuda_status'] == 'unsupported'
    assert diag['error_code'] == 'cuda_gpu_unsupported'
    assert diag['nvidia_gpu_detected'] is False
    assert diag['requires_user_confirmation'] is False
    assert 'action_tool' not in diag

    with _MockUpstreamSolver(upstream_port, token, mode='dependency_missing'):
        srv, _thread, store, gateway_url = _start_gateway(tmp_path, upstream_port, token)
        try:
            monkeypatch.setenv('SOLVER_API_URL', gateway_url)
            client = SolverIntegrationClient(gateway_url, token, workspace_id='ws-1', retry_delays=[])
            with pytest.raises(SolverIntegrationError) as exc_info:
                client.submit('val-1', 'idem-1', title='unsupported-gpu-case')
            err = exc_info.value
            assert err.status == 503
            assert err.code == 'CUDA_GPU_UNSUPPORTED'
            assert err.payload['status'] == 'unsupported'
            assert err.payload['cuda_status'] == 'unsupported'
            assert err.payload['error_code'] == 'cuda_gpu_unsupported'
            assert err.payload['nvidia_gpu_detected'] is False
            assert err.payload['requires_user_confirmation'] is False
            assert 'action_tool' not in err.payload
            assert 'download_size_mb' not in err.payload
            assert 'shared_cuda_dir' not in err.payload

            raw_dep_err = SolverIntegrationError(
                500,
                {'code': 'DEPENDENCY_MISSING', 'message': 'Missing cudart64_12.dll (dependency-missing)'},
            )
            ctx = integration_tools.service_unavailable_context(raw_dep_err)
            assert ctx['availability'] == 'unavailable'
            assert ctx['code'] == 'CUDA_GPU_UNSUPPORTED'
            assert ctx['cuda_status'] == 'unsupported'
            assert ctx['nvidia_gpu_detected'] is False
            assert ctx['requires_user_confirmation'] is False
            assert 'action_tool' not in ctx
            assert 'shared_cuda_dir' not in ctx

            adapter = studio_mcp.StudioAdapter.__new__(studio_mcp.StudioAdapter)
            receipt = adapter.tool_failure_result('get_solver_capabilities', {}, raw_dep_err)
            assert receipt['ok'] is False
            assert receipt['code'] == 'CUDA_GPU_UNSUPPORTED'
            assert receipt['status'] == 'unsupported'
            assert receipt['nvidia_gpu_detected'] is False
            assert receipt['requires_user_confirmation'] is False
            assert 'action_tool' not in receipt
            assert 'shared_cuda_dir' not in receipt
            assert 'download_size_mb' not in receipt
        finally:
            srv.shutdown()
            srv.server_close()
            store.close()


@pytest.mark.parametrize(
    'driver_state,expected_code,expected_error_code',
    [
        ('driver-outdated', 'CUDA_DRIVER_OUTDATED', 'cuda_driver_outdated'),
        ('driver-unavailable', 'CUDA_DRIVER_UNAVAILABLE', 'cuda_driver_unavailable'),
    ],
)
def test_negative_boundary_outdated_or_unavailable_driver_never_prompts_cuda_download(
    monkeypatch, tmp_path, driver_state, expected_code, expected_error_code
):
    shared_dir = tmp_path / f'{driver_state}-shared-cuda'
    shared_dir.mkdir()
    upstream_port = _free_port()
    token = 'hub054-driver-state-token'

    monkeypatch.setenv('PARTICRAFT_SHARED_CUDA_DIR', str(shared_dir))
    monkeypatch.setenv('TIANIX_DISABLE_UPSTREAM_AUTOSTART', '1')
    monkeypatch.setenv('CUDA_PATH', '')
    monkeypatch.setenv('UNIFIED_CUDA_BIN', '')
    monkeypatch.setenv('PATH', '')
    monkeypatch.delenv('TIANIX_SOLVER_URL', raising=False)
    monkeypatch.delenv('TIANIX_MPM_UPSTREAM', raising=False)
    monkeypatch.delenv('PARTICRAFT_RUNTIME_ROOT', raising=False)
    monkeypatch.setattr(solver_discovery, 'detect_nvidia_driver_status', lambda: driver_state)
    monkeypatch.setattr(cuda_setup, 'device_status', lambda: driver_state)

    diag = solver_discovery.diagnose_local_cuda_runtime()
    assert diag['ready'] is False
    assert diag['status'] == driver_state
    assert diag['cuda_status'] == driver_state
    assert diag['error_code'] == expected_error_code
    assert diag['nvidia_gpu_detected'] is False
    assert diag['requires_user_confirmation'] is False
    assert 'action_tool' not in diag

    with _MockUpstreamSolver(upstream_port, token, mode='dependency_missing'):
        srv, _thread, store, gateway_url = _start_gateway(tmp_path, upstream_port, token)
        try:
            monkeypatch.setenv('SOLVER_API_URL', gateway_url)
            client = SolverIntegrationClient(gateway_url, token, workspace_id='ws-1', retry_delays=[])
            with pytest.raises(SolverIntegrationError) as exc_info:
                client.submit('val-1', 'idem-1', title='outdated-driver-case')
            err = exc_info.value
            assert err.status == 503
            assert err.code == expected_code
            assert err.payload['status'] == driver_state
            assert err.payload['cuda_status'] == driver_state
            assert err.payload['error_code'] == expected_error_code
            assert err.payload['nvidia_gpu_detected'] is False
            assert err.payload['requires_user_confirmation'] is False
            assert 'action_tool' not in err.payload
            assert 'download_size_mb' not in err.payload

            raw_dep_err = SolverIntegrationError(
                500,
                {'code': 'INTERNAL_ERROR', 'message': "dependency-missing: No module named 'cupy'"},
            )
            adapter = studio_mcp.StudioAdapter.__new__(studio_mcp.StudioAdapter)
            receipt = adapter.tool_failure_result('submit_solver_job', {}, raw_dep_err)
            assert receipt['ok'] is False
            assert receipt['code'] == expected_code
            assert receipt['status'] == driver_state
            assert receipt['cuda_status'] == driver_state
            assert receipt['error_code'] == expected_error_code
            assert receipt['nvidia_gpu_detected'] is False
            assert receipt['requires_user_confirmation'] is False
            assert 'action_tool' not in receipt
            assert 'shared_cuda_dir' not in receipt
        finally:
            srv.shutdown()
            srv.server_close()
            store.close()


def test_negative_boundary_remote_solver_url_never_prompts_local_shared_cuda_download(monkeypatch, tmp_path):
    shared_dir = tmp_path / 'remote-test-shared-cuda'
    shared_dir.mkdir()
    upstream_port = _free_port()
    token = 'hub054-remote-solver-token'

    # Even if the client machine itself has a supported NVIDIA GPU without local CUDA DLLs,
    # targeting a remote solver (TIANIX_SOLVER_URL=http://10.0.0.5:18789) must NEVER prompt local CUDA download.
    monkeypatch.setenv('PARTICRAFT_SHARED_CUDA_DIR', str(shared_dir))
    monkeypatch.setenv('TIANIX_SOLVER_URL', 'http://10.0.0.5:18789')
    monkeypatch.setenv('TIANIX_DISABLE_UPSTREAM_AUTOSTART', '1')
    monkeypatch.setenv('CUDA_PATH', '')
    monkeypatch.setenv('UNIFIED_CUDA_BIN', '')
    monkeypatch.setenv('PATH', '')
    monkeypatch.delenv('PARTICRAFT_RUNTIME_ROOT', raising=False)
    monkeypatch.setattr(solver_discovery, 'detect_nvidia_driver_status', lambda: 'supported')

    with _MockUpstreamSolver(upstream_port, token, mode='dependency_missing'):
        srv, _thread, store, gateway_url = _start_gateway(tmp_path, upstream_port, token)
        try:
            monkeypatch.setenv('SOLVER_API_URL', gateway_url)
            client = SolverIntegrationClient(gateway_url, token, workspace_id='ws-1', retry_delays=[])
            with pytest.raises(SolverIntegrationError) as exc_info:
                client.submit('val-1', 'idem-1', title='remote-solver-case')
            err = exc_info.value
            assert err.status == 500
            assert err.code == 'DEPENDENCY_MISSING'
            assert 'shared_cuda_dir' not in err.payload
            assert 'action_tool' not in err.payload

            adapter = studio_mcp.StudioAdapter.__new__(studio_mcp.StudioAdapter)
            for candidate_err in (
                err,
                SolverIntegrationError(
                    503,
                    {
                        'code': 'CUDA_RUNTIME_MISSING',
                        'message': 'Remote worker missing cudart64_12.dll',
                        'details': {
                            'error_code': 'cuda_runtime_missing',
                            'shared_cuda_dir': str(shared_dir),
                            'action_tool': 'configure_compute_environment',
                        },
                    },
                ),
            ):
                ctx = integration_tools.service_unavailable_context(candidate_err)
                assert ctx['availability'] == 'unavailable'
                assert ctx['recovery']['service_mode'] == 'external'
                assert ctx.get('code') != 'CUDA_RUNTIME_MISSING'
                assert ctx.get('requires_user_confirmation') is False
                assert ctx.get('nvidia_gpu_detected') is False
                assert 'shared_cuda_dir' not in ctx
                assert 'action_tool' not in ctx
                assert 'download_size_mb' not in ctx

                receipt = adapter.tool_failure_result('get_solver_capabilities', {}, candidate_err)
                assert receipt['ok'] is False
                assert receipt['availability'] == 'unavailable'
                assert receipt['code'] != 'CUDA_RUNTIME_MISSING'
                assert receipt['status'] != 'cuda_setup_required'
                assert receipt.get('requires_user_confirmation') is False
                assert receipt.get('nvidia_gpu_detected') is False
                assert 'shared_cuda_dir' not in receipt
                assert 'action_tool' not in receipt
                assert 'download_size_mb' not in receipt
                assert 'shared_cuda_dir' not in receipt.get('details', {})
                assert 'action_tool' not in receipt.get('details', {})
        finally:
            srv.shutdown()
            srv.server_close()
            store.close()


def test_negative_boundary_incomplete_shared_cuda_falls_back_to_system_cuda_or_honest_driver_status(
    monkeypatch, tmp_path
):
    shared_dir = tmp_path / 'incomplete-shared-cuda'
    broken_name = 'cuda12-' + ('c' * 32)
    broken_bin = shared_dir / broken_name / 'cuda' / 'bin'
    broken_bin.mkdir(parents=True)
    # Incomplete: only cudart64_12.dll present, nvrtc64_120_0.dll missing!
    (broken_bin / 'cudart64_12.dll').write_bytes(dll_image())
    (shared_dir / 'active').write_text(broken_name, encoding='ascii')

    sys_cuda = tmp_path / 'SystemCUDA_v12_4'
    sys_bin = sys_cuda / 'bin'
    sys_bin.mkdir(parents=True)
    (sys_bin / 'cudart64_12.dll').write_bytes(dll_image())
    (sys_bin / 'nvrtc64_120_0.dll').write_bytes(dll_image())

    # Part A: Incomplete shared-cuda/active must NOT clobber system CUDA_PATH and must auto-fallback to system_cuda.
    env_with_sys_cuda = {
        'PARTICRAFT_SHARED_CUDA_DIR': str(shared_dir),
        'CUDA_PATH': str(sys_cuda),
        'UNIFIED_CUDA_BIN': '',
        'PATH': '',
    }
    assert solver_discovery.inject_shared_cuda_env(env_with_sys_cuda, shared_root=shared_dir) is None
    assert env_with_sys_cuda['CUDA_PATH'] == str(sys_cuda)

    fallback_diag = solver_discovery.diagnose_local_cuda_runtime(env=env_with_sys_cuda, shared_root=shared_dir)
    assert fallback_diag['ready'] is True
    assert fallback_diag['status'] == 'ready'
    assert fallback_diag['cuda_status'] == 'ready'
    assert fallback_diag['source'] == 'system_cuda'
    assert fallback_diag['cuda_path'] == str(sys_cuda)
    assert fallback_diag['cuda_bin'] == str(sys_bin)
    assert fallback_diag['warnings']
    assert fallback_diag['incomplete_shared_cuda']['missing_components'] == ['nvrtc64_120_0.dll']

    # Part B: When all CUDA candidates are absent/incomplete, pass through real detect_nvidia_driver_status().
    env_no_fallback = {
        'PARTICRAFT_SHARED_CUDA_DIR': str(shared_dir),
        'CUDA_PATH': '',
        'UNIFIED_CUDA_BIN': '',
        'PATH': '',
    }
    for non_supported, expected_err_code in (
        ('unsupported', 'cuda_gpu_unsupported'),
        ('driver-outdated', 'cuda_driver_outdated'),
        ('driver-unavailable', 'cuda_driver_unavailable'),
    ):
        monkeypatch.setattr(solver_discovery, 'detect_nvidia_driver_status', lambda state=non_supported: state)
        diag = solver_discovery.diagnose_local_cuda_runtime(env=env_no_fallback, shared_root=shared_dir)
        assert diag['ready'] is False
        assert diag['status'] == non_supported
        assert diag['cuda_status'] == non_supported
        assert diag['error_code'] == expected_err_code
        assert diag.get('code') != 'CUDA_RUNTIME_MISSING'
        assert diag['nvidia_gpu_detected'] is False
        assert diag['requires_user_confirmation'] is False
        assert 'action_tool' not in diag

    monkeypatch.setattr(solver_discovery, 'detect_nvidia_driver_status', lambda: 'supported')
    supported_diag = solver_discovery.diagnose_local_cuda_runtime(env=env_no_fallback, shared_root=shared_dir)
    assert supported_diag['ready'] is False
    assert supported_diag['status'] == 'runtime-error'
    assert supported_diag['cuda_status'] == 'runtime-error'
    assert supported_diag['source'] == 'shared_cuda_incomplete'
    assert supported_diag['error_code'] == 'cuda_runtime_missing'
    assert supported_diag['code'] == 'CUDA_RUNTIME_MISSING'
    assert supported_diag['nvidia_gpu_detected'] is True
    assert supported_diag['requires_user_confirmation'] is True
    assert supported_diag['missing_components'] == ['nvrtc64_120_0.dll']
    assert supported_diag['action_tool'] == 'configure_compute_environment'
