"""Regression tests for HUB-004: historical job retry from snapshots, loopback proxy bypass, and self-healing."""
from __future__ import annotations

import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import threading
import time
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import uuid4

import pytest

from tianix_compute.process import _vendor_environment
from tianix_compute.protocol_gateway import ProtocolGateway
from tianix_compute.server import handler
from tianix_compute.store import ComputeStore, read, write
from tianix_solver_sdk.compute import ComputeClient
from tianix_solver_sdk.integration import (
    SolverIntegrationClient,
    SolverIntegrationError,
    ensure_loopback_no_proxy,
    normalize_loopback_url,
)

ABAQUS_DECK_TEMPLATE = {
    'schema_version': 'abaqus-deck/v1',
    'title': '历史结构有限元作业',
    'deck': (
        '*HEADING\n'
        '*INCLUDE, INPUT=mesh.inc\n'
        '*ELEMENT,TYPE=C3D8\n'
        '1,1,2,3,4,5,6,7,8\n'
        '*STEP\n*STATIC\n*END STEP\n'
    ),
}


def _json_response(req_handler: BaseHTTPRequestHandler, payload, status: int = 200) -> None:
    binary = isinstance(payload, bytes)
    encoded = payload if binary else json.dumps(payload, ensure_ascii=False).encode('utf-8')
    req_handler.send_response(status)
    req_handler.send_header('Content-Length', str(len(encoded)))
    req_handler.send_header('Content-Type', 'application/octet-stream' if binary else 'application/json; charset=utf-8')
    req_handler.end_headers()
    req_handler.wfile.write(encoded)


def _start_snapshot_upstream(state: dict) -> ThreadingHTTPServer:
    class SnapshotUpstream(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            self._dispatch()

        def do_POST(self):
            self._dispatch()

        def _dispatch(self):
            size = int(self.headers.get('Content-Length', 0))
            raw = self.rfile.read(size) if size else b''
            route = urlsplit(self.path).path
            is_json = 'json' in self.headers.get('Content-Type', '')
            body = json.loads(raw) if raw and is_json else raw
            if self.headers.get('Authorization') != f"Bearer {state['token']}":
                return _json_response(self, dict(code='UNAUTHENTICATED', message='bad token', retryable=False), 401)
            if route == '/solver/v1/health':
                return _json_response(self, dict(ok=True, ready=True))
            if route == '/solver/v1/protocol':
                return _json_response(self, dict(
                    name='tianix-solver-integration',
                    version='1.0.0',
                    protocol_version='1.0.0',
                    features=[],
                    service_version='2.0.0',
                    limits=dict(max_preview_entities=200000, max_preview_bytes=8388608),
                ))
            if route == '/solver/v1/solvers':
                return _json_response(self, dict(solvers=[state['descriptor']]))
            if route == '/solver/v1/workspaces' and self.command == 'POST':
                ws_id = state.get('next_workspace_id') or f'ws-{uuid4().hex[:8]}'
                state['workspaces'].add(ws_id)
                return _json_response(self, dict(workspace_id=ws_id, display_name=body.get('display_name', '')), 201)
            if route == '/solver/v1/artifacts' and self.command == 'POST':
                art_id = f'art-{uuid4().hex[:10]}'
                digest = hashlib.sha256(raw).hexdigest()
                state['artifacts'][art_id] = dict(
                    artifact_id=art_id,
                    sha256=digest,
                    size_bytes=len(raw),
                    bytes=raw,
                    role=self.headers.get('X-Artifact-Role', 'input'),
                    name=self.headers.get('X-Artifact-Name', 'asset.bin'),
                )
                return _json_response(self, {
                    k: v for k, v in state['artifacts'][art_id].items() if k != 'bytes'
                }, 201)
            parts = route.strip('/').split('/')
            if len(parts) == 4 and parts[:3] == ['solver', 'v1', 'artifacts']:
                art_id = parts[3]
                if art_id == '0' * 32 and state.get('probe_missing'):
                    return _json_response(self, dict(code='OBJECT_NOT_FOUND', message='Unknown workspace.'), 404)
                if art_id not in state['artifacts']:
                    return _json_response(self, dict(code='OBJECT_NOT_FOUND', message='missing artifact', retryable=False), 404)
                return _json_response(self, {k: v for k, v in state['artifacts'][art_id].items() if k != 'bytes'})
            if len(parts) == 5 and parts[:3] == ['solver', 'v1', 'artifacts'] and parts[4] == 'content':
                art_id = parts[3]
                if art_id not in state['artifacts']:
                    return _json_response(self, dict(code='OBJECT_NOT_FOUND', message='missing artifact content', retryable=False), 404)
                return _json_response(self, state['artifacts'][art_id]['bytes'])
            if route == '/solver/v1/validations' and self.command == 'POST':
                ws_id = body.get('workspace_id')
                if ws_id not in state['workspaces']:
                    return _json_response(self, dict(code='OBJECT_NOT_FOUND', message=state.get('workspace_missing', 'workspace not found'), retryable=False), 404)
                for asset in (body.get('document') or {}).get('assets') or []:
                    if asset.get('artifact_id') not in state['artifacts']:
                        return _json_response(self, dict(code='OBJECT_NOT_FOUND', message='asset missing', retryable=False), 404)
                val_id = f'val-{uuid4().hex[:10]}'
                resolved_bytes = json.dumps(dict(
                    parameters=body['document']['parameters'],
                    assets=body['document'].get('assets', []),
                    assumptions=body['document'].get('assumptions', []),
                )).encode('utf-8')
                resolved_id = f'resolved-{val_id}'
                state['artifacts'][resolved_id] = dict(
                    artifact_id=resolved_id,
                    sha256=hashlib.sha256(resolved_bytes).hexdigest(),
                    size_bytes=len(resolved_bytes),
                    bytes=resolved_bytes,
                )
                val_record = dict(
                    validation_id=val_id,
                    workspace_id=ws_id,
                    status='valid',
                    expired=False,
                    solver=dict(state['descriptor']['solver']),
                    profile=dict(body['profile']),
                    issues=[],
                    resolved_input=dict(artifact_id=resolved_id, sha256=state['artifacts'][resolved_id]['sha256']),
                )
                state['validations'][val_id] = val_record
                return _json_response(self, val_record, 201)
            if len(parts) == 4 and parts[:3] == ['solver', 'v1', 'validations'] and self.command == 'GET':
                val_id = parts[3]
                if val_id not in state['validations']:
                    return _json_response(self, dict(code='OBJECT_NOT_FOUND', message='validation missing', retryable=False), 404)
                return _json_response(self, state['validations'][val_id])
            if route == '/solver/v1/jobs' and self.command == 'POST':
                val_id = body['validation_id']
                key = body['idempotency_key']
                if key in state['submissions']:
                    return _json_response(self, state['submissions'][key], 202)
                val = state['validations'].get(val_id)
                if val is None:
                    return _json_response(self, dict(code='OBJECT_NOT_FOUND', message=state.get('submit_missing', 'validation deleted'), retryable=False), 404)
                if val.get('expired'):
                    return _json_response(
                        self,
                        dict(code='REVALIDATE', message='Validation expired or the solver changed. Validate again.', retryable=False),
                        409,
                    )
                new_job_id = f'job-{uuid4().hex[:12]}'
                job = dict(
                    job_id=new_job_id,
                    workspace_id=body['workspace_id'],
                    validation_id=val_id,
                    title=body.get('title') or 'retried-job',
                    solver=dict(state['descriptor']['solver']),
                    status='queued',
                    progress={'fraction': 0.0, 'phase': 'queued'},
                    operation_id='solve',
                    created_at='2026-12-04T10:00:00Z',
                )
                state['submissions'][key] = job
                state['jobs'][new_job_id] = job
                return _json_response(self, job, 202)
            if len(parts) == 4 and parts[:3] == ['solver', 'v1', 'jobs'] and self.command == 'GET':
                jid = parts[3]
                if jid not in state['jobs']:
                    return _json_response(self, dict(code='OBJECT_NOT_FOUND', message='job not found', retryable=False), 404)
                return _json_response(self, state['jobs'][jid])
            return _json_response(self, dict(code='NOT_FOUND', message=route, retryable=False), 404)

    server = ThreadingHTTPServer(('127.0.0.1', 0), SnapshotUpstream)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.mark.parametrize('terminal_status', ['succeeded', 'failed', 'cancelled', 'interrupted'])
def test_row15_retry_terminal_historical_job_with_expired_validation_and_deleted_source_clones_new_job(
    tmp_path: Path, terminal_status: str
):
    """Row 15: Retrying completed/failed/cancelled/interrupted job >24h later (409 REVALIDATE) with missing external file."""
    schema_sha = 'a' * 64
    descriptor = dict(
        solver=dict(id='mpm.unified.implicit', version='2.1.0', build='build-current'),
        revision='b' * 64,
        display_name='Unified MPM',
        availability=dict(state='ready'),
        input_profiles=[dict(id='mpm.unified.case', version='1.0.0', schema=dict(artifact_id='schema-1', sha256=schema_sha))],
    )
    state = dict(
        token='upstream-secret-token',
        descriptor=descriptor,
        workspaces={'ws-hist'},
        artifacts={},
        validations={},
        submissions={},
        jobs={},
    )
    upstream = _start_snapshot_upstream(state)
    try:
        service_root = tmp_path / 'compute-state'
        service_root.mkdir()
        gw = ProtocolGateway(service_root, f'http://127.0.0.1:{upstream.server_port}', state['token'])

        client = SolverIntegrationClient(f'http://127.0.0.1:{upstream.server_port}', state['token'], 'ws-hist')
        ext_source = tmp_path / 'external_project' / 'rubber_collision.yaml'
        ext_source.parent.mkdir(parents=True)
        ext_source.write_text('schema_version: 1\nsolver: coupled\n', encoding='utf-8')
        mesh_file = tmp_path / 'external_project' / 'ball.stl'
        mesh_file.write_bytes(b'solid ball\nendsolid ball\n')
        uploaded_mesh = client.upload_artifact(mesh_file, name='ball.stl', role='contact.geometry.ball.stl')

        val = client.validate(dict(
            protocol_version='1.0.0',
            workspace_id='ws-hist',
            solver={**descriptor['solver'], 'descriptor_revision': descriptor['revision']},
            operation_id='solve',
            profile=dict(id='mpm.unified.case', version='1.0.0', schema_sha256=schema_sha),
            document=dict(
                parameters={'schema_version': 1, 'solver': 'coupled', 'grid': {'nx': 8, 'ny': 8, 'nz': 8}},
                assets=[dict(role='contact.geometry.ball.stl', artifact_id=uploaded_mesh['artifact_id'], sha256=uploaded_mesh['sha256'])],
                assumptions=['hyperelastic collision'],
            ),
            required_features=[],
        ))
        first_job = client.submit(val['validation_id'], 'initial-idem-key', title='橡胶相互碰撞：接触部位变形')
        old_job_id = first_job['job_id']
        state['jobs'][old_job_id]['status'] = terminal_status
        gw.observe(
            'POST',
            '/solver/v1/jobs',
            dict(validation_id=val['validation_id'], idempotency_key='initial-idem-key', title='橡胶相互碰撞：接触部位变形'),
            state['jobs'][old_job_id],
            workspace='ws-hist',
            title='橡胶相互碰撞：接触部位变形',
        )
        gw.index['jobs'][old_job_id]['source_path'] = str(ext_source)
        write(gw.path, gw.index)

        # Simulate >24h later + user deleted external project files
        ext_source.unlink()
        mesh_file.unlink()
        state['validations'][val['validation_id']]['expired'] = True

        retried = gw.retry(old_job_id, {'idempotency_key': f'ui-nonce-{terminal_status}'}, workspace='ws-hist')
        assert retried['job_id'] != old_job_id
        assert retried['parent_job_id'] == old_job_id
        assert retried['title'] == '橡胶相互碰撞：接触部位变形（重试）'
        assert retried['status'] in ('queued', 'running', 'completed')

        # Repeating retry with explicit same idempotency_key is idempotent
        retried_same = gw.retry(old_job_id, {'idempotency_key': 'explicit-retry-1'}, workspace='ws-hist')
        retried_same_2 = gw.retry(old_job_id, {'idempotency_key': 'explicit-retry-1'}, workspace='ws-hist')
        assert retried_same['job_id'] == retried_same_2['job_id']
        assert retried_same['job_id'] != old_job_id
    finally:
        upstream.shutdown()
        upstream.server_close()


@pytest.mark.parametrize('scenario', ['legacy', 'validation', 'probe', 'validate'])
def test_row15_retry_reconstructs_from_disk_job_input_snapshot_when_validation_deleted(tmp_path: Path, scenario):
    """Row 15: Even if upstream validations/workspaces were purged, jobs/<id>/input/{case.yaml,assets.json,asset-*} clones cleanly."""
    schema_sha = 'c' * 64
    descriptor = dict(
        solver=dict(id='mpm.unified.implicit', version='2.2.0', build='build-upgraded'),
        revision='d' * 64,
        display_name='Unified MPM',
        availability=dict(state='ready'),
        input_profiles=[dict(id='mpm.unified.case', version='1.0.0', schema=dict(artifact_id='schema-2', sha256=schema_sha))],
    )
    state = dict(
        token='upstream-secret-token',
        descriptor=descriptor,
        workspaces=set(),  # Old workspace 'ws-purged' no longer registered in upstream!
        artifacts={},
        validations={},    # Old validation 'val-purged' no longer exists in upstream!
        submissions={},
        jobs={},
    )
    if scenario == 'validation':
        state['workspaces'].add('ws-purged')
        state['submit_missing'] = 'Submit a valid validation_id from this workspace.'
    elif scenario == 'probe':
        state.update(submit_missing='Unknown workspace.', probe_missing=True)
    elif scenario == 'validate':
        state['workspace_missing'] = 'Unknown workspace.'
    upstream = _start_snapshot_upstream(state)
    try:
        service_root = tmp_path / 'tianix-data' / 'compute'
        service_root.mkdir(parents=True)
        snap_input = (
            tmp_path
            / 'tianix-data'
            / 'solver-mpm-2.0.0'
            / 'service'
            / 'workspaces'
            / 'ws-purged'
            / 'jobs'
            / 'job-hist-001'
            / 'input'
        )
        snap_input.mkdir(parents=True)
        (snap_input / 'case.yaml').write_text(
            'schema_version: 1\nsolver: coupled\ngrid:\n  nx: 10\n  ny: 10\n  nz: 10\n'
            'contact:\n  bodies:\n    - name: collider\n      geometry:\n        shape: mesh\n        file: asset-001-collider.stl\n',
            encoding='utf-8',
        )
        staged_stl_bytes = b'solid collider\nendsolid collider\n'
        staged_sha = hashlib.sha256(staged_stl_bytes).hexdigest()
        (snap_input / 'asset-001-collider.stl').write_bytes(staged_stl_bytes)
        (snap_input / 'assets.json').write_text(
            json.dumps([dict(
                role='contact.geometry.collider.stl',
                artifact_id='art-purged-001',
                sha256=staged_sha,
                staged_file='asset-001-collider.stl',
                media_type='model/stl',
            )]),
            encoding='utf-8',
        )

        gw = ProtocolGateway(service_root, f'http://127.0.0.1:{upstream.server_port}', state['token'])
        gw.index['workspaces']['ws-purged'] = {'local_directory': str(tmp_path / 'deleted-conversation-dir')}
        gw.index['jobs']['job-hist-001'] = dict(
            job_id='job-hist-001',
            workspace_id='ws-purged',
            validation_id='val-purged',
            title='橡胶相互碰撞：接触部位变形',
            source_path=str(tmp_path / 'deleted-conversation-dir' / 'inputs' / 'missing.yaml'),
            response=dict(
                job_id='job-hist-001',
                workspace_id='ws-purged',
                validation_id='val-purged',
                status='succeeded',
                solver=dict(id='mpm.unified.implicit', version='2.0.0', build='old-build'),
                created_at='2026-11-20T08:00:00Z',
                completed_at='2026-11-20T08:02:00Z',
            ),
        )
        write(gw.path, gw.index)

        retried = gw.retry('job-hist-001', {}, workspace='ws-purged')
        assert retried['job_id'] != 'job-hist-001'
        assert retried['parent_job_id'] == 'job-hist-001'
        assert retried['title'] == '橡胶相互碰撞：接触部位变形（重试）'
        uploads = sum(item['bytes'] == staged_stl_bytes for item in state['artifacts'].values())
        assert uploads == (2 if scenario in ('legacy', 'validate') else 1)
        assert len(state['jobs']) == 1

        # Physically delete the snapshot directory too and verify clear Chinese error on a purged job
        for child in snap_input.iterdir():
            child.unlink()
        snap_input.rmdir()
        gw.index['jobs']['job-purged-all'] = dict(
            job_id='job-purged-all',
            workspace_id='ws-purged',
            validation_id='val-nonexistent',
            title='彻底清理的历史任务',
            response=dict(
                job_id='job-purged-all',
                workspace_id='ws-purged',
                validation_id='val-nonexistent',
                status='succeeded',
                solver=dict(id='mpm.unified.implicit', version='2.0.0', build='old-build'),
            ),
        )
        write(gw.path, gw.index)
        with pytest.raises(SolverIntegrationError) as exc_info:
            gw.retry('job-purged-all', {'idempotency_key': 'purged-retry'}, workspace='ws-purged')
        assert exc_info.value.status in (404, 409)
        assert exc_info.value.code == 'RETRY_REVALIDATION_REQUIRED'
        assert '请在对话中重新校验后提交' in str(exc_info.value)
    finally:
        upstream.shutdown()
        upstream.server_close()


def test_row15_compute_store_retry_falls_back_to_job_directory_snapshot_when_external_files_deleted(
    tmp_path: Path,
):
    """ComputeStore.retry clones a new job from old['directory'] snapshot even after external project mesh is deleted."""
    state_dir = tmp_path / 'store-state'
    project_dir = tmp_path / 'project'
    models_dir = project_dir / 'models'
    models_dir.mkdir(parents=True)
    ext_mesh = models_dir / 'mesh.inc'
    ext_mesh.write_text('*NODE\n1,0,0,0\n2,1,0,0\n3,1,1,0\n4,0,1,0\n5,0,0,1\n6,1,0,1\n7,1,1,1\n8,0,1,1\n', encoding='utf-8')

    store = ComputeStore(state_dir, 'http://127.0.0.1:9', 'unused-token')
    try:
        store.data['installations']['test-abaqus'] = dict(
            id='test-abaqus',
            adapter='abaqus',
            executable='test.exe',
            version='test',
            label='Abaqus Test',
            status='ready',
        )
        ws_id = store.register(project_dir)['workspace_id']
        model = dict(ABAQUS_DECK_TEMPLATE, asset_refs=[{'source': 'models/mesh.inc', 'path': 'mesh.inc'}])
        uploaded = store.upload(ws_id, model)
        validated = store.validate(ws_id, uploaded['file_id'], 'test-abaqus')

        with patch.object(store, '_launch'):
            first_job = store.submit(ws_id, validated['validation_id'], 'idem-1')
            old_id = first_job['job_id']
            store.data['jobs'][old_id].update(status='completed', finished_at='2026-12-04T09:00:00Z')
            store.save()

            # Delete external project mesh asset!
            ext_mesh.unlink()

            retried = store.retry(ws_id, old_id, {'idempotency_key': 'retry-attempt-1'})
            assert retried['job_id'] != old_id
            assert retried['parent_job_id'] == old_id
            new_job_dir = Path(store.data['jobs'][retried['job_id']]['directory'])
            assert (new_job_dir / 'mesh.inc').is_file()
    finally:
        store.close()


def test_row03_row04_loopback_bypasses_dead_proxy_and_normalizes_localhost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """With broken VPN/system proxy env vars and localhost URLs, all loopback clients still succeed."""
    monkeypatch.setenv('HTTP_PROXY', 'http://127.0.0.1:9')
    monkeypatch.setenv('HTTPS_PROXY', 'http://127.0.0.1:9')
    monkeypatch.setenv('ALL_PROXY', 'http://127.0.0.1:9')
    monkeypatch.delenv('NO_PROXY', raising=False)
    monkeypatch.delenv('no_proxy', raising=False)

    assert normalize_loopback_url('http://localhost:18788/solver/v1') == 'http://127.0.0.1:18788/solver/v1'
    env = _vendor_environment({'PATH': os.environ.get('PATH', '')})
    assert '127.0.0.1' in env['NO_PROXY'] and 'localhost' in env['NO_PROXY']
    assert env['NO_PROXY'] == env['no_proxy']

    merged = ensure_loopback_no_proxy({'NO_PROXY': 'corp.internal'})
    assert merged['NO_PROXY'] == 'corp.internal,127.0.0.1,localhost,::1'
    assert merged['no_proxy'] == 'corp.internal,127.0.0.1,localhost,::1'

    state = dict(
        token='upstream-loopback-token',
        descriptor=dict(
            solver=dict(id='mpm.unified.implicit', version='2.0.0', build='b1'),
            revision='e' * 64,
            display_name='MPM',
            availability=dict(state='ready'),
            input_profiles=[],
        ),
        workspaces=set(),
        artifacts={},
        validations={},
        submissions={},
        jobs={},
    )
    upstream = _start_snapshot_upstream(state)
    service_root = tmp_path / 'svc'
    service_root.mkdir()
    compute_store = ComputeStore(service_root, f'http://localhost:{upstream.server_port}', state['token'])
    gateway_http = ThreadingHTTPServer(
        ('127.0.0.1', 0),
        handler(compute_store, 'host-secret-token-1234', f'http://localhost:{upstream.server_port}', state['token']),
    )
    threading.Thread(target=gateway_http.serve_forever, daemon=True).start()
    try:
        localhost_gateway_url = f'http://localhost:{gateway_http.server_port}'
        sdk_client = SolverIntegrationClient(localhost_gateway_url, 'host-secret-token-1234')
        proto = sdk_client.protocol()
        assert proto['version'] == '1.0.0'

        comp_client = ComputeClient(localhost_gateway_url, 'host-secret-token-1234')
        health = comp_client.call('GET', '/v1/health')
        assert health['ok'] is True
    finally:
        gateway_http.shutdown()
        gateway_http.server_close()
        compute_store.close()
        upstream.shutdown()
        upstream.server_close()


def test_row03_row04_self_heals_corrupt_state_stale_install_paths_dead_locks_and_degrades_jobs_list_fast(
    tmp_path: Path,
):
    """Overwrite-install stale paths, corrupt JSON, 0-byte .worker.lock, dynamic endpoint reconnect, and fast jobs:list fallback."""
    state_dir = tmp_path / 'tianix-data' / 'compute'
    state_dir.mkdir(parents=True)

    # 1. Corrupt truncated JSON + stale absolute installation executable + orphaned queued job
    (state_dir / 'corrupt-sample.json').write_text('{"truncated": [1, 2', encoding='utf-8')
    recovered = read(state_dir / 'corrupt-sample.json', {'ok_default': True})
    assert recovered == {'ok_default': True}
    assert list(state_dir.glob('corrupt-sample.json.corrupt-*'))

    dead_exe = tmp_path / 'old_install_v1' / 'abaqus.exe'
    write(state_dir / 'registry.json', dict(
        installations={
            'stale-fem': dict(
                id='stale-fem',
                adapter='abaqus',
                status='ready',
                executable=str(dead_exe),
                launch=dict(initialization=dict(script=str(tmp_path / 'old_install_v1' / 'env.bat'))),
            ),
        },
        workspaces={},
        files={},
        validations={},
        jobs={
            'orphan-q1': dict(job_id='orphan-q1', workspace_id='ws-1', status='queued', title='残留排队作业'),
        },
        idempotency={},
    ))

    store = ComputeStore(state_dir, 'http://127.0.0.1:9', 'token-x')
    try:
        inst = store.installations()[0]
        assert inst['status'] == 'unverified'
        assert 'launch' not in inst
        assert store.data['jobs']['orphan-q1']['status'] == 'interrupted'
    finally:
        store.close()

    # 2. Stale PID/port files + unlocked 0-byte .worker.lock cleanup + fast jobs:list degradation when mpm is offline
    runtime_dir = tmp_path / 'tianix-data' / 'solver-runtime'
    runtime_dir.mkdir(parents=True)
    stale_pid_file = runtime_dir / 'mpm.pid'
    stale_pid_file.write_text('99999999', encoding='utf-8')
    stale_lock = tmp_path / 'tianix-data' / 'solver-mpm-2.0.0' / 'service' / 'jobs' / 'j1' / '.worker.lock'
    stale_lock.parent.mkdir(parents=True)
    stale_lock.write_bytes(b'')

    temp_srv = ThreadingHTTPServer(('127.0.0.1', 0), BaseHTTPRequestHandler)
    dead_port = temp_srv.server_port
    temp_srv.server_close()

    gw = ProtocolGateway(state_dir, f'http://127.0.0.1:{dead_port}', 'token-old')
    assert not stale_pid_file.exists()
    assert not stale_lock.exists()

    gw.index['workspaces']['ws-live'] = {'local_directory': str(tmp_path)}
    solver_meta = dict(id='mpm.unified.implicit', version='2.0.0', build='b1')
    for idx in range(6):
        jid = f'job-run-{idx}'
        gw.index['jobs'][jid] = dict(
            job_id=jid,
            workspace_id='ws-live',
            validation_id='v1',
            title=f'运行中任务-{idx}',
            response=dict(
                job_id=jid,
                workspace_id='ws-live',
                status='running',
                solver=solver_meta,
                created_at=f'2026-12-04T0{idx}:00:00Z',
            ),
        )
    gw.index['jobs']['job-done'] = dict(
        job_id='job-done',
        workspace_id='ws-live',
        validation_id='v1',
        title='已完成历史任务',
        response=dict(
            job_id='job-done',
            workspace_id='ws-live',
            status='succeeded',
            solver=solver_meta,
            created_at='2026-12-04T09:00:00Z',
        ),
    )
    write(gw.path, gw.index)

    t0 = time.monotonic()
    listing = gw.jobs({'archived': ['all']})
    elapsed = time.monotonic() - t0
    assert elapsed < 5.0
    assert listing['complete'] is False
    assert listing['total'] == 7
    by_id = {item['job_id']: item for item in listing['jobs']}
    assert by_id['job-done']['status'] == 'completed'
    assert by_id['job-run-0']['status'] == 'unknown'

    # 3. Start a live upstream on a NEW port and publish endpoint.json -> gateway self-heals & reconnects!
    live_state = dict(
        token='fresh-token-after-restart',
        descriptor=dict(
            solver=solver_meta,
            revision='f' * 64,
            display_name='MPM',
            availability=dict(state='ready'),
            input_profiles=[],
        ),
        workspaces={'ws-live'},
        artifacts={},
        validations={},
        submissions={},
        jobs={
            f'job-run-{idx}': dict(
                job_id=f'job-run-{idx}',
                workspace_id='ws-live',
                status='succeeded',
                solver=solver_meta,
                created_at=f'2026-12-04T0{idx}:00:00Z',
                completed_at='2026-12-04T10:00:00Z',
            )
            for idx in range(6)
        },
    )
    live_upstream = _start_snapshot_upstream(live_state)
    try:
        (runtime_dir / 'endpoint.json').write_text(
            json.dumps(dict(url=f'http://localhost:{live_upstream.server_port}', token='fresh-token-after-restart')),
            encoding='utf-8',
        )
        recovered_listing = gw.jobs({'archived': ['all']})
        assert recovered_listing['complete'] is True
        assert gw.upstream == f'http://127.0.0.1:{live_upstream.server_port}'
        assert all(item['status'] == 'completed' for item in recovered_listing['jobs'])
    finally:
        live_upstream.shutdown()
        live_upstream.server_close()


def test_p1_detail_without_validation_id_returns_clean_payload_instead_of_keyerror_404(tmp_path: Path):
    """P1 regression: opening detail drawer on a historical snapshot job without validation_id must not raise KeyError/404."""
    from urllib.request import ProxyHandler, Request, build_opener

    service_root = tmp_path / 'compute-detail-state'
    service_root.mkdir()
    gw = ProtocolGateway(service_root, 'http://127.0.0.1:9', 'unused-token')
    gw.index['workspaces']['ws-snap'] = {'local_directory': str(tmp_path)}
    gw.index['jobs']['job-no-val'] = dict(
        job_id='job-no-val',
        workspace_id='ws-snap',
        title='无validation_id的历史快照任务',
        response=dict(
            job_id='job-no-val',
            workspace_id='ws-snap',
            status='succeeded',
            solver=dict(id='mpm.unified.implicit', version='2.0.0', build='b1'),
            created_at='2026-11-25T10:00:00Z',
            completed_at='2026-11-25T10:05:00Z',
        ),
    )
    write(gw.path, gw.index)

    direct = gw.detail('job-no-val', 'ws-snap')
    assert direct['job_id'] == 'job-no-val'
    assert direct['status'] == 'completed'
    assert direct['effective_parameters'] is None
    assert direct['resolved_input'] is None

    compute_store = ComputeStore(service_root, 'http://127.0.0.1:9', 'unused-token')
    http_srv = ThreadingHTTPServer(
        ('127.0.0.1', 0),
        handler(compute_store, 'host-detail-token-1234', 'http://127.0.0.1:9', 'unused-token'),
    )
    threading.Thread(target=http_srv.serve_forever, daemon=True).start()
    try:
        req = Request(
            f'http://127.0.0.1:{http_srv.server_port}/v1/jobs/job-no-val/detail',
            headers={'Authorization': 'Bearer host-detail-token-1234', 'X-Workspace-Id': 'ws-snap'},
        )
        opener = build_opener(ProxyHandler({}))
        with opener.open(req, timeout=5) as resp:
            assert resp.status == 200
            body = json.loads(resp.read().decode('utf-8'))
            assert body['job_id'] == 'job-no-val'
            assert body['status'] == 'completed'
    finally:
        http_srv.shutdown()
        http_srv.server_close()
        compute_store.close()


@pytest.mark.parametrize('status,code,message', [
    (403, 'FORBIDDEN', 'Unknown workspace.'),
    (404, 'REQUEST_OUTCOME_UNKNOWN', 'Unknown workspace.'),
    (403, 'OBJECT_NOT_FOUND', 'Unknown workspace.'),
    (404, 'OBJECT_NOT_FOUND', 'missing artifact'),
])
def test_retry_does_not_revalidate_unrelated_errors(tmp_path, status, code, message):
    gw = ProtocolGateway(tmp_path, 'http://127.0.0.1:1', 'test-token')
    job = dict(status='failed', validation_id='old')
    record = dict(response=job, title='test', workspace_id='ws')
    with patch.object(gw, '_record', return_value=record), patch.object(gw, 'client') as client, \
            patch.object(gw, '_revalidate_from_snapshot') as rebuild:
        submit = client.return_value.submit
        submit.side_effect = SolverIntegrationError(status, dict(code=code, message=message))
        with pytest.raises(SolverIntegrationError) as caught:
            gw.retry('old-job', {})
        if code == 'REQUEST_OUTCOME_UNKNOWN':
            assert caught.value.code == code
        submit.assert_called_once()
        rebuild.assert_not_called()
