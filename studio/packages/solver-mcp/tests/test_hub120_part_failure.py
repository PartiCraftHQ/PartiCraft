"""CAD preparation errors through Studio MCP and the model text mirror."""
from contextlib import nullcontext
import json

import pytest

from tianix_solver_mcp import integration_tools as tools, studio_mcp as m


def test_part_failure_mcp(tmp_path, monkeypatch):
    from particraft_agent.agent import Agent, extract_tool_images

    issues = [dict(code=f'bad_{i}', field_path='/parts/1/spacing_mm', message='too coarse',
                   hint='reduce spacing_mm') for i in range(200)]
    failure = dict(ok=False, code='empty_discretization', summary='empty',
                   details=dict(issues=issues, token='hidden123',
                                nested=[dict(private_key='pk123', access_key='ak123', auth='auth123',
                                             author='CAD', material_key='steel', note='accessKey=bad123')],
                                location=r'C:\Users' + r'\local123\box.step',
                                message='Bearer secret123', parameters=dict(huge='x'*50000)))
    monkeypatch.setattr(tools, '_resolve_active_cad_document', lambda *a: ('fake', 1))
    monkeypatch.setattr(m.precision_cad, 'invoke', lambda *a, **kw: failure)
    monkeypatch.setattr(m.shared, '_project_root', lambda: tmp_path)
    monkeypatch.setattr(m.StudioAdapter, 'conversation', lambda *a: nullcontext())
    monkeypatch.setattr(m.StudioAdapter, 'workflow', lambda *a: {})
    args = dict(parts=[dict(name='water', role='fluid'), dict(name='wall', role='rigid')], validate=False)
    calls = iter([dict(id=1, method='tools/call', params=dict(name='compose_solver_case', arguments=args)), None])
    replies = []
    monkeypatch.setattr(m.shared, '_read_message', lambda *a: next(calls))
    monkeypatch.setattr(m.shared, '_reply', lambda i, result: replies.append(result))
    m.main()
    raw, = replies
    structured = raw['structuredContent']
    assert structured['code'] == 'empty_discretization', structured
    detail = structured['details']
    assert detail['part_id'] == 'wall' and detail['part_path'] == 'parts[1]'
    assert detail['field_path'] == '/parts/1/spacing_mm'
    assert detail['issue_count'] == 200
    receipt = (tmp_path / detail['details_path']).read_text('utf8')
    assert json.loads(receipt)['diagnostic']['details']['issues'] == issues
    nested = json.loads(receipt)['diagnostic']['details']['nested'][0]
    assert nested['author'] == 'CAD' and nested['material_key'] == 'steel'
    for secret in ('pk123', 'ak123', 'auth123', 'bad123', 'hidden123', 'secret123', 'local123', 'huge'):
        assert secret not in receipt + json.dumps(raw)
    clean, _, _ = extract_tool_images(raw)
    for payload in (raw['content'], Agent._deduplicate_mcp_outcome_mirror(clean)):
        text = json.dumps(payload)
        assert len(text) < 5000
        for key in ('wall', 'empty_discretization', 'bad_0', 'bad_199', 'reduce spacing_mm', detail['details_path']):
            assert key in text


def test_no_receipt_on_success_and_write_failure_preserves_error(tmp_path, monkeypatch):
    tools._check_part_preparation(tmp_path, 0, 'water', dict(ok=True))
    assert not list(tmp_path.iterdir())

    def denied(*args):
        raise PermissionError()

    monkeypatch.setattr(tools, 'atomic_json', denied)
    with pytest.raises(ValueError) as caught:
        tools._check_part_preparation(tmp_path, 0, 'water', dict(ok=False, summary='empty'))
    assert caught.value.details['receipt_available'] is False
    assert caught.value.details['field_path'] == 'parts[0]'


def test_empty_distribution_guide(tmp_path):
    warning = dict(code='empty', message='reduce spacing_mm to 0.1')
    failure = dict(ok=False, code='empty_discretization', summary=warning['message'],
                   discretization_guide=dict(warnings=[warning]))
    with pytest.raises(ValueError) as caught:
        tools._check_part_preparation(tmp_path, 3, 'liquid', failure)
    details = caught.value.details
    assert details['field_path'] == 'parts[3].spacing_mm'
    assert details['next_step'] == warning['message']
    assert details['issues'] == [warning]
