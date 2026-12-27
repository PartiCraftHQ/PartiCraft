"""Public geometry and pose identities, without a surrogate solver run."""
import copy
import hashlib
import io
import json
from pathlib import Path

import numpy as np
import pytest

from tianix_solver_mcp import rigid_results as rigid


class Assets:
    def __init__(self): self.data = {}
    def add(self, data, name):
        key = str(len(self.data))
        self.data[key] = data
        return dict(artifact_id=key, sha256=hashlib.sha256(data).hexdigest(), display_name=name)
    def load(self, client, reference, directory, suffix):
        directory.mkdir(parents=True, exist_ok=True)
        data = self.data[reference['artifact_id']]
        assert hashlib.sha256(data).hexdigest() == reference['sha256']
        path = directory / (reference['sha256'] + suffix)
        path.write_bytes(data)
        return path


def scene_fixture(tmp_path):
    assets = Assets()
    body = dict(body_id=1, name='tool', type='rigid', motion='kinematic',
                local_geometry_center_m=[1.,2.,3.], initial_translation_m=[9.,8.,7.],
                geometry=dict(shape='box', bounds=[0.,0.,0.,2.,4.,6.]))
    doc = dict(version='1.0.0', units='SI', frame_pose_keys=['body_center','rigid_rotation'], bodies=[body])
    ref = assets.add(json.dumps(doc).encode(), 'geometry_scene.json')
    manifest = dict(artifacts=[ref])
    prepared = rigid.prepare_geometry(assets, manifest, tmp_path, assets.load)
    return assets, manifest, prepared, doc


def pose_fixture(assets, names=('soft','tool'), time=.2, rotation=None):
    stream = io.BytesIO()
    r = np.tile(np.eye(3), (2,1,1))
    if rotation is not None: r[1] = rotation
    np.savez_compressed(stream, time=time, body_names=np.array(names),
        body_center=np.array([[0.,0.,0.],[4.,5.,6.]]), rigid_rotation=r)
    ref = assets.add(stream.getvalue(), 'actual-frame.npz')
    return dict(id='frame', coordinates=dict(time=.2), representations=[dict(format_id='mpm.native.npz',format_version='1.0.0',artifact=ref)])


def test_geometry_keeps_local_coordinates_and_center_without_double_initial_transform(tmp_path):
    assets, manifest, scene, doc = scene_fixture(tmp_path)
    body = scene['items'][0]
    with np.load(body['cache_path'], allow_pickle=False) as mesh:
        np.testing.assert_allclose(mesh['vertices'].min(axis=0), [0,0,0])
        np.testing.assert_allclose(mesh['vertices'].max(axis=0), [2,4,6])
        assert mesh['faces'].shape == (12,3)
        # Picking a box face must hide its two triangles together.
        assert mesh['face_ids'].tolist() == [0,0,1,1,2,2,3,3,4,4,5,5]
    assert body['local_center_m'] == [1,2,3]
    assert hashlib.sha256(Path(body['cache_path']).read_bytes()).hexdigest() == body['sha256']


def test_geometry_cache_owns_its_directory_when_all_sources_are_reused_elsewhere(tmp_path):
    assets, manifest, _, _ = scene_fixture(tmp_path / 'fixture')
    original = assets.load(assets, manifest['artifacts'][0], tmp_path / 'authorized-originals', '.json')
    before = original.read_bytes(), original.stat().st_mtime_ns
    cache = tmp_path / 'new-conversation' / 'result-cache'

    def reuse(_client, reference, _directory, _suffix):
        assert reference == manifest['artifacts'][0]
        return original

    scene = rigid.prepare_geometry(assets, manifest, cache, reuse)
    assert len(scene['items']) == 1
    assert Path(scene['items'][0]['cache_path']).is_relative_to(cache)
    assert Path(scene['items'][0]['cache_path']).is_file()
    assert not list(cache.rglob('*.tmp'))
    assert (original.read_bytes(), original.stat().st_mtime_ns) == before


def test_pose_uses_actual_named_body_rotation_and_cleans_only_temporary_download(tmp_path):
    assets, _, scene, _ = scene_fixture(tmp_path)
    r = np.array([[0.,-1.,0.],[1.,0.,0.],[0.,0.,1.]])
    sample = pose_fixture(assets, rotation=r)
    poses = rigid.frame_poses(assets, sample, scene, tmp_path, assets.load, [])
    np.testing.assert_array_equal(poses[0]['rotation'], r)
    assert poses[0]['center_m'] == [4.,5.,6.]
    np.testing.assert_allclose(r @ (np.array([0,0,0])-scene['items'][0]['local_center_m']) + poses[0]['center_m'], [6,4,3])
    assert not list((tmp_path/'pose-downloads').glob('*'))
    assert Path(scene['items'][0]['cache_path']).is_file()


@pytest.mark.parametrize('change', ['name', 'time', 'rotation', 'missing'])
def test_invalid_pose_is_not_replaced_with_fixed_geometry(tmp_path, change):
    assets, _, scene, _ = scene_fixture(tmp_path)
    sample = pose_fixture(assets, names=('soft','wrong') if change=='name' else ('soft','tool'),
        time=.1 if change=='time' else .2, rotation=np.ones((3,3)) if change=='rotation' else None)
    if change=='missing': sample['representations'] = []
    with pytest.raises(ValueError): rigid.frame_poses(assets, sample, scene, tmp_path, assets.load, [])


def test_selected_original_pose_asset_is_preserved(tmp_path):
    assets, _, scene, _ = scene_fixture(tmp_path)
    sample = pose_fixture(assets)
    ref = sample['representations'][0]['artifact']
    original = assets.load(assets, ref, tmp_path/'originals', '.npz')
    poses = rigid.frame_poses(assets, sample, scene, tmp_path, assets.load, [dict(**ref,path=str(original))])
    assert poses and original.is_file()


def test_reused_authorized_source_pose_is_never_unlinked_by_temporary_cleanup(tmp_path):
    assets, _, scene, _ = scene_fixture(tmp_path)
    sample = pose_fixture(assets)
    ref = sample['representations'][0]['artifact']
    original = assets.load(assets, ref, tmp_path / 'authorized-originals', '.npz')
    original_bytes, stamp = original.read_bytes(), original.stat().st_mtime_ns
    def reuse(_client, reference, _directory, _suffix):
        assert reference == ref
        return original
    poses = rigid.frame_poses(assets, sample, scene, tmp_path, reuse, [])
    assert poses[0]['center_m'] == [4., 5., 6.]
    assert original.read_bytes() == original_bytes and original.stat().st_mtime_ns == stamp
    assert not list((tmp_path / 'pose-downloads').glob('*'))


def test_mesh_reference_must_match_a_unique_public_asset(tmp_path):
    assets, manifest, scene, doc = scene_fixture(tmp_path)
    doc['bodies'][0]['geometry'] = dict(shape='mesh',file='../secret.npz')
    manifest['artifacts'][0] = assets.add(json.dumps(doc).encode(), 'geometry_scene.json')
    with pytest.raises(ValueError, match='引用无效'):
        rigid.prepare_geometry(assets, manifest, tmp_path, assets.load)
    doc['bodies'][0]['geometry']['file'] = 'geometry/tool.npz'
    manifest['artifacts'][0] = assets.add(json.dumps(doc).encode(), 'geometry_scene.json')
    with pytest.raises(ValueError, match='唯一匹配'):
        rigid.prepare_geometry(assets, manifest, tmp_path, assets.load)


def test_no_geometry_manifest_keeps_existing_point_cloud_path(tmp_path):
    assert rigid.prepare_geometry(None, dict(artifacts=[]), tmp_path, None) is None


def test_documented_numeric_mesh_is_not_replaced_by_its_bounds(tmp_path):
    assets, manifest, _, doc = scene_fixture(tmp_path)
    vertices = np.array([[0.,0.,0.],[2.,0.,0.],[0.,3.,0.],[0.,0.,4.]])
    faces = np.array([[0,2,1],[0,1,3],[1,2,3],[2,0,3]],dtype=np.int32)
    stream = io.BytesIO()
    np.savez_compressed(stream,vertices=vertices,faces=faces)
    source = assets.add(stream.getvalue(),'geometry/tool.npz')
    doc['bodies'][0]['geometry'] = dict(shape='mesh',file='geometry/tool.npz')
    scene_ref = assets.add(json.dumps(doc).encode(),'geometry_scene.json')
    scene = rigid.prepare_geometry(assets,dict(artifacts=[scene_ref,source]),tmp_path,assets.load)
    with np.load(scene['items'][0]['cache_path'],allow_pickle=False) as mesh:
        np.testing.assert_array_equal(mesh['vertices'],vertices)
        np.testing.assert_array_equal(mesh['faces'],faces)


def test_numeric_mesh_preserves_verified_surface_groups(tmp_path):
    assets, _, _, doc = scene_fixture(tmp_path)
    vertices = np.array([[0.,0.,0.],[2.,0.,0.],[0.,3.,0.],[0.,0.,4.]])
    faces = np.array([[0,2,1],[0,1,3],[1,2,3],[2,0,3]],dtype=np.int32)
    groups = np.array([10,10,20,30], dtype=np.int32)
    stream = io.BytesIO()
    np.savez_compressed(stream, vertices=vertices, faces=faces, face_ids=groups)
    source = assets.add(stream.getvalue(), 'geometry/tool.npz')
    doc['bodies'][0]['geometry'] = dict(shape='mesh',file='geometry/tool.npz')
    scene_ref = assets.add(json.dumps(doc).encode(),'geometry_scene.json')
    scene = rigid.prepare_geometry(assets, dict(artifacts=[scene_ref,source]), tmp_path, assets.load)
    with np.load(scene['items'][0]['cache_path'], allow_pickle=False) as mesh:
        np.testing.assert_array_equal(mesh['face_ids'], groups)
    assert hashlib.sha256(assets.data[source['artifact_id']]).hexdigest() == source['sha256']
