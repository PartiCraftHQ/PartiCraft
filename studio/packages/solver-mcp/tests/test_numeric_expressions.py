"""Pure arithmetic and actual Studio dispatch, with no project side effects."""
import builtins
import hashlib
import io
import json
import math
import os
from pathlib import Path
import socket
import subprocess
import sys
import urllib.request

import pytest

from tianix_solver_mcp import numeric_expressions as calc
from tianix_solver_mcp.studio_adapter import StudioAdapter
from test_studio_tool_inventory import studio_tool_inventory


def evaluate(*expressions, bindings=None):
    return calc.evaluate(dict(bindings=bindings or {}, expressions=[
        dict(name='v' + str(i), expression=value) for i, value in enumerate(expressions)]))


def test_ordered_results_and_real_strict_relations_preserve_small_positive_values():
    result = calc.evaluate(dict(bindings=dict(a=3, b=4, tiny=1e-14), expressions=[
        dict(name='distance', expression='hypot(a,b)'),
        dict(name='delta', expression='distance - 5'),
        dict(name='touch', expression='delta == 0'),
        dict(name='positive', expression='tiny > 0'),
        dict(name='strict', expression='delta > 0'),
        dict(name='joint', expression='touch and positive and not strict'),
    ]))
    assert result['ok'] and result['status'] == 'completed'
    assert [row['value'] for row in result['results']] == [5, 0, True, True, False, True]
    assert result['bindings']['tiny'] == 1e-14
    assert 'no implicit units/tolerance' in result['numeric_semantics']


def test_finite_math_functions_and_formula_substitution():
    result = evaluate('pi * 7**2', 'sqrt(9) + abs(-2)', 'sin(pi/2)',
        'atan2(1,1)', 'log(e)', 'min(4,2,5)', 'max(-2,3)', 'floor(2.8)+ceil(2.1)',
        '7//2', '7%2', '0 < 1 < 2')
    assert result['ok']
    values = [r['value'] for r in result['results']]
    assert values == pytest.approx([math.pi*49, 5, 1, math.pi/4, 1, 2, 3, 5, 3, 1, True])


@pytest.mark.parametrize('source', [
    '__import__("os").system("x")', 'open("x","w")', 'getattr(1,"real")',
    '(1).__class__', '[1][0]', '[x for x in (1,2)]', '(lambda:1)()',
    'sqrt.__call__(4)', 'sqrt(x=4)', 'sqrt(*[4])', 'sqrt(**{})',
    '(x:=1)', '1 if True else 2', '{1:2}', '"x"*200', 'None',
    '1 << 999999', '2 ^ 3', 'True+1', 'sqrt(True)', '1 and 2',
])
def test_rejects_code_objects_io_and_non_numeric_constructs(source):
    result = evaluate(source)
    assert result['ok'] is False and result['status'] == 'partial_error'
    assert 'error' in result['results'][0] and 'value' not in result['results'][0]


@pytest.mark.parametrize(('source', 'code'), [
    ('1/0', 'division_by_zero'), ('3%0', 'division_by_zero'),
    ('sqrt(-1)', 'numeric_domain'), ('log(0)', 'numeric_domain'),
    ('1e309', 'non_finite'), ('1e308*1e308', 'non_finite'),
    ('exp(10000)', 'numeric_domain'), ('2**1000000000', 'budget_exceeded'),
    ('10**1000', 'numeric_domain'), ('unknown+1', 'unknown_name'),
])
def test_math_errors_are_actual_errors_not_success_or_missing_values(source, code):
    result = evaluate(source, '2+2')
    assert result['results'][0]['error']['code'] == code
    assert result['results'][1]['value'] == 4
    assert result['ok'] is False


def test_unsuccessful_binding_cannot_look_like_a_computed_value():
    result = calc.evaluate(dict(expressions=[dict(name='failed', expression='1/0'),
        dict(name='dependent', expression='failed+1')]))
    assert [r['error']['code'] for r in result['results']] == ['division_by_zero', 'unknown_name']


@pytest.mark.parametrize('args', [
    {}, {'expressions': []}, {'expressions': [dict(name='a', expression='1')]*33},
    {'bindings': {'a': float('nan')}, 'expressions': [dict(name='b', expression='a')]},
    {'bindings': {'a': float('inf')}, 'expressions': [dict(name='b', expression='a')]},
    {'bindings': {'a': True}, 'expressions': [dict(name='b', expression='a')]},
    {'bindings': {'pi': 2}, 'expressions': [dict(name='a', expression='1')]},
    {'bindings': {'x': 2}, 'expressions': [dict(name='x', expression='3')]},
    {'expressions': [dict(name='__x', expression='1')]},
    {'expressions': [dict(name='a', expression='1', extra=2)]},
    {'expressions': [dict(name='a', expression='1'*513)]},
    {'expressions': [dict(name='v'+str(i), expression='1'*300) for i in range(28)]},
    {'expressions': [dict(name='a', expression='1')], 'source': 'print(1)'},
])
def test_rejects_invalid_requests_and_total_resource_budgets(args):
    with pytest.raises(ValueError): calc.evaluate(args)


def test_depth_and_node_bombs_return_errors_without_computing_them():
    # Redundant parentheses disappear from the AST; exceed the parser nesting
    # guard as well as exercising real unary/operator AST depth/node budgets.
    for source in ['-'*100+'1', '+'.join(['1']*130), '('*250+'1'+')'*250]:
        result = evaluate(source)
        assert not result['ok'] and result['results'][0]['error']['code'] in ('budget_exceeded', 'invalid_expression')


def test_total_ast_budget_is_shared_across_individually_small_expressions():
    expression = '1'
    for _ in range(6): expression = '(' + expression + '+' + expression + ')'
    result = evaluate(*([expression]*32))
    assert result['results'][0]['value'] == 64
    assert result['results'][-1]['error']['code'] == 'budget_exceeded'
    assert not result['ok']


def inventory(root):
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in root.rglob('*') if p.is_file()}


def test_dispatch_is_memory_only_even_when_all_project_io_process_network_and_exec_are_forbidden(monkeypatch, tmp_path):
    (tmp_path/'original.txt').write_text('unchanged', encoding='utf8')
    before = inventory(tmp_path)
    adapter = StudioAdapter.__new__(StudioAdapter)
    def forbidden(*_args, **_kwargs): raise AssertionError('Calculator attempted an I/O or execution side effect')
    with monkeypatch.context() as patch:
        for owner, names in [(builtins, ['open', 'eval', 'exec']), (io, ['open']),
            (os, ['open', 'system', 'getenv']), (subprocess, ['Popen', 'run', 'call', 'check_output']),
            (socket, ['socket', 'create_connection']), (urllib.request, ['urlopen']),
            (Path, ['open', 'read_bytes', 'read_text', 'write_bytes', 'write_text', 'mkdir', 'unlink', 'rename'])]:
            for name in names: patch.setattr(owner, name, forbidden)
        patch.setattr(adapter, 'workflow', forbidden)
        result = adapter.invoke(calc.TOOL_NAME, dict(expressions=[dict(name='answer', expression='sqrt(81)')]))
        attack = adapter.invoke(calc.TOOL_NAME, dict(expressions=[dict(name='attack', expression='open("x","w")')]))
    assert result['results'][0]['value'] == 9 and not attack['ok']
    assert inventory(tmp_path) == before


def test_real_stdio_discovery_annotations_and_call_make_no_project_files(tmp_path):
    tools = studio_tool_inventory()
    tool = next(t for t in tools if t['name'] == calc.TOOL_NAME)
    assert tool['annotations'] == calc.ANNOTATIONS
    assert tool['inputSchema'] == calc.INPUT_SCHEMA
    project = tmp_path/'project'; directory = project/'conversations'/'one'; directory.mkdir(parents=True)
    (directory/'conversation.json').write_text(json.dumps(dict(sessionId='numeric-test', project=dict(rootPath=str(project)))), encoding='utf8')
    before = inventory(tmp_path)
    source = Path(__file__).resolve().parents[3]
    command = 'import sys; sys.path[:0]=sys.argv[1:]; from tianix_solver_mcp.studio_mcp import main; main()'
    request = dict(jsonrpc='2.0', id=5, method='tools/call', params=dict(name=calc.TOOL_NAME,
        arguments=dict(expressions=[dict(name='gap', expression='1e-12'), dict(name='noncontact', expression='gap > 0')]),
        _meta={'agent-session-id':'numeric-test','agent-working-dir':str(directory)}))
    process = subprocess.run([sys.executable, '-I', '-B', '-X', 'utf8', '-c', command,
        str(source/'packages/solver-mcp/src'), str(source/'packages/solver-sdk/src'),
        str(source/'packages/solver-adapter-sdk/src'), str(source/'packages/preprocessing/src')],
        input=json.dumps(request)+'\n', capture_output=True, text=True, encoding='utf8', timeout=15)
    assert process.returncode == 0, process.stderr
    response = json.loads(process.stdout)['result']
    body = response['structuredContent']
    assert body['ok'] and body['results'][1]['value'] is True
    assert inventory(tmp_path) == before
