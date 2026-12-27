"""DeepSeek request replay and bounded recovery through the normal agent loop."""
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Thread
from unittest import TestCase

import httpx

from particraft_agent.agent import Agent, Session
from particraft_agent.model import Model, ModelError
from particraft_agent.store import SessionStore

TOOL = 'validate_solver_input'


class ValidationTool:
    name = TOOL

    def __init__(self, failures):
        self.failures = iter(failures)
        self.calls = []

    def model_tool(self):
        return {'type': 'function', 'function': {'name': self.name, 'parameters': {'type': 'object'}}}

    async def call(self, args, **kwargs):
        self.calls.append(args)
        code = next(self.failures)
        if code is None:
            return {'structuredContent': {'ok': True, 'dispatch': len(self.calls)}}
        return {'structuredContent': {
            'ok': False, 'code': code,
            'issues': [{'code': code, 'pointer': '/document/parameters/time/end_s'}],
            'field_corrections': [{'canonical_path': 'time.end_s'}],
        }}


def reply(delta, finish):
    chunk = {'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish}]}
    return httpx.Response(200, headers={'Content-Type': 'text/event-stream'},
                          text=f'data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n')


def call_chunk(index, arguments='{}', *, thought=None, name=TOOL):
    payload = {'tool_calls': [
        {'index': 0, 'id': f'tool-{index}', 'type': 'function',
         'function': {'name': name, 'arguments': arguments}}
    ]}
    if thought is not None:
        payload['reasoning_content'] = thought
    return payload


def run_agent(handler, tool, model_name='deepseek-chat', thinking='disabled', earlier=()):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            model = Model(client, 'https://api.deepseek.com', model_name, 'fixture', thinking=thinking)
            sent = []
            agent = Agent(model, sent.append)
            session = Session(id='hub021', messages=[*earlier, {'role': 'user', 'content': '校验算例'}])
            session.tools[tool.name] = tool
            session.always_allowed_tools.add(tool.name)
            stop = await agent._run_model(session, model)
            return stop, session
    return asyncio.run(run())


def test_same_turn_replay_even_when_thinking_disabled_and_old_turn_unchanged():
    requests = []
    earlier = [
        {'role': 'user', 'content': 'previous request'},
        {'role': 'assistant', 'reasoning_content': 'old private', 'tool_calls': [
            {'id': 'old', 'type': 'function', 'function': {'name': TOOL, 'arguments': '{}'}}
        ]},
        {'role': 'tool', 'tool_call_id': 'old', 'content': 'old receipt'},
        {'role': 'assistant', 'content': 'old answer'},
    ]

    def handler(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return reply(call_chunk(1, thought='current private'), 'tool_calls')
        return reply({'content': '已校验'}, 'stop')

    stop, session = run_agent(handler, ValidationTool([None]), earlier=earlier)
    assert stop == 'end_turn'
    assert requests[1]['messages'][-2]['reasoning_content'] == 'current private'
    assert 'reasoning_content' not in requests[1]['messages'][1]
    assert 'old receipt' in requests[1]['messages'][0]['content']
    assert requests[1]['messages'][-3]['content'] == '校验算例'
    assert requests[0]['max_tokens'] == 8192
    assert 'reasoning_effort' not in requests[0]
    assert 'reasoning_content' not in session.messages[-3]


def test_deepseek_cross_turn_replay_uses_only_live_scoped_history(tmp_path):
    tool = ValidationTool([None, None])
    wire = []
    notifications = []
    tool_step = 'FIXTURE_PRIVATE_TOOL_STEP'
    final_step = 'FIXTURE_PRIVATE_FINAL_STEP'
    no_tools_step = 'FIXTURE_PRIVATE_WITHOUT_TOOLS'
    replies = iter([
        (call_chunk(1, thought=tool_step), 'tool_calls'),
        ({'content': '首次校验完成', 'reasoning_content': final_step}, 'stop'),
        (call_chunk(2, thought='FIXTURE_PRIVATE_SECOND_TOOL'), 'tool_calls'),
        ({'content': '再次校验完成'}, 'stop'),
        ({'content': '纯对话', 'reasoning_content': no_tools_step}, 'stop'),
        ({'content': '恢复工具'}, 'stop'),
        ({'content': '新会话'}, 'stop'),
        ({'content': '关闭思考'}, 'stop'),
        ({'content': '另一个供应商'}, 'stop'),
        ({'content': '重载会话'}, 'stop'),
    ])

    def handler(request):
        wire.append(json.loads(request.content))
        return reply(*next(replies))

    def send(agent, session, text):
        return agent._prompt(session, [{'type': 'text', 'text': text}])

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            base = 'https://api.deepseek.com'
            model = Model(client, base, 'deepseek-flash', 'fixture', thinking='enabled')
            store = SessionStore(tmp_path / 'state')
            agent = Agent(model, notifications.append, store=store)
            params = {'cwd': str(tmp_path), 'mcpServers': []}
            session = await agent._new_session(params)
            session.tools[TOOL] = tool
            session.always_allowed_tools.add(TOOL)
            assert await send(agent, session, '首次校验') == 'end_turn'
            assert await send(agent, session, '/compact') == 'end_turn'
            assert await send(agent, session, '再次校验') == 'end_turn'
            store.set_preference('PARTICRAFT_MODE', 'chat')
            assert await send(agent, session, '只问个问题') == 'end_turn'
            store.set_preference('PARTICRAFT_MODE', 'auto')
            assert await send(agent, session, '恢复校验工具') == 'end_turn'

            other = await agent._new_session(params, source=agent.record(session))
            other.tools[TOOL] = tool
            assert await send(agent, other, '从分支会话继续') == 'end_turn'

            agent.model = Model(client, base, model.name, 'fixture', thinking='disabled')
            assert await send(agent, session, '关闭思考后回答') == 'end_turn'
            # A distinct profile must stay isolated even if it shares its URL, model, and key.
            agent.model = Model(client, base, model.name, 'fixture', provider_id='particraft_compatible',
                                thinking='enabled')
            assert await send(agent, session, '切换供应商后回答') == 'end_turn'

            restarted = Agent(model, notifications.append, store=store)
            await restarted._load({**params, 'sessionId': session.id}, replay=False)
            reloaded = restarted.sessions[session.id]
            reloaded.tools[TOOL] = tool
            assert await send(restarted, reloaded, '继续旧会话') == 'end_turn'
            await restarted.shutdown()
            await agent.shutdown()
            return store.read(session.id)

    persisted = asyncio.run(run())
    assert len(wire) == 10
    assert tool.calls == [{}, {}]
    completed_turn = [row for row in wire[2]['messages'] if row['role'] != 'system']
    assert all(row['role'] == 'user' for row in completed_turn)
    assert 'tool-1' in completed_turn[0]['content']
    assert tool_step not in json.dumps(completed_turn) and final_step not in json.dumps(completed_turn)
    current_tool, current_receipt = wire[3]['messages'][-2:]
    assert current_tool['reasoning_content'] == 'FIXTURE_PRIVATE_SECOND_TOOL'
    assert current_tool['tool_calls'][0]['id'] == current_receipt['tool_call_id'] == 'tool-2'
    assert 'tools' not in wire[4]
    assert 'reasoning_content' not in json.dumps(wire[4]['messages'])
    assert no_tools_step not in json.dumps(wire[5]['messages'])
    for request in wire[6:]:
        assert 'tools' in request
        assert 'reasoning_content' not in json.dumps(request['messages'])
    assert 'FIXTURE_PRIVATE_' not in json.dumps([persisted, notifications])


def test_rejected_legacy_history_uses_recorded_outcomes_without_redispatch():
    tool = ValidationTool([None])
    old_call = call_chunk(1)['tool_calls']
    old_history = [
        {'role': 'user', 'content': '前次校验'},
        {'role': 'assistant', 'tool_calls': old_call, 'reasoning_content': 'UNSCOPED_FIXTURE'},
        {'role': 'tool', 'tool_call_id': 'tool-1', 'content': 'saved legacy receipt'},
        {'role': 'assistant', 'content': '前次已完成'},
    ]
    requests = []

    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        messages = body['messages']
        assert 'UNSCOPED_FIXTURE' not in json.dumps(messages)
        if any(row.get('tool_call_id') == 'tool-1' for row in messages):
            return httpx.Response(400, json={'error': {
                'message': 'Thinking is enabled but reasoning_content is missing in assistant tool call message',
            }})
        assert any(row['role'] == 'user' and 'saved legacy receipt' in row['content'] for row in messages)
        if messages[-1]['role'] == 'user':
            return reply(call_chunk(2, thought='SCOPED_FIXTURE'), 'tool_calls')
        assert messages[-1]['tool_call_id'] == 'tool-2'
        assert messages[-2]['reasoning_content'] == 'SCOPED_FIXTURE'
        return reply({'content': '已校验'}, 'stop')

    stop, session = run_agent(handler, tool, model_name='deepseek-flash', thinking='enabled', earlier=old_history)
    assert stop == 'end_turn'
    assert len(requests) == 2  # folded legacy pair never reaches provider replay
    assert tool.calls == [{}]
    assert session.messages[:4] == old_history


def test_truncation_replans_without_dispatching_partial_tool_call():
    requests = []
    tool = ValidationTool([None])

    def handler(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return reply(call_chunk(1, '{"case_path":'), 'length')
        if len(requests) == 2:
            return reply(call_chunk(2), 'tool_calls')
        return reply({'content': '已校验'}, 'stop')

    stop, _ = run_agent(handler, tool, model_name='deepseek-reasoner', thinking=None)
    assert stop == 'end_turn'
    assert requests[0]['max_tokens'] == 32768
    assert any('参数不完整' in row.get('content', '') for row in requests[1]['messages'] if row['role'] == 'user' and row['content'].startswith('<turn-context>'))
    assert 'reasoning_content' not in requests[2]['messages'][-2]
    assert tool.calls == [{}]


def batch(*chunks):
    calls = [dict(chunk['tool_calls'][0], index=i) for i, chunk in enumerate(chunks)]
    return {'tool_calls': calls, 'reasoning_content': 'complete batch'}, 'tool_calls'


def cutoff(index):
    return call_chunk(index, '{"path":', thought='unfinished'), 'length'


def run_steps(tool, *steps):
    replies = iter([*steps, ({'content': '已校验'}, 'stop')])
    wire = []

    def handler(request):
        wire.append(json.loads(request.content)['messages'])
        return reply(*next(replies))

    stop, _ = run_agent(handler, tool, model_name='deepseek-flash', thinking='enabled')
    assert stop == 'end_turn'
    assert len(wire) == len(steps) + 1
    return wire


def check_replan_receipt(retry_id):
    tool = ValidationTool([None] * 4)
    original = '{"path":"模型.yaml","opts":{"a":1,"b":true}}'
    reordered = json.dumps({'opts': {'b': True, 'a': 1}, 'path': '模型.yaml'})
    wire = run_steps(
        tool, batch(call_chunk(1, original)), cutoff(2), cutoff(3),
        batch(call_chunk(retry_id, reordered)), batch(call_chunk(5, original)),
    )
    assert tool.calls == [json.loads(original)] * 2
    assistant, receipt = wire[-2][-2:]
    assert assistant['reasoning_content'] == 'complete batch'
    assert assistant['tool_calls'][0]['id'] == receipt['tool_call_id'] == f'tool-{retry_id}'
    assert receipt['content'] == wire[1][-1]['content']
    assert json.loads(wire[-1][-1]['content'])['structuredContent']['dispatch'] == 2
    assert not any(row.get('tool_call_id') in ('tool-2', 'tool-3') for row in wire[-1])


def test_replan_binds_receipt_once_to_current_id_then_allows_normal_repeat():
    check_replan_receipt(1)
    check_replan_receipt(4)


def test_replan_reserves_exact_ids_and_counts_dispatches_not_aliases():
    tool = ValidationTool([None] * 10)
    wire = run_steps(
        tool, batch(call_chunk(1), call_chunk(2)), cutoff(3),
        batch(call_chunk(4), call_chunk(1), call_chunk(5)), cutoff(6),
        batch(call_chunk(7), call_chunk(8), call_chunk(9), call_chunk(10)),
    )
    assert tool.calls == [{}] * 4
    for messages, ids, dispatches in [
        (wire[3], [4, 1, 5], [2, 1, 3]),
        (wire[-1], [7, 8, 9, 10], [1, 2, 3, 4]),
    ]:
        rows = messages[-len(ids):]
        assert [row['tool_call_id'] for row in rows] == [f'tool-{i}' for i in ids]
        assert [json.loads(row['content'])['structuredContent']['dispatch'] for row in rows] == dispatches


def test_replan_does_not_swallow_changed_parameters_or_unrelated_tools():
    tool = ValidationTool([None] * 4)
    other = call_chunk(3, '{"x":[true,2]}')
    other['tool_calls'][0]['function']['name'] = 'other__' + TOOL
    wire = run_steps(
        tool, batch(call_chunk(1, '{"x":[true,2]}')), cutoff(2),
        batch(other, call_chunk(4, '{"x":[1,2]}'), call_chunk(5, '{"x":[2,true]}')),
        batch(call_chunk(6, '{"x":[true,2]}')),
    )
    assert json.loads(wire[3][-3]['content'])['outcome'] == 'not_dispatched'
    assert [json.dumps(args['x']) for args in tool.calls] == ['[true, 2]', '[1, 2]', '[2, true]', '[true, 2]']


def test_replan_alias_rejects_conflicting_id_and_reuses_exact_receipt():
    tool = ValidationTool([None] * 3)
    with TestCase().assertRaisesRegex(ModelError, 'reused a tool call ID'):
        run_steps(tool, batch(call_chunk(1)), cutoff(2), batch(call_chunk(3)),
                  batch(call_chunk(3)), batch(call_chunk(3, '{"changed":true}')))
    assert tool.calls == [{}]


def test_replan_retries_only_proven_reads_and_preserves_unknown_outcome():
    # A rejected validation replaces the current validation state.
    tool = ValidationTool(['INVALID_PARAMETER', None])
    wire = run_steps(tool, batch(call_chunk(1)), cutoff(2), batch(call_chunk(3)))
    assert tool.calls == [{}]
    assert next(row for row in reversed(wire[-1]) if row['role'] == 'tool')['content'] == wire[1][-1]['content']

    tool = ValidationTool(['INVALID_PARAMETER', None])
    tool.name = 'read_project_python_log'
    wire = run_steps(tool, batch(call_chunk(1, name=tool.name)), cutoff(2), batch(call_chunk(3, name=tool.name)))
    assert tool.calls == [{}, {}]
    assert json.loads(wire[-1][-1]['content'])['structuredContent']['ok']

    class UncertainTool(ValidationTool):
        async def call(self, args, **kwargs):
            self.calls.append(args)
            return {'outcome': 'unknown'}

    tool = UncertainTool([])
    wire = run_steps(
        tool, batch(call_chunk(1)), cutoff(2), batch(call_chunk(3), call_chunk(4, '{"x":2}')),
        batch(call_chunk(3), call_chunk(5, '{"x":3}')),
    )
    assert tool.calls == [{}]
    for messages in wire[-2:]:
        assert [json.loads(row['content'])['outcome'] for row in messages[-2:]] == ['unknown', 'not_dispatched']
        assert not has_correction(messages)

    class UncertainRead(ValidationTool):
        name = 'read_project_python_log'

        async def call(self, args, **kwargs):
            self.calls.append(args)
            return {'structuredContent': {'outcome': 'unknown'}}

    tool = UncertainRead([])
    wire = run_steps(tool, batch(call_chunk(1, name=tool.name)), cutoff(2), batch(call_chunk(3, name=tool.name)))
    assert tool.calls == [{}]
    assert next(row for row in reversed(wire[-1]) if row['role'] == 'tool')['content'] == wire[1][-1]['content']


def run_http(tools, *steps, agent_type=Agent):
    """Drive Model's actual SSE parser and inspect the next POST after each batch."""
    wire = []
    replies = iter([*steps, ({'content': 'done'}, 'stop')])

    class Server(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            wire.append(json.loads(self.rfile.read(int(self.headers['Content-Length'])))['messages'])
            body = reply(*next(replies)).content
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    async def run(base):
        async with httpx.AsyncClient(trust_env=False, timeout=10) as client:
            model = Model(client, base, 'deepseek-flash', 'offline', thinking='enabled')
            session = Session(id='recovery', messages=[{'role': 'user', 'content': '检查文件'}])
            for tool in tools:
                session.tools[tool.name] = tool
            return await agent_type(model, lambda event: None)._run_model(session, model)

    with ThreadingHTTPServer(('127.0.0.1', 0), Server) as server:
        thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            assert asyncio.run(run(f'http://127.0.0.1:{server.server_port}')) == 'end_turn'
        finally:
            server.shutdown()
            thread.join()
    assert len(wire) == len(steps) + 1
    return {row['tool_call_id']: json.loads(row['content']) for row in wire[-1] if row['role'] == 'tool'}


class AssetTool(ValidationTool):
    def __init__(self, path, name=TOOL):
        super().__init__([])
        self.path = path
        self.name = name

    def chunk(self, index, **options):
        return call_chunk(index, json.dumps({'path': self.path.name, **options}), name=self.name)

    async def call(self, args, **kwargs):
        self.calls.append(args)
        return {'structuredContent': {'ok': self.path.read_text() == 'valid', 'dispatch': len(self.calls)}}


class AppendTool(AssetTool):
    async def call(self, args, **kwargs):
        self.calls.append(args)
        with self.path.open('a') as stream:
            stream.write('+')
        return {'structuredContent': {'ok': not args.get('fail'), 'dispatch': len(self.calls)}}


def test_http_invalidates_observations_across_batches_and_inside_replan(tmp_path):
    path = tmp_path / 'asset.yaml'
    read = AssetTool(path)
    edit = AppendTool(path, 'get_revision')  # Read-like prefix does not grant purity.
    for steps in [
        [batch(read.chunk(1)), batch(edit.chunk(2)), cutoff(3), batch(read.chunk(4))],
        [batch(read.chunk(1), edit.chunk(2)), cutoff(3), batch(edit.chunk(2), read.chunk(4))],
        [batch(read.chunk(1)), cutoff(3), batch(edit.chunk(2), read.chunk(4))],
    ]:
        path.write_text('valid')
        read.calls.clear()
        edit.calls.clear()
        rows = run_http([read, edit], *steps)
        assert path.read_text() == 'valid+'
        assert rows['tool-1']['structuredContent']['ok'] is True
        assert rows['tool-4']['structuredContent'] == {'ok': False, 'dispatch': 2}


def test_http_preserves_earlier_writes_and_post_write_failure_through_aliases(tmp_path):
    path = tmp_path / 'asset.yaml'
    path.write_text('valid')
    read = AssetTool(path)
    edit = AppendTool(path, 'record_revision')
    rows = run_http(
        [read, edit], batch(edit.chunk(1), read.chunk(2)), batch(edit.chunk(3, fail=True)),
        cutoff(4), cutoff(5), batch(edit.chunk(6), edit.chunk(7, fail=True), read.chunk(8)),
        cutoff(9), batch(edit.chunk(10, fail=True), edit.chunk(1), read.chunk(11)),
        batch(edit.chunk(12, fail=True)),  # normal intentional repeat
    )
    assert rows['tool-1'] == rows['tool-6']
    assert rows['tool-3'] == rows['tool-7'] == rows['tool-10'] == {'structuredContent': {'ok': False, 'dispatch': 2}}
    assert rows['tool-8'] == rows['tool-11'] == {'structuredContent': {'ok': False, 'dispatch': 2}}
    assert rows['tool-12']['structuredContent']['dispatch'] == 3
    assert path.read_text() == 'valid+++'


def test_http_exact_id_reserves_one_write_and_extension_cannot_claim_host_contract(tmp_path):
    path = tmp_path / 'asset.yaml'
    path.write_text('valid')
    edit = AppendTool(path, 'read_project_python_log')
    edit.server = object()
    rows = run_http(
        [edit], batch(edit.chunk(1, fail=True), edit.chunk(2, fail=True)),
        cutoff(3), batch(edit.chunk(4, fail=True), edit.chunk(1, fail=True)),
        cutoff(5), batch(edit.chunk(6, fail=True)),
    )
    assert rows['tool-2'] == rows['tool-4'] == rows['tool-6'] == {'structuredContent': {'ok': False, 'dispatch': 2}}
    assert path.read_text() == 'valid++'


def test_http_permission_denial_does_not_invalidate_reads_or_block_retry(tmp_path):
    class AskOnce(Agent):
        def _tool_requires_approval(self, mode, tool_name, tool=None):
            return tool_name == 'append'

        async def _request_tool_permission(self, *args):
            return next(decisions), 'denied'

    decisions = iter([False, True])
    path = tmp_path / 'asset.yaml'
    path.write_text('valid')
    read = AssetTool(path)
    edit = AppendTool(path, 'append')
    rows = run_http(
        [read, edit], batch(read.chunk(1), edit.chunk(2)), cutoff(3),
        batch(read.chunk(4), edit.chunk(5), read.chunk(6)), cutoff(7),
        batch(read.chunk(8), edit.chunk(9)), agent_type=AskOnce,
    )
    assert rows['tool-2']['outcome'] == 'not_dispatched'
    assert rows['tool-1'] == rows['tool-4']
    assert rows['tool-5']['structuredContent']['ok'] is True
    assert rows['tool-6']['structuredContent'] == {'ok': False, 'dispatch': 2}
    assert rows['tool-8'] == rows['tool-6']
    assert rows['tool-9'] == rows['tool-5']
    assert path.read_text() == 'valid+'


def test_http_replayed_failures_do_not_block_fresh_validation(tmp_path):
    path = tmp_path / 'asset.yaml'
    path.write_text('valid')
    edit = AppendTool(path, 'append')
    read = AssetTool(path)
    rows = run_http(
        [edit, read], batch(edit.chunk(1, fail=True)),
        cutoff(2), batch(edit.chunk(3, fail=True)),
        batch(edit.chunk(1, fail=True)), batch(edit.chunk(3, fail=True)),
        cutoff(4), batch(edit.chunk(5, fail=True)),
        cutoff(6), batch(edit.chunk(7, fail=True), read.chunk(8)),
    )
    assert path.read_text() == 'valid+' and len(edit.calls) == 1
    for index in (1, 3, 5, 7):
        assert rows[f'tool-{index}']['structuredContent'] == {'ok': False, 'dispatch': 1}
    assert read.calls == [{'path': path.name}]
    assert rows['tool-8']['structuredContent'] == {'ok': False, 'dispatch': 1}


def has_correction(messages):
    return any(row['role'] == 'user' and row['content'].startswith('<turn-context>') and '连续工具调用失败' in row['content'] for row in messages)


def test_guidance_tracks_only_dispatched_results_and_resets_on_real_success():
    tool = ValidationTool(['FIRST', 'SECOND', None, 'SECOND'])
    wire = run_steps(
        tool, batch(call_chunk(1)), cutoff(2), batch(call_chunk(3)),
        batch(call_chunk(1), call_chunk(4, name='missing_tool')),
        batch(call_chunk(5)), batch(call_chunk(6)), batch(call_chunk(3)), batch(call_chunk(7)),
    )
    assert len(tool.calls) == 4
    assert json.loads(wire[4][-1]['content'])['outcome'] == 'not_dispatched'
    assert [i for i, messages in enumerate(wire) if has_correction(messages)] == [5]


def test_real_success_resets_the_same_error_streak():
    tool = ValidationTool(['INVALID_PARAMETER'] * 5 + [None] + ['INVALID_PARAMETER'] * 5)
    wire = run_steps(tool, *(batch(call_chunk(i)) for i in range(1, 12)))
    assert len(tool.calls) == 11
    assert [i for i, messages in enumerate(wire) if has_correction(messages)] == [2, 3, 4, 5, 8, 9, 10, 11]


def test_replayed_success_does_not_clear_guidance_or_delay_six_actual_failures():
    tool = ValidationTool([None] + ['INVALID_PARAMETER'] * 7)
    tool.name = 'record_revision'  # A write receipt survives subsequent dispatches.

    def step(index, value):
        return call_chunk(index, json.dumps({'value': value}), name=tool.name)

    steps = iter([
        batch(step(1, 'saved')), batch(step(2, 'bad'), step(3, 'bad')),
        batch(step(1, 'saved')), cutoff(4), batch(step(5, 'saved')),
        batch(*(step(i, 'bad') for i in range(6, 11))),
        ({'content': 'unexpected continuation'}, 'stop'),
    ])
    wire = []

    def handler(request):
        wire.append(json.loads(request.content)['messages'])
        return reply(*next(steps))

    stop, session = run_agent(handler, tool, model_name='deepseek-flash', thinking='enabled')
    assert stop == 'end_turn' and len(wire) == 6
    assert tool.calls == [{'value': 'saved'}] + [{'value': 'bad'}] * 6
    assert all(has_correction(messages) for messages in wire[2:])
    assert next(row for row in reversed(wire[-1]) if row['role'] == 'tool')['content'] == wire[1][-1]['content']
    assert session.messages[-2]['tool_call_id'] == 'tool-10'
    assert json.loads(session.messages[-2]['content'])['outcome'] == 'not_dispatched'
    assert '连续六次' in session.messages[-1]['content']


def test_truncated_first_request_cannot_replay_from_another_turn_or_session():
    tool = ValidationTool([None] * 3)
    replies = iter([cutoff(1), batch(call_chunk(2)), ({'content': '已校验'}, 'stop')] * 3)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: reply(*next(replies)))) as client:
            model = Model(client, 'https://api.deepseek.com', 'deepseek-flash', 'fixture', thinking='enabled')
            agent = Agent(model, lambda event: None)
            first = Session(id='first')
            for session in (first, first, Session(id='second')):
                session.tools[TOOL] = tool
                session.always_allowed_tools.add(TOOL)
                session.messages.append({'role': 'user', 'content': '再次校验'})
                assert await agent._run_model(session, model) == 'end_turn'

    asyncio.run(run())
    assert tool.calls == [{}] * 3


def test_repeated_tool_failure_injects_guidance_and_stops_at_six():
    requests = []
    tool = ValidationTool(['INVALID_PARAMETER'] * 6)

    def handler(request):
        requests.append(json.loads(request.content))
        return reply(call_chunk(len(requests), json.dumps({'attempt': len(requests)})), 'tool_calls')

    stop, session = run_agent(handler, tool)
    assert stop == 'end_turn'
    assert len(tool.calls) == len(requests) == 6
    assert any('field_corrections' in row['content'] and 'import_solver_case' in row['content']
               for row in requests[2]['messages'] if row['role'] == 'user' and row['content'].startswith('<turn-context>'))
    assert 'INVALID_PARAMETER' in session.messages[-1]['content']
    assert '连续六次' in session.messages[-1]['content']
