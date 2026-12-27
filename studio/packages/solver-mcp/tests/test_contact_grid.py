"""CPU-only CAD contact grading and draft preview contract."""
import hashlib
import json
from pathlib import Path
from uuid import uuid4

import numpy as np
import pytest

from tianix_solver_mcp import integration_tools as tools


def _features():
    return [dict(id=name, kind='box', width_mm=size, depth_mm=size, height_mm=size,
                 origin_mm=[-size / 2] * 3) for name, size in [('tool', 10), ('bulk', 300)]]


@pytest.fixture
def scene(tmp_path, monkeypatch):
    pytest.importorskip('OCP')
    from particraft_cad.service import dispatch
    monkeypatch.setenv('PARTICRAFT_EDITION', 'preprocessing')
    doc = dispatch(tmp_path, dict(action='create_model', operation_id=str(uuid4()),
                                  features=_features()))['result']['document']
    return dict(document_id=doc['id'], expected_revision=1, spacing_mm=2, validate=False,
                parts=[dict(name='tool', role='rigid', feature_ids=['tool'],
                            initial_pose=dict(translation_m=[.02, 0, 0])),
                       dict(name='bulk', role='solid', feature_ids=['bulk'], allow_analytic=False)],
                contact_grading=dict(estimate_only=True, padding_mm=0))


def test_contact_plan(tmp_path, scene):
    result = tools.invoke(tmp_path, 'compose_solver_case', scene)
    assert result['status'] == 'estimated' and not result['submittable']
    plan = result['grid_plan']
    assert plan['candidate_upper_bound'] == np.prod(plan['cells']) * 8
    np.testing.assert_allclose(np.array(plan['fine_bounds_m'])[:, 0], [.015, .025])
    for i, nodes in enumerate(plan['grid']['axes_m'].values()):
        h = np.diff(nodes)
        np.testing.assert_allclose([nodes[0], nodes[-1]], [-.15, .15])
        assert np.all(h > 0) and np.max(np.abs(np.diff(np.log(h)))) <= np.log(1.35) + 1e-10
        lo, hi = np.array(plan['fine_bounds_m'])[:, i]
        assert max(h[(nodes[:-1] < hi) & (nodes[1:] > lo)]) <= .0020000001
    scene['contact_grading'] = dict(candidate_budget=500)
    assert tools.invoke(tmp_path, 'compose_solver_case', scene)['status'] == 'over_budget'
    with pytest.raises(ValueError, match='contact_grading'):
        tools.invoke(tmp_path, 'compose_solver_case', dict(scene, grid_mode='uniform'))
    scene.pop('contact_grading')
    with pytest.raises(ValueError, match='27000000'):
        tools.invoke(tmp_path, 'compose_solver_case', dict(scene, grid_mode='uniform'))
    assert not list(tmp_path.rglob('*.npz'))


def test_stale_draft(tmp_path, scene):
    path = tmp_path / 'input.json'
    path.write_text(json.dumps(dict(schema_version=1, mpm={}, grid={})))
    args = dict(input_path=str(path), document_id=scene['document_id'], expected_revision=2)
    with pytest.raises(ValueError, match='修订'):
        tools.invoke(tmp_path, 'show_solver_input_preview', args)
    with pytest.raises(ValueError, match='输入文件'):
        tools.invoke(tmp_path, 'show_solver_input_preview', dict(args, input_sha256='bad'))


def test_published_draft(tmp_path, scene, monkeypatch):
    from particraft_cad import preprocess
    monkeypatch.setattr(tools, '_client', lambda root: (None, tools._load(root)))
    asset = tmp_path / 'extra.dat'
    asset.write_bytes(b'asset')
    digest = hashlib.sha256(asset.read_bytes()).hexdigest()
    tools._save(tmp_path, dict(validation_id='old', validations={'old': {}}, title='test',
                               asset_sources={'extra': dict(path=str(asset), role='extra', sha256=digest)}))
    tools.invoke(tmp_path, 'compose_solver_case', scene)
    assert tools._load(tmp_path)['validation_id'] == 'old'
    scene.pop('contact_grading')
    scene.update(spacing_mm=30, assets=[dict(artifact_id='extra', role='extra', sha256=digest)],
                 parts=[dict(name='bulk', role='solid', feature_ids=['bulk'])])
    draft = tools.invoke(tmp_path, 'compose_solver_case', scene)
    request = draft['preview_request']
    result = tools.invoke(tmp_path, 'show_solver_input_preview', request)
    assert result['ok'] and result['displayed'], result
    assert result['cells'] > 0 and result['particles'] == result['sampled_particles'] > 0
    assert result['solver_validation'] == 'not_run' and not result['submittable']
    assert any(row.get('manifest_path') == result['view_request']['manifest_path']
               for row in preprocess.published_datasets(tmp_path, {}))

    state = tools._load(tmp_path)
    monkeypatch.setattr(tools, 'preprocessing_only', lambda: False)
    monkeypatch.setattr(tools, '_check_local_cuda_for_submission', lambda client, vid: {'stopped': vid})
    with pytest.raises(ValueError, match='校验当前输入'):
        tools._submit(tmp_path, None, state, {}, None)
    assert tools._submit(tmp_path, None, state, {'validation_id': 'old'}, None) == {'stopped': 'old'}

    from particraft_cad.service import dispatch
    monkeypatch.setattr(tools, 'preprocessing_only', lambda: True)
    dispatch(tmp_path, dict(action='replace_model', operation_id=str(uuid4()), features=_features(),
                            document_id=scene['document_id'], expected_revision=1))
    new = tools.invoke(tmp_path, 'compose_solver_case', dict(scene, expected_revision=2))['preview_request']
    assert new['input_sha256'] == request['input_sha256']
    assert tools.invoke(tmp_path, 'show_solver_input_preview', new)['displayed']
    state = tools._load(tmp_path)
    state.update(validation_id='new', validations={'new': {}, 'old': {}})
    tools._save(tmp_path, state)
    with monkeypatch.context() as other:
        other.setenv('PARTICRAFT_STUDIO_SESSION_ID', 'other')
        with pytest.raises(ValueError, match='工作区'):
            tools.invoke(tmp_path, 'show_solver_input_preview', new)
    for revision in (1, 2):
        with pytest.raises(ValueError, match='修订'):
            tools.invoke(tmp_path, 'show_solver_input_preview', dict(request, expected_revision=revision))
    asset.write_bytes(b'changed')
    with pytest.raises(ValueError, match='资产'):
        tools.invoke(tmp_path, 'show_solver_input_preview', new)
    path = Path(new['input_path'])
    path.write_bytes(path.read_bytes() + b' ')
    with pytest.raises(ValueError, match='输入文件'):
        tools.invoke(tmp_path, 'show_solver_input_preview',
                     dict(new, input_sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
    assert tools._load(tmp_path) == state
