"""HTTP transport/ledger fixtures only, never the numerical engine or examples."""
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
from pathlib import Path
import struct
from types import SimpleNamespace
import threading
from uuid import uuid4
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

import pytest
import numpy as np

from tianix_compute.store import write
from tianix_compute.server import handler
from tianix_compute.protocol_gateway import ProtocolGateway
from tianix_solver_sdk.integration import SolverIntegrationClient, SolverIntegrationError


def response(handler, data, status=200):
    binary = isinstance(data, bytes)
    encoded = data if binary else json.dumps(data, ensure_ascii=False).encode('utf-8')
    handler.send_response(status)
    handler.send_header('Content-Length', str(len(encoded)))
    handler.send_header('Content-Type', 'application/octet-stream' if binary else 'application/json')
    handler.end_headers()
    handler.wfile.write(encoded)


def test_managed_progress_keeps_authoritative_diagnostics_and_timestamps():
    gateway = ProtocolGateway.__new__(ProtocolGateway)
    gateway.index = {'workspaces': {}}
    diagnostics = dict(physical_time=dict(value=.25, unit='s'), total_time=dict(value=1., unit='s'),
                       step=25, time_step=dict(value=.01, unit='s'), elapsed_seconds=5.,
                       eta_seconds=None, saved_frames=3, latest_frame_time=dict(value=.2, unit='s'),
                       native_stage='registering_results')
    public = dict(job_id='job-p', workspace_id='ws', status='finalizing',
                  solver=dict(version='2.1.0'), created_at='2026-10-22T01:00:00Z',
                  started_at='2026-10-22T01:00:01Z', progress=dict(fraction=None, phase='finalizing',
                  message='Registering result files', diagnostics=diagnostics))
    result = gateway._managed('job-p', dict(response=public, workspace_id='ws', title='case'))
    assert result['progress'] is None and result['progress_phase'] == 'finalizing'
    assert result['progress_diagnostics'] == diagnostics
    assert result['started_at'] == public['started_at'] and result['finished_at'] is None
    public.update(status='succeeded', completed_at='2026-10-22T01:00:09Z')
    public['progress'].update(fraction=1, phase='succeeded')
    result = gateway._managed('job-p', dict(response=public, workspace_id='ws', title='case'))
    assert result['status'] == 'completed' and result['progress'] == 1
    assert result['finished_at'] == public['completed_at']


@pytest.fixture
def gateway(tmp_path):
    job_id = 'job-' + 'a' * 32
    effective_bytes = json.dumps(dict(parameters=dict(grid=dict(nx=2, ny=3, nz=4, Lx=.02, Ly=.03, Lz=.04,
        origin=[0.,0.,0.]), contact=dict(bodies=[dict(type='rigid')])))).encode()
    reference = lambda name: dict(artifact_id=name, sha256=hashlib.sha256(effective_bytes).hexdigest() if name == 'effective' else 'b' * 64)
    solver = dict(id='mpm.partitioned.solid-water', version='2.0.0', build='build-exact', descriptor_revision='c' * 64)
    public_job = dict(job_id=job_id, workspace_id='ws-owned', validation_id='val-pinned', solver=solver,
        status='running', progress={'fraction': .25}, operation_id='solve', created_at='2026-10-15T10:00:00Z', input_digest='d' * 64)
    field = dict(id='water.pressure', label='压力', unit='Pa', data_type='float64', shape=[], components=['scalar'],
                 association=dict(kind='particle', spatial=True, entity_set='water'), semantics={'source_key': 'pressure'})
    sample = dict(id='frame-0', coordinates={'time': .001}, topology_revision='e' * 64,
                  field_ids=['water.pressure'], representations=[])
    manifest = dict(protocol_version='1.0.0', job_id=job_id, revision='f' * 64, complete=True,
                    provenance={}, artifacts=[], datasets=[dict(id='water', label='水相',
                    axes=[dict(id='time', kind='time', label='时间', unit='s')], fields=[field],
                    sample_index=dict(count=1, inline=[sample]))])
    cloud = json.dumps(dict(format='mpm.point-cloud.json', version='1.0.0', dataset_id='water', sample_id='frame-0',
        entity_ids=[0, 1], positions=[[0., 0., 0.], [.001, 0., 0.]],
        fields={'water.pressure': [1., 2.]}, ranges={'water.pressure': {'min': -10., 'max': 30.}})).encode('utf-8')
    state = dict(requests=[], job=public_job, manifest=manifest, artifacts={'cloud': cloud, 'effective': effective_bytes}, job_posts=0,
                 failure=None, preview=None, submissions={}, jobs={})

    class Upstream(BaseHTTPRequestHandler):
        def log_message(self, *_args): pass
        def do_GET(self): self.dispatch()
        def do_POST(self): self.dispatch()
        def dispatch(self):
            raw = self.rfile.read(int(self.headers.get('Content-Length', 0)))
            route = urlsplit(self.path).path
            is_json = 'json' in self.headers.get('Content-Type', '')
            body = json.loads(raw) if raw and is_json else raw
            state['requests'].append(dict(path=self.path, body=body, headers=dict(self.headers)))
            if self.headers.get('Authorization') != 'Bearer fixture-upstream-token':
                return response(self, dict(code='WRONG_UPSTREAM_TOKEN', message='unauthorized', retryable=False), 401)
            if state.get('disconnect') and self.command == 'POST':
                return
            if '/validation-requests/' in route:
                if state.get('legacy'):
                    return response(self, {}, 404)
                if not state.get('poll'):
                    state['poll'] = True
                    return response(self, dict(status='running'), 202)
                return response(self, dict(validation_id='val-late', status='valid'))
            if state['failure']:
                return response(self, state['failure'], 409)
            if route.endswith('/protocol'):
                return response(self, dict(name='tianix-solver-integration', version='1.0.0',
                    features=[], service_version='2.0.0', limits=state.get('limits', dict(max_preview_entities=200000, max_preview_bytes=8388608))))
            if route.endswith('/solvers'):
                return response(self, dict(solvers=[dict(solver={key:value for key,value in solver.items() if key != 'descriptor_revision'},
                    revision=solver['descriptor_revision'], display_name='MPM 2.0', availability={'state':'configured'}, input_profiles=[])]))
            if route.endswith('/workspaces'):
                return response(self, dict(workspace_id='ws-owned', display_name=body['display_name']), 201)
            if route.endswith('/artifacts'):
                state['artifacts']['asset-upload'] = raw
                return response(self, dict(artifact_id='asset-upload', sha256=hashlib.sha256(raw).hexdigest(), size_bytes=len(raw)), 201)
            if route.endswith('/content'):
                return response(self, state['artifacts'][route.split('/')[-2]])
            if route.endswith('/validations'):
                return response(self, dict(validation_id='val-pinned', status='valid', issues=[],
                    resolved_input=reference('resolved'), effective_parameters=reference('effective')), 201)
            if route.endswith('/jobs'):
                state['job_posts'] += 1
                key = body['idempotency_key']
                if key not in state['submissions']:
                    job = state['job'] if not state['submissions'] else dict(state['job'],
                        job_id='job-' + uuid4().hex, status='queued', progress={'fraction': None},
                        validation_id=body['validation_id'], workspace_id=body['workspace_id'])
                    state['submissions'][key] = job
                    state['jobs'][job['job_id']] = job
                return response(self, state['submissions'][key], 202)
            if self.headers.get('X-Workspace-Id') != 'ws-owned':
                return response(self, dict(code='WORKSPACE_MISMATCH', message='不属于当前工作区。', retryable=False), 403)
            if route.endswith('/commands'):
                state['job']['status'] = 'cancel_requested'
                return response(self, state['job'])
            if route.endswith('/results'):
                return response(self, state['manifest'])
            if route.endswith('/previews'):
                state['preview'] = body
                artifact_id = state.get('preview_artifacts', {}).get(body['dataset_id'], 'cloud')
                payload = state['artifacts'][artifact_id]
                return response(self, dict(dataset_id=body['dataset_id'], sample_id=body['sample_id'],
                    source_count=state.get('source_count', 10), display_count=len(json.loads(payload)['entity_ids']),
                    size_bytes=len(payload), reduction={'method':'uniform','range_scope':'full','extrema_preserved':False},
                    representation=dict(format_id='mpm.point-cloud.json',format_version='1.0.0',
                    artifact={'artifact_id':artifact_id,'sha256':hashlib.sha256(payload).hexdigest()})))
            if route.endswith('/events'):
                return response(self, dict(events=[], next_seq=7, oldest_seq=1, has_more=False))
            return response(self, state['jobs'].get(route.split('/')[-1], state['job']))

    upstream = ThreadingHTTPServer(('127.0.0.1', 0), Upstream)
    upstream_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    upstream_thread.start()
    upstream_url = 'http://127.0.0.1:' + str(upstream.server_port)
    root = tmp_path / 'service'
    root.mkdir()
    store = SimpleNamespace(root=root, installations=lambda: [])
    server = ThreadingHTTPServer(('127.0.0.1', 0), handler(store, 'fixture-host-token', upstream_url, 'fixture-upstream-token'))
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    url = 'http://127.0.0.1:' + str(server.server_port)
    client = SolverIntegrationClient(url, 'fixture-host-token')

    def legacy(method, route, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        request = Request(url + route, method=method, data=data,
                          headers={'Authorization':'Bearer fixture-host-token','Content-Type':'application/json'})
        with urlopen(request, timeout=5) as result:
            content = result.read()
            return content if 'octet-stream' in result.headers.get('Content-Type','') else json.loads(content)

    try:
        yield dict(client=client, state=state, legacy=legacy, root=root, upstream_url=upstream_url,
                   job_id=job_id, tmp=tmp_path)
    finally:
        server.shutdown(); server.server_close(); server_thread.join()
        upstream.shutdown(); upstream.server_close(); upstream_thread.join()


def submit(gateway):
    client = gateway['client']
    client.register_workspace(gateway['tmp'] / '用户工程' / 'conversations/当前对话')
    envelope = dict(workspace_id=client.workspace_id, protocol_version='1.0.0',
        solver=dict(id='mpm.partitioned.solid-water',version='2.0.0',build='exact',descriptor_revision='a'*64),
        profile=dict(id='mpm.explicit',version='2.0.0',schema_sha256='b'*64),operation_id='solve',required_features=[],
        document={'parameters':{'nested':{'unchanged':1.23456789}},'assets':[]})
    client.validate(envelope)
    return client.submit('val-pinned','stable-key',title='纯水体溃坝真实计算')


def test_transparent_public_routes_inject_only_upstream_token_and_preserve_exact_parameters(gateway):
    submit(gateway)
    request = next(item for item in gateway['state']['requests'] if item['path'].endswith('/validations'))
    assert request['body']['document']['parameters'] == {'nested':{'unchanged':1.23456789}}
    assert request['headers']['Authorization'] == 'Bearer fixture-upstream-token'
    ledger = json.loads((gateway['root'] / 'solver-public-index.json').read_text(encoding='utf-8'))
    assert ledger['jobs'][gateway['job_id']]['title'] == '纯水体溃坝真实计算'
    assert ledger['workspaces']['ws-owned']['local_directory'].endswith('当前对话')


def test_legacy_job_list_uses_new_authoritative_state_and_persistent_binding(gateway):
    submit(gateway)
    gateway['state']['job']['progress']['fraction'] = .75
    page = gateway['legacy']('GET','/v1/jobs?status=active&archived=all')
    assert page['active_count'] == page['total'] == 1
    assert page['jobs'][0]['progress'] == .75
    assert page['jobs'][0]['solver_version'] == '2.0.0'
    reloaded = ProtocolGateway(gateway['root'],gateway['upstream_url'],'fixture-upstream-token')
    assert reloaded.detail(gateway['job_id'])['workspace_id'] == 'ws-owned'
    assert reloaded.detail(gateway['job_id'])['title'] == '纯水体溃坝真实计算'
    detail = reloaded.detail(gateway['job_id'])
    assert detail['input_summary']['grid']['cells'] == [2, 3, 4]
    assert detail['input_summary']['grid']['cell_count'] == 24
    assert detail['input_summary']['rigid_contact_bodies'] == 1


def test_retry_submits_frozen_validation_with_new_idempotency_and_keeps_original(gateway):
    submit(gateway)
    gateway['state']['job']['status'] = 'failed'
    old = gateway['legacy']('GET', '/v1/jobs/' + gateway['job_id'] + '/detail')
    before = json.loads((gateway['root'] / 'solver-public-index.json').read_text(encoding='utf-8'))['jobs'][gateway['job_id']]
    count = len(gateway['state']['requests'])
    route = '/v1/jobs/' + gateway['job_id'] + '/retry'
    # Even reusing the original nonce cannot return the original job.
    new = gateway['legacy']('POST', route, {'idempotency_key': 'stable-key'})
    requests = gateway['state']['requests'][count:]
    assert len(requests) == 1 and requests[0]['path'] == '/solver/v1/jobs'
    assert requests[0]['body'] == dict(protocol_version='1.0.0', workspace_id='ws-owned',
        validation_id='val-pinned', idempotency_key='retry-' + hashlib.sha256((gateway['job_id'] + ':stable-key').encode()).hexdigest())
    assert requests[0]['headers']['X-Workspace-Id'] == 'ws-owned'
    assert new['job_id'] != old['job_id'] and new['status'] == 'queued'
    assert new['title'] == old['title'] + '（重试）'
    assert new['parent_job_id'] == old['job_id']
    assert new['workspace_path'] == old['workspace_path']
    assert new['available_actions'] == ['metadata', 'cancel']
    # Lost responses and service reloads reuse the same public idempotency binding.
    assert gateway['legacy']('POST', route, {'idempotency_key': 'stable-key'}) == new
    loaded = ProtocolGateway(gateway['root'], gateway['upstream_url'], 'fixture-upstream-token')
    assert loaded.retry(old['job_id'], {'idempotency_key': 'stable-key'})['job_id'] == new['job_id']
    assert loaded.index['jobs'][old['job_id']] == before
    page = gateway['legacy']('GET', '/v1/jobs?archived=all')
    assert {job['job_id'] for job in page['jobs']} == {old['job_id'], new['job_id']}
    assert gateway['legacy']('GET', '/v1/jobs/' + old['job_id'] + '/detail') == old


@pytest.mark.parametrize('code,status', [('VALIDATION_EXPIRED', 410), ('SOLVER_IDENTITY_MISMATCH', 409), ('OBJECT_NOT_FOUND', 404)])
def test_retry_invalid_validation_explains_revalidation_in_chinese(gateway, code, status, monkeypatch):
    submit(gateway)
    gateway['state']['job']['status'] = 'failed'
    gateway['legacy']('GET', '/v1/jobs/' + gateway['job_id'] + '/detail')
    count = gateway['state']['job_posts']
    def expired(*args, **kwargs):
        raise SolverIntegrationError(status, dict(code=code, message='Validation cannot be submitted.', retryable=False))
    monkeypatch.setattr(SolverIntegrationClient, 'submit', expired)
    with pytest.raises(HTTPError) as caught:
        gateway['legacy']('POST', '/v1/jobs/' + gateway['job_id'] + '/retry', {'idempotency_key': 'new-nonce'})
    error = json.load(caught.value)
    assert error['code'] == 'RETRY_REVALIDATION_REQUIRED'
    assert '请在对话中重新校验后提交' in error['message']
    assert 'LEGACY_EXECUTION_RETIRED' not in json.dumps(error)
    assert gateway['state']['job_posts'] == count
    assert len(json.loads((gateway['root'] / 'solver-public-index.json').read_text(encoding='utf-8'))['jobs']) == 1


def test_retry_rejects_active_jobs_without_upstream_submission(gateway):
    submit(gateway)
    count = len(gateway['state']['requests'])
    with pytest.raises(HTTPError) as caught:
        gateway['legacy']('POST', '/v1/jobs/' + gateway['job_id'] + '/retry', {'idempotency_key': 'nonce'})
    assert '请等待作业结束' in json.load(caught.value)['error']['message']
    assert len(gateway['state']['requests']) == count


def test_legacy_metadata_is_a_persistent_local_overlay_without_touching_history(gateway):
    identity = 'job-' + '1' * 32
    historical = gateway['root'].parent / 'solver/state.json'
    original = dict(workspaces={'ws-old': {'path': str(gateway['tmp'] / '历史工程')}}, jobs={identity: dict(
        job_id=identity, workspace_id='ws-old', title='历史原名', status='failed',
        created_at='2026-10-01T00:00:00Z', input_path='original.yaml', run_spec={'immutable': 1})})
    write(historical, original)
    frozen = historical.read_bytes()
    count = len(gateway['state']['requests'])
    route = '/v1/jobs/' + identity
    detail = gateway['legacy']('GET', route + '/detail')
    assert detail['available_actions'] == ['metadata']
    renamed = gateway['legacy']('POST', route + '/metadata', {'title': '历史新名', 'archived': True})
    assert renamed['title'] == '历史新名' and renamed['archived'] is True
    assert gateway['legacy']('GET', '/v1/jobs')['total'] == 0
    assert gateway['legacy']('GET', '/v1/jobs?' + urlencode(dict(archived='true', q='历史新名')))['total'] == 1
    loaded = ProtocolGateway(gateway['root'], gateway['upstream_url'], 'fixture-upstream-token')
    assert loaded.detail(identity)['title'] == '历史新名'
    with pytest.raises(SolverIntegrationError) as caught:
        loaded.metadata(identity, {'title': '不应写入'}, 'wrong-workspace')
    assert caught.value.code == 'WORKSPACE_MISMATCH'
    restored = loaded.metadata(identity, {'archived': False}, 'ws-old')
    assert not restored['archived'] and restored['effective_parameters'] == {'immutable': 1}
    with pytest.raises(ValueError):
        loaded.metadata(identity, {'title': '不可部分写入', 'archived': 'yes'})
    assert loaded.detail(identity)['title'] == '历史新名'
    for action, payload in [('retry', {'idempotency_key': 'nonce'}), ('cancel', {})]:
        with pytest.raises(HTTPError) as caught:
            gateway['legacy']('POST', route + '/' + action, payload)
        assert caught.value.code == 409
        assert '旧版作业' in json.load(caught.value)['error']['message']
    assert historical.read_bytes() == frozen
    assert len(gateway['state']['requests']) == count


def test_cancel_does_not_claim_termination_and_old_new_input_posts_are_retired(gateway):
    submit(gateway)
    result = gateway['legacy']('POST','/v1/jobs/' + gateway['job_id'] + '/cancel',{})
    assert result['status'] == 'cancel_requested'
    assert gateway['legacy']('GET','/v1/jobs?status=active&archived=all')['active_count'] == 1
    gateway['state']['job']['status'] = 'cancelled'
    assert gateway['legacy']('GET','/v1/jobs?status=active&archived=all')['active_count'] == 0
    before = len(gateway['state']['requests'])
    with pytest.raises(HTTPError) as error:
        gateway['legacy']('POST','/v1/jobs',{'old_input':'must not execute'})
    assert error.value.code == 410
    assert len(gateway['state']['requests']) == before


def test_public_error_status_code_details_and_workspace_ownership_remain_exact(gateway):
    submit(gateway)
    other = SolverIntegrationClient(gateway['client'].base_url,'fixture-host-token','other-workspace')
    with pytest.raises(SolverIntegrationError) as error:
        other.job(gateway['job_id'])
    assert error.value.status == 403 and error.value.code == 'WORKSPACE_MISMATCH'
    gateway['state']['failure'] = dict(code='IDEMPOTENCY_CONFLICT',message='输入已变化',retryable=False,details={'validation_id':'different'})
    with pytest.raises(SolverIntegrationError) as error:
        gateway['client'].submit('new-validation','stable-key')
    assert error.value.status == 409
    assert error.value.details == {'validation_id':'different'}


def test_binary_asset_stream_is_not_limited_by_retired_24mib_json_gate(gateway, tmp_path):
    gateway['client'].register_workspace(tmp_path)
    path=tmp_path/'二进制输入.bin'
    content=b'x'*(24*1024*1024+1)
    path.write_bytes(content)
    result=gateway['client'].upload_artifact(path,role='grid.inp')
    assert result['size_bytes']==len(content)
    assert gateway['state']['artifacts']['asset-upload']==content


def test_old_viewer_uses_public_manifest_preview_full_ranges_and_actual_sampling(gateway):
    submit(gateway)
    manifest=gateway['legacy']('GET','/v1/jobs/'+gateway['job_id']+'/results?phase=water')
    assert manifest['fields'][0]['key']=='water.pressure'
    assert manifest['frames'][0]['time']==.001
    encoded=gateway['legacy']('GET','/v1/jobs/'+gateway['job_id']+'/frames/0?phase=water&format=binary&max_points=0')
    assert encoded[:4]==b'MPM1'
    size=struct.unpack('<I',encoded[4:8])[0]
    header=json.loads(encoded[8:8+size])
    assert header['count']==2 and header['total_points']==10 and header['sampled']
    assert header['field_ranges']['water.pressure']==[-10.,30.]
    assert gateway['state']['preview']['field_ids']==['water.pressure']
    assert header['source_entity_sets'][0]['topology']=='e'*64


@pytest.mark.parametrize('status', ['running', 'cancelled', 'interrupted', 'succeeded'])
def test_coupled_display_retains_material_fields_and_bounded_preview_for_every_job_state(gateway, status):
    import copy
    import numpy as np
    submit(gateway)
    state = gateway['state']
    state['job']['status'] = status
    state['manifest']['complete'] = status == 'succeeded'
    solid = copy.deepcopy(state['manifest']['datasets'][0])
    solid['id'] = 'solid'
    solid['fields'][0]['id'] = 'solid.stress'
    solid['sample_index']['inline'][0]['field_ids'] = ['solid.stress']
    state['manifest']['datasets'].append(solid)
    cloud = json.loads(state['artifacts']['cloud'])
    cloud.update(dataset_id='solid', fields={'solid.stress': [-3., 7.]},
                 ranges={'solid.stress': {'min': -30., 'max': 70.}})
    state['artifacts']['solid-cloud'] = json.dumps(cloud).encode()
    state['preview_artifacts'] = {'solid': 'solid-cloud'}
    result = gateway['legacy']('GET', '/v1/jobs/' + gateway['job_id'] + '/results')
    assert {field['key'] for field in result['fields']} == {'water.pressure', 'solid.stress'}
    assert result['frames'][0]['time'] == .001
    encoded = gateway['legacy']('GET', '/v1/jobs/' + gateway['job_id'] + '/frames/0?format=binary&max_points=9999999')
    size = struct.unpack('<I', encoded[4:8])[0]
    header = json.loads(encoded[8:8+size])
    assert header['count'] == 4 and header['total_points'] == 20 and header['sampled']
    assert header['field_ranges_scope'] == 'full'
    offset = 8 + size + header['count'] * 16
    fields = np.frombuffer(encoded, dtype='<f4', offset=offset).reshape((2, 4))
    assert header['fields'] == ['solid.stress', 'water.pressure']
    assert np.isnan(fields[0, :2]).all() and fields[0, 2:].tolist() == [-3., 7.]
    assert fields[1, :2].tolist() == [1., 2.] and np.isnan(fields[1, 2:]).all()
    requests = [r['body'] for r in state['requests'] if urlsplit(r['path']).path.endswith('/previews')]
    assert [r['budget']['max_entities'] for r in requests] == [100000, 199998]
    assert requests[0]['budget']['max_bytes'] == 4194304
    assert requests[1]['budget']['max_bytes'] == 8388608 - len(gateway['state']['artifacts']['cloud'])
    # JSON remains valid JSON and never fabricates a field for the other material.
    points = gateway['legacy']('GET', '/v1/jobs/' + gateway['job_id'] + '/frames/0')['points']
    assert 'solid.stress' not in points[0] and 'water.pressure' not in points[2]


def test_display_preserves_an_unknown_source_count_and_rejects_negative_budgets(gateway):
    submit(gateway)
    gateway['state']['source_count'] = None
    frame = gateway['legacy']('GET', '/v1/jobs/' + gateway['job_id'] + '/frames/0?max_points=20')
    assert frame['total_points'] is None and frame['sampled'] and frame['count'] == 2
    assert gateway['state']['preview']['budget']['max_entities'] == 20
    with pytest.raises(HTTPError) as error:
        gateway['legacy']('GET', '/v1/jobs/' + gateway['job_id'] + '/frames/0?max_points=-1')
    assert error.value.code == 409


@pytest.mark.parametrize('requested,expected', [(0, 0), (9999999, 200000), (1234, 1234)])
def test_legacy_result_view_is_full_by_default_and_preserves_explicit_preview_api(gateway, monkeypatch, requested, expected):
    protocol = ProtocolGateway(gateway['root'], gateway['upstream_url'], 'fixture-upstream-token')
    calls = []
    monkeypatch.setattr(protocol.legacy, 'has', lambda identity: True)
    def frame(identity, index, phase, **options):
        calls.append(options)
        return b'unchanged legacy transport'
    monkeypatch.setattr(protocol.legacy, 'frame', frame)
    assert protocol.frame('old-result', 0, limit=requested) == b'unchanged legacy transport'
    assert calls == [dict(binary=True, limit=expected)]


def test_empty_index_does_not_probe_an_offline_unused_solver_and_corrupt_state_is_not_idle(gateway):
    protocol=ProtocolGateway(gateway['tmp']/'empty','http://127.0.0.1:1','fixture-upstream-token')
    assert protocol.jobs({'status':['active']})=={'jobs':[],'total':0,'active_count':0,'complete':True,'unknown_count':0}
    submit(gateway)
    offline=ProtocolGateway(gateway['root'],'http://127.0.0.1:1','fixture-upstream-token')
    page = offline.jobs({'status':['active']})
    assert page['complete'] is False and page['unknown_count'] == 1
    assert page['active_count'] == 0 and page['jobs'][0]['status'] == 'unknown'
    assert page['jobs'][0]['last_known_status'] == 'running'


def test_missing_historical_id_does_not_hide_a_new_job_or_claim_completion(gateway, monkeypatch):
    submit(gateway)
    protocol = ProtocolGateway(gateway['root'], gateway['upstream_url'], 'fixture-upstream-token')
    stale = 'job-' + '9' * 32
    protocol.index['jobs'][stale] = dict(protocol.index['jobs'][gateway['job_id']])
    protocol.index['jobs'][stale]['response'] = dict(protocol.index['jobs'][stale]['response'], job_id=stale)
    original = protocol._refresh
    def refresh(identity, workspace=''):
        if identity == stale:
            raise SolverIntegrationError(404, dict(code='JOB_NOT_FOUND', message='Historical ID is absent', retryable=False))
        return original(identity, workspace)
    monkeypatch.setattr(protocol, '_refresh', refresh)
    page = protocol.jobs({'status':['active'], 'archived':['all']})
    assert page['total'] == 2 and page['active_count'] == 1
    assert page['complete'] is False and page['unknown_count'] == 1
    assert next(j for j in page['jobs'] if j['job_id'] == stale)['refresh_error']['code'] == 'JOB_NOT_FOUND'
    assert next(j for j in page['jobs'] if j['job_id'] != stale)['status'] == 'running'


def test_job_absent_from_authoritative_service_is_interrupted_and_cancel_does_not_fail(gateway, monkeypatch):
    submit(gateway)
    protocol = ProtocolGateway(gateway['root'], gateway['upstream_url'], 'fixture-upstream-token')
    record = protocol.index['jobs'][gateway['job_id']]
    assert record['response']['status'] not in ('succeeded', 'failed', 'cancelled', 'interrupted')
    class Missing:
        def job(self, identity):
            raise SolverIntegrationError(404, dict(code='OBJECT_NOT_FOUND', message='Object does not exist.', retryable=False))
        command = lambda self, identity, command: self.job(identity)
    monkeypatch.setattr(protocol, 'client', lambda workspace='': Missing())
    page = protocol.jobs({'status':['active'], 'archived':['all']})
    assert page['jobs'] == [] and page['active_count'] == 0 and page['complete'] is True
    history = protocol.jobs({'status':['terminal'], 'archived':['all']})
    job = history['jobs'][0]
    assert job['status'] == 'interrupted' and job['upstream_missing']['code'] == 'OBJECT_NOT_FOUND'
    cancelled = protocol.cancel(gateway['job_id'])
    assert cancelled['status'] == 'interrupted'
    # The last real observation is kept; only its presentation changes.
    assert protocol.index['jobs'][gateway['job_id']]['response']['status'] == record['response']['status']


def test_partial_manifest_is_available_while_running_and_after_cancellation(gateway):
    submit(gateway)
    gateway['state']['manifest']['complete'] = False
    for status in ['running', 'cancelled']:
        gateway['state']['job']['status'] = status
        result = gateway['legacy']('GET', '/v1/jobs/' + gateway['job_id'] + '/results')
        assert result['status'] == 'partial' and result['frame_count'] == 1
        page = gateway['legacy']('GET', '/v1/jobs?archived=all')
        assert page['jobs'][0]['results_available'] is True


def test_body_centers_are_not_misreported_as_material_particles_or_erase_fields(gateway):
    submit(gateway)
    manifest = gateway['state']['manifest']
    body = dict(id='body_state', label='Rigid poses', axes=[],
        fields=[dict(id='body.center', label='Center', shape=[3], components=['x','y','z'], unit='m',
                     association=dict(kind='body', spatial=True))], sample_index=dict(count=0, inline=[]))
    manifest['datasets'].append(body)
    result = gateway['legacy']('GET','/v1/jobs/'+gateway['job_id']+'/results')
    assert result['phases'] == ['water']
    assert result['fields'][0]['key'] == 'water.pressure'


def test_complete_external_sample_index_is_read_by_digest_without_128_frame_truncation(gateway):
    submit(gateway)
    dataset=gateway['state']['manifest']['datasets'][0]
    source=dataset['sample_index']['inline'][0]
    samples=[dict(source,id='frame-'+str(i),coordinates={'time':i*.001}) for i in range(130)]
    encoded=json.dumps({'samples':samples}).encode('utf-8')
    gateway['state']['artifacts']['all-samples']=encoded
    dataset['sample_index']={'count':130,'artifact':{'artifact_id':'all-samples','sha256':hashlib.sha256(encoded).hexdigest()}}
    result=gateway['legacy']('GET','/v1/jobs/'+gateway['job_id']+'/results?phase=water')
    assert result['frame_count']==len(result['frames'])==130
    assert result['frames'][-1]['time']==.129


def test_public_result_artifacts_remain_downloadable_in_the_legacy_desktop(gateway):
    submit(gateway)
    encoded=b'original scientific output bytes'
    artifact=dict(artifact_id='scientific-output',display_name='完整结果.npz',media_type='application/x-npz',
                  size_bytes=len(encoded),sha256=hashlib.sha256(encoded).hexdigest(),role='result')
    gateway['state']['manifest']['artifacts']=[artifact]
    gateway['state']['artifacts']['scientific-output']=encoded
    result=gateway['legacy']('GET','/v1/jobs/'+gateway['job_id']+'/results?phase=water')
    assert result['artifacts'][0]['filename']=='完整结果.npz'
    assert result['artifacts'][0]['file_id']=='scientific-output'
    assert gateway['legacy']('GET','/v1/files/scientific-output/content')==encoded


def test_public_job_date_filter_compares_instants_instead_of_timezone_strings(gateway):
    submit(gateway)
    instant='2026-10-15T18:00:00%2B08:00'
    result=gateway['legacy']('GET','/v1/jobs?since='+instant+'&until='+instant+'&archived=all')
    assert result['total']==1


def test_large_result_manifests_live_outside_the_status_index(gateway):
    submit(gateway)
    protocol = ProtocolGateway(gateway['root'], gateway['upstream_url'], 'fixture-upstream-token')
    record = protocol.index['jobs'][gateway['job_id']]
    record['manifest'] = dict(gateway['state']['manifest'], artifacts=[{'artifact_id': 'asset-legacy'}])
    write(gateway['root'] / 'solver-public-index.json', protocol.index)
    migrated = ProtocolGateway(gateway['root'], gateway['upstream_url'], 'fixture-upstream-token')
    stored = json.loads((gateway['root'] / 'solver-public-index.json').read_text(encoding='utf8'))
    assert 'manifest' not in stored['jobs'][gateway['job_id']]
    assert stored['jobs'][gateway['job_id']]['manifest_summary']['artifact_ids'] == ['asset-legacy']
    _, artifact = migrated.artifact('asset-legacy')
    assert artifact == {'artifact_id': 'asset-legacy'}


def test_display_catalog_excludes_support_arrays_and_preserves_physics():
    def field(name, shape=None):
        return dict(id='solid.' + name, label=name, unit='m', shape=shape or [],
                    components=['x', 'y', 'z'] if shape else ['scalar'],
                    association=dict(kind='particle', spatial=True))
    dataset = dict(fields=[field('position', [3]), field('reference_position', [3]),
        field('particle_id'), field('volume'), field('particle_size'), field('velocity', [3]),
        field('displacement', [3]), field('density')])
    fields = ProtocolGateway._fields(dataset)
    keys = {f['key'] for f in fields}
    assert not any('position' in key or 'volume' in key or 'particle_' in key for key in keys)
    assert {'solid.velocity__magnitude', 'solid.displacement__magnitude', 'solid.density'} <= keys


def test_selected_field_keeps_79000_particles_within_eight_mb_and_refetches(gateway):
    submit(gateway)
    state = gateway['state']
    dataset = state['manifest']['datasets'][0]
    other = dict(dataset['fields'][0], id='water.temperature', label='Temperature', unit='K')
    dataset['fields'].append(other)
    dataset['sample_index']['inline'][0]['field_ids'].append(other['id'])
    n = 79000
    # Transport fixture: long floating-point coordinates and one scalar, no GPU solve.
    rng = np.random.default_rng(18)
    cloud = dict(entity_ids=list(range(n)), positions=rng.random((n,3)).tolist(),
                 fields={'water.pressure': rng.random(n).tolist()},
                 ranges={'water.pressure': {'min': 0., 'max': 1.}})
    pressure = json.dumps(cloud, separators=(',', ':')).encode()
    assert len(pressure) < 8 * 1024 * 1024
    state['artifacts']['cloud'] = pressure
    state['source_count'] = n
    route = '/v1/jobs/' + gateway['job_id'] + '/frames/0?format=binary&field='
    encoded = gateway['legacy']('GET', route + 'water.pressure')
    size = struct.unpack('<I', encoded[4:8])[0]
    header = json.loads(encoded[8:8+size])
    assert header['count'] == header['total_points'] == n and not header['sampled']
    assert header['fields'] == ['water.pressure']
    assert state['preview']['field_ids'] == ['water.pressure']
    assert state['preview']['budget'] == dict(max_entities=200000, max_bytes=8388608)
    cloud['fields'] = {'water.temperature': [300.] * n}
    cloud['ranges'] = {'water.temperature': {'min': 300., 'max': 300.}}
    state['artifacts']['cloud'] = json.dumps(cloud, separators=(',', ':')).encode()
    encoded = gateway['legacy']('GET', route + 'water.temperature')
    size = struct.unpack('<I', encoded[4:8])[0]
    assert json.loads(encoded[8:8+size])['fields'] == ['water.temperature']
    assert state['preview']['field_ids'] == ['water.temperature']


def test_selected_field_obeys_upstream_budget_and_rejects_unknown_or_oversized(gateway):
    submit(gateway)
    state = gateway['state']
    state['limits'] = dict(max_preview_entities=7, max_preview_bytes=1024)
    route = '/v1/jobs/' + gateway['job_id'] + '/frames/0?field='
    frame = gateway['legacy']('GET', route + 'water.pressure')
    assert state['preview']['budget'] == dict(max_entities=7, max_bytes=1024)
    assert frame['sampled'] and frame['count'] == 2
    with pytest.raises(HTTPError):
        gateway['legacy']('GET', route + 'water.position__component_0')
    state['limits']['max_preview_bytes'] = 10
    with pytest.raises(HTTPError):
        gateway['legacy']('GET', route + 'water.pressure')


@pytest.mark.parametrize('empty', [False, True])
def test_selected_vector_magnitude_uses_actual_norm_and_honest_range_scope(gateway, empty):
    submit(gateway)
    state = gateway['state']
    dataset = state['manifest']['datasets'][0]
    dataset['fields'].append(dict(dataset['fields'][0], id='water.velocity', shape=[3],
        components=['x','y','z'], semantics={'source_key':'velocity'}, unit='m/s'))
    dataset['sample_index']['inline'][0]['field_ids'].append('water.velocity')
    cloud = json.loads(state['artifacts']['cloud'])
    if empty:
        cloud.update(positions=[], entity_ids=[])
        state['source_count'] = 0
    cloud['fields'] = {'water.velocity': [] if empty else [[3.,4.,0.],[0.,0.,2.]]}
    cloud['ranges'] = {'water.velocity': {'min':[0.,0.,0.], 'max':[3.,4.,2.]}}
    state['artifacts']['cloud'] = json.dumps(cloud).encode()
    route = '/v1/jobs/' + gateway['job_id'] + '/frames/0?field='
    frame = gateway['legacy']('GET', route + 'water.velocity__magnitude')
    assert state['preview']['field_ids'] == ['water.velocity']
    assert frame['fields'] == ['water.velocity__magnitude']
    assert frame['field_ranges_scope'] == 'preview'
    if not empty:
        assert [p['water.velocity__magnitude'] for p in frame['points']] == [5.,2.]
        assert frame['field_ranges']['water.velocity__magnitude'] == [2.,5.]
    else:
        assert frame['count'] == 0
        component = gateway['legacy']('GET', route + 'water.velocity__component_1')
        assert component['count'] == 0 and component['points'] == []


def add_rigid_assets(state):
    def artifact(name, content):
        state['artifacts'][name] = content
        reference = dict(artifact_id=name, sha256=hashlib.sha256(content).hexdigest(), display_name=name)
        state['manifest']['artifacts'].append(reference)
        return reference
    scene = dict(version='1.0.0', units='SI', frame_pose_keys=['body_center', 'rigid_rotation'],
                 bodies=[dict(body_id=0, name='finger', type='rigid', local_geometry_center_m=[1,0,0],
                              geometry=dict(shape='box', bounds=[0,0,0,2,1,1]))])
    artifact('geometry_scene.json', json.dumps(scene).encode())
    dataset = state['manifest']['datasets'][0]
    first = dataset['sample_index']['inline'][0]
    samples = []
    for index, rotation in enumerate([np.eye(3), np.array([[0,-1,0],[1,0,0],[0,0,1]])]):
        stream = BytesIO()
        np.savez(stream, body_names=np.array(['finger']), body_center=[[index+1.,2.,3.]],
                 rigid_rotation=[rotation], time=.001 + index * .01)
        reference = artifact('pose-' + str(index) + '.npz', stream.getvalue())
        samples.append(dict(first, id='frame-' + str(index), coordinates={'time': .001 + index * .01},
                            representations=[dict(format_id='mpm.native.npz', format_version='1.0.0', artifact=reference)]))
    dataset['sample_index'] = dict(count=2, inline=samples)
    return samples


def test_public_rigid_geometry_and_actual_saved_poses_share_particle_timeline(gateway):
    submit(gateway)
    samples = add_rigid_assets(gateway['state'])
    route = '/v1/jobs/' + gateway['job_id']
    manifest = gateway['legacy']('GET', route + '/results')
    assert manifest['rigid_diagnostic'] is None
    body = manifest['rigid_bodies'][0]
    assert body['body_id'] == 0 and body['name'] == 'finger' and body['local_center_m'] == [1,0,0]
    assert len(body['vertices']) == 8 and len(body['faces']) == 12
    first = gateway['legacy']('GET', route + '/frames/0?field=water.pressure')
    last = gateway['legacy']('GET', route + '/frames/1?field=water.pressure')
    assert first['time'] == .001 and last['time'] == .011
    assert first['rigid_poses'][0]['center_m'] == [1.,2.,3.]
    assert last['rigid_poses'][0]['center_m'] == [2.,2.,3.]
    assert last['rigid_poses'][0]['rotation'] == [[0.,-1.,0.],[1.,0.,0.],[0.,0.,1.]]
    samples[1]['representations'] = []
    missing = gateway['legacy']('GET', route + '/frames/1?field=water.pressure')
    assert missing['rigid_poses'] == [] and 'no public rigid pose' in missing['rigid_diagnostic']
    assert missing['count'] == 2


@pytest.mark.parametrize('fault', ['time', 'name', 'rotation', 'digest'])
def test_rigid_pose_faults_never_reuse_previous_or_fabricate_pose(gateway, fault):
    submit(gateway)
    state = gateway['state']
    samples = add_rigid_assets(state)
    representation = samples[1]['representations'][0]
    reference = representation['artifact']
    stream = BytesIO()
    np.savez(stream, body_names=['other' if fault == 'name' else 'finger'], body_center=[[2.,2.,3.]],
             rigid_rotation=[np.zeros((3,3)) if fault == 'rotation' else np.eye(3)],
             time=999. if fault == 'time' else .011)
    content = stream.getvalue()
    state['artifacts'][reference['artifact_id']] = content
    reference['sha256'] = '0' * 64 if fault == 'digest' else hashlib.sha256(content).hexdigest()
    frame = gateway['legacy']('GET', '/v1/jobs/' + gateway['job_id'] + '/frames/1?field=water.pressure')
    assert frame['rigid_poses'] == [] and frame['rigid_diagnostic']
    assert frame['fields'] == ['water.pressure']


def test_frame_supports_phase_fields_and_position_geometry_only_fast_path(gateway):
    """[SR-P0-3 Host] /v1/jobs/{id}/frames/{idx} parses phase_fields JSON and allows 'position' pure-geometry requests."""
    import copy
    from urllib.parse import quote

    submit(gateway)
    state = gateway['state']
    solid = copy.deepcopy(state['manifest']['datasets'][0])
    solid['id'] = 'solid'
    solid['fields'][0]['id'] = 'solid.stress'
    solid['sample_index']['inline'][0]['field_ids'] = ['solid.stress']
    state['manifest']['datasets'].append(solid)

    water_geom_cloud = json.dumps(
        dict(
            format='mpm.point-cloud.json',
            version='1.0.0',
            dataset_id='water',
            sample_id='frame-0',
            entity_ids=[0, 1],
            positions=[[0.0, 0.0, 0.0], [0.001, 0.0, 0.0]],
            fields={},
            ranges={},
        )
    ).encode('utf-8')
    solid_full_cloud = json.dumps(
        dict(
            format='mpm.point-cloud.json',
            version='1.0.0',
            dataset_id='solid',
            sample_id='frame-0',
            entity_ids=[0, 1],
            positions=[[0.1, 0.0, 0.0], [0.2, 0.0, 0.0]],
            fields={'solid.stress': [-5.0, 15.0]},
            ranges={'solid.stress': {'min': -5.0, 'max': 15.0}},
        )
    ).encode('utf-8')
    solid_geom_cloud = json.dumps(
        dict(
            format='mpm.point-cloud.json',
            version='1.0.0',
            dataset_id='solid',
            sample_id='frame-0',
            entity_ids=[0, 1],
            positions=[[0.1, 0.0, 0.0], [0.2, 0.0, 0.0]],
            fields={},
            ranges={},
        )
    ).encode('utf-8')
    state['artifacts']['water-geom'] = water_geom_cloud
    state['artifacts']['solid-full'] = solid_full_cloud
    state['artifacts']['solid-geom'] = solid_geom_cloud

    # 1. Pure-geometry request via phase_fields={"solid":"position","water":"position","rigid":"position"}
    state['preview_artifacts'] = {'water': 'water-geom', 'solid': 'solid-geom'}
    state['requests'].clear()
    pf_geom = quote(json.dumps({'solid': 'position', 'water': 'position', 'rigid': 'position'}))
    encoded_geom = gateway['legacy'](
        'GET',
        f"/v1/jobs/{gateway['job_id']}/frames/0?phase=all&format=binary&phase_fields={pf_geom}",
    )
    assert encoded_geom[:4] == b'MPM1'
    hlen = struct.unpack('<I', encoded_geom[4:8])[0]
    header_geom = json.loads(encoded_geom[8 : 8 + hlen])
    assert header_geom['count'] == 4
    assert header_geom['fields'] == []
    assert header_geom['field_ranges'] == {}
    # Exact binary byte length with 0 scalar columns: 8 + padded_header + count * (12 pos + 4 id)
    assert len(encoded_geom) == 8 + hlen + 4 * 16
    preview_bodies = [r['body'] for r in state['requests'] if urlsplit(r['path']).path.endswith('/previews')]
    assert len(preview_bodies) == 2
    assert all(b['field_ids'] == [] for b in preview_bodies)

    # 2. Direct ?field=position on single phase also works with 0 scalar columns
    state['requests'].clear()
    encoded_direct = gateway['legacy'](
        'GET',
        f"/v1/jobs/{gateway['job_id']}/frames/0?phase=solid&format=binary&field=position",
    )
    hlen_d = struct.unpack('<I', encoded_direct[4:8])[0]
    header_d = json.loads(encoded_direct[8 : 8 + hlen_d])
    assert header_d['count'] == 2 and header_d['fields'] == []
    assert len(encoded_direct) == 8 + hlen_d + 2 * 16

    # 3. Per-phase selective phase_fields={"solid":"solid.stress","water":"position","rigid":"position"}
    state['preview_artifacts'] = {'water': 'water-geom', 'solid': 'solid-full'}
    state['requests'].clear()
    pf_mixed = quote(json.dumps({'solid': 'solid.stress', 'water': 'position', 'rigid': 'position'}))
    encoded_mixed = gateway['legacy'](
        'GET',
        f"/v1/jobs/{gateway['job_id']}/frames/0?phase=all&format=binary&phase_fields={pf_mixed}",
    )
    hlen_m = struct.unpack('<I', encoded_mixed[4:8])[0]
    header_m = json.loads(encoded_mixed[8 : 8 + hlen_m])
    assert header_m['count'] == 4
    assert header_m['fields'] == ['solid.stress']
    assert header_m['field_ranges'] == {'solid.stress': [-5.0, 15.0]}
    mixed_reqs = {
        r['body']['dataset_id']: r['body']['field_ids']
        for r in state['requests']
        if urlsplit(r['path']).path.endswith('/previews')
    }
    assert mixed_reqs == {'water': [], 'solid': ['solid.stress']}

    # 4. Unknown non-'position' field in phase_fields still raises 409 ValueError
    pf_bad = quote(json.dumps({'water': 'water.nonexistent'}))
    with pytest.raises(HTTPError) as exc_info:
        gateway['legacy']('GET', f"/v1/jobs/{gateway['job_id']}/frames/0?phase=water&format=binary&phase_fields={pf_bad}")
    assert exc_info.value.code == 409
    err_body = json.loads(exc_info.value.read().decode('utf-8'))
    assert '所选显示场不在当前结果字段目录中' in err_body['error']['message']


def test_lost_validation_reply_recovers_document_without_reposting(gateway):
    client, state = gateway['client'], gateway['state']
    state['disconnect'] = True
    document = dict(parameters={'x': 42})
    result = client.validate(dict(workspace_id='ws-owned', document=document))
    assert result['validation_id'] == 'val-late'
    post, first, second = state['requests']
    key = post['headers']['X-Validation-Request-Id']
    assert len(key) == 32 and key == key.lower()
    assert first['path'] == second['path'] == '/solver/v1/validation-requests/' + key
    assert second['headers']['X-Workspace-Id'] == 'ws-owned'
    ledger = json.loads((gateway['root'] / 'solver-public-index.json').read_text(encoding='utf-8'))
    assert ledger['validations']['val-late']['document'] == document


def test_legacy_lost_reply_and_command_are_never_replayed(gateway):
    client, state = gateway['client'], gateway['state']
    state.update(disconnect=True, legacy=True)
    with pytest.raises(SolverIntegrationError) as caught:
        client.validate(dict(workspace_id='ws-owned'))
    assert caught.value.code == 'REQUEST_OUTCOME_UNKNOWN' and not caught.value.retryable
    assert caught.value.details['request_id'] == state['requests'][0]['headers']['X-Validation-Request-Id']
    with pytest.raises(SolverIntegrationError) as caught:
        client.call('POST', '/solver/v1/jobs/test/commands', {'command': 'cancel'})
    assert caught.value.code == 'REQUEST_OUTCOME_UNKNOWN'
    assert len(state['requests']) == 3
