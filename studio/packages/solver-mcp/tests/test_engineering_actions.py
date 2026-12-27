"""Navigation/state contracts; no native process, solver, CAD or example runs."""
import json
from types import SimpleNamespace

import pytest

from tianix_solver_mcp import engineering, engineering_actions as actions, integration_tools, native_geometry, native_results


JOB = 'job-' + 'c' * 32
REQUEST = 'a' * 32
SOLVER = dict(id='mpm.partitioned.solid-water', version='2.0.0')


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


@pytest.fixture
def registered(tmp_path, monkeypatch):
    state = dict(workspace_id='workspace-owned', solver=SOLVER,
                 jobs={JOB: dict(title='纯水体溃坝计算', status='running', status_checked_at=10)})
    integration_tools._save(tmp_path, state)
    calls = []

    def job(job_id):
        calls.append(('job', job_id))
        return dict(job_id=job_id, status='succeeded')

    def results(job_id):
        calls.append(('results', job_id))
        return dict(job_id=job_id, revision='f' * 64, datasets=[dict(id='water', fields=[])])

    client = SimpleNamespace(job=job, results=results, workspace_id='workspace-owned')
    monkeypatch.setattr(integration_tools, '_client', lambda root: (client, integration_tools._load(root)))
    monkeypatch.setattr(engineering, 'reconcile', lambda *_, **__: dict(nodes=[
        dict(id='result-node', kind='result', action=dict(type='show_result', job_id=JOB))]))
    return tmp_path, state, client, calls


def test_terminal_success_still_fetches_missing_manifest_without_mutating_registry(registered):
    root, state, _, calls = registered
    state['jobs'][JOB]['status'] = 'succeeded'
    integration_tools._save(root, state)
    original = (root / '.solver-integration/state.json').read_bytes()
    response = actions.refresh(root)
    assert response['ok']
    assert read(root / 'results' / JOB / 'result-manifest.json')['job_id'] == JOB
    assert calls.count(('results', JOB)) == 1
    assert (root / '.solver-integration/state.json').read_bytes() == original


def test_failed_manifest_fetch_retries_even_after_succeeded_status_receipt(registered):
    root, _, client, calls = registered
    original = client.results
    attempts = [0]

    def results(job_id):
        attempts[0] += 1
        if attempts[0] == 1:
            raise ConnectionError('真实清单下载中断')
        return original(job_id)

    client.results = results
    first = actions.refresh(root)
    assert not first['ok'] and first['pending_count'] > 0
    assert not (root / 'results' / JOB / 'result-manifest.json').exists()
    second = actions.refresh(root)
    assert second['ok']
    assert attempts == [2]
    assert read(root / 'results' / JOB / 'result-manifest.json')['job_id'] == JOB


@pytest.mark.parametrize('alteration', ['foreign_inner_job', 'wrong_solver', 'stale_time', 'different_status'])
def test_invalid_previous_terminal_overlay_never_prevents_authoritative_refresh(registered, alteration):
    root, _, _, calls = registered
    previous = dict(job_id=JOB, status='succeeded', job=dict(job_id=JOB, status='succeeded'), solver=SOLVER, checked_at=11)
    if alteration == 'foreign_inner_job':
        previous['job'] = dict(job_id='job-foreign', status='succeeded')
    elif alteration == 'wrong_solver':
        previous['solver'] = dict(id='other-solver')
    elif alteration == 'stale_time':
        previous['checked_at'] = 9
    else:
        previous['job']['status'] = 'running'
    native_geometry.atomic_json(root / '.particraft/engineering/job-status' / (JOB + '.json'), previous)
    response = actions.refresh(root)
    assert response['ok']
    assert ('job', JOB) in calls
    receipt = read(root / '.particraft/engineering/job-status' / (JOB + '.json'))
    assert receipt['job']['job_id'] == JOB and receipt['solver'] == SOLVER


@pytest.fixture
def navigation(registered, monkeypatch):
    root, state, client, calls = registered
    base = native_geometry.provider_paths(root, 'native')
    engine = dict(pid=12345, runtime_id='runtime-owned', provider='native', status='ready', active_directory=str(root))
    native_geometry.atomic_json(base / 'engine.json', engine)
    native_geometry.atomic_json(base / 'engineering-navigation.json', dict(request_id=REQUEST, directory=str(root), **engine))
    request = dict(schema='particraft-engineering-request/v1', request_id=REQUEST, node_id='result-node',
                   directory=str(root), runtime_id=engine['runtime_id'], pid=engine['pid'],
                   action=dict(type='show_result', job_id=JOB))
    native_geometry.atomic_json(base / 'engineering-requests' / (REQUEST + '.json'), request)
    monkeypatch.setattr(native_geometry, 'engine_process_alive', lambda _: True)
    prepared = []

    def prepare(*args):
        prepared.append(args)
        return root / '.particraft/results/catalog.json', dict(job_id=JOB), {}

    monkeypatch.setattr(native_results, 'prepare', prepare)
    clock = [0.]
    monkeypatch.setattr(actions.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(actions.time, 'sleep', lambda interval: clock.__setitem__(0, clock[0] + max(.1, interval)))
    return root, base, request, prepared


def test_delayed_native_receipt_remains_pending_and_same_request_never_prepares_twice(navigation):
    root, base, _, prepared = navigation
    response = actions.invoke(root, dict(request_id=REQUEST))
    assert response.get('pending') is True
    assert response.get('finished') is False
    assert response['status'] in ('pending', 'running')
    assert len(prepared) == 1
    # A late real native receipt completes the same immutable navigation; no
    # second API preparation, solver submission or new command is needed.
    native_geometry.atomic_json(base / 'command-results' / (REQUEST + '.json'),
                                dict(ok=True, request_id=REQUEST, sample_id='actual-last-sample', job_id=JOB))
    completed = actions.invoke(root, dict(request_id=REQUEST))
    assert completed['ok'] and completed['finished']
    assert not completed.get('pending')
    assert completed['sample_id'] == 'actual-last-sample'
    assert len(prepared) == 1


def test_superseded_navigation_does_not_prepare_or_enqueue_a_result(navigation):
    root, base, _, prepared = navigation
    native_geometry.atomic_json(base / 'engineering-navigation.json', dict(request_id='b' * 32))
    response = actions.invoke(root, dict(request_id=REQUEST))
    assert not response['ok'] and response['finished']
    assert '其他视图' in response['error'] or '较早' in response['error']
    assert not prepared
    assert not (base / 'commands' / (REQUEST + '.json')).exists()


def test_legacy_sampling_upgrade_preserves_authorized_frame_field_and_omits_budget(navigation, monkeypatch):
    root, base, request, prepared = navigation
    legacy = root / '.particraft/results/legacy-catalog.json'
    native_geometry.atomic_json(legacy, dict(job_id=JOB, manifest_revision='d' * 64,
        dataset=dict(id='water', fields=[dict(id='water.pressure')]), samples=[dict(id='real-last-frame')]))
    request['restore_result'] = dict(catalog_path=str(legacy), sample_id='real-last-frame', field_id='water.pressure', component='magnitude')
    native_geometry.atomic_json(base / 'engineering-requests' / (REQUEST + '.json'), request)
    def full_prepare(*args):
        prepared.append(args)
        return root / '.particraft/results/new-full-v1/catalog.json', dict(job_id=JOB, manifest_revision='d' * 64), {}
    monkeypatch.setattr(native_results, 'prepare', full_prepare)
    result = actions.invoke(root, dict(request_id=REQUEST))
    assert result['pending'] and len(prepared) == 1
    assert prepared[0][1] == dict(dataset_id='water', sample_id='real-last-frame', field_id='water.pressure', component='magnitude')
    assert legacy.is_file() and read(legacy)['manifest_revision'] == 'd' * 64


def test_reused_pid_cannot_prepare_or_enqueue_result_navigation(navigation, monkeypatch):
    root, base, _, prepared = navigation
    monkeypatch.setattr(native_geometry, 'process_alive', lambda _: True)
    monkeypatch.setattr(native_geometry, 'engine_process_alive', lambda _: False)
    response = actions.invoke(root, dict(request_id=REQUEST))
    assert response['ok'] is False and response['finished'] is True
    assert not prepared
    assert not (base / 'commands' / (REQUEST + '.json')).exists()


def test_engineering_lock_failure_does_not_relabel_or_fail_real_geometry_status(tmp_path, monkeypatch):
    def unavailable(*_, **__):
        raise RuntimeError('工程状态正在更新')
    monkeypatch.setattr(engineering, 'reconcile', unavailable)
    result = native_geometry.task_result(tmp_path)
    assert result['ok']
    assert result['task'] is None
    assert result['engineering']['ok'] is False
    assert '正在更新' in result['engineering']['error']
