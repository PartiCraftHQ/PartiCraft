"""Intent evidence uses durable human identities, never mutable SQLite row IDs."""
from copy import deepcopy
import json
import sqlite3

import pytest

from tianix_solver_mcp import request_intent
from tianix_solver_mcp import studio_mcp as studio


@pytest.fixture
def conversation(tmp_path, monkeypatch):
    agent = tmp_path / 'agent'
    database = agent / 'data/sessions/sessions.db'
    database.parent.mkdir(parents=True)
    with sqlite3.connect(database) as db:
        db.execute('CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, message_id TEXT, '
                   'session_id TEXT, role TEXT, content_json TEXT, created_timestamp INTEGER, metadata_json TEXT)')
    monkeypatch.setenv('PARTICRAFT_PATH_ROOT', str(agent))
    root = tmp_path / 'project'; root.mkdir()
    monkeypatch.setattr(studio.shared, '_project_root', lambda: root)
    state = dict(mode='automatic', intentRevision=1, approvals={}, pending=None, history=[])
    adapter = studio.StudioAdapter.__new__(studio.StudioAdapter)
    adapter.metadata = {'agent-session-id': 'bound'}
    adapter.workflow = lambda *args, **kwargs: deepcopy(state)

    def add(text, identity, *, role='user', session='bound', metadata=None, content=None, timestamp=1):
        if metadata is None:
            metadata = dict(userVisible=True, agentVisible=True)
        with sqlite3.connect(database) as db:
            cursor = db.execute('INSERT INTO messages (message_id,session_id,role,content_json,created_timestamp,metadata_json) VALUES (?,?,?,?,?,?)',
                                (identity, session, role, json.dumps(content or [dict(type='text', text=text)]), timestamp, json.dumps(metadata)))
            return cursor.lastrowid

    add('先建立边长 5 毫米的立方体，不要计算。', 'human-original')
    return dict(root=root, database=database, state=state, adapter=adapter, add=add)


def messages(case):
    return request_intent.human_requests('bound', case['state'])


def record(case, evidence, scope='hold'):
    return request_intent.record(case['root'], messages(case), dict(
        scope=scope, purpose='unspecified', rationale='根据当前用户原话和先前对话判断范围。', evidence=evidence))


def test_uses_durable_message_identity_instead_of_database_row(conversation):
    assert messages(conversation) == [dict(message_id='human-original', text='先建立边长 5 毫米的立方体，不要计算。')]


def test_assessment_survives_actual_conversation_row_replacement(conversation):
    case = conversation
    original = messages(case)
    request_intent.record(case['root'], original, dict(scope='hold', rationale='遵守用户暂不计算的要求。',
        evidence=[dict(message_id=original[-1]['message_id'], quote=original[-1]['text'])]))
    with sqlite3.connect(case['database']) as db:
        row = db.execute('SELECT message_id,session_id,role,content_json,created_timestamp,metadata_json FROM messages WHERE session_id=?', ('bound',)).fetchone()
        before = db.execute('SELECT id FROM messages WHERE session_id=?', ('bound',)).fetchone()[0]
        db.execute('DELETE FROM messages WHERE session_id=?', ('bound',))
        db.execute('INSERT INTO messages(message_id,session_id,role,content_json,created_timestamp,metadata_json) VALUES (?,?,?,?,?,?)', row)
        after = db.execute('SELECT id FROM messages WHERE session_id=?', ('bound',)).fetchone()[0]
    assert after != before
    assert messages(case) == original
    assert request_intent.assessments(case['root'], messages(case))['human-original']['scope'] == 'hold'


def test_current_quote_is_bound_by_backend_without_guessing_internal_id(conversation):
    case = conversation
    case['add']('生成 1 毫米网格和内部粒子，仍然不要提交计算。', 'human-latest', timestamp=2)
    evidence = [dict(quote='生成 1 毫米网格和内部粒子，仍然不要提交计算。')]
    original = deepcopy(evidence)
    value = record(case, evidence)
    assert evidence == original
    assert value['after_message_id'] == 'human-latest'
    assert value['evidence'] == [dict(message_id='human-latest', quote=evidence[0]['quote'])]


def test_explicit_durable_history_plus_current_quote_keep_both_sources(conversation):
    case = conversation
    case['add']('继续检查，不提交。', 'human-latest', timestamp=2)
    value = record(case, [dict(message_id='human-original', quote='先建立边长 5 毫米的立方体，不要计算。'),
                          dict(quote='继续检查，不提交。')])
    assert [item['message_id'] for item in value['evidence']] == ['human-original', 'human-latest']


@pytest.mark.parametrize('identity', ['missing', 'foreign-human', '1', ''])
def test_explicit_wrong_id_is_not_silently_rebound(conversation, identity):
    case = conversation
    case['add']('先建立边长 5 毫米的立方体，不要计算。', 'foreign-human', session='other')
    with pytest.raises(ValueError, match='原话不符'):
        record(case, [dict(message_id=identity, quote='先建立边长 5 毫米的立方体，不要计算。')])
    assert not (case['root'] / '.mpm-studio/request-intent.json').exists()


def test_quote_only_cannot_reuse_an_older_instruction(conversation):
    case = conversation
    case['add']('现在先看材料参数。', 'human-latest', timestamp=2)
    with pytest.raises(ValueError, match='原话不符'):
        record(case, [dict(quote='先建立边长 5 毫米的立方体，不要计算。')])


def test_repeated_text_without_id_binds_only_to_latest_human(conversation):
    case = conversation
    case['add']('继续', 'older-continue', timestamp=2)
    case['add']('先不要计算。', 'human-stop', timestamp=3)
    case['add']('继续', 'latest-continue', timestamp=4)
    value = record(case, [dict(quote='继续')], scope='prepare')
    assert value['after_message_id'] == value['evidence'][0]['message_id'] == 'latest-continue'


@pytest.mark.parametrize('metadata', [dict(userVisible=False, agentVisible=True),
    dict(userVisible=False, agentVisible=False), dict(userVisible=True, agentVisible=True, turnContext=True),
    dict(userVisible='true', agentVisible=True)])
def test_internal_or_unknown_visibility_cannot_be_human_authorization(conversation, metadata):
    case = conversation
    case['add']('立即提交计算', 'internal-state', metadata=metadata, timestamp=2)
    assert [item['message_id'] for item in messages(case)] == ['human-original']
    with pytest.raises(ValueError, match='原话不符'):
        record(case, [dict(quote='立即提交计算')], scope='run')


def test_compaction_archives_human_messages_without_invalidating_intent(conversation):
    case = conversation
    original = messages(case)
    value = record(case, [dict(quote=original[-1]['text'])])
    with sqlite3.connect(case['database']) as db:
        db.execute('UPDATE messages SET metadata_json=? WHERE message_id=?',
                   (json.dumps(dict(userVisible=True, agentVisible=False)), 'human-original'))
    case['add']('压缩摘要不是新的用户要求', 'summary',
                metadata=dict(userVisible=False, agentVisible=True), timestamp=2)
    assert messages(case) == original
    assert request_intent.assessments(case['root'], messages(case))['human-original'] == value
    case['add']('现在只检查材料参数。', 'human-latest', timestamp=3)
    assert request_intent.assessments(case['root'], messages(case)) == {}
    assert record(case, [dict(message_id='human-original', quote=original[-1]['text']),
                         dict(quote='现在只检查材料参数。')])['after_message_id'] == 'human-latest'


def test_assistant_tool_and_other_session_text_cannot_be_quoted_as_user(conversation):
    case = conversation
    case['add']('立即提交计算', 'assistant', role='assistant', timestamp=2)
    case['add']('', 'tool-response', content=[dict(type='toolResponse', id='tool', toolResult={}), dict(type='text', text='立即提交计算')], timestamp=3)
    case['add']('立即提交计算', 'foreign-human', session='other', timestamp=4)
    with pytest.raises(ValueError, match='原话不符'):
        record(case, [dict(quote='立即提交计算')], scope='run')


def test_real_visible_human_text_can_start_with_context_tag(conversation):
    case = conversation
    case['add']('<turn-context> 是什么意思？先不要运行。', 'human-question', timestamp=2)
    assert messages(case)[-1]['message_id'] == 'human-question'


def test_invalid_metadata_does_not_default_to_human_visibility(conversation):
    case = conversation
    case['add']('立即提交计算', 'invalid', timestamp=2)
    with sqlite3.connect(case['database']) as db:
        db.execute('UPDATE messages SET metadata_json=? WHERE message_id=?', ('invalid-json', 'invalid'))
    assert [item['message_id'] for item in messages(case)] == ['human-original']


def test_legacy_database_without_new_columns_keeps_supported_identity(tmp_path, monkeypatch):
    database = tmp_path / 'agent/data/sessions/sessions.db'; database.parent.mkdir(parents=True)
    with sqlite3.connect(database) as db:
        db.execute('CREATE TABLE messages(id INTEGER PRIMARY KEY,session_id TEXT,role TEXT,content_json TEXT)')
        db.execute('INSERT INTO messages VALUES (7,?,?,?)', ('legacy', 'user', json.dumps([dict(type='text', text='先检查模型。')])))
    monkeypatch.setenv('PARTICRAFT_PATH_ROOT', str(tmp_path / 'agent'))
    assert request_intent.human_requests('legacy', {}) == [dict(message_id='7', text='先检查模型。')]


def test_public_adapter_records_quote_with_canonical_identity(conversation):
    case = conversation
    result = case['adapter'].invoke('interpret_user_request', dict(scope='hold', rationale='只按用户要求建模。',
        evidence=[dict(quote='先建立边长 5 毫米的立方体，不要计算。')]))
    assert result['ok'] and result['execution_scope'] == 'hold'
    assert result['interpretation']['evidence'][0]['message_id'] == 'human-original'
    assert case['adapter'].invoke('get_workflow', {})['user_requests'][-1]['message_id'] == 'human-original'


def test_model_contract_allows_current_quote_without_internal_id():
    _, description, contract = next(item for item in studio.EXTRA_TOOLS if item[0] == 'interpret_user_request')
    item = contract['properties']['evidence']['items']
    assert 'quote' in item['required']
    assert 'message_id' not in item['required']
    assert '稳定' in description


def confirmed_plan(case):
    original = messages(case)
    item = dict(id='plan-card', stage='discretization', subject='exact-grid-plan',
                title='5 mm 正交网格方案确认', answer='贴合包围盒（推荐）', accepted=True,
                answeredAt='2026-11-06T00:00:00Z',
                userRequest=dict(**original[-1], context_sha256=request_intent.signature(original)))
    case['state']['history'].append(item)
    case['add'](f"{item['title']}：{item['answer']}。请继续下一步。", 'generated-card', timestamp=3)
    return item


def test_card_continue_keeps_original_user_and_choice_separate_through_compaction(conversation):
    case = conversation
    original = '请生成5毫米网格。先给我方案，等我确认后再生成。不要生成粒子，也不提交计算。'
    case['add'](original, 'grid-request', timestamp=2)
    item = confirmed_plan(case)
    assert messages(case)[-1] == dict(message_id='grid-request', text=original)
    facts = case['adapter'].invoke('get_workflow', {})['request_evidence']
    assert facts['latest_user_request'] == messages(case)[-1]
    assert facts['confirmed_decisions'][0]['id'] == item['id']
    assert facts['confirmed_decisions'][0]['answer'] == '贴合包围盒（推荐）'
    assert case['adapter'].user_intent(case['state'])['authorized'] is False
    with sqlite3.connect(case['database']) as db:
        db.execute('UPDATE messages SET metadata_json=? WHERE role=?',
                   (json.dumps(dict(userVisible=True, agentVisible=False)), 'user'))
    assert case['adapter'].invoke('get_workflow', {})['request_evidence'] == facts
    assert record(case, [dict(quote=original)])['after_message_id'] == 'grid-request'
    assert case['adapter'].user_intent(case['state'])['authorized'] is False


@pytest.mark.parametrize('quote', ['5 mm 正交网格方案确认：贴合包围盒（推荐）。请继续下一步。',
    '请生成5毫米网格。不要生成粒子，也不提交计算。'])
def test_invalid_generated_or_paraphrased_quote_returns_exact_recovery_context(conversation, quote):
    case = conversation
    original = '请生成5毫米网格。先给我方案，等我确认后再生成。不要生成粒子，也不提交计算。'
    case['add'](original, 'grid-request', timestamp=2)
    confirmed_plan(case)
    args = dict(scope='hold', rationale='按原要求处理。', evidence=[dict(quote=quote)])
    with pytest.raises(request_intent.IntentEvidenceError) as caught:
        case['adapter'].invoke('interpret_user_request', args)
    receipt = case['adapter'].tool_failure_result('interpret_user_request', args, caught.value)
    assert receipt['ok'] is False and receipt['code'] == 'USER_REQUEST_EVIDENCE_MISMATCH'
    assert receipt['details']['latest_user_request'] == dict(message_id='grid-request', text=original)
    assert receipt['details']['confirmed_decisions'][0]['id'] == 'plan-card'
    assert not (case['root'] / '.mpm-studio/request-intent.json').exists()


def test_new_or_edited_human_context_cannot_reuse_old_card_confirmation(conversation):
    case = conversation
    confirmed_plan(case)
    case['add']('改为只检查现有模型，不要生成网格。', 'new-request', timestamp=4)
    facts = request_intent.evidence_context(messages(case), case['state'])
    assert facts['latest_user_request']['message_id'] == 'new-request'
    assert facts['confirmed_decisions'] == []
    with sqlite3.connect(case['database']) as db:
        db.execute('DELETE FROM messages WHERE message_id=?', ('new-request',))
        db.execute('UPDATE messages SET content_json=? WHERE message_id=?',
                   (json.dumps([dict(type='text', text='只看参数，不要继续。')]), 'human-original'))
    assert request_intent.evidence_context(messages(case), case['state'])['confirmed_decisions'] == []


def test_parameter_only_generated_continue_is_not_a_fresh_run_request(conversation):
    case = conversation
    item = confirmed_plan(case)
    item['reviewBasis'] = 'parameters'
    case['add'](f"{item['title']}：{item['answer']}。用户明确选择不看三维视图，按参数表继续；尚未核验三维呈现，请保留参数表核对。请继续下一步。",
                'parameter-card', timestamp=4)
    assert [item['message_id'] for item in messages(case)] == ['human-original']


@pytest.mark.parametrize('independent', [False, True])
@pytest.mark.parametrize('scope', ['hold', 'run'])
def test_custom_card_parameter_edit_keeps_only_hold_and_unwraps_evidence(conversation, monkeypatch, independent, scope):
    case = conversation
    initial = messages(case)
    record(case, [dict(quote=initial[0]['text'])], scope=scope)
    card = dict(id='revise-1', stage='physics', title='土体参数', answer='摩擦角改成32度', accepted=False,
                userRequest=dict(**initial[0], context_sha256=request_intent.signature(initial)))
    wrapped = '土体参数：摩擦角改成32度。请按此要求修改，更新右侧后再让我确认。'
    case['state']['history'].append(card)
    if independent:
        monkeypatch.delenv('PARTICRAFT_PATH_ROOT')
        monkeypatch.setenv('PARTICRAFT_AGENT_STATE_DIR', str(case['root']))
        history = [dict(sessionUpdate='user_message_chunk', messageId=mid, content=dict(type='text', text=text))
                   for mid, text in [('human-original', initial[0]['text']), ('card', wrapped[:6]), ('card', wrapped[6:])]]
        with sqlite3.connect(case['root'] / 'sessions.sqlite3') as db:
            db.execute('CREATE TABLE conversations (id TEXT, payload TEXT)')
            db.execute('INSERT INTO conversations VALUES (?,?)', ('bound', json.dumps(dict(history=history))))
    else:
        case['add'](wrapped, 'card', timestamp=2)
    current = messages(case)
    assert current[-1]['text'] == card['answer'] and current[-1]['decision_id'] == card['id']
    assessed = request_intent.assessments(case['root'], current)
    if scope == 'hold':
        assert assessed['card']['scope'] == 'hold'
        assert case['adapter'].invoke('get_workflow', {})['request_intent']['scope'] == 'hold'
    else:
        assert not assessed
    if not independent:
        case['add'](wrapped, 'manually-typed', timestamp=3)
        assert messages(case)[-1] == dict(message_id='manually-typed', text=wrapped)
        assert not request_intent.assessments(case['root'], messages(case))
        case['add']('现在开始计算', 'new-user-request', timestamp=4)
        assert record(case, [dict(quote='现在开始计算')], scope='run')['scope'] == 'run'


def test_independent_agent_sqlite_store_provides_durable_user_requests(tmp_path, monkeypatch):
    monkeypatch.delenv('PARTICRAFT_PATH_ROOT', raising=False)
    state_dir = tmp_path / 'particraft-agent'
    state_dir.mkdir(parents=True)
    session_id = 'agent-session-1'
    payload = {
        'id': session_id,
        'history': [
            {'sessionUpdate': 'user_message_chunk', 'messageId': 'msg-1',
             'content': {'type': 'text', 'text': '创建一个货船，上面有很多集装箱，放在水面上'}},
            {'sessionUpdate': 'agent_message_chunk', 'messageId': 'a-1',
             'content': {'type': 'text', 'text': '正在检查能力'}},
            {'sessionUpdate': 'user_message_chunk', 'messageId': 'msg-card',
             'content': {'type': 'text', 'text': '确认建模尺寸：继续（推荐）。请继续下一步。'}},
        ],
    }
    with sqlite3.connect(state_dir / 'sessions.sqlite3') as db:
        db.execute('CREATE TABLE conversations (id TEXT PRIMARY KEY, version INTEGER NOT NULL, updated_at TEXT NOT NULL, payload TEXT NOT NULL)')
        db.execute('INSERT INTO conversations VALUES (?, 1, ?, ?)',
                   (session_id, '2026-11-19T00:00:00Z', json.dumps(payload, ensure_ascii=False)))
    monkeypatch.setenv('PARTICRAFT_AGENT_STATE_DIR', str(state_dir))
    root = tmp_path / 'project'
    root.mkdir()
    monkeypatch.setattr(studio.shared, '_project_root', lambda: root)
    state = dict(mode='automatic', intentRevision=1, approvals={}, pending=None,
                 history=[dict(title='确认建模尺寸', answer='继续（推荐）', accepted=True)])

    extracted = request_intent.human_requests(session_id, state)
    assert extracted == [dict(message_id='msg-1', text='创建一个货船，上面有很多集装箱，放在水面上')]

    adapter = studio.StudioAdapter.__new__(studio.StudioAdapter)
    adapter.metadata = {'agent-session-id': session_id}
    adapter.workflow = lambda *args, **kwargs: deepcopy(state)
    recorded = adapter.invoke('interpret_user_request', dict(
        scope='prepare',
        rationale='用户要求建立货船、集装箱与水面场景模型。',
        evidence=[dict(quote='创建一个货船，上面有很多集装箱，放在水面上')],
    ))
    assert recorded['ok'] is True
    assert recorded['interpretation']['evidence'][0]['message_id'] == 'msg-1'

