import hashlib
import json
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock

import pytest

from tianix_solver_mcp import integration_tools as tools


class PublicClient:
    workspace_id = 'workspace-one'

    def __init__(self):
        self.requests = []
        self.failure = None
        self.valid = True
        self.raw_rule = json.dumps({'properties': {'contact': {'type': 'object'}}, 'description': '完整中文规则'}).encode('utf8')
        self.descriptor = dict(solver=deepcopy(tools.PINNED_SOLVER), revision='a' * 64,
            input_profiles=[dict(id='mpm.explicit', version=tools.PINNED_SOLVER['version'],
                schema=dict(artifact_id='schema-one', sha256=hashlib.sha256(self.raw_rule).hexdigest()),
                parameter_catalog=dict(artifact_id='catalog-one', sha256=hashlib.sha256(self.raw_rule).hexdigest()))])

    def protocol(self):
        return dict(name='tianix-solver-integration', version='1.0.0')

    def solvers(self):
        return dict(solvers=[self.descriptor])

    def validate(self, body):
        self.requests.append(deepcopy(body))
        if self.failure:
            raise self.failure
        return dict(validation_id='validation-one', status='valid' if self.valid else 'invalid',
                    solver=body['solver'], profile=body['profile'], operation_id=body['operation_id'],
                    issues=[] if self.valid else [dict(message='真实物理限制')])

    def submit(self, validation_id, key, title=None):
        self.requests.append(dict(validation_id=validation_id, key=key, title=title))
        if self.failure:
            raise self.failure
        return dict(job_id='job-' + 'b' * 32, status='queued')

    def artifact_content(self, key):
        return self.raw_rule

    def results(self, key):
        return dict(job_id=key, datasets=[dict(dataset_id='water', fields=[dict(id='pressure', units='Pa')])])

    def job(self, key):
        return dict(job_id=key, status='succeeded')

    def events(self, key, cursor):
        self.requests.append(dict(cursor=cursor))
        return dict(events=[dict(seq=cursor + 1)], next_seq=cursor + 1)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    client = PublicClient()
    state = dict(workspace_id=client.workspace_id)
    tools._save(tmp_path, state)
    monkeypatch.setattr(tools, '_client', lambda root: (client, tools._load(root)))
    return tmp_path, client


def test_output_observations_do_not_mutate_signed_schema_or_valid_inputs(setup):
    root, client = setup
    descriptor_before = deepcopy(client.descriptor)
    response = tools.invoke(root, 'get_solver_profile', dict(full=True))
    assert response['value'] == json.loads(client.raw_rule)
    assert Path(response['path']).read_bytes() == client.raw_rule
    assert client.descriptor == descriptor_before
    assert 'host_guidance' not in response and 'next_step' not in response
    parameters = dict(output=dict(write_vtu=False, history_stride=1), arbitrary_native=dict(keep=True))
    tools.invoke(root, 'validate_solver_input', dict(parameters=parameters))
    assert client.requests[-1]['document']['parameters'] == parameters


def validate(root, parameters=None):
    return tools.invoke(root, 'validate_solver_input', dict(parameters=parameters or {'solver': {'dt': .001}}, title='当前实际任务'))


def test_diagnostic_probe_never_generates_or_selects_a_preview(setup, monkeypatch):
    root, client = setup
    original = client.validate
    def distinct(body):
        result = original(body)
        result['validation_id'] = 'validation-probe-' + str(len(client.requests))
        return result
    monkeypatch.setattr(client, 'validate', distinct)
    monkeypatch.setattr(tools, '_input_preview', lambda *_: pytest.fail('validation cannot change the model view'))
    for side in [1., .01, .02]:
        response = validate(root, dict(grid=dict(nx=1, ny=1, nz=1, Lx=side, Ly=side, Lz=side)))
        assert response['ok'] and response['preview_policy'] == 'explicit_show_solver_input_preview'
        assert 'preprocessing_preview' not in response
    assert not (root / 'discretization').exists()


def test_submission_receipt_uses_selected_frozen_identity_not_latest_validation(setup):
    root, _ = setup
    validated = validate(root)
    frozen = validated['frozen_input']
    state = tools._load(root)
    state['solver'] = dict(id='newer', build='different')
    tools._save(root, state)
    submitted = tools.invoke(root, 'submit_solver_job', dict(title='已冻结的原任务', validation_id='validation-one'))
    assert '本次回执记录的状态为 queued' in submitted['summary'] and '作业链接' in submitted['summary']
    assert submitted['status'] == submitted['job']['status'] == 'queued'
    assert submitted['job_link'] == 'tianix-job:mpm:' + submitted['job_id']
    assert submitted['frozen_input'] == frozen
    assert submitted['solver'] == tools.PINNED_SOLVER
    assert submitted['validation_id'] == frozen['validation_id']
    assert len(frozen['document_sha256']) == 64 and frozen['descriptor_revision'] == 'a'*64


def test_preview_rejects_changed_frozen_input_before_touching_view(setup, monkeypatch):
    root, _ = setup
    validated = validate(root)
    Path(validated['input_path']).write_text(json.dumps(dict(document=dict(parameters={'changed': True}))), encoding='utf-8')
    monkeypatch.setattr(tools, '_input_preview', lambda *_: pytest.fail('must verify source before display'))
    with pytest.raises(ValueError, match='冻结摘要'):
        tools.invoke(root, 'show_solver_input_preview', dict(validation_id=validated['validation_id']))


def test_preview_verifies_effective_parameter_asset_digest(setup, monkeypatch):
    root, _ = setup
    validated = validate(root)
    state = tools._load(root)
    record = state['validations'][validated['validation_id']]
    file = root / 'changed-effective.json'
    file.write_text('{"parameters":{"changed":true}}', encoding='utf-8')
    record['effective_parameters_path'] = str(file)
    record['frozen_input']['effective_parameters'] = dict(artifact_id='effective', sha256='0'*64)
    tools._save(root, state)
    monkeypatch.setattr(tools, '_input_preview', lambda *_: pytest.fail('must verify frozen effective asset'))
    with pytest.raises(ValueError, match='有效参数资产'):
        tools.invoke(root, 'show_solver_input_preview', dict(validation_id=validated['validation_id']))


def test_complete_public_envelope_preserves_unknown_nested_native_parameters(setup):
    root, client = setup
    parameters = dict(contact=dict(bodies=[dict(name='真实工具', motion=dict(curve={'future_field': [1, 2, 3]}))]))
    result = validate(root, parameters)
    request = client.requests[0]
    assert result['ok']
    assert request['protocol_version'] == '1.0.0'
    assert request['solver']['descriptor_revision'] == 'a' * 64
    assert request['profile']['schema_sha256'] == hashlib.sha256(client.raw_rule).hexdigest()
    assert request['document']['parameters'] == parameters
    assert json.loads((root / '.solver-api/workspace.json').read_text('utf8'))['validation_id'] == result['validation_id']
    assert not (root / '.mpm-studio/workflow.json').exists()


def test_assumptions_are_preserved_in_the_validated_document(setup):
    root, client = setup
    assumptions = ['侧壁仅限制法向，切向可滑动', '顶部开放']
    tools.invoke(root, 'validate_solver_input', dict(parameters={'water': {'enabled': True}}, assumptions=assumptions))
    assert client.requests[-1]['document']['assumptions'] == assumptions


def test_explicit_historical_validation_approval_matches_actual_submission(setup):
    from types import SimpleNamespace
    root, client = setup
    validate(root)
    state = tools._load(root)
    state['validation_id'] = 'validation-later'
    state['validations']['validation-later'] = dict(input_path='later.json')
    tools._save(root, state)
    approvals = []
    adapter = SimpleNamespace(checkpoint=lambda *_, **kwargs: approvals.append(kwargs) or {'ok': True, 'pending': True})
    result = tools.invoke(root, 'submit_solver_job', dict(validation_id='validation-one', title='恢复原作业'), adapter)
    assert result['pending']
    assert approvals == [dict(subject_override='validation-one')]
    assert not any('key' in request for request in client.requests)


@pytest.mark.parametrize('exception', [False, True])
def test_rejected_or_failed_new_input_cannot_submit_previous_current_validation(setup, exception):
    root, client = setup
    validate(root)
    client.valid = False
    if exception:
        client.failure = RuntimeError('断线或物理诊断')
        with pytest.raises(RuntimeError):
            validate(root, {'grid': {'changed': True}})
    else:
        result = validate(root, {'grid': {'changed': True}})
        assert result['ok'] is False
        assert result['issues'][0]['message'] == '真实物理限制'
    assert not tools._load(root).get('validation_id')
    with pytest.raises(ValueError, match='先校验'):
        tools.invoke(root, 'submit_solver_job', {'title': '禁止误提交'})


def test_submit_timeout_keeps_same_key_and_validation_for_recovery(setup):
    root, client = setup
    validate(root)
    client.failure = TimeoutError('uncertain response')
    with pytest.raises(TimeoutError):
        tools.invoke(root, 'submit_solver_job', {'title': '真实计算'})
    first = client.requests[-1]
    client.failure = None
    result = tools.invoke(root, 'submit_solver_job', {'title': '真实计算'})
    assert client.requests[-1] == first
    assert result['job_link'].startswith('tianix-job:mpm:job-')
    tools.invoke(root, 'submit_solver_job', dict(idempotency_key='another', title='真实计算'))
    assert client.requests[-1]['key'] == 'another'


def test_version_mismatch_never_falls_back_or_submits(setup):
    root, client = setup
    client.descriptor['solver']['build'] = 'c' * 64
    with pytest.raises(ValueError, match='不一致'):
        validate(root)
    assert not client.requests


def test_rules_preserve_utf8_and_allow_any_pointer_with_hash_verification(setup):
    root, client = setup
    result = tools.invoke(root, 'get_solver_profile', dict(pointer='/properties/contact'))
    assert result['value'] == {'type': 'object'}
    assert tools._pointer({'a/b': {'~': 3}}, '/a~1b/~0') == 3
    client.raw_rule = b'{}'
    cached = tools.invoke(root, 'get_solver_profile', dict(pointer='/properties/contact'))
    assert cached['value'] == result['value']
    Path(result['path']).write_bytes(b'corrupted local copy')
    with pytest.raises(ValueError, match='摘要'):
        tools.invoke(root, 'get_solver_profile', {})


@pytest.mark.parametrize('kind,key', list(tools.DISCOVERY_RULES.items()))
def test_published_programming_documents_use_exact_asset_and_digest(setup, kind, key):
    root, client = setup
    payload = {'description': '完整的原生接口，不替换为HTTP子集', 'operations': [{'id': 'vendor.extension'}]}
    raw = json.dumps(payload, ensure_ascii=False).encode('utf8')
    sha = hashlib.sha256(raw).hexdigest()
    client.descriptor['discovery'] = {key: {'artifact_id': 'published-' + key, 'sha256': sha}}
    requested = []
    client.artifact_content = lambda asset: requested.append(asset) or raw
    result = tools.invoke(root, 'get_solver_profile', {'kind': kind, 'pointer': '/operations/0/id'})
    assert requested == ['published-' + key]
    assert result['value'] == 'vendor.extension'
    assert Path(result['path']).read_bytes() == raw
    assert result['sha256'] == sha
    client.artifact_content = lambda _: raw + b' '
    assert tools.invoke(root, 'get_solver_profile', {'kind': kind})['sha256'] == sha
    Path(result['path']).write_bytes(b'corrupted local copy')
    with pytest.raises(ValueError, match='摘要'):
        tools.invoke(root, 'get_solver_profile', {'kind': kind})


def test_unpublished_programming_document_does_not_fall_back_to_http_schema(setup):
    root, client = setup
    client.artifact_content = lambda _: pytest.fail('Unpublished document must not silently use another rule')
    with pytest.raises(ValueError, match='未发布'):
        tools.invoke(root, 'get_solver_profile', {'kind': 'native_schema'})


def test_pinned_solver_reads_runtime_lock_without_hard_coded_version(tmp_path, monkeypatch):
    monkeypatch.setenv('PARTICRAFT_RUNTIME_ROOT', str(tmp_path))
    with pytest.raises(ValueError, match='缺少'):
        tools._pinned_solver()
    identity = {'id': tools.SOLVER_ID, 'version': '2.1.0', 'build': 'exact-new-release'}
    (tmp_path / 'mpm-runtime.lock.json').write_text(json.dumps({'solver': identity}), encoding='utf8')
    assert tools._pinned_solver() == identity


def test_foreign_job_cannot_be_mutated_through_current_conversation(setup):
    root, _ = setup
    with pytest.raises(ValueError, match='不属于'):
        tools.invoke(root, 'cancel_solver_job', dict(job_id='foreign-job'))


def test_state_and_event_cursor_survive_new_calls(setup):
    root, client = setup
    validate(root)
    tools.invoke(root, 'submit_solver_job', {'title': '真实计算'})
    first = tools.invoke(root, 'get_solver_job', {})
    second = tools.invoke(root, 'get_solver_job', {})
    assert first['finished'] and second['finished']
    assert client.requests[-2:] == [{'cursor': 0}, {'cursor': 1}]


def test_result_manifest_never_invents_missing_fields(setup):
    root, _ = setup
    validate(root)
    tools.invoke(root, 'submit_solver_job', {'title': '真实计算'})
    result = tools.invoke(root, 'get_solver_results', {'full': True})
    assert result['manifest']['datasets'][0]['fields'] == [dict(id='pressure', units='Pa')]
    assert result['display_sources'] == dict(sources=[], issues=[])
    assert 'displacement' not in json.dumps(result)


@pytest.fixture
def complete_result_index(setup, monkeypatch):
    """Real SDK byte/SHA verification of a small numeric sample-index asset."""
    import io
    from types import MethodType
    from tianix_solver_sdk.integration import SolverIntegrationClient
    root, client = setup
    job = 'job-' + 'c' * 32
    tools._save(root, dict(workspace_id=client.workspace_id, job_id=job, jobs={job: {}}))
    samples = [dict(id=f'frame_{i*250:08d}', coordinates=dict(time=i*.95/199)) for i in range(200)]
    samples[127]['coordinates']['time'] = .6066579379688011
    raw = json.dumps(dict(samples=samples)).encode('utf-8')
    reference = dict(artifact_id='asset-complete-index', sha256=hashlib.sha256(raw).hexdigest())
    manifest = dict(job_id=job, revision='real-index-revision', complete=True,
        datasets=[dict(id='solid', sample_index=dict(count=200, inline=deepcopy(samples[:128]), artifact=reference))])
    payloads = {reference['artifact_id']: raw}
    reads = []
    def opened(method, path):
        assert method == 'GET'
        key = path.split('/')[-2]
        reads.append(key)
        return io.BytesIO(payloads[key])
    monkeypatch.setattr(client, '_open', opened, raising=False)
    monkeypatch.setattr(client, 'artifact_content', MethodType(SolverIntegrationClient.artifact_content, client))
    monkeypatch.setattr(client, 'artifact_json', MethodType(SolverIntegrationClient.artifact_json, client), raising=False)
    # Exercise an opaque revision with a backend which may ignore the requested version.
    monkeypatch.setattr(client, 'results', lambda _, revision=None: deepcopy(manifest))
    return root, client, manifest, payloads, reads


@pytest.mark.parametrize('name', ['get_solver_results', 'get_results'])
def test_result_overview_reports_complete_endpoints_instead_of_inline_prefix(complete_result_index, name):
    root, _, manifest, _, reads = complete_result_index
    before = deepcopy(manifest)
    result = tools.invoke(root, name, {'full': True})
    assert result['ok'] and result['manifest'] == manifest == before
    assert json.loads(Path(result['path']).read_text(encoding='utf-8')) == manifest
    entry = result['overview'][0]
    assert entry['sample_count'] == entry['declared_sample_count'] == 200
    assert entry['inline_count'] == 128 and entry['inline_complete'] is False
    assert entry['first_sample'] == dict(id='frame_00000000', coordinates=dict(time=0))
    assert entry['last_sample'] == dict(id='frame_00049750', coordinates=dict(time=.95))
    assert entry['complete_index'] == dict(source='sample_index.artifact', artifact=manifest['datasets'][0]['sample_index']['artifact'])
    assert entry['complete_index_resolved'] is True
    assert '200' in result['summary'] and 'frame_00049750' in result['summary'] and '0.95' in result['summary']
    assert 'frame_00031750' not in result['summary']
    assert reads == ['asset-complete-index']  # Index only; no frame or solver execution.


@pytest.mark.parametrize('fault', ['short', 'duplicate', 'missing_asset', 'missing_index', 'missing_sha', 'wrong_sha'])
def test_invalid_complete_index_never_reports_prefix_as_last_sample_and_retains_manifest(complete_result_index, fault):
    root, _, manifest, payloads, reads = complete_result_index
    index = manifest['datasets'][0]['sample_index']
    if fault in ['short', 'duplicate']:
        document = json.loads(payloads['asset-complete-index'])
        if fault == 'short':document['samples'].pop()
        else:document['samples'][-1] = deepcopy(document['samples'][0])
        raw = json.dumps(document).encode('utf-8')
        payloads['asset-complete-index'] = raw
        index['artifact']['sha256'] = hashlib.sha256(raw).hexdigest()
    elif fault == 'missing_asset':index.pop('artifact')
    elif fault == 'missing_index':manifest['datasets'][0].pop('sample_index')
    elif fault == 'missing_sha':index['artifact'].pop('sha256')
    else:index['artifact']['sha256'] = '0' * 64
    before = deepcopy(manifest)
    result = tools.invoke(root, 'get_solver_results', {'full': True})
    assert result['ok'] is False and result['manifest'] == before == manifest
    assert json.loads(Path(result['path']).read_text(encoding='utf-8')) == manifest
    entry = result['overview'][0]
    assert entry['complete_index_resolved'] is False and entry['first_sample'] is entry['last_sample'] is None
    assert entry['error']['error_type'] in ['ValueError', 'KeyError']
    assert '0.606' not in result['summary'] and 'frame_00031750' not in result['summary']
    if fault in ['missing_asset','missing_index','missing_sha']:assert not reads
    if fault == 'wrong_sha':assert '摘要不匹配' in entry['error']['message']


def test_complete_inline_index_needs_no_asset_and_empty_index_has_no_fabricated_endpoints(complete_result_index):
    root, _, manifest, _, reads = complete_result_index
    manifest['datasets'] = [dict(id='static', sample_index=dict(count=1, inline=[dict(id='single-真实', coordinates=dict(time=.95))])),
                            dict(id='empty', sample_index=dict(count=0, inline=[]))]
    result = tools.invoke(root, 'get_results', {})
    assert result['ok'] and not reads
    first, empty = result['overview']
    assert first['complete_index'] == dict(source='sample_index.inline', artifact=None)
    assert first['last_sample'] == dict(id='single-真实', coordinates=dict(time=.95))
    assert empty['complete_index_resolved'] and empty['sample_count'] == 0
    assert empty['first_sample'] is empty['last_sample'] is None


def test_one_unreadable_dataset_keeps_other_verified_facts_and_original_manifest(complete_result_index):
    from tianix_solver_sdk.integration import SolverIntegrationError
    root, client, manifest, _, _ = complete_result_index
    manifest['datasets'].append(dict(id='unavailable', sample_index=dict(count=2, inline=[],
        artifact=dict(artifact_id='missing',sha256='d'*64))))
    read = client.artifact_json
    def interrupted(reference):
        if reference['artifact_id']=='missing':raise SolverIntegrationError(503,dict(message='real index transport failure'))
        return read(reference)
    client.artifact_json=interrupted
    result=tools.invoke(root,'get_solver_results',{'full': True})
    assert not result['ok'] and result['manifest']==manifest
    assert result['overview'][0]['last_sample']['coordinates']['time']==.95
    assert result['overview'][1]['last_sample'] is None
    assert result['overview'][1]['error']['message']=='real index transport failure'


def test_tool_discovery_removes_old_budget_instructions_and_duplicate_names():
    existing = [('create_model', 'old one hour budget', {}), ('create_model', 'duplicate', {}), ('get_results', 'old', {})]
    result = tools.tool_definitions(existing)
    assert len([t for t in result if t[0] == 'create_model']) == 1
    assert 'one hour' not in str(result)
    assert tools.NAMES <= {t[0] for t in result}


def test_result_download_uses_manifest_names_and_hash_without_per_frame_http(setup, monkeypatch):
    root, client = setup
    validate(root)
    tools.invoke(root, 'submit_solver_job', {'title': '真实计算'})
    body = 'time,pressure\n0,10\n'.encode('utf8')
    artifact = dict(artifact_id='artifact-history', display_name='水压历史.csv', sha256=hashlib.sha256(body).hexdigest())
    monkeypatch.setattr(client, 'results', lambda job: dict(job_id=job, artifacts=[artifact], datasets=[]))
    monkeypatch.setattr(client, 'artifact', lambda _: pytest.fail('Metadata already in public manifest'), raising=False)
    def download(key, path, sha256):
        assert key == artifact['artifact_id'] and sha256 == artifact['sha256']
        path.write_bytes(body)
    monkeypatch.setattr(client, 'download_artifact', download, raising=False)
    result = tools.invoke(root, 'download_result', {'filename': '水压历史.csv'})
    assert result['ok']
    assert (root / 'results' / ('job-' + 'b' * 32) / 'artifact-history' / '水压历史.csv').read_bytes() == body


@pytest.fixture
def batch_results(setup, monkeypatch):
    root, client = setup
    validate(root)
    tools.invoke(root, 'submit_solver_job', {'title': '真实计算'})
    bodies = {'artifact-frame-one': b'complete native frame one', 'artifact-history': b'time,force\n0,2\n'}
    artifacts = [dict(artifact_id=key, display_name='geometry/frame.npz' if 'frame' in key else 'history.csv',
                      sha256=hashlib.sha256(body).hexdigest()) for key, body in bodies.items()]
    monkeypatch.setattr(client, 'results', lambda job: dict(job_id=job, revision='real-revision', artifacts=artifacts, datasets=[]))
    monkeypatch.setattr(client, 'artifact', lambda _: pytest.fail('Metadata already in public manifest'), raising=False)
    calls = []
    def download(key, path, sha256):
        calls.append(key)
        assert sha256 == hashlib.sha256(bodies[key]).hexdigest()
        path.write_bytes(bodies[key])
    monkeypatch.setattr(client, 'download_artifact', download, raising=False)
    return root, client, bodies, artifacts, calls


def test_batch_download_verifies_reuses_and_reports_real_local_assets(batch_results):
    root, _, bodies, _, calls = batch_results
    result = tools.invoke(root, 'download_solver_artifacts', {'artifact_ids': list(bodies) + [next(iter(bodies))]})
    assert result['complete'] and result['manifest_revision'] == 'real-revision'
    assert len(result['files']) == len(calls) == 2
    for item in result['files']:
        assert Path(item['path']).read_bytes() == bodies[item['artifact_id']]
        assert item['size_bytes'] == len(bodies[item['artifact_id']])
        assert not item['cached']
    again = tools.invoke(root, 'download_solver_artifacts', {'artifact_ids': list(bodies)})
    assert all(item['cached'] for item in again['files']) and len(calls) == 2
    assert json.loads(Path(again['receipt_path']).read_text(encoding='utf8'))['complete']


def test_batch_download_keeps_user_edits_and_creates_a_verified_copy(batch_results):
    root, _, bodies, _, _ = batch_results
    first = tools.invoke(root, 'download_solver_artifacts', {'artifact_ids': list(bodies)})
    edited = Path(first['files'][0]['path'])
    edited.write_bytes(b'user postprocessing edit')
    second = tools.invoke(root, 'download_solver_artifacts', {'artifact_ids': list(bodies)})
    assert edited.read_bytes() == b'user postprocessing edit'
    assert Path(second['files'][0]['path']) != edited
    assert Path(second['files'][0]['path']).read_bytes() == bodies[second['files'][0]['artifact_id']]


@pytest.mark.parametrize('ids', [[], ['unknown-asset'], ['artifact-history', 'unknown-asset'], [True]])
def test_batch_download_rejects_invalid_requests_before_any_download(batch_results, ids):
    root, _, _, _, calls = batch_results
    with pytest.raises(ValueError):
        tools.invoke(root, 'download_solver_artifacts', {'artifact_ids': ids})
    assert not calls


def test_partial_batch_failure_preserves_successful_files_and_a_source_receipt(batch_results, monkeypatch):
    root, client, bodies, _, _ = batch_results
    def download(key, path, sha256):
        if key == 'artifact-history': raise RuntimeError('Connection interrupted')
        path.write_bytes(bodies[key])
    monkeypatch.setattr(client, 'download_artifact', download)
    with pytest.raises(ValueError, match='已验证文件保留'):
        tools.invoke(root, 'download_solver_artifacts', {'artifact_ids': list(bodies)})
    receipts = list((root / '.particraft/result-downloads').glob('*.json'))
    record = json.loads(receipts[0].read_text(encoding='utf8'))
    assert not record['complete'] and 'Connection interrupted' in record['error']
    assert len(record['files']) == 1
    assert Path(record['files'][0]['path']).read_bytes() == bodies['artifact-frame-one']


def test_batch_download_does_not_accept_unverified_bytes(batch_results, monkeypatch):
    root, client, bodies, _, _ = batch_results
    monkeypatch.setattr(client, 'download_artifact', lambda _key, path, _sha: path.write_bytes(b'corrupt'))
    with pytest.raises(ValueError, match='字节摘要'):
        tools.invoke(root, 'download_solver_artifacts', {'artifact_ids': list(bodies)})
    record = json.loads(next((root / '.particraft/result-downloads').glob('*.json')).read_text(encoding='utf8'))
    assert not record['complete'] and not record['files']


@pytest.fixture
def failed_job_diagnostics(setup, monkeypatch):
    from tianix_solver_sdk.integration import SolverIntegrationError
    root, client = setup
    validate(root)
    tools.invoke(root, 'submit_solver_job', {'title': '未收敛作业'})
    job_id = 'job-' + 'b' * 32
    bodies = {'artifact-failure-log': b'actual diagnostic log\n',
              'artifact-failure-json': b'{"error":"NONCONVERGENCE"}\n'}
    artifacts = [dict(artifact_id=key, display_name='solver.log' if key.endswith('log') else 'failure.json',
                      sha256=hashlib.sha256(body).hexdigest(), size_bytes=len(body), role='failure_diagnostic')
                 for key, body in bodies.items()]
    job = dict(job_id=job_id, workspace_id=client.workspace_id, status='failed', diagnostic_artifacts=artifacts)
    calls = []
    def results(_):
        calls.append('results')
        raise SolverIntegrationError(409, dict(code='RESULT_NOT_READY', message='No complete result manifest has been committed.', retryable=False))
    def current_job(_):
        calls.append('job')
        return deepcopy(job)
    def download(key, path, expected):
        calls.append(('download', key))
        assert expected == hashlib.sha256(bodies[key]).hexdigest()
        path.write_bytes(bodies[key])
    monkeypatch.setattr(client, 'results', results)
    monkeypatch.setattr(client, 'job', current_job)
    monkeypatch.setattr(client, 'download_artifact', download, raising=False)
    return root, client, job, bodies, calls


def test_failed_job_keeps_result_not_ready_but_downloads_advertised_diagnostics(failed_job_diagnostics):
    from tianix_solver_sdk.integration import SolverIntegrationError
    root, _, job, bodies, calls = failed_job_diagnostics
    with pytest.raises(SolverIntegrationError) as error:
        tools.invoke(root, 'get_solver_results', {'full': True})
    assert error.value.code == 'RESULT_NOT_READY'
    result = tools.invoke(root, 'download_solver_artifacts', {'artifact_ids': list(bodies)})
    assert result['complete'] and result['source_kind'] == 'job_diagnostics'
    assert result['job_status'] == 'failed' and result['manifest_revision'] is None
    assert result['diagnostic_artifacts'] == job['diagnostic_artifacts']
    assert len(result['files']) == 2
    for item in result['files']:
        assert Path(item['path']).read_bytes() == bodies[item['artifact_id']]
        assert item['sha256'] == hashlib.sha256(bodies[item['artifact_id']]).hexdigest()
    assert calls.count('job') == 1
    receipt = json.loads(Path(result['receipt_path']).read_text(encoding='utf8'))
    assert receipt['job_status'] == 'failed' and receipt['source_kind'] == 'job_diagnostics'


def test_failed_diagnostic_download_reuses_cache_and_preserves_user_edits(failed_job_diagnostics):
    root, _, _, bodies, calls = failed_job_diagnostics
    first = tools.invoke(root, 'download_solver_artifacts', {'artifact_ids': list(bodies)})
    again = tools.invoke(root, 'download_solver_artifacts', {'artifact_ids': list(bodies)})
    assert all(item['cached'] for item in again['files'])
    assert len([call for call in calls if isinstance(call, tuple)]) == 2
    original = Path(first['files'][0]['path'])
    original.write_bytes(b'user analysis of the failure')
    third = tools.invoke(root, 'download_solver_artifacts', {'artifact_ids': list(bodies)})
    assert original.read_bytes() == b'user analysis of the failure'
    assert third['files'][0]['path'] != str(original)
    assert Path(third['files'][0]['path']).read_bytes() == bodies[first['files'][0]['artifact_id']]


@pytest.mark.parametrize('field,value', [('job_id', 'job-other'), ('workspace_id', 'workspace-other')])
def test_failed_diagnostic_download_rejects_other_job_or_workspace(failed_job_diagnostics, field, value):
    root, _, job, bodies, calls = failed_job_diagnostics
    job[field] = value
    with pytest.raises(ValueError):
        tools.invoke(root, 'download_solver_artifacts', {'artifact_ids': list(bodies)})
    assert not any(isinstance(call, tuple) for call in calls)


@pytest.mark.parametrize('digest', ['', 'f' * 63, 'G' * 64, None])
def test_failed_diagnostic_download_requires_valid_published_sha(failed_job_diagnostics, digest):
    root, _, job, bodies, calls = failed_job_diagnostics
    job['diagnostic_artifacts'][0]['sha256'] = digest
    with pytest.raises(ValueError):
        tools.invoke(root, 'download_solver_artifacts', {'artifact_ids': list(bodies)})
    assert not any(isinstance(call, tuple) for call in calls)


def test_failed_diagnostic_download_rejects_unknown_or_conflicting_refs_before_download(failed_job_diagnostics):
    root, _, job, bodies, calls = failed_job_diagnostics
    with pytest.raises(ValueError):
        tools.invoke(root, 'download_solver_artifacts', {'artifact_ids': [*bodies, 'artifact-unrelated']})
    job['diagnostic_artifacts'].append({**job['diagnostic_artifacts'][0], 'sha256': 'd' * 64})
    with pytest.raises(ValueError):
        tools.invoke(root, 'download_solver_artifacts', {'artifact_ids': list(bodies)})
    assert not any(isinstance(call, tuple) for call in calls)


@pytest.mark.parametrize('status,code', [(403, 'WORKSPACE_MISMATCH'), (502, 'SERVICE_UNAVAILABLE')])
def test_diagnostic_download_does_not_fallback_on_unrelated_errors(failed_job_diagnostics, monkeypatch, status, code):
    from tianix_solver_sdk.integration import SolverIntegrationError
    root, client, _, bodies, calls = failed_job_diagnostics
    def denied(_): raise SolverIntegrationError(status, dict(code=code, message='Real upstream refusal'))
    monkeypatch.setattr(client, 'results', denied)
    with pytest.raises(SolverIntegrationError) as error:
        tools.invoke(root, 'download_solver_artifacts', {'artifact_ids': list(bodies)})
    assert error.value.code == code and calls == []


def test_mixed_result_and_job_diagnostics_keep_manifest_revision(failed_job_diagnostics, monkeypatch):
    root, client, _, bodies, calls = failed_job_diagnostics
    ref = dict(artifact_id='artifact-result-history', display_name='history.csv', sha256=hashlib.sha256(b'time,force\n').hexdigest())
    bodies[ref['artifact_id']] = b'time,force\n'
    monkeypatch.setattr(client, 'results', lambda job: dict(job_id=job, revision='real-original-revision', artifacts=[ref], datasets=[]))
    result = tools.invoke(root, 'download_solver_artifacts', {'artifact_ids': [ref['artifact_id'], 'artifact-failure-log']})
    assert result['complete'] and len(result['files']) == 2
    assert result['source_kind'] == 'result_manifest_and_job_diagnostics'
    assert result['manifest_revision'] == 'real-original-revision' and result['job_status'] == 'failed'


def test_failed_diagnostic_partial_download_and_bad_bytes_remain_incomplete(failed_job_diagnostics, monkeypatch):
    root, client, _, bodies, _ = failed_job_diagnostics
    def partial(key, path, _):
        if key.endswith('json'): raise OSError('Diagnostic connection interrupted')
        path.write_bytes(bodies[key])
    monkeypatch.setattr(client, 'download_artifact', partial)
    with pytest.raises(ValueError, match='已验证文件保留'):
        tools.invoke(root, 'download_solver_artifacts', {'artifact_ids': list(bodies)})
    record = json.loads(next((root / '.particraft/result-downloads').glob('*.json')).read_text(encoding='utf8'))
    assert record['source_kind'] == 'job_diagnostics' and not record['complete'] and len(record['files']) == 1
    monkeypatch.setattr(client, 'download_artifact', lambda _, path, __: path.write_bytes(b'wrong bytes'))
    with pytest.raises(ValueError, match='字节摘要'):
        tools.invoke(root, 'download_solver_artifacts', {'artifact_ids': ['artifact-failure-json']})


def _numeric_material_contract(client):
    """Offline public-client double: the E JSON contract accepts numbers only."""
    validate_request = client.validate

    def validate_number(body):
        value = body['document']['parameters']['material']['E']
        client.valid = isinstance(value, (int, float)) and not isinstance(value, bool)
        response = validate_request(body)
        if client.valid:
            response['validation_id'] = 'numeric-validation-' + str(len(client.requests))
        if not client.valid:
            response['issues'] = [dict(code='INPUT_SCHEMA_INVALID',
                pointer='/document/parameters/material/E', message='E must be a JSON number')]
        return response

    client.validate = validate_number


def test_create_model_scientific_number_survives_saved_read_edit_and_revalidation(setup):
    root, client = setup
    _numeric_material_contract(client)
    assumptions = ['Original business assumption retained.']
    result = tools.invoke(root, 'create_model', dict(
        input_yaml='material:\n  E: 3.0e6\nfuture_native:\n  samples: [3e-2, -4E2]\n',
        title='Current original model', assumptions=assumptions))
    assert result['ok'] is True
    envelope = json.loads(Path(result['input_path']).read_text('utf8'))
    parameters = envelope['document']['parameters']
    assert parameters == dict(material=dict(E=3000000.0), future_native=dict(samples=[0.03, -400.0]))
    assert envelope['document']['assumptions'] == assumptions
    # Reading/editing uses the existing JSON parameters API, not an invented YAML update tool.
    parameters['future_native']['user_edit'] = 'preserved'
    updated = tools.invoke(root, 'validate_solver_input', dict(parameters=parameters, assumptions=assumptions))
    assert updated['ok'] is True
    assert client.requests[-1]['document']['parameters'] == parameters
    assert isinstance(client.requests[-1]['document']['parameters']['material']['E'], float)


def test_explicit_filename_keeps_exact_editable_yaml_and_authoritative_json_separate(setup):
    root, client = setup
    source = '\ufeff# 中文原始资料，不重写注释或换行\r\nmaterial: {E: 3.0e6}\r\nfuture_native: {keep: [one, 2]}\r\n'
    result = tools.invoke(root, 'create_model', dict(input_yaml=source, filename='A07-完整 80ms-未提交.yaml',
        assumptions=['原假设']))
    editable = Path(result['source_input_path'])
    assert editable == root / 'inputs' / 'A07-完整 80ms-未提交.yaml'
    assert editable.read_bytes() == source.encode('utf8')
    assert result['source_input_sha256'] == hashlib.sha256(source.encode('utf8')).hexdigest()
    assert result['source_input_version'] == 1 and not result['source_input_reused']
    envelope = Path(result['input_path'])
    assert envelope.suffix == '.json' and envelope.name.startswith('solver-input-')
    assert envelope != editable and json.loads(envelope.read_bytes()) == client.requests[-1]
    assert client.requests[-1]['document']['parameters'] == dict(material=dict(E=3000000.), future_native=dict(keep=['one', 2]))
    assert client.requests[-1]['document']['assumptions'] == ['原假设']
    state = tools._load(root)
    assert state['input_path'] == state['validations'][result['validation_id']]['input_path'] == str(envelope)
    assert not (root / '.mpm-studio/workflow.json').exists()


def test_named_source_conflicts_keep_old_bytes_and_reuse_matching_versions(setup):
    root, client = setup
    original_validate = client.validate
    def validate_distinct_input(body):
        result = original_validate(body)
        return {**result, 'validation_id': 'validation-' + hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:24]}
    client.validate = validate_distinct_input
    folder = root / 'inputs'
    folder.mkdir()
    original = folder / '工程 输入.yaml'
    original.write_bytes(b'# original asset\nsolver: {dt: .1}\n')
    source = '# next editable version\nsolver: {dt: .002}\n'
    second = tools.invoke(root, 'create_model', dict(input_yaml=source, filename=original.name))
    repeated = tools.invoke(root, 'create_model', dict(input_yaml=source, filename=original.name))
    third_source = 'solver: {dt: .003}\n'
    third = tools.invoke(root, 'create_model', dict(input_yaml=third_source, filename=original.name))
    assert original.read_bytes() == b'# original asset\nsolver: {dt: .1}\n'
    assert Path(second['source_input_path']) == folder / '工程 输入-2.yaml'
    assert Path(second['source_input_path']).read_bytes() == source.encode('utf8')
    assert repeated['source_input_path'] == second['source_input_path'] and repeated['source_input_reused']
    assert second['source_input_version'] == repeated['source_input_version'] == 2
    assert Path(third['source_input_path']) == folder / '工程 输入-3.yaml'
    assert Path(third['source_input_path']).read_bytes() == third_source.encode('utf8')
    assert third['source_input_version'] == 3
    assert len({value['input_path'] for value in (second, repeated, third)}) == 3


@pytest.mark.parametrize('filename', ['../escape.yaml', '..\\escape.yaml', '/outside.yaml', 'C:\\outside.yaml',
                                     '../apps/studio/runtime/native_results_view.py', 'apps/studio/core.py',
                                     'model.yaml:stream', 'NUL.yaml', 'CON', 'bad.yaml ', 'bad.yaml.',
                                     '.', '..', ''])
def test_named_source_rejects_paths_and_does_not_leave_previous_validation_current(setup, filename):
    root, client = setup
    validate(root)
    requests_before = len(client.requests)
    inputs_before = {path.name:path.read_bytes() for path in (root / 'inputs').iterdir()}
    with pytest.raises(ValueError, match='单个文件名'):
        tools.invoke(root, 'create_model', dict(input_yaml='solver: {dt: .002}', filename=filename))
    assert len(client.requests) == requests_before
    assert 'validation_id' not in tools._load(root)
    assert {path.name:path.read_bytes() for path in (root / 'inputs').iterdir()} == inputs_before


def test_create_model_without_filename_keeps_existing_json_only_behavior(setup):
    root, _ = setup
    result = tools.invoke(root, 'create_model', dict(input_yaml='solver: {dt: .001}'))
    assert not any(key.startswith('source_input_') for key in result)
    assert [path.suffix for path in (root / 'inputs').iterdir()] == ['.json']


def test_named_source_preserves_solver_rejection_and_unknown_schema_fields(setup):
    root, client = setup
    _numeric_material_contract(client)
    source = 'material: {E: "3e6"}\nfuture_native: {solver_decides_this: true}\n'
    result = tools.invoke(root, 'create_model', dict(input_yaml=source, filename='待修正输入.yml'))
    assert result['ok'] is False and result['issues'][0]['code'] == 'INPUT_SCHEMA_INVALID'
    assert Path(result['source_input_path']).read_bytes() == source.encode('utf8')
    assert json.loads(Path(result['input_path']).read_bytes()) == client.requests[-1]
    assert client.requests[-1]['document']['parameters'] == dict(material=dict(E='3e6'), future_native=dict(solver_decides_this=True))
    assert 'validation_id' not in tools._load(root)


def test_run_simulation_alias_returns_named_source_without_changing_the_envelope(setup):
    root, client = setup
    source = '# Same public filename parameter on the submit alias.\nsolver: {total_time: 2.0}\n'
    result = tools.invoke(root, 'run_simulation', dict(input_yaml=source, filename='模型来源.yaml', title='Mock-only job'))
    assert Path(result['source_input_path']).read_bytes() == source.encode('utf8')
    envelope = json.loads(Path(tools._load(root)['input_path']).read_bytes())
    assert envelope['document']['parameters'] == dict(solver=dict(total_time=2.0))
    assert len([request for request in client.requests if 'protocol_version' in request]) == 1


@pytest.mark.parametrize('literal', ['"3.0e6"', "'3e6'", '!!str 3e6'])
def test_quoted_numeric_text_reaches_number_contract_unchanged_and_is_rejected(setup, literal):
    root, client = setup
    _numeric_material_contract(client)
    accepted = tools.invoke(root, 'validate_solver_input', dict(parameters=dict(material=dict(E=3000000))))
    assert accepted['ok'] is True
    rejected = tools.invoke(root, 'create_model', dict(input_yaml='material:\n  E: ' + literal + '\n'))
    assert rejected['ok'] is False
    assert isinstance(client.requests[-1]['document']['parameters']['material']['E'], str)
    assert rejected['issues'][0]['code'] == 'INPUT_SCHEMA_INVALID'
    assert 'validation_id' not in tools._load(root)


def test_studio_public_create_model_dispatch_uses_numeric_native_input(setup, monkeypatch):
    from tianix_solver_mcp import studio_mcp
    root, client = setup
    _numeric_material_contract(client)
    adapter = studio_mcp.StudioAdapter.__new__(studio_mcp.StudioAdapter)
    state = dict(mode='automatic', intentRevision=1, solver=dict(adapter='mpm'))

    def workflow(route='/read', **body):
        return dict(lease='test-lease') if route == '/acquire' else state

    adapter.workflow = workflow
    monkeypatch.setattr(studio_mcp.shared, '_project_root', lambda: root)
    from tianix_solver_mcp import engineering
    source = root / 'model.FCStd'
    source.write_bytes(b'fixture-native-model')
    publication = dict(documents=[dict(name='Test', path=str(source), saved_current=True,
        sha256=engineering._file_hash(source), units='mm',
        features=[dict(name='Block', shape_fingerprint='shape-1', placement=[0, 0, 0])])])
    from tianix_solver_sdk.workspace import atomic_json
    atomic_json(root / '.particraft/geometry/providers/native/document.json', publication)
    monkeypatch.setattr(studio_mcp.native_geometry, 'task_result', lambda root: dict(document=publication))
    result = adapter.invoke('create_model', dict(input_yaml='material: {E: 3.0e6}'))
    assert result['ok'] is True
    assert client.requests[-1]['document']['parameters']['material']['E'] == 3000000.0


def test_structured_parameters_are_not_string_coerced(setup):
    root, client = setup
    _numeric_material_contract(client)
    rejected = tools.invoke(root, 'validate_solver_input', dict(parameters=dict(material=dict(E='3.0e6'))))
    assert rejected['ok'] is False
    assert client.requests[-1]['document']['parameters']['material']['E'] == '3.0e6'


@pytest.mark.parametrize('input_yaml', ['', '[1, 2]', 'material: ['])
def test_bad_native_yaml_does_not_reuse_previous_validation_or_reach_client(setup, input_yaml):
    root, client = setup
    validate(root)
    before = len(client.requests)
    with pytest.raises(Exception):
        tools.invoke(root, 'create_model', dict(input_yaml=input_yaml))
    assert len(client.requests) == before
    assert 'validation_id' not in tools._load(root)


def _stable_job_ids_for_keys(client):
    submit = client.submit

    def accepted(validation_id, key, title=None):
        response = submit(validation_id, key, title)
        return {**response, 'job_id': 'job-' + hashlib.sha256((validation_id + ':' + key).encode()).hexdigest()[:32]}

    client.submit = accepted


def test_explicit_new_key_and_old_key_recovery_preserve_unknown_attempt(setup):
    root, client = setup
    validate(root)
    _stable_job_ids_for_keys(client)
    client.failure = TimeoutError('uncertain response')
    with pytest.raises(TimeoutError):
        tools.invoke(root, 'submit_solver_job', dict(idempotency_key='old-intent', title='Original attempt'))
    client.failure = None
    new = tools.invoke(root, 'submit_solver_job', dict(idempotency_key='new-intent', title='Authorized rerun'))
    snapshot = (root / '.particraft/engineering/submissions/validation-one.json').read_bytes()
    state = tools._load(root)
    attempts = state['submissions']['validation-one']['attempts']
    assert set(attempts) == {'old-intent', 'new-intent'}
    assert attempts['old-intent']['job_ids'] == []
    assert attempts['old-intent']['requests'][0]['outcome'] == 'unknown'
    assert attempts['new-intent']['job_ids'] == [new['job_id']]
    old = tools.invoke(root, 'submit_solver_job', dict(idempotency_key='old-intent', title='Recover original attempt'))
    client.job = Mock(return_value=dict(job_id=old['job_id'], status='running'))
    requests_before = deepcopy(client.requests)
    repeated = tools.invoke(root, 'submit_solver_job', dict(title='Recover original attempt'))
    client.job.assert_called_once_with(old['job_id'])
    assert client.requests == requests_before
    assert old['status'] == 'queued' and repeated['status'] == repeated['job']['status'] == 'running'
    assert '本次回执记录的状态为 running' in repeated['summary'] and '提交时' not in repeated['summary']
    assert repeated['job_link'] == old['job_link']
    assert repeated['job_id'] == old['job_id'] != new['job_id']
    state = tools._load(root)
    assert set(state['jobs']) == {old['job_id'], new['job_id']}
    assert state['submissions']['validation-one']['idempotency_key'] == 'old-intent'
    assert state['submissions']['validation-one']['attempts']['old-intent']['requests'][0]['outcome'] == 'unknown'
    assert [x['outcome'] for x in state['submissions']['validation-one']['attempts']['old-intent']['requests']] == ['unknown', 'accepted', 'accepted']
    assert (root / '.particraft/engineering/submissions/validation-one.json').read_bytes() == snapshot
    assert len([x for x in client.requests if 'document' in x]) == 1


def test_public_conflict_is_preserved_and_does_not_remove_other_key_history(setup):
    from tianix_solver_sdk.integration import SolverIntegrationError
    root, client = setup
    validate(root)
    old = tools.invoke(root, 'submit_solver_job', dict(idempotency_key='accepted', title='Original'))
    payload = dict(code='IDEMPOTENCY_CONFLICT', message='Already bound upstream', retryable=False,
                   details=dict(validation_id='different-validation'))
    error = SolverIntegrationError(409, payload)
    client.failure = error
    with pytest.raises(SolverIntegrationError) as caught:
        tools.invoke(root, 'submit_solver_job', dict(idempotency_key='rejected', title='Explicit intent'))
    assert caught.value is error
    assert caught.value.payload == payload and caught.value.details == payload['details']
    state = tools._load(root)
    assert state['job_id'] == old['job_id']
    assert state['submissions']['validation-one']['attempts']['accepted']['job_ids'] == [old['job_id']]
    request = state['submissions']['validation-one']['attempts']['rejected']['requests'][-1]
    assert {key: request[key] for key in ['outcome','http_status','code','retryable']} == dict(
        outcome='error', http_status=409, code='IDEMPOTENCY_CONFLICT', retryable=False)
    assert client.requests[-1]['key'] == 'rejected'


def test_legacy_single_key_and_job_ledgers_migrate_without_losing_unknown_key(setup):
    root, client = setup
    validate(root)
    state = tools._load(root)
    state['submissions'] = {'validation-one': dict(idempotency_key='legacy-unknown', title='Before disconnect')}
    state['jobs'] = {'job-historical': dict(validation_id='validation-one', idempotency_key='legacy-known',
        title='Prior known job', status='cancelled', engineering_snapshot_sha256='preserved')}
    tools._save(root, state)
    tools.invoke(root, 'submit_solver_job', dict(idempotency_key='new-explicit', title='Authorized new request'))
    state = tools._load(root)
    attempts = state['submissions']['validation-one']['attempts']
    assert set(attempts) == {'legacy-unknown','legacy-known','new-explicit'}
    assert attempts['legacy-unknown'] == dict(title='Before disconnect', job_ids=[])
    assert attempts['legacy-known']['job_ids'] == ['job-historical']
    assert state['jobs']['job-historical']['engineering_snapshot_sha256'] == 'preserved'
    assert attempts['new-explicit']['requests'][0]['outcome'] == 'accepted'


def test_legacy_default_key_is_reused_without_explicit_override(setup):
    root, client = setup
    validate(root)
    state = tools._load(root)
    state['submissions'] = {'validation-one': dict(idempotency_key='saved-before-http', title='Original')}
    tools._save(root, state)
    tools.invoke(root, 'submit_solver_job', dict(title='Original'))
    assert client.requests[-1]['key'] == 'saved-before-http'
    assert tools._load(root)['submissions']['validation-one']['attempts']['saved-before-http']['job_ids']


def test_legacy_current_job_key_recovers_when_submission_pointer_is_absent(setup):
    root, client = setup
    validate(root)
    state = tools._load(root)
    state['job_id'] = 'job-legacy-current'
    state['jobs'] = {'job-legacy-current': dict(validation_id='validation-one', idempotency_key='known-current-key',
        title='Existing actual job', status='cancelled')}
    state.pop('submissions', None)
    tools._save(root, state)
    tools.invoke(root, 'submit_solver_job', dict(title='Recover existing request'))
    assert client.requests[-1]['key'] == 'known-current-key'
    attempt = tools._load(root)['submissions']['validation-one']['attempts']['known-current-key']
    assert 'job-legacy-current' in attempt['job_ids']


def test_time_step_is_owned_by_the_solver_cfl_not_the_agent(setup):
    root, client = setup
    result = tools.invoke(root, 'validate_solver_input', dict(
        parameters={'solver': {'dt': .005, 'cfl': 2.0, 'total_time': 120.0}}, title='程序时间步'))
    envelope = json.loads(Path(tools._load(root)['input_path']).read_bytes())
    assert envelope['document']['parameters'] == {'solver': {'total_time': 120.0}}
    assert result['time_step']['owner'] == 'solver_cfl'
    assert result['time_step']['ignored_request'] == {'dt': .005, 'cfl': 2.0}


def test_throughput_defaults_fill_only_unset_values_of_a_complete_case(setup):
    root, client = setup
    grid = {'nx': 2, 'ny': 2, 'nz': 2, 'Lx': 1, 'Ly': 1, 'Lz': 1, 'origin': [0, 0, 0]}
    result = tools.invoke(root, 'validate_solver_input', dict(
        parameters={'grid': grid, 'output': {'history_stride': 1}, 'solver': {'total_time': 1.0}}, title='吞吐默认值'))
    envelope = json.loads(Path(tools._load(root)['input_path']).read_bytes())
    parameters = envelope['document']['parameters']
    assert parameters['output']['history_stride'] == 1  # explicit value kept
    assert parameters['pressure'] == {'convergence_check_interval': 5}
    assert result['performance_defaults']['pressure.convergence_check_interval'] == 5
    assert 'output.history_stride' not in result['performance_defaults']
