from io import BytesIO
import numpy as np
import pytest

from tianix_compute import rigid_display


class Assets:
    def __init__(self, mesh):
        self.mesh = mesh
        self.scene = dict(version='1.0.0', units='SI', frame_pose_keys=['body_center', 'rigid_rotation'],
            bodies=[dict(body_id=0, name='mesh', type='rigid', local_geometry_center_m=[0,0,0],
                         geometry=dict(shape='mesh', file='geometry/mesh.npz'))])

    def artifact_json(self, reference):
        return self.scene

    def artifact_content(self, identity, digest):
        return self.mesh


def manifest():
    return dict(artifacts=[dict(artifact_id='scene', sha256='a'*64, display_name='geometry_scene.json'),
                           dict(artifact_id='mesh', sha256='b'*64, display_name='geometry/mesh.npz')])


def test_mesh_geometry_preserves_original_vertices_and_faces():
    stream = BytesIO()
    np.savez(stream, vertices=[[0.,0.,0.],[1.,0.,0.],[0.,1.,0.]], faces=[[0,1,2]])
    client = Assets(stream.getvalue())
    body = rigid_display.geometry(client, manifest())[0]
    assert body['vertices'] == [[0.,0.,0.],[1.,0.,0.],[0.,1.,0.]] and body['faces'] == [[0,1,2]]


@pytest.mark.parametrize('fault', ['units', 'version', 'path', 'index'])
def test_invalid_public_geometry_is_rejected_without_a_substitute(fault):
    stream = BytesIO()
    np.savez(stream, vertices=[[0.,0.,0.],[1.,0.,0.],[0.,1.,0.]], faces=[[0,1,9 if fault == 'index' else 2]])
    client = Assets(stream.getvalue())
    if fault in {'units', 'version'}:
        client.scene[fault] = 'unsupported'
    if fault == 'path':
        client.scene['bodies'][0]['geometry']['file'] = '../original.npz'
    with pytest.raises(ValueError):
        rigid_display.geometry(client, manifest())


def test_analytic_sphere_uses_the_declared_radius_and_center():
    client = Assets(b'')
    client.scene['bodies'][0]['geometry'] = dict(shape='sphere', radius=2., center=[3.,4.,5.])
    body = rigid_display.geometry(client, manifest())[0]
    distances = np.linalg.norm(np.asarray(body['vertices']) - [3.,4.,5.], axis=1)
    assert np.allclose(distances, 2., atol=1e-6) and len(body['faces']) > 100


@pytest.mark.parametrize('without_algorithm', [False, True])
def test_obj_display_reader_uses_the_public_mesh_instead_of_its_bounds(monkeypatch, without_algorithm):
    if without_algorithm:
        import pyvista as pv
        extract = pv.PolyData.extract_surface

        def extract_surface(mesh):
            return extract(mesh)

        monkeypatch.setattr(pv.PolyData, 'extract_surface', extract_surface)

    client = Assets(b'v 0 0 0\nv 2 0 0\nv 0 1 0\nf 1 2 3\n')
    client.scene['bodies'][0]['geometry']['file'] = 'triangle.obj'
    source = manifest()
    source['artifacts'][1]['display_name'] = 'triangle.obj'
    body = rigid_display.geometry(client, source)[0]
    assert body['vertices'] == [[0.,0.,0.],[2.,0.,0.],[0.,1.,0.]] and body['faces'] == [[0,1,2]]
