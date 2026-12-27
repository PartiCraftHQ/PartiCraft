"""Regression paths for stale submissions, imported geometry and CPU child environments."""
import json
import sys
from pathlib import Path
from uuid import uuid4

import pytest
import yaml

from tianix_solver_mcp import input_preview, integration_tools as tools, precision_cad, project_python
from tianix_solver_mcp import studio_workflow_tools as workflow
from test_integration_tools import PublicClient, validate


@pytest.fixture
def client(tmp_path, monkeypatch):
    client = PublicClient()
    tools._save(tmp_path, dict(workspace_id=client.workspace_id))
    monkeypatch.setattr(tools, '_client', lambda root: (client, tools._load(root)))
    return client


def _legacy_case(root, shape='circle_xz'):
    case = dict(grid=dict(nx=40, ny=1, nz=40, Lx=5., Ly=.05, Lz=5., origin=[-2.5, 0, -2.5]),
                particles=dict(enabled=False),
                water=dict(enabled=True, box=[-1., 0., -1., 1., .05, 1.],
                           flow=dict(initial_shape=shape, initial_center=[0., .025, 0.], initial_radius=1.)),
                solver=dict(total_time=1., initial_dt=.01))
    (root / 'case.yaml').write_text(json.dumps(case), encoding='utf8')
    return dict(case_path='case.yaml')


def _assert_stale(reply, identity):
    assert not reply['ok'] and reply['submitted'] is False
    assert reply['code'] == 'STALE_VALIDATION_AFTER_UNAPPLIED_EDIT'
    assert reply['validation_id'] == identity
    assert 'validate_solver_input' in reply['next_step']
    return reply['validation_stale_reason']


def test_import_then_failed_validate_and_compose_require_explicit_opt_in(tmp_path, client):
    args = _legacy_case(tmp_path)
    imported = tools.invoke(tmp_path, 'import_solver_case', args)
    identity = imported['validation_id']
    assert imported['ok'] and identity
    client.valid = False
    assert not validate(tmp_path)['ok']
    client.valid = True
    with pytest.raises(ValueError):
        tools.invoke(tmp_path, 'compose_solver_case', dict(parts=[]))
    for flag in (None, False, 'true', 1):
        opts = {} if flag is None else dict(allow_previous_validated=flag)
        refused = tools.invoke(tmp_path, 'submit_solver_job', dict(validation_id=identity, **opts))
        reasons = _assert_stale(refused, identity)
        assert [event['tool'] for event in reasons] == ['validate_solver_input', 'compose_solver_case']
        assert all(event['reason'] == 'edit_failed' for event in reasons)
    assert not any('key' in req for req in client.requests)
    assert tools.invoke(tmp_path, 'submit_solver_job', dict(validation_id=identity, allow_previous_validated=True))['ok']
    assert client.requests[-1]['validation_id'] == identity
    _assert_stale(tools.invoke(tmp_path, 'submit_job', dict(validation_id=identity)), identity)
    assert tools.invoke(tmp_path, 'import_solver_case', args)['ok']
    assert tools.invoke(tmp_path, 'submit_solver_job', dict(validation_id=identity))['ok']


def test_early_workflow_failure_and_distinct_workspace(tmp_path, client, monkeypatch):
    identity = validate(tmp_path)['validation_id']
    other = tmp_path / 'another-session'
    other.mkdir()
    tools._save(other, dict(workspace_id=client.workspace_id))
    validate(other)
    monkeypatch.setattr(workflow.shared, '_project_root', lambda: tmp_path)
    host = workflow.WorkflowTools()
    blocked = dict(ok=False, status='model_required')
    monkeypatch.setattr(host, 'require_simulation_geometry', lambda *_: (None, blocked), raising=False)
    monkeypatch.setattr(host, 'user_intent', lambda *_: dict(hold=False), raising=False)
    assert host.public_solver_invoke('validate_solver_input', dict(parameters={}), {}) == blocked
    reasons = _assert_stale(host.public_solver_invoke('submit_solver_job', dict(validation_id=identity), {}), identity)
    assert reasons[0]['status'] == 'model_required'
    assert tools.invoke(other, 'submit_solver_job', dict(validation_id=identity))['ok']
    with pytest.raises(yaml.YAMLError):
        host.public_solver_invoke('validate_solver_input', dict(input_yaml='grid: ['), {})
    events = _assert_stale(host.public_solver_invoke('submit_solver_job', dict(validation_id=identity), {}), identity)
    assert len(events) == 2 and events[-1]['reason'] == 'edit_failed'
    assert validate(tmp_path)['ok']
    assert tools.invoke(tmp_path, 'submit_solver_job', dict(validation_id=identity))['ok']


def test_changed_cad_head_blocks_old_validation_and_replay_does_not(tmp_path, client):
    pytest.importorskip('OCP')
    identity = validate(tmp_path)['validation_id']
    create = dict(operation_id=str(uuid4()), variables={'width': 12}, features=[
        dict(id='block', kind='box', width_mm={'parameter': 'width'}, depth_mm=10, height_mm=20)])
    doc = precision_cad.invoke(tmp_path, 'create_precision_cad_model', create)['document']
    events = _assert_stale(tools.invoke(tmp_path, 'submit_solver_job', {}), identity)
    assert events[0]['document_id'] == doc['id'] and events[0]['revision'] == 1
    validate(tmp_path)
    edit = dict(operation_id=str(uuid4()), document_id=doc['id'], expected_revision=1, name='width', value=15)
    precision_cad.invoke(tmp_path, 'set_precision_cad_parameter', edit)
    events = _assert_stale(tools.invoke(tmp_path, 'submit_solver_job', dict(validation_id=identity)), identity)
    assert len(events) == 1 and events[0]['parameter'] == 'width' and events[0]['revision'] == 2
    validate(tmp_path)
    precision_cad.invoke(tmp_path, 'set_precision_cad_parameter', edit)
    assert tools.invoke(tmp_path, 'submit_solver_job', dict(validation_id=identity))['ok']


def test_axes_type_error_before_preview_and_solver(tmp_path, client):
    grid = dict(axes_m=[[0, 1], [0, 1], [0, 1]])
    assert input_preview.domain(dict(grid=grid)) is None
    identity = validate(tmp_path)['validation_id']
    calls = len(client.requests)
    (tmp_path / 'preview.json').write_text(json.dumps(dict(schema_version=1, grid=grid, fluid={})), encoding='utf8')
    for name, args in (
        ('show_solver_input_preview', dict(input_path='preview.json')),
        ('validate_solver_input', dict(parameters=dict(grid=grid))),
        ('validate_solver_input', dict(input_yaml='grid: {axes_m: [[0, 1], [0, 1], [0, 1]]}')),
        ('compose_solver_case', dict(overrides=dict(grid=grid))),
        ('import_solver_case', dict(**_legacy_case(tmp_path), overrides=dict(grid=grid))),
    ):
        error = tools.invoke(tmp_path, name, args)
        assert error['ok'] is False and error['code'] == 'INPUT_FIELD_TYPE_ERROR'
        issue = error['issues'][0]
        assert issue['path'] == 'grid.axes_m' and issue['expected'] == 'object' and issue['actual'] == 'list'
        assert set(error['field_corrections'][0]['example']) == set('xyz')
    assert len(client.requests) == calls
    _assert_stale(tools.invoke(tmp_path, 'submit_solver_job', dict(validation_id=identity)), identity)


@pytest.mark.parametrize('shape', ['circle_xz', 'cylinder', 'sphere'])
def test_subregion_summary_uses_effective_filter(tmp_path, client, shape):
    args = _legacy_case(tmp_path, shape)
    result = tools.invoke(tmp_path, 'import_solver_case', dict(**args, validate=False,
                          overrides=dict(fluid=dict(flow=dict(initial_radius=.875)))))
    assert result['legacy_migration']['fluid_geometry_filter'] == dict(
        shape=shape, radius_m=.875, center_m=[0., .025, 0.])
    assert all(value in result['summary'] for value in (shape, '0.875', '0.025'))


def test_project_python_inherits_only_explicit_cuda_mask(tmp_path, monkeypatch):
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES', '-1')
    monkeypatch.setenv('SENSITIVE_TEST_KEY', 'secret')
    child = project_python._environment(tmp_path, Path(sys.executable))
    assert child['CUDA_VISIBLE_DEVICES'] == '-1' and 'SENSITIVE_TEST_KEY' not in child
    monkeypatch.delenv('CUDA_VISIBLE_DEVICES')
    assert 'CUDA_VISIBLE_DEVICES' not in project_python._environment(tmp_path, Path(sys.executable))


@pytest.mark.parametrize('suffix', ['.obj', '.stl'])
def test_offline_surface_import_and_idempotent_prepare_registration(tmp_path, monkeypatch, suffix):
    import struct
    from tianix_solver_sdk.integration import SolverIntegrationError

    source = tmp_path / ('hull' + suffix)
    if suffix == '.obj':
        source.write_text(
            'v 0 0 0\nv 1 0 0\nv 0 1 0\nv 0 0 1\nf 1 2 3\nf 1 2 4\nf 2 3 4\nf 3 1 4\n',
            encoding='utf8',
        )
    else:
        source.write_bytes(bytes(80) + struct.pack('<I12fH', 1, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0))

    online_state = {'available': False, 'calls': 0}

    def fake_register(root, tool_name, args):
        assert tool_name == 'register_solver_asset'
        online_state['calls'] += 1
        if not online_state['available']:
            raise SolverIntegrationError(None, {'code': 'SOLVER_SERVICE_UNAVAILABLE'})
        return {
            'ok': True,
            'document_asset': {
                'artifact_id': f'surface-{online_state["calls"]}',
                'role': args['role'],
            },
        }

    monkeypatch.setattr(tools, 'invoke', fake_register)

    imported = precision_cad.invoke(
        tmp_path,
        'import_precision_cad_geometry',
        dict(operation_id=str(uuid4()), source_path=source.name, role_tag='hull'),
    )
    assert imported['ok'] is True
    assert imported['representation'] == 'rigid_surface_npz'
    assert imported['solver_asset_registered'] is False
    assert imported['solver_asset_pending_reason'] == 'SOLVER_SERVICE_UNAVAILABLE'
    assert 'document_asset' not in imported

    doc = imported['document']
    online_state['available'] = True
    prepared = precision_cad.invoke(
        tmp_path,
        'prepare_precision_cad_solver_assets',
        dict(
            operation_id=str(uuid4()),
            document_id=doc['id'],
            expected_revision=doc['revision'],
            role='rigid',
            feature_ids=['hull'],
        ),
    )
    assert prepared['ok'] is True
    assert prepared['solver_asset_registered'] is True
    assert prepared['document_asset']['role'] == 'hull'
    assert 'solver_asset_pending_reason' not in prepared
