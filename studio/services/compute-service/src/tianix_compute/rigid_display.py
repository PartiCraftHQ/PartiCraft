"""Read-only display adapter for the public MPM RESULT_FORMATS contract.

Uses the same local_geometry_center_m/body_names/body_center/rigid_rotation
conventions as solver-mcp rigid_results; never integrates or guesses motion.
"""
from io import BytesIO
import math
from pathlib import PurePosixPath
import tempfile
from pathlib import Path

import numpy as np


def vector(value, shape):
    result = np.asarray(value, dtype=np.float64)
    if result.shape != shape or not np.isfinite(result).all():
        raise ValueError('Invalid rigid geometry or pose dimensions.')
    return result


def _quat_wxyz_to_rot(q):
    w, x, y, z = float(q[0]), float(q[1]), float(q[2]), float(q[3])
    n = math.sqrt(w * w + x * x + y * y + z * z)
    if n > 0.0:
        w, x, y, z = w / n, x / n, y / n, z / n
    return np.array([
        [1.0 - 2.0 * (y * y + z * z), 2.0 * (x * y - z * w), 2.0 * (x * z + y * w)],
        [2.0 * (x * y + z * w), 1.0 - 2.0 * (x * x + z * z), 2.0 * (y * z - x * w)],
        [2.0 * (x * z - y * w), 2.0 * (y * z + x * w), 1.0 - 2.0 * (x * x + y * y)],
    ], dtype=np.float64)


def _geometry_from_static_topology(client, topo_ref):
    content = client.artifact_content(topo_ref['artifact_id'], topo_ref['sha256'])
    with np.load(BytesIO(content), allow_pickle=False) as st:
        if 'rigid_vertices_local' not in st.files or 'rigid_triangles' not in st.files:
            return []
        v_local = np.asarray(st['rigid_vertices_local'], dtype=np.float64)
        tris = np.asarray(st['rigid_triangles'], dtype=np.int32)
        if not len(v_local) or not len(tris):
            return []
        v_body = np.asarray(st['rigid_point_body_index'] if 'rigid_point_body_index' in st.files else np.zeros(len(v_local), dtype=np.int32), dtype=np.int32)
        t_body = np.asarray(st['rigid_triangle_body_index'] if 'rigid_triangle_body_index' in st.files else v_body[tris[:, 0]], dtype=np.int32)
        raw_names = st['rigid_body_names'] if 'rigid_body_names' in st.files else None
        names = [x.decode('utf-8') if isinstance(x, bytes) else str(x) for x in np.asarray(raw_names).ravel().tolist()] if raw_names is not None else []
    n_bodies = max(len(names), int(t_body.max()) + 1)
    while len(names) < n_bodies:
        names.append(f'rigid_{len(names)}')
    bodies = []
    for bi in range(n_bodies):
        vmask = v_body == bi
        tmask = t_body == bi
        if not np.any(vmask) or not np.any(tmask):
            continue
        v_idx = np.flatnonzero(vmask)
        remap = np.full(len(v_local), -1, dtype=np.int32)
        remap[v_idx] = np.arange(len(v_idx), dtype=np.int32)
        b_verts = v_local[v_idx]
        b_faces = remap[tris[tmask]]
        bodies.append(dict(body_id=bi, name=names[bi], local_center_m=[0.0, 0.0, 0.0],
                           vertices=b_verts.tolist(), faces=b_faces.tolist()))
    return bodies


def geometry(client, manifest):
    artifacts = manifest.get('artifacts', [])
    scenes = [a for a in artifacts if PurePosixPath(str(a.get('display_name', '')).replace('\\', '/')).name == 'geometry_scene.json']
    if not scenes:
        topos = [a for a in artifacts if a.get('role') == 'static-topology' or PurePosixPath(str(a.get('display_name', '')).replace('\\', '/')).name == 'static_topology.npz']
        return _geometry_from_static_topology(client, topos[0]) if len(topos) == 1 else []
    if len(scenes) != 1:
        raise ValueError('Ambiguous public rigid scene.')
    scene = client.artifact_json(scenes[0])
    if scene.get('version') != '1.0.0' or scene.get('units') != 'SI':
        raise ValueError('Unsupported rigid scene version or units.')
    if not {'body_center', 'rigid_rotation'}.issubset(scene.get('frame_pose_keys', [])):
        raise ValueError('Rigid scene does not declare actual frame poses.')
    bodies = []
    for body in scene.get('bodies', []):
        if body.get('type') != 'rigid':
            continue
        identity = body['body_id']
        if type(identity) is not int or identity < 0:
            raise ValueError('Invalid rigid body identity.')
        center = vector(body['local_geometry_center_m'], (3,))
        shape = body['geometry']
        if shape['shape'] == 'box':
            bounds = vector(shape['bounds'], (6,))
            low, high = bounds[:3], bounds[3:]
            if np.any(high <= low):
                raise ValueError('Invalid rigid box bounds.')
            vertices = np.array([[low[0],low[1],low[2]], [high[0],low[1],low[2]],
                [high[0],high[1],low[2]], [low[0],high[1],low[2]],
                [low[0],low[1],high[2]], [high[0],low[1],high[2]],
                [high[0],high[1],high[2]], [low[0],high[1],high[2]]])
            faces = np.array([[0,2,1],[0,3,2],[4,5,6],[4,6,7],[0,1,5],[0,5,4],
                [1,2,6],[1,6,5],[2,3,7],[2,7,6],[3,0,4],[3,4,7]])
        elif shape['shape'] == 'sphere':
            import pyvista as pv
            radius = float(shape['radius'])
            if not np.isfinite(radius) or radius <= 0:
                raise ValueError('Invalid rigid sphere radius.')
            mesh = pv.Sphere(radius=radius, center=vector(shape['center'], (3,)),
                             theta_resolution=64, phi_resolution=48).triangulate()
            vertices, faces = np.asarray(mesh.points), np.asarray(mesh.faces).reshape((-1,4))[:,1:]
        elif shape['shape'] == 'mesh':
            relative = PurePosixPath(shape['file'])
            if relative.is_absolute() or '..' in relative.parts or '\\' in str(relative):
                raise ValueError('Invalid public geometry reference.')
            exact = [a for a in artifacts if a.get('display_name') == str(relative)]
            matches = exact or [a for a in artifacts if a.get('display_name') == relative.name]
            if len(matches) != 1:
                raise ValueError('Public rigid mesh is missing or ambiguous.')
            content = client.artifact_content(matches[0]['artifact_id'], matches[0]['sha256'])
            if relative.suffix.lower() == '.npz':
                with np.load(BytesIO(content), allow_pickle=False) as mesh:
                    vertices, faces = mesh['vertices'].copy(), mesh['faces'].copy()
            else:
                import pyvista as pv
                # Only an owned temporary display copy; result originals stay untouched.
                with tempfile.TemporaryDirectory(prefix='particraft-rigid-') as directory:
                    file = Path(directory) / ('mesh' + relative.suffix.lower())
                    file.write_bytes(content)
                    mesh = pv.read(str(file))
                    if isinstance(mesh, pv.MultiBlock):
                        mesh = mesh.combine()
                    try:
                        surface = mesh.extract_surface(algorithm='dataset_surface')
                    except TypeError as exc:
                        if 'algorithm' not in str(exc):
                            raise
                        surface = mesh.extract_surface()
                    mesh = surface.triangulate()
                    cells = np.asarray(mesh.faces).reshape((-1,4))
                    if np.any(cells[:,0] != 3):
                        raise ValueError('Rigid display mesh is not triangulated.')
                    vertices, faces = np.asarray(mesh.points).copy(), cells[:,1:].copy()
        else:
            raise ValueError('Unsupported rigid geometry; no substitute shape was used.')
        vertices, faces = np.asarray(vertices, dtype=np.float64), np.asarray(faces)
        if (vertices.ndim != 2 or vertices.shape[1] != 3 or not len(vertices)
                or not np.isfinite(vertices).all() or faces.ndim != 2 or faces.shape[1] != 3
                or not len(faces) or faces.dtype.kind not in 'iu'
                or faces.min() < 0 or faces.max() >= len(vertices)):
            raise ValueError('Invalid public rigid mesh.')
        bodies.append(dict(body_id=identity, name=body['name'], local_center_m=center.tolist(),
                           vertices=vertices.tolist(), faces=faces.tolist()))
    if len({b['body_id'] for b in bodies}) != len(bodies) or len({b['name'] for b in bodies}) != len(bodies):
        raise ValueError('Duplicate rigid body identities.')
    return bodies


def poses(client, sample, bodies):
    representations = [r for r in sample.get('representations', []) if r.get('format_id') in ('mpm.native.npz', 'mpm.unified.snapshot.npz')]
    if len(representations) != 1 or representations[0].get('format_version') != '1.0.0':
        raise ValueError('No unique supported public pose representation for this frame.')
    reference = representations[0]['artifact']
    content = client.artifact_content(reference['artifact_id'], reference['sha256'])
    with np.load(BytesIO(content), allow_pickle=False) as frame:
        if 'body_poses' in frame.files:
            raw_poses = vector(frame['body_poses'], (len(frame['body_poses']), 7))
            if 'body_names' in frame.files:
                names = np.asarray([x.decode('utf-8') if isinstance(x, bytes) else str(x) for x in np.asarray(frame['body_names']).ravel().tolist()])
            else:
                names = np.asarray([b['name'] for b in sorted(bodies, key=lambda item: item['body_id'])])
            centers = raw_poses[:, :3]
            rotations = np.stack([_quat_wxyz_to_rot(raw_poses[k, 3:7]) for k in range(len(raw_poses))], axis=0)
            t_key = 'time_s' if 'time_s' in frame.files else 'time'
            time = float(vector(frame[t_key], ()))
        else:
            names = frame['body_names']
            if names.ndim != 1 or names.dtype.kind not in 'US' or len(set(names.tolist())) != len(names):
                raise ValueError('Invalid rigid body names in frame.')
            centers = vector(frame['body_center'], (len(names), 3))
            rotations = vector(frame['rigid_rotation'], (len(names), 3, 3))
            time = float(vector(frame['time'], ()))
        if not np.isclose(time, sample['coordinates']['time'], rtol=1e-10, atol=1e-10):
            raise ValueError('Rigid pose time differs from particle sample time.')
        output = []
        for body in bodies:
            i = body['body_id']
            if i >= len(names) or names[i] != body['name']:
                raise ValueError('Rigid pose identity differs from the public scene.')
            rotation = rotations[i]
            if (not np.allclose(rotation.T @ rotation, np.eye(3), rtol=0., atol=1e-6)
                    or not np.isclose(np.linalg.det(rotation), 1., rtol=0., atol=1e-6)):
                raise ValueError('Invalid rigid rotation in frame.')
            output.append(dict(body_id=i, name=body['name'], center_m=centers[i].tolist(), rotation=rotation.tolist()))
        return output
