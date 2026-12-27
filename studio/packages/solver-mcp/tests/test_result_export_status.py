import json
from pathlib import Path
from types import SimpleNamespace
import pytest
from tianix_solver_mcp import native_results as results


@pytest.fixture
def export_task(tmp_path, monkeypatch):
    base = tmp_path / 'native'
    task = dict(backend='native', job_id='job-abcd', manifest_revision='a' * 64,
                runtime_id='runtime-one', pid=123, path=str(tmp_path / 'reports/video.mp4'),
                file='reports/video.mp4', format='mp4', speed=1, resolution='480')
    results.register_export(tmp_path, 'owned', **task)
    base.joinpath('command-results').mkdir(parents=True)
    monkeypatch.setattr(results.native_geometry, 'provider_paths', lambda *_: base)
    monkeypatch.setattr(results, 'view_state', lambda *_: None)
    receipt = dict(action='export_results', request_id='owned', directory=str(tmp_path.resolve()),
                   **{key: task[key] for key in ('job_id', 'manifest_revision', 'runtime_id', 'pid')})
    def write(**updates):
        value = dict(receipt, **updates)
        (base / 'command-results/owned.json').write_text(json.dumps(value), encoding='utf8')
    return tmp_path, base, task, write


@pytest.mark.parametrize('status', ['exported', 'failed', 'cancelled', 'interrupted'])
def test_all_real_terminals_survive_reconnect_without_active_view(export_task, status):
    root, _, _, write = export_task
    write(status=status, finished=True, ok=status == 'exported', validation=dict(full_decode=status == 'exported'))
    value = results.export_status(root, 'owned', 30)
    assert value['status'] == status and value['finished']
    assert value['ok'] == (status == 'exported')
    assert value['manifest_revision'] == 'a' * 64 and value['job_id'] == 'job-abcd'
    assert value['validation']['full_decode'] == (status == 'exported')
    assert 'exported' in value['terminal_statuses']


def test_timeout_is_retryable_query_and_preserves_request_identity(export_task, monkeypatch):
    root, _, _, write = export_task
    write(status='pending', finished=False, ok=True)
    clock = [0.]
    monkeypatch.setattr(results, 'time', SimpleNamespace(monotonic=lambda: clock[0], sleep=lambda duration: clock.__setitem__(0, clock[0] + duration)))
    pending = results.export_status(root, 'owned', .2)
    assert pending['timed_out'] and not pending['finished']
    write(status='exported', finished=True, ok=True)
    final = results.export_status(root, 'owned')
    assert final['finished'] and final['request_id'] == pending['request_id']


def test_wrong_conversation_revision_and_dead_process_are_not_success(export_task, monkeypatch):
    root, base, _, write = export_task
    write(status='exported', finished=True, manifest_revision='b' * 64)
    with pytest.raises(ValueError, match='身份不一致'):
        results.export_status(root, 'owned')
    write(status='pending', finished=False)
    (base / 'engine.json').write_text(json.dumps(dict(runtime_id='new-runtime', pid=456)), encoding='utf8')
    assert results.export_status(root, 'owned')['status'] == 'interrupted'
    assert results.export_status(root, 'missing')['status'] == 'unknown_request'
    with pytest.raises(ValueError):
        results.export_status(root, '../outside')


def test_live_progress_is_bound_to_output_and_workflow_export_uses_its_own_revision(export_task, monkeypatch):
    root, _, task, write = export_task
    write(status='pending', finished=False)
    monkeypatch.setattr(results, 'view_state', lambda _: dict(runtime_id='runtime-one', export=dict(path=task['path'], stage='verifying', completed_frames=5)))
    assert results.export_status(root, 'owned')['progress']['stage'] == 'verifying'
    results.register_export(root, 'workflow-7', backend='workflow', revision=7, job_id='run-abcd')
    state = dict(resultExport=dict(revision=7), resultExportReceipt=dict(revision=7, status='exported'))
    assert results.export_status(root, 'workflow-7', workflow=lambda: state)['status'] == 'exported'
    state['resultExportReceipt']['revision'] = 8
    state['resultExport']['revision'] = 8
    assert results.export_status(root, 'workflow-7', workflow=lambda: state)['status'] == 'interrupted'


@pytest.mark.parametrize('wait', [-1, 31, True, float('nan'), float('inf')])
def test_invalid_wait_does_not_read_or_dispatch(export_task, wait):
    with pytest.raises(ValueError):
        results.export_status(export_task[0], 'owned', wait)
