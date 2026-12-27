import hashlib
import json
from pathlib import Path

import numpy as np
import pytest

from tianix_solver_mcp import visual_results


def setup_bundle(root):
    source = root / 'arm.FCStd'
    source.write_bytes(b'original CAD provenance')
    mesh = root / 'arm.npz'
    np.savez(mesh, vertices=[[0., 0., 0.], [.1, 0., 0.], [0., .1, 0.]], faces=np.array([[0, 1, 2]]))
    ref = lambda p: dict(path=p.name, sha256=hashlib.sha256(p.read_bytes()).hexdigest())
    samples = [dict(id='start', coordinates=dict(time=0.)), dict(id='end', coordinates=dict(time=.95))]
    bundle = dict(schema='particraft-result-appearance/v1', units='m', motion_kind='kinematic_visualization',
                  description='IK driven from actual end effector poses; not robot dynamics',
                  job_id='job', manifest_revision='a' * 64, dataset_id='solid', sources=[ref(source)],
                  items=[dict(id='link', label='实际连杆', mesh=ref(mesh), color=[.2, .3, .4])],
                  frames=[dict(sample_id=s['id'], time=s['coordinates']['time'],
                               poses=[dict(body_id='link', center_m=[0., 0., s['coordinates']['time']], rotation=np.eye(3).tolist())])
                          for s in samples])
    path = root / 'appearance.json'
    path.write_text(json.dumps(bundle), encoding='utf8')
    return bundle, path, samples


def prepare(root, bundle, path, samples):
    path.write_text(json.dumps(bundle), encoding='utf8')
    return visual_results.prepare(root, path, dict(job_id='job', revision='a' * 64), dict(id='solid'), samples, root / 'cache')


def test_frozen_actual_mesh_and_source_motion_are_distinct_from_solver(tmp_path):
    root = tmp_path
    bundle, path, samples = setup_bundle(root)
    value = prepare(root, bundle, path, samples)
    assert value['motion_kind'] == 'kinematic_visualization'
    np.testing.assert_equal(value['frames'][1]['poses'][0]['center_m'], [0., 0., .95])
    assert value['frames'][1]['poses'][0]['name'] == '实际连杆'
    frozen = Path(value['sources'][0]['path'])
    (root / 'arm.FCStd').write_bytes(b'next user revision')
    assert frozen.read_bytes() == b'original CAD provenance'
    with pytest.raises(ValueError, match='已改变'):
        prepare(root, bundle, path, samples)


def test_independent_motion_needs_no_solver_job_or_particles(tmp_path):
    bundle, path, _ = setup_bundle(tmp_path)
    bundle['schema'] = 'particraft-motion-preview/v1'
    for key in ['job_id', 'manifest_revision', 'dataset_id']: bundle.pop(key)
    path.write_text(json.dumps(bundle), encoding='utf8')
    target, catalog, frame = visual_results.motion_catalog(tmp_path, path)
    assert target.is_file() and catalog['display_mode'] == 'kinematic'
    assert catalog['dataset']['fields'] == []
    assert catalog['samples'][1]['coordinates']['time'] == .95
    assert frame['preview']['source_count'] == frame['preview']['display_count'] == 0
    assert catalog['visual_scene']['items'][0]['name'] == '实际连杆'
    assert not (tmp_path / '.solver-integration').exists()


@pytest.mark.parametrize('times', [[0., 0.], [1., 0.], [0., float('nan')]])
def test_independent_motion_rejects_ambiguous_time_without_rewriting_source(tmp_path, times):
    bundle, path, _ = setup_bundle(tmp_path)
    bundle['schema'] = 'particraft-motion-preview/v1'
    for frame, clock in zip(bundle['frames'], times): frame['time'] = clock
    path.write_text(json.dumps(bundle), encoding='utf8')
    original = path.read_bytes()
    with pytest.raises(ValueError): visual_results.motion_catalog(tmp_path, path)
    assert path.read_bytes() == original


@pytest.mark.parametrize('change', ['revision', 'time', 'sample', 'missing_frame', 'missing_pose', 'rotation', 'duplicate', 'outside'])
def test_invalid_or_incomplete_motion_never_reuses_a_previous_pose(tmp_path, change):
    bundle, path, samples = setup_bundle(tmp_path)
    if change == 'revision': bundle['manifest_revision'] = 'b' * 64
    if change == 'time': bundle['frames'][1]['time'] = .9
    if change == 'sample': bundle['frames'][1]['sample_id'] = 'wrong'
    if change == 'missing_frame': bundle['frames'].pop()
    if change == 'missing_pose': bundle['frames'][1]['poses'] = []
    if change == 'rotation': bundle['frames'][1]['poses'][0]['rotation'][0][0] = 2.
    if change == 'duplicate': bundle['items'].append(bundle['items'][0])
    if change == 'outside': bundle['sources'][0]['path'] = '../outside.FCStd'
    with pytest.raises(ValueError): prepare(tmp_path, bundle, path, samples)
