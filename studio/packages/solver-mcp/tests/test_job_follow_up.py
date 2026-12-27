import json
import pytest
from tianix_solver_mcp import integration_tools as tools


def prepare(root):
    (root / 'conversation.json').write_text(json.dumps(dict(project=dict(id='project-one'), sessionId='session-one')), encoding='utf8')
    folder = root / '.mpm-studio'
    folder.mkdir()
    (folder / 'workflow.json').write_text(json.dumps(dict(intentRevision=3, mode='guided', approvals=dict(physics='approved'), pending=None)), encoding='utf8')
    return dict(workspace_id='workspace-one', jobs={'job-abcd': dict(validation_id='validation-one')})


def test_persistent_follow_up_preserves_session_frozen_revision_constraints_and_duplicate_registration(tmp_path):
    state = prepare(tmp_path)
    first = tools._follow_up(tmp_path, state, 'job-abcd', dict(follow_up='按原约束后处理；失败时保留部分结果。'))
    assert first['state'] == 'waiting'
    assert first['sessionId'] == 'session-one' and first['projectId'] == 'project-one'
    assert first['validation_id'] == 'validation-one' and first['constraints']['mode'] == 'guided'
    assert first == tools._follow_up(tmp_path, state, 'job-abcd', dict(follow_up='重复注册不得覆盖'))
    assert first == tools._follow_up(tmp_path, state, 'job-abcd', {})
    tools._follow_up(tmp_path, state, 'job-abcd', dict(cancel_follow_up=True))
    assert tools._follow_up(tmp_path, state, 'job-abcd', dict(follow_up='不能重新执行'))['state'] == 'cancelled'
    workflow = tmp_path / '.mpm-studio' / 'workflow.json'
    current = json.loads(workflow.read_text(encoding='utf8'))
    current['intentRevision'] = 4
    workflow.write_text(json.dumps(current), encoding='utf8')
    renewed = tools._follow_up(tmp_path, state, 'job-abcd', dict(follow_up='新的用户消息明确重新授权后处理'))
    assert renewed['id'] != first['id'] and renewed['state'] == 'waiting'
    assert len(list((tmp_path / '.particraft/continuations/history').glob('*.json'))) == 1


def test_stop_before_registration_and_pending_confirmation_are_respected(tmp_path):
    state = prepare(tmp_path)
    folder = tmp_path / '.particraft' / 'continuations'
    folder.mkdir(parents=True)
    (folder / 'revoked.json').write_text(json.dumps(dict(intentRevision=3)), encoding='utf8')
    assert tools._follow_up(tmp_path, state, 'job-abcd', dict(follow_up='后处理'))['state'] == 'cancelled'
    workflow_file = tmp_path / '.mpm-studio' / 'workflow.json'
    workflow = json.loads(workflow_file.read_text(encoding='utf8'))
    workflow['pending'] = dict(stage='physics')
    workflow_file.write_text(json.dumps(workflow), encoding='utf8')
    with pytest.raises(ValueError, match='确认点'):
        tools._follow_up(tmp_path, state, 'job-abcd', dict(follow_up='后处理'))
    with pytest.raises(ValueError, match='只读'):
        tools._follow_up(tmp_path, state, 'job-eeee', dict(follow_up='后处理'))


def test_host_completion_event_does_not_release_a_human_inspection_hold(tmp_path, monkeypatch):
    import sqlite3
    from tianix_solver_mcp.studio_mcp import StudioAdapter
    database = tmp_path / 'data/sessions/sessions.db'
    database.parent.mkdir(parents=True)
    with sqlite3.connect(database) as db:
        db.execute('CREATE TABLE messages(id INTEGER, session_id TEXT, role TEXT, content_json TEXT)')
        for identity, message in [(1, '先检查，不要提交。'), (2, '<turn-context>作业终态事件，继续原先授权的后处理。</turn-context>')]:
            db.execute('INSERT INTO messages VALUES (?, ?, ?, ?)', (identity, 'owned', 'user', json.dumps([dict(type='text', text=message)])))
    monkeypatch.setenv('PARTICRAFT_PATH_ROOT', str(tmp_path))
    from tianix_solver_mcp import request_intent, studio_mcp
    monkeypatch.setattr(studio_mcp.shared, '_project_root', lambda: tmp_path)
    # The current authorization contract records the Agent's semantic reading
    # against real human text. A host continuation must not invalidate that
    # existing hold, or become a new human authorization of its own.
    state = dict(intentRevision=3, history=[])
    messages = request_intent.human_requests('owned', state)
    assert messages == [dict(message_id='1', text='先检查，不要提交。')]
    request_intent.record(tmp_path, messages, dict(scope='hold',
        rationale='用户当前只要求检查，尚未要求执行计算。',
        evidence=[dict(message_id='1', quote='先检查，不要提交。')]))
    adapter = StudioAdapter.__new__(StudioAdapter)
    adapter.metadata = {'agent-session-id': 'owned'}
    value = adapter.user_intent(dict(intentRevision=3, history=[]))
    assert value['hold'] and not value['authorized']
    assert value['hold_source']['message_id'] == '1'
