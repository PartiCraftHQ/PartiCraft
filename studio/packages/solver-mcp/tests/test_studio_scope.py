import pytest
from tianix_solver_mcp import studio_mcp


@pytest.mark.parametrize('key', ['job_id', 'validation_id', 'geometry_id'])
def test_adapter_rejects_other_conversation_handles(monkeypatch, key):
    monkeypatch.setattr(studio_mcp.shared, '_load_state', lambda: {key: 'owned-current'})
    adapter = studio_mcp.StudioAdapter.__new__(studio_mcp.StudioAdapter)
    assert adapter._resolve_handle('current', key, '对象') == 'owned-current'
    assert adapter._resolve_handle('owned-current', key, '对象') == 'owned-current'
    with pytest.raises(ValueError, match='当前对话'):
        adapter._resolve_handle('owned-by-another-conversation', key, '对象')


def test_repeated_errors_remain_actual_errors_without_a_retry_budget():
    adapter = studio_mcp.StudioAdapter.__new__(studio_mcp.StudioAdapter)
    adapter.metadata = {'agent-session-id': 'session-a'}
    for index in range(12):
        result = adapter.tool_failure_result('create_abaqus_input', {'deck': str(index % 2)}, ValueError('字段错误'))
        assert result == dict(ok=False, status='tool_error', summary='字段错误',
                              error='字段错误', error_type='ValueError')


@pytest.mark.parametrize('retryable', [False, True])
def test_failure_preserves_retry_information_supplied_by_the_actual_service(retryable):
    from tianix_solver_sdk.integration import SolverIntegrationError
    error = SolverIntegrationError(503, {'error': dict(code='SERVICE_STATE', message='实际服务错误',
                                                      retryable=retryable, details={'state': 'actual'})})
    adapter = studio_mcp.StudioAdapter.__new__(studio_mcp.StudioAdapter)
    result = adapter.tool_failure_result('submit_solver_job', {}, error)
    assert result['code'] == 'SERVICE_STATE'
    assert result['details'] == {'state': 'actual'}
    assert result['retryable'] is retryable
    assert 'retry_count' not in result and 'next_action' not in result


@pytest.mark.parametrize('mode,force,requests', [('automatic', False, 0), ('guided', False, 1),
                                               ('automatic', True, 1)])
def test_checkpoint_respects_user_mode_and_explicit_business_question(mode, force, requests):
    adapter = studio_mcp.StudioAdapter.__new__(studio_mcp.StudioAdapter)
    adapter.intent_revision = 3
    calls = []
    state = dict(mode=mode, intentRevision=3)
    pending = dict(title='实际业务选择', stage='physics', subject='validation-current')
    def workflow(route='/read', **body):
        if route == '/request':
            calls.append(body)
            return {**state, 'pending': pending}
        return state
    adapter.workflow = workflow
    result = adapter.checkpoint('physics', '实际业务选择', '材料尚有分歧', force=force,
                                subject_override='validation-current')
    assert len(calls) == requests
    if requests:
        assert result['status'] == 'awaiting_user'
        assert result['pending'] is pending
        assert 'instruction' not in result
    else:
        assert result is None
