import json
from pathlib import Path
import time
from types import SimpleNamespace

import pytest

from particraft_preprocessing import task_cancellation
from tianix_solver_mcp import native_geometry as native, project_python, project_task_control


def cad(root, suffix, created, status='running'):
    identity = 'cad-' + suffix * 32
    file = native.provider_paths(root) / 'tasks' / (identity + '.json')
    native.atomic_json(file, dict(task_id=identity, created_at=created, status=status))
    return identity, file


def test_turn_cancels_only_tasks_accepted_inside_that_turn_and_preserves_saved_files(tmp_path):
    old, old_file = cad(tmp_path, 'a', 90)
    current, current_file = cad(tmp_path, 'b', 150)
    later, later_file = cad(tmp_path, 'c', 210)
    terminal, terminal_file = cad(tmp_path, 'd', 160, 'completed')
    asset = tmp_path / 'saved-user-asset.bin'
    asset.write_bytes(b'existing saved asset')
    result = project_task_control.cancel(tmp_path, dict(mode='turn', since=100, through=200))
    assert result['ok'] and [task['task_id'] for task in result['requested']] == [current]
    for identity, file in ((old, old_file), (current, current_file), (later, later_file), (terminal, terminal_file)):
        assert (file.parent.parent / 'cancel' / file.name).is_file() == (identity == current)
        assert json.loads(file.read_text())['status'] == ('completed' if identity == terminal else 'running')
    assert asset.read_bytes() == b'existing saved asset'
    assert task_cancellation.matches(tmp_path, 150)
    assert not task_cancellation.matches(tmp_path, 90) and not task_cancellation.matches(tmp_path, 210)


def test_explicit_cancel_uses_real_python_token_protocol_and_does_not_claim_stopped(tmp_path):
    identity = 'python-' + 'a' * 32
    directory = tmp_path / '.particraft/python/tasks' / identity
    native.atomic_json(directory / 'task.json', dict(task_id=identity, status='queued', _token='own-token',
        log_path=str(directory / 'stdout.log')))
    result = project_task_control.cancel(tmp_path, dict(mode='tasks', task_ids=[identity]))
    assert result['ok'] and result['requested'][0]['status'] == 'cancel_requested'
    assert native.read_json(directory / 'cancel.json')['token'] == 'own-token'
    assert native.read_json(directory / 'task.json')['status'] == 'queued'


def test_cancelled_preparation_does_not_spawn_a_python_worker(tmp_path, monkeypatch):
    now = time.time()
    task_cancellation.record(tmp_path, now-1, now+10)
    monkeypatch.setattr(project_python.subprocess, 'Popen', lambda *_a, **_k: pytest.fail('Cancelled dispatch must not spawn'))
    result = project_python.run_task(tmp_path, dict(source="print('should not run')", wait_seconds=0))
    assert result['task']['status'] == 'cancelled' and result['task']['cancel_requested']


def test_late_python_child_checks_cancel_interval_before_running_user_code(tmp_path):
    identity = 'python-' + 'b' * 32
    directory = tmp_path / '.particraft/python/tasks' / identity
    native.atomic_json(directory / 'task.json', dict(task_id=identity, _token='own',
        working_directory=str(tmp_path), created_at=150))
    task_cancellation.record(tmp_path, 100, 200)
    assert project_python._execute(directory, 'own') == 130
    assert native.read_json(directory / 'cancel.json')['token'] == 'own'


def test_cancel_intervals_remain_project_local_and_keep_older_delayed_dispatches(tmp_path):
    task_cancellation.record(tmp_path, 100, 200)
    task_cancellation.record(tmp_path, 300, 400)
    folder = tmp_path / '.particraft/task-cancellations'
    (folder / 'broken.json').write_text('{unfinished', encoding='utf-8')
    (folder / 'unrelated.json').write_text('null', encoding='utf-8')
    assert task_cancellation.matches(tmp_path, 150)
    assert task_cancellation.matches(tmp_path, 350)
    assert not task_cancellation.matches(tmp_path, 250)
    assert not task_cancellation.matches(tmp_path / 'other', 150)


@pytest.mark.parametrize('cancel_request', [dict(mode='turn', since=True, through=200),
    dict(mode='turn', since=300, through=200), dict(mode='tasks', task_ids=['../other']),
    dict(mode='tasks', task_ids=[]), dict(mode='unknown')])
def test_invalid_cancel_scope_is_rejected_without_writes(tmp_path, cancel_request):
    with pytest.raises(ValueError):
        project_task_control.cancel(tmp_path, cancel_request)
    assert list(tmp_path.iterdir()) == []
