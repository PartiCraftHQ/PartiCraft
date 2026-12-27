"""Bounded Agent waits retain task identity without repeatedly loading publications."""
import json
from types import SimpleNamespace

import pytest

from tianix_solver_mcp import native_geometry as native

TASK = 'cad-' + 'a' * 32


@pytest.fixture
def waiting(tmp_path, monkeypatch):
    base = native.provider_paths(tmp_path, 'native')
    task_file = base / 'tasks' / (TASK + '.json')
    native.atomic_json(task_file, dict(task_id=TASK, status='running', provider='native'))
    engine = dict(provider='native', status='ready', runtime_base=str(tmp_path / 'runtime'))
    clock = SimpleNamespace(now=0., updates=lambda: None, snapshots=[])
    def snapshot(root, task_id=None):
        clock.snapshots.append(task_id)
        assert root == tmp_path
        task = native._read_task_receipt(root, base, task_id or TASK, engine)
        return dict(task=task, engine=engine,
                    cancel_requested=(base / 'cancel' / (TASK + '.json')).is_file())
    def sleep(seconds):
        clock.now += seconds
        clock.updates()
    monkeypatch.setattr(native, 'task_result', snapshot)
    monkeypatch.setattr(native, 'engine_process_alive', lambda _engine: True)
    monkeypatch.setattr(native.time, 'monotonic', lambda: clock.now)
    monkeypatch.setattr(native.time, 'sleep', sleep)
    return tmp_path, base, task_file, clock


def test_wait_returns_on_completion_and_only_projects_initial_and_final_state(waiting):
    root, _base, file, clock = waiting
    def finish():
        if clock.now >= .4:
            native.atomic_json(file, dict(task_id=TASK, status='completed'))
    clock.updates = finish
    result = native.wait_for_task(root, TASK, 20)
    assert result['task']['status'] == 'completed'
    assert .4 <= clock.now < 1
    assert clock.snapshots == [TASK, TASK]


def test_timeout_does_not_fail_or_resubmit_a_live_task(waiting):
    root, _base, _file, clock = waiting
    result = native.wait_for_task(root, TASK, .6)
    assert result['task']['status'] == 'running'
    assert .6 <= clock.now < .8
    assert clock.snapshots == [TASK, TASK]


def test_zero_wait_and_terminal_tasks_return_without_sleeping(waiting):
    root, _base, file, clock = waiting
    assert native.wait_for_task(root, TASK, 0)['task']['status'] == 'running'
    native.atomic_json(file, dict(task_id=TASK, status='failed', error='original failure'))
    assert native.wait_for_task(root, TASK, 20)['task']['error'] == 'original failure'
    assert clock.now == 0


def test_wait_observes_cancel_request_without_claiming_task_has_already_stopped(waiting):
    root, base, _file, clock = waiting
    clock.updates = lambda: native.atomic_json(base / 'cancel' / (TASK + '.json'), dict(cancel=True))
    result = native.wait_for_task(root, TASK, 20)
    assert result['task']['status'] == 'running'
    assert result['cancel_requested'] and clock.now < 1


def test_wait_observes_real_terminal_fallback_when_project_receipt_cannot_be_written(waiting):
    root, _base, _file, clock = waiting
    def fallback():
        native.atomic_json(root / 'runtime/task-receipts' / (TASK + '.json'), dict(directory=str(root),
            provider='native', task=dict(task_id=TASK, status='failed', error='disk full',
                receipt_error='project write failed', completed_at=1)))
    clock.updates = fallback
    result = native.wait_for_task(root, TASK, 20)
    assert result['task']['error'] == 'disk full' and clock.now < 1


def test_current_task_is_pinned_at_start_of_wait(waiting):
    root, base, file, clock = waiting
    def switch_current():
        native.atomic_json(base.parent.parent / 'current.json', dict(task_id='cad-' + 'b' * 32))
        native.atomic_json(file, dict(task_id=TASK, status='completed'))
    clock.updates = switch_current
    assert native.wait_for_task(root, None, 20)['task']['task_id'] == TASK
    assert clock.snapshots == [None, TASK]


@pytest.mark.parametrize('value', [float('nan'), float('inf'), None, True, 'invalid'])
def test_invalid_wait_rejected_before_reading_or_mutating_state(waiting, value):
    root, _base, _file, clock = waiting
    with pytest.raises(ValueError, match='有限数值'):
        native.wait_for_task(root, TASK, value)
    assert not clock.snapshots
