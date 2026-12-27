from copy import deepcopy
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from tianix_solver_mcp import task_feedback
from tianix_solver_mcp import studio_mcp
from tianix_solver_mcp.studio_mcp import StudioAdapter


def receipt(status='running', **extra):
    return dict(ok=status != 'failed', task=dict(
        dict(task_id='actual-task', status=status, stdout_tail='', log_bytes=0), **extra))


def test_unchanged_receipt_is_reported_without_cancelling_or_blocking_long_native_work(monkeypatch):
    now = [10.]
    monkeypatch.setattr(task_feedback.time, 'monotonic', lambda: now[0])
    feedback = task_feedback.TaskFeedback()
    original = receipt()
    before = deepcopy(original)
    first = feedback.observe('session', 'run_native_geometry', original)
    assert first['task_feedback']['observation'] == 'first_observation'
    for index in range(100):
        now[0] += 100.
        # Neither elapsed time nor a changing UI publication proves progress.
        current = {**original, 'elapsed_seconds': index, 'document': {'revision': index}}
        observed = feedback.observe('session', 'get_geometry_task', current)
        assert observed['ok'] is True
        assert observed['task'] == original['task']
        assert observed['task_feedback']['observation'] == 'unchanged'
        assert observed['task_feedback']['seconds_since_observed_progress'] == now[0] - 10.
        assert 'retry_blocked' not in str(observed)
        assert 'guidance' not in observed['task_feedback']
    assert original == before


@pytest.mark.parametrize('change', [
    {'task': {'stdout_tail': '原生实体已封闭', 'log_bytes': 24}},
    {'task': {'checkpoints': [{'revision': 1, 'label': '实体封闭'}]}},
    {'progress': {'phase': 'classify', 'candidates_done': 2048}},
    {'task': {'status': 'completed', 'completed_at': 123}},
])
def test_real_log_checkpoint_counter_or_terminal_change_advances_task(change):
    feedback = task_feedback.TaskFeedback()
    original = receipt()
    feedback.observe('s', 'fill_geometry_particles', original)
    updated = {**original, **{key: value for key, value in change.items() if key != 'task'},
               'task': {**original['task'], **change.get('task', {})}}
    result = feedback.observe('s', 'get_discretization_task', updated)
    assert result['task_feedback']['observation'] == 'advanced'
    assert result['task_feedback']['seconds_since_observed_progress'] == 0


def test_queue_reports_not_executed_and_completion_does_not_invent_deliverable_evidence():
    feedback = task_feedback.TaskFeedback()
    queued = feedback.observe('s', 'run_native_geometry', receipt('queued'))
    assert 'guidance' not in queued['task_feedback']
    completed = feedback.observe('s', 'run_project_python', receipt('completed', returncode=0))
    assert completed['ok'] is True
    assert completed['task_feedback']['completion_evidence'] == []
    assert 'guidance' not in completed['task_feedback']


def test_completed_native_task_names_existing_evidence_without_restarting_a_checklist():
    original = dict(receipt('completed', stdout='实体有效，直径20毫米。',
        checkpoints=[dict(native_view_presented=True)]),
        delivery_state=dict(current_revision=48, visible_shapes=[dict(
            object='PostPad', valid=True, dimensions=[60, 40, 33],
            path='models/安装底板.FCStd', file_sha256_at_publication='recorded-sha')]))
    before = deepcopy(original)
    feedback = task_feedback.TaskFeedback()
    result = feedback.observe('s', 'run_native_geometry', original)
    evidence = result['task_feedback']['completion_evidence']
    assert evidence == ['task_log_output', 'current_published_measurements',
                        'native_file_publication', 'task_native_view_receipt']
    assert 'guidance' not in result['task_feedback']
    assert original == before
    repeated = feedback.observe('s', 'get_geometry_task', original)
    assert repeated['task_feedback']['observation'] == 'unchanged'
    assert repeated['task_feedback']['completion_evidence'] == evidence
    assert 'guidance' not in repeated['task_feedback']


def test_python_stdout_or_zero_exit_does_not_establish_a_saved_model_or_display():
    original = receipt('completed', returncode=0, stdout_tail='saved: models/model.FCStd')
    result = task_feedback.TaskFeedback().observe('s', 'get_project_python_task', original)
    assert result['task_feedback']['completion_evidence'] == ['task_log_output']
    assert 'guidance' not in result['task_feedback']
    assert 'native_file_publication' not in result['task_feedback']['completion_evidence']
    assert 'task_native_view_receipt' not in result['task_feedback']['completion_evidence']


def test_completed_task_does_not_treat_a_path_or_visibility_flag_as_verified_delivery():
    original = dict(receipt('completed'), delivery_state=dict(visible_shapes=[dict(
        object='Part', path='models/model.FCStd', visible=True)]))
    result = task_feedback.TaskFeedback().observe('s', 'get_geometry_task', original)
    assert result['task_feedback']['completion_evidence'] == []
    assert result['task'] is original['task']


def test_current_published_measurements_do_not_relabel_an_old_tasks_scope():
    original = dict(receipt('completed'), delivery_state=dict(
        current_revision=51, task_checkpoint_revision=48, current_vs_task_checkpoint='different_revision',
        visible_shapes=[dict(object='Part', dimensions=[60, 40, 33], valid=True)]))
    result = task_feedback.TaskFeedback().observe('s', 'get_geometry_task', original)
    assert result['task_feedback']['completion_evidence'] == ['current_published_measurements']
    assert result['delivery_state'] is original['delivery_state']
    assert result['delivery_state']['current_vs_task_checkpoint'] == 'different_revision'


def test_full_native_receipt_reuses_measurements_without_needing_the_compact_projection():
    original = dict(receipt('completed'), document=dict(documents=[dict(
        path='models/原生模型.FCStd', sha256='published-file-sha',
        features=[dict(name='Final', valid=False, volume=0)])]))
    result = task_feedback.TaskFeedback().observe('s', 'get_geometry_task', original)
    assert result['task_feedback']['completion_evidence'] == [
        'current_published_measurements', 'native_file_publication']
    assert original['document']['documents'][0]['features'][0]['valid'] is False
    assert 'guidance' not in result['task_feedback']


def test_completed_discretization_names_the_existing_manifest_without_new_stage_requirements():
    original = dict(receipt('completed'), discretization=dict(
        manifest_path='discretization/网格/manifest.json', cell_count=24))
    result = task_feedback.TaskFeedback().observe('s', 'get_discretization_task', original)
    assert result['task_feedback']['completion_evidence'] == ['discretization_metadata']
    assert result['discretization'] is original['discretization']
    assert 'guidance' not in result['task_feedback']


def test_task_failure_preserves_error_and_log_and_allows_evidence_based_repair():
    original = receipt('failed', error='CAD module missing', traceback='actual traceback',
                       log_path='actual/log/path')
    result = task_feedback.TaskFeedback().observe('s', 'get_project_python_task', original)
    assert result['ok'] is False
    assert result['task'] is original['task']
    assert result['task']['error'] == 'CAD module missing'
    assert result['task']['traceback'] == 'actual traceback'
    assert 'guidance' not in result['task_feedback']


def test_failed_result_with_completed_process_does_not_claim_success():
    original = dict(receipt('completed'), ok=False, summary='退出但未生成离散产物')
    result = task_feedback.TaskFeedback().observe('s', 'get_discretization_task', original)
    assert result['ok'] is False
    assert 'guidance' not in result['task_feedback']


def test_feedback_scopes_sessions_tasks_and_tool_families():
    feedback = task_feedback.TaskFeedback()
    value = receipt()
    for session, name in [('a', 'get_geometry_task'), ('b', 'get_geometry_task'),
                          ('a', 'get_project_python_task')]:
        assert feedback.observe(session, name, value)['task_feedback']['observation'] == 'first_observation'
    other = dict(value, task=dict(value['task'], task_id='other'))
    assert feedback.observe('a', 'get_geometry_task', other)['task_feedback']['observation'] == 'first_observation'


def test_adapter_feedback_only_applies_to_actual_task_receipts():
    adapter = StudioAdapter.__new__(StudioAdapter)
    adapter.metadata = {'agent-session-id': 'current'}
    for result in ({'ok': True}, {'task': None}, {'task': {'task_id': 'incomplete'}}):
        assert adapter.task_feedback('get_geometry_task', result) is result
    unrelated = receipt()
    assert adapter.task_feedback('capture_view', unrelated) is unrelated
    assert adapter.task_feedback('get_geometry_task', unrelated)['task_feedback']['observation'] == 'first_observation'


def test_mcp_delivers_feedback_and_does_not_clear_failure_diagnostics_on_failed_task(monkeypatch):
    adapter = StudioAdapter.__new__(StudioAdapter)
    original = receipt('failed', error='real diagnostic')
    adapter.conversation = lambda _metadata: nullcontext()
    adapter.invoke = lambda _name, _args: original
    succeeded = []
    adapter.tool_success = succeeded.append
    messages = iter([dict(id=1, method='tools/call', params=dict(
        name='get_project_python_task', arguments={'task_id': 'actual-task'},
        _meta={'agent-session-id': 'real-session'}))])
    replies = []
    monkeypatch.setattr(studio_mcp, 'StudioAdapter', lambda: adapter)
    monkeypatch.setattr(studio_mcp.shared, '_read_message', lambda _stream: next(messages, None))
    monkeypatch.setattr(studio_mcp.shared, '_reply', lambda _identity, result: replies.append(result))
    monkeypatch.setattr(studio_mcp.sys, 'stdin', SimpleNamespace(buffer=None))
    studio_mcp.main()
    assert not succeeded
    assert replies[0]['isError'] is True
    assert replies[0]['structuredContent']['task_feedback']['status'] == 'failed'
    assert replies[0]['structuredContent']['task']['error'] == 'real diagnostic'
