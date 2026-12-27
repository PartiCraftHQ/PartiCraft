"""Public HTTP wire contract only; no numerical code or delivery examples."""
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
from urllib.parse import unquote, urlsplit

import pytest

from tianix_solver_sdk.integration import SolverIntegrationClient, SolverIntegrationError, result_read_session


@pytest.fixture
def service():
    state = dict(requests=[], artifacts={}, error=None, wrong_hash=False)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            self.dispatch()

        def do_POST(self):
            self.dispatch()

        def dispatch(self):
            raw = self.rfile.read(int(self.headers.get('Content-Length', 0)))
            route = urlsplit(self.path).path
            body = json.loads(raw) if raw and 'application/json' in self.headers.get('Content-Type', '') else raw
            state['requests'].append(dict(method=self.command, path=self.path, body=body, headers=dict(self.headers),
                                          port=self.client_address[1]))
            if len(state['requests']) <= state.get('drop_first', 0):
                return
            if state.get('slow') and route.endswith('/validations'):
                threading.Event().wait(.35)
                return
            if '/validation-requests/' in route:
                return self.send(dict(status='invalid', validation_id='late'))
            if state['error']:
                self.send(state['error'], 409)
            elif route.endswith('/protocol'):
                self.send(dict(name='tianix-solver-integration', version='1.0.0'))
            elif route.endswith('/solvers'):
                self.send(dict(solvers=[dict(solver=dict(id='mpm.partitioned.solid-water', version='2.0.0', build='exact'))]))
            elif route.endswith('/workspaces'):
                self.send(dict(workspace_id='ws-owned', display_name=body['display_name']))
            elif route.endswith('/artifacts'):
                record = dict(artifact_id='asset-1', sha256=hashlib.sha256(raw).hexdigest(),
                              size_bytes=len(raw), display_name=unquote(self.headers['X-Artifact-Name']))
                if state['wrong_hash']:
                    record['sha256'] = '0' * 64
                state['artifacts']['asset-1'] = raw
                self.send(record)
            elif route.endswith('/artifacts/asset-1/content'):
                self.send(state['artifacts']['asset-1'], binary=True)
            elif route.endswith('/artifacts/asset-1'):
                raw = state['artifacts']['asset-1']
                self.send(dict(artifact_id='asset-1', sha256=hashlib.sha256(raw).hexdigest()))
            elif route.endswith('/validations'):
                self.send(dict(validation_id='validation-pinned', status='invalid', issues=[dict(code='PHYSICS_INVALID')]))
            elif route.endswith('/jobs'):
                self.send(dict(job_id='job-pinned', status='queued'))
            elif route.endswith('/events'):
                self.send(dict(events=[], next_seq=7, oldest_seq=1, has_more=False))
            else:
                self.send(dict(path=self.path, status='cancel_requested' if route.endswith('/commands') else 'running'))

        def send(self, value, status=200, binary=False):
            raw = value if binary else json.dumps(value, ensure_ascii=False).encode('utf-8')
            reuse = state.get('reuse') and self.headers.get('X-Solver-Read-Session') == '1'
            if reuse:
                self.protocol_version = 'HTTP/1.1'
            self.send_response(status)
            if reuse:
                self.send_header('Connection', 'keep-alive')
            if state.get('truncate'):
                self.close_connection = True
            self.send_header('Content-Length', str(len(raw) + int(bool(state.get('truncate')))))
            self.send_header('Content-Type', 'application/octet-stream' if binary else 'application/json')
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    client = SolverIntegrationClient('http://127.0.0.1:' + str(server.server_port), 'fixture-client-token')
    try:
        yield client, state
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_discovery_and_workspace_are_public_and_do_not_probe_or_import_engine(service, tmp_path):
    client, state = service
    assert client.protocol()['version'] == '1.0.0'
    assert client.solvers()['solvers'][0]['solver']['version'] == '2.0.0'
    result = client.register_workspace(tmp_path / '中文对话', '当前真实工程')
    assert client.workspace_id == result['workspace_id'] == 'ws-owned'
    requests = state['requests']
    assert all(request['path'].startswith('/solver/v1/') for request in requests)
    assert requests[2]['body'] == dict(display_name='当前真实工程', local_directory=str((tmp_path / '中文对话').resolve()))
    assert 'X-Workspace-Id' not in requests[0]['headers']


@pytest.mark.parametrize('file_source', [False, True])
def test_artifact_upload_preserves_chinese_filename_raw_bytes_and_workspace(service, tmp_path, file_source):
    client, state = service
    client.workspace_id = 'ws-owned'
    content = '真实资产原始字节\n'.encode('utf-8') * 10000
    path = tmp_path / '用户输入 中文.npz'
    path.write_bytes(content)
    result = client.upload_artifact(path if file_source else content, name=path.name,
                                    role='contact.geometry.body.npz', media_type='application/x-npz')
    assert result['sha256'] == hashlib.sha256(content).hexdigest()
    request = state['requests'][0]
    assert request['body'] == content
    assert request['headers']['X-Workspace-Id'] == 'ws-owned'
    assert request['headers']['X-Artifact-Name'].isascii()
    assert unquote(request['headers']['X-Artifact-Name']) == path.name
    assert request['headers']['X-Artifact-Role'] == 'contact.geometry.body.npz'
    assert request['headers']['X-Artifact-Media-Type'] == 'application/x-npz'


def test_uploaded_hash_disagreement_is_not_silently_accepted(service):
    client, state = service
    state['wrong_hash'] = True
    with pytest.raises(ValueError, match='摘要'):
        client.upload_artifact(b'original')


def test_download_checks_exact_asset_bytes_before_replacing_a_user_file(service, tmp_path):
    client, state = service
    content = b'{"samples": []}'
    state['artifacts']['asset-1'] = content
    digest = hashlib.sha256(content).hexdigest()
    assert client.artifact_json(dict(artifact_id='asset-1', sha256=digest)) == {'samples': []}
    target = tmp_path / '结果.json'
    target.write_bytes(b'preserve original')
    with pytest.raises(ValueError, match='摘要'):
        client.download_artifact('asset-1', target, '0' * 64)
    assert target.read_bytes() == b'preserve original'
    assert list(tmp_path.glob('*.part')) == []
    assert client.download_artifact('asset-1', target).read_bytes() == content


@pytest.mark.parametrize('reuse', [False, True])
def test_result_session_negotiation_and_ownership(service, tmp_path, reuse):
    client, state = service
    state['reuse'] = reuse
    client.workspace_id = 'ws-owned'
    content = bytes(range(251)) * 4200
    state['artifacts']['asset-1'] = content
    digest = hashlib.sha256(content).hexdigest()
    requests = state['requests']
    with result_read_session():
        client.results('job', revision='a')
        other = SolverIntegrationClient(client.base_url, client.api_key, client.workspace_id)
        target = other.download_artifact('asset-1', tmp_path / 'data', digest)
        assert target.read_bytes() == content
        assert (requests[0]['port'] == requests[1]['port']) == reuse
        assert all(r['headers']['X-Workspace-Id'] == 'ws-owned' and
                   r['headers']['Authorization'] == 'Bearer ' + client.api_key for r in requests)
        for field, value in [('workspace_id', 'another'), ('api_key', 'fixture-rotated')]:
            setattr(other, field, value)
            other.results('job', revision='b')
            assert requests[-1]['port'] != requests[-2]['port']
        assert requests[-1]['headers']['X-Workspace-Id'] == 'another'
        assert requests[-1]['headers']['Authorization'] == 'Bearer fixture-rotated'
        other.job('job')
        other.command('job')
        assert all('X-Solver-Read-Session' not in r['headers'] for r in requests[-2:])
    client.results('job')
    assert 'X-Solver-Read-Session' not in requests[-1]['headers']


def test_session_rejects_corrupt_truncated_and_unauthorized_assets(service, tmp_path):
    client, state = service
    state['reuse'] = True
    content = b'snapshot' * 65537
    digest = hashlib.sha256(content).hexdigest()
    target = tmp_path / 'snapshot.npz'
    target.write_bytes(b'old')
    with result_read_session():
        for truncated in (False, True):
            state['artifacts']['asset-1'] = content if truncated else content[:-1]
            state['truncate'] = truncated
            with pytest.raises(ValueError, match='摘要'):
                client.download_artifact('asset-1', target, digest)
            assert target.read_bytes() == b'old' and not list(tmp_path.glob('*.part'))
        state.update(truncate=False, error=dict(code='WORKSPACE_MISMATCH', message='changed'))
        with pytest.raises(SolverIntegrationError) as result:
            client.results('job')
        assert result.value.status == 409 and result.value.code == 'WORKSPACE_MISMATCH'
        state['error'] = None
        assert client.download_artifact('asset-1', target, digest).read_bytes() == content
        assert len({r['port'] for r in state['requests']}) == len(state['requests']) == 4


def test_validation_sends_exact_envelope_and_never_treats_http200_as_valid(service):
    client, state = service
    client.workspace_id = 'ws-owned'
    envelope = dict(protocol_version='1.0.0', workspace_id='ws-owned',
        solver=dict(id='mpm.partitioned.solid-water', version='2.0.0', build='exact', descriptor_revision='a' * 64),
        profile=dict(id='mpm.explicit', version='2.0.0', schema_sha256='b' * 64), operation_id='solve',
        required_features=['mpm.events.replay'], document=dict(assets=[], assumptions=['用户已指定完整参数'],
        parameters={'any_nested_native_option': {'precision': 1e-12, 'value': [1, 2, 3]}}))
    response = client.validate(envelope)
    assert response['status'] == 'invalid'
    assert state['requests'][0]['body'] == envelope


def test_submit_reuses_exact_idempotency_binding_and_title_is_only_host_metadata(service):
    client, state = service
    client.workspace_id = 'ws-owned'
    for _ in range(2):
        assert client.submit('validation-pinned', 'same-key', title='纯水溃坝计算')['job_id'] == 'job-pinned'
    for request in state['requests']:
        assert request['body'] == dict(protocol_version='1.0.0', workspace_id='ws-owned',
            validation_id='validation-pinned', idempotency_key='same-key')
        assert unquote(request['headers']['X-Job-Title']) == '纯水溃坝计算'


def test_query_cancel_events_results_and_preview_keep_public_semantics(service):
    client, state = service
    client.workspace_id = 'ws-owned'
    assert client.job('job-pinned')['status'] == 'running'
    assert client.command('job-pinned')['status'] == 'cancel_requested'
    assert client.events('job-pinned', after_seq=7, limit=30)['next_seq'] == 7
    client.results('job-pinned', revision='a' * 64)
    preview = dict(dataset_id='water', sample_id='frame-1', field_ids=['water.pressure'],
        accepted_formats=[dict(id='mpm.point-cloud.json', version='1.0.0')],
        budget=dict(max_entities=1000, max_bytes=100000), required_features=[])
    client.preview('job-pinned', preview)
    requests = state['requests']
    assert requests[1]['body'] == dict(command='cancel', parameters={}, required_features=[])
    assert 'after_seq=7&limit=30' in requests[2]['path']
    assert requests[3]['path'].endswith('?revision=' + 'a' * 64)
    assert requests[4]['body'] == preview
    assert all(item['headers']['X-Workspace-Id'] == 'ws-owned' for item in requests)


def test_structured_errors_keep_conflict_details_and_do_not_automatically_retry(service):
    client, state = service
    state['error'] = dict(code='IDEMPOTENCY_CONFLICT', message='幂等键已绑定其他输入。',
                          retryable=False, details=dict(validation_id='different-validation'))
    with pytest.raises(SolverIntegrationError) as result:
        client.submit('validation-pinned', 'same-key')
    assert result.value.status == 409
    assert result.value.code == 'IDEMPOTENCY_CONFLICT'
    assert result.value.details == dict(validation_id='different-validation')
    assert not result.value.retryable
    assert len(state['requests']) == 1


def test_client_cannot_accidentally_use_old_numerical_routes(service):
    client, state = service
    with pytest.raises(ValueError, match='/solver/v1'):
        client.call('POST', '/v1/jobs', {'old_parameters': True})
    assert state['requests'] == []


def test_slow_validation_only_queries_original_request(service):
    client, state = service
    state['slow'] = True
    client.validation_timeout = .1
    assert client.validate({'workspace_id': 'ws'})['validation_id'] == 'late'
    post, lookup = state['requests']
    assert lookup['method'] == 'GET'
    assert lookup['path'] == '/solver/v1/validation-requests/' + post['headers']['X-Validation-Request-Id']


def test_read_recovers_but_truncated_upload_is_unknown(service):
    client, state = service
    state['drop_first'] = 2
    client.protocol()
    assert len(state['requests']) == 3
    state['truncate'] = True
    with pytest.raises(SolverIntegrationError) as caught:
        client.upload_artifact(b'one')
    assert caught.value.code == 'REQUEST_OUTCOME_UNKNOWN'
    assert len(state['requests']) == 4
