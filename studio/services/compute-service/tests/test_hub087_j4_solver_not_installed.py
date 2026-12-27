"""Regression tests for HUB-087 J4 SR-4: HTTP 503 SOLVER_NOT_INSTALLED before CUDA diagnosis or generic 502."""
from __future__ import annotations

from http.server import ThreadingHTTPServer
import socket
import threading
from pathlib import Path

import pytest

from tianix_compute.protocol_gateway import ProtocolGateway
from tianix_compute.server import ComputeHTTPServer, handler
from tianix_compute.store import ComputeStore
import tianix_solver_sdk.solver_discovery as solver_discovery
from tianix_solver_sdk.integration import SolverIntegrationClient, SolverIntegrationError


STUDIO_ROOT = Path(__file__).resolve().parents[3]
EXPECTED_CONTRACT_VERSION = (STUDIO_ROOT / 'contracts' / 'solver_public' / 'VERSION').read_text(encoding='utf-8').strip()


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(('127.0.0.1', 0))
        return int(sock.getsockname()[1])


def _isolate_missing_solver_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    empty_studio = tmp_path / 'clean_open_studio'
    contracts_dir = empty_studio / 'contracts' / 'solver_public'
    contracts_dir.mkdir(parents=True)
    (contracts_dir / 'VERSION').write_text(f'{EXPECTED_CONTRACT_VERSION}\n', encoding='utf-8')

    empty_shared_cuda = tmp_path / 'empty_shared_cuda'
    empty_shared_cuda.mkdir()

    monkeypatch.setenv('PARTICRAFT_STUDIO_ROOT', str(empty_studio))
    monkeypatch.setenv('PARTICRAFT_SHARED_CUDA_DIR', str(empty_shared_cuda))
    monkeypatch.setenv('CUDA_PATH', '')
    monkeypatch.setenv('UNIFIED_CUDA_BIN', '')
    monkeypatch.setenv('PATH', '')
    for env_key in (
        'PARTICRAFT_UNIFIED_SOLVER_ENTRY',
        'PARTICRAFT_SOLVER_RELEASE_DIR',
        'PARTICRAFT_DEV_SOLVER_SOURCE',
        'PARTICRAFT_RUNTIME_ROOT',
        'PARTICRAFT_EDITION',
        'TIANIX_SOLVER_URL',
        'TIANIX_MPM_UPSTREAM',
    ):
        monkeypatch.delenv(env_key, raising=False)
    # Simulate an RTX GPU machine WITHOUT local CUDA 12 DLLs to ensure CUDA download prompt is NOT triggered!
    monkeypatch.setattr(solver_discovery, 'detect_nvidia_driver_status', lambda: 'supported')
    return empty_studio


def test_server_returns_503_solver_not_installed_without_misleading_cuda_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _isolate_missing_solver_env(monkeypatch, tmp_path)
    assert solver_discovery.discover_unified_solver_entry() is None

    dead_port = _free_port()
    token = 'hub087-j4-missing-solver-token'
    upstream_url = f'http://127.0.0.1:{dead_port}'
    store = ComputeStore(tmp_path / 'compute_state', upstream_url, token, [])
    srv = ComputeHTTPServer(('127.0.0.1', 0), handler(store, token, upstream_url, token))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        gateway_url = f'http://127.0.0.1:{srv.server_port}'
        client = SolverIntegrationClient(gateway_url, token, workspace_id='ws-1', retry_delays=[])

        for call in (
            lambda: client.solvers(),
            lambda: client.protocol(),
            lambda: client.submit('val-1', 'idem-1', title='missing-exe-test'),
        ):
            with pytest.raises(SolverIntegrationError) as exc_info:
                call()
            err = exc_info.value
            assert err.status == 503
            assert err.code == 'SOLVER_NOT_INSTALLED'
            assert err.retryable is False
            assert err.payload['ok'] is False
            assert err.payload['code'] == 'SOLVER_NOT_INSTALLED'
            assert err.payload['error_code'] == 'solver_not_installed'
            assert err.payload['retryable'] is False
            assert err.payload['compatible_solver_version'] == EXPECTED_CONTRACT_VERSION
            assert err.payload['requires_user_confirmation'] is False
            assert 'mpm-solver.exe' in err.payload['message']
            assert EXPECTED_CONTRACT_VERSION in err.payload['message']
            assert 'PARTICRAFT_UNIFIED_SOLVER_ENTRY' in err.payload['message']
            assert 'action_tool' not in err.payload
            assert 'download_size_mb' not in err.payload
            assert err.payload.get('status') != 'cuda_setup_required'
    finally:
        srv.shutdown()
        srv.server_close()
        store.close()


def test_protocol_gateway_installations_raises_503_solver_not_installed_even_with_cached_descriptors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _isolate_missing_solver_env(monkeypatch, tmp_path)
    dead_port = _free_port()
    gw = ProtocolGateway(tmp_path / 'gw_state', f'http://127.0.0.1:{dead_port}', 'secret-token-value-1234')
    # Even if stale cached descriptors exist on disk, missing mpm-solver.exe must NOT report cuda_setup_required!
    gw.index['descriptors'] = [
        {
            'solver': {'id': 'mpm.unified.implicit', 'version': EXPECTED_CONTRACT_VERSION, 'build': 'cached'},
            'display_name': 'Unified MPM',
        }
    ]

    cuda_probe_called = False
    orig_diag = gw.diagnose_local_cuda

    def _spy_diag():
        nonlocal cuda_probe_called
        cuda_probe_called = True
        return orig_diag()

    monkeypatch.setattr(gw, 'diagnose_local_cuda', _spy_diag)

    with pytest.raises(SolverIntegrationError) as exc_info:
        gw.installations()

    err = exc_info.value
    assert cuda_probe_called is False
    assert err.status == 503
    assert err.code == 'SOLVER_NOT_INSTALLED'
    assert err.retryable is False
    assert err.payload['compatible_solver_version'] == EXPECTED_CONTRACT_VERSION
    assert 'mpm-solver.exe' in err.payload['message']
    assert 'PARTICRAFT_UNIFIED_SOLVER_ENTRY' in err.payload['message']
    assert 'action_tool' not in err.payload


def test_remote_configured_upstream_keeps_502_unavailable_when_local_exe_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _isolate_missing_solver_env(monkeypatch, tmp_path)
    dead_port = _free_port()
    token = 'hub087-j4-remote-upstream-token'
    # User explicitly configured a remote solver URL: local mpm-solver.exe absence must not mask remote 502.
    monkeypatch.setenv('TIANIX_SOLVER_URL', 'http://198.51.100.25:18789')

    upstream_url = f'http://127.0.0.1:{dead_port}'
    store = ComputeStore(tmp_path / 'remote_state', upstream_url, token, [])
    srv: ThreadingHTTPServer = ComputeHTTPServer(('127.0.0.1', 0), handler(store, token, upstream_url, token))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        client = SolverIntegrationClient(f'http://127.0.0.1:{srv.server_port}', token, retry_delays=[])
        with pytest.raises(SolverIntegrationError) as exc_info:
            client.solvers()
        assert exc_info.value.status == 502
        assert exc_info.value.code == 'SOLVER_SERVICE_UNAVAILABLE'
        assert exc_info.value.retryable is True
    finally:
        srv.shutdown()
        srv.server_close()
        store.close()
