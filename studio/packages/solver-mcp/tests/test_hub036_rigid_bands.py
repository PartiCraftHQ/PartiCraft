"""Frozen rigid instances drive both mesh display and t=0 grid refinement."""
import hashlib
from copy import deepcopy

import numpy as np
import pytest

from particraft_preprocessing import octree_preview
from tianix_solver_mcp import input_preview


@pytest.fixture
def sample(tmp_path):
    vertices, triangles = input_preview._box_mesh(np.zeros(3), np.array([.1, .2, .1]))
    path = tmp_path / 'closed.npz'
    np.savez(path, vertices=vertices, triangles=triangles)
    asset = dict(role='probe', artifact_id='registered', sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    doc = dict(document_assets=[asset], asset_sources={'registered': dict(asset, path=str(path))})
    target = dict(id='tool', mesh='asset:probe', motion=dict(kind='fixed'),
                  initial_pose=dict(translation_m=[2.1, .3, .4], quaternion_wxyz=[0, 0, 0, 1]))
    band = dict(rigid='tool', bands=[dict(level=1, distance_m=.12), dict(level=2, distance_m=.04)])
    grid = dict(kind='octree', cells=[4, 1, 1], lengths_m=[4, 1, 1], max_level=2,
                adapt=dict(every_steps=2, rigid_surface=band))
    case = dict(grid=grid, rigids=[target], time=dict(max_dt_s=.5),
                fluid=dict(initial=dict(kind='box', bounds_m=[0, 0, 0, 4, 1, 1], npp_cell=8)))
    return case, doc


def preview(root, case, doc):
    path, manifest = input_preview._unified_preview(root, case, 'test', '', **doc)
    assert manifest['particles']['count'] == 32
    lower = np.load(path.parent / 'octree_leaf_lower.npy')
    sizes = np.load(path.parent / 'octree_leaf_size.npy')
    level = np.load(path.parent / 'octree_leaf_level.npy')
    assert np.prod(sizes, axis=1).sum() == pytest.approx(4)
    return manifest, path.parent, np.column_stack((lower, sizes, level))


def test_named_instance_transform_and_sweep(tmp_path, sample):
    pytest.importorskip('vtkmodules.vtkFiltersCore')
    case, doc = sample
    target = case['rigids'][0]
    m, folder, fixed = preview(tmp_path, case, doc)
    assert 'warnings' not in m
    v = np.load(folder / m['rigids'][0]['vertices'])
    np.testing.assert_allclose(v.min(axis=0), [2, .1, .4])
    np.testing.assert_allclose(v.max(axis=0), [2.1, .3, .5])
    case['rigids'].insert(0, dict(target, id='other', initial_pose=dict(translation_m=[.1, .2, .3])))
    m, _, both = preview(tmp_path, case, doc)
    assert len(m['rigids']) == 2
    np.testing.assert_array_equal(fixed, both)
    target['motion'] = dict(kind='constant_velocity', velocity_m_s=[-1.6, 0, 0])
    _, _, swept = preview(tmp_path, case, doc)
    assert min(swept[swept[:, -1] == 2, 0]) < min(fixed[fixed[:, -1] == 2, 0])
    target['mesh'] = doc['asset_sources']['registered']['path']
    np.testing.assert_array_equal(preview(tmp_path, case, doc)[2], swept)


@pytest.mark.parametrize('defect', ['missing', 'digest', 'bytes', 'role', 'duplicate'])
def test_never_borrows_another_binding(tmp_path, sample, defect):
    case, doc = sample
    sources = doc['asset_sources']
    original = sources['registered']
    sources.update(other=deepcopy(original), probe=deepcopy(original))
    if defect == 'missing':
        del sources['registered']
    elif defect == 'digest':
        original['sha256'] = 'a' * 64
    elif defect == 'role':
        original['role'] = 'unrelated'
    elif defect == 'duplicate':
        doc['document_assets'].append(dict(doc['document_assets'][0], artifact_id='other'))
    else:
        with open(original['path'], 'ab') as handle:
            handle.write(b'changed')
    m, _, leaves = preview(tmp_path, case, doc)
    assert 'rigids' not in m and len(leaves) == 4
    assert 'tool' in m['warnings'][0] and '冻结' in m['warnings'][0]


def test_approximation_is_visible_without_vtk_or_motion_table(monkeypatch, tmp_path, sample):
    def offline(*args):
        raise ImportError

    monkeypatch.setattr(octree_preview, '_surface_distance', offline)
    case, doc = sample
    # pose_table displacement sweep is supported; only VTK surface-distance fallback warns.
    case['rigids'][0]['motion'] = dict(kind='pose_table')
    m_pose, _, leaves_pose = preview(tmp_path, case, doc)
    assert len(leaves_pose) > 4
    assert not any('初始位姿' in w for w in m_pose['warnings'])
    assert any('包围盒' in w for w in m_pose['warnings'])

    # Non-prescribed dynamic motion cannot be swept offline and still warns about initial-pose approximation.
    case['rigids'][0]['motion'] = dict(kind='dynamic', mass_kg=10.0)
    m, _, leaves = preview(tmp_path, case, doc)
    assert len(leaves) > 4
    assert any('初始位姿' in w for w in m['warnings'])
    assert any('包围盒' in w for w in m['warnings'])
