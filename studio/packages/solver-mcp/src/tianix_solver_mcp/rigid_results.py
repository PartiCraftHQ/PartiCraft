"""Documented MPM geometry/pose assets to transient display data only.

The solver's public RESULT_FORMATS.md defines SI, local_geometry_center_m,
body_names, body_center and rigid_rotation. No motion is integrated here.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
from uuid import uuid4

import numpy as np


def _vector(value, shape):
    result = np.asarray(value, dtype=np.float64)
    if result.shape != shape or not np.isfinite(result).all():
        raise ValueError('结果中的刚体坐标或姿态无效。')
    return result


def box_triangles(bounds):
    bounds = _vector(bounds, (6,))
    low, high = bounds[:3], bounds[3:]
    if np.any(high <= low): raise ValueError('结果中的刚体尺寸无效。')
    vertices = np.array([[low[0], low[1], low[2]], [high[0], low[1], low[2]],
                         [high[0], high[1], low[2]], [low[0], high[1], low[2]],
                         [low[0], low[1], high[2]], [high[0], low[1], high[2]],
                         [high[0], high[1], high[2]], [low[0], high[1], high[2]]])
    faces = np.array([[0,2,1],[0,3,2],[4,5,6],[4,6,7],[0,1,5],[0,5,4],
                      [1,2,6],[1,6,5],[2,3,7],[2,7,6],[3,0,4],[3,4,7]], dtype=np.int32)
    return vertices, faces


def _mesh_arrays(path):
    if path.suffix.lower() == '.npz':
        with np.load(path, allow_pickle=False) as mesh:
            return mesh['vertices'].copy(), mesh['faces'].copy()
    # Mature upstream readers handle OBJ polygons and ASCII/binary STL. This
    # display triangulation never modifies the numerical/collision input.
    import pyvista as pv
    mesh = pv.read(str(path))
    if isinstance(mesh, pv.MultiBlock): mesh = mesh.combine()
    mesh = mesh.extract_surface().triangulate()
    cells = np.asarray(mesh.faces)
    if len(cells) % 4 or np.any(cells.reshape((-1,4))[:,0] != 3):
        raise ValueError('刚体显示网格没有可用的三角面。')
    return np.asarray(mesh.points).copy(), cells.reshape((-1,4))[:,1:].copy()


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


def _prepare_unified_topology_geometry(client, topo_ref, directory, asset_loader):
    topo_path = asset_loader(client, topo_ref, directory / 'geometry-assets', '.npz')
    with np.load(topo_path, allow_pickle=False) as st:
        if 'rigid_vertices_local' not in st.files or 'rigid_triangles' not in st.files:
            return None
        v_local = np.asarray(st['rigid_vertices_local'], dtype=np.float64)
        tris = np.asarray(st['rigid_triangles'], dtype=np.int32)
        if not len(v_local) or not len(tris):
            return None
        v_body = np.asarray(st['rigid_point_body_index'] if 'rigid_point_body_index' in st.files else np.zeros(len(v_local), dtype=np.int32), dtype=np.int32)
        t_body = np.asarray(st['rigid_triangle_body_index'] if 'rigid_triangle_body_index' in st.files else v_body[tris[:, 0]], dtype=np.int32)
        raw_fids = np.asarray(st['rigid_face_ids'], dtype=np.int32) if 'rigid_face_ids' in st.files else None
        raw_names = st['rigid_body_names'] if 'rigid_body_names' in st.files else None
        names = [x.decode('utf-8') if isinstance(x, bytes) else str(x) for x in np.asarray(raw_names).ravel().tolist()] if raw_names is not None else []
    n_bodies = max(len(names), int(t_body.max()) + 1)
    while len(names) < n_bodies:
        names.append(f'rigid_{len(names)}')
    (directory / 'geometry-assets').mkdir(parents=True, exist_ok=True)
    output = []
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
        if np.any(b_faces < 0):
            raise ValueError('统一 MPM 静态拓扑中的刚体面索引跨刚体越界。')
        b_fids = raw_fids[tmask] if raw_fids is not None and len(raw_fids) == len(tris) else None
        temporary = directory / 'geometry-assets' / (uuid4().hex + '.tmp')
        try:
            with temporary.open('wb') as stream:
                arrays = dict(vertices=b_verts, faces=b_faces.astype(np.int32))
                if b_fids is not None:
                    arrays['face_ids'] = np.maximum(b_fids.astype(np.int32), 0)
                np.savez_compressed(stream, **arrays)
            digest = hashlib.sha256(temporary.read_bytes()).hexdigest()
            target = directory / 'geometry-assets' / (digest + '.npz')
            if not target.is_file() or hashlib.sha256(target.read_bytes()).hexdigest() != digest:
                os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
        output.append(dict(body_id=bi, name=names[bi], motion='rigid',
                           local_center_m=[0.0, 0.0, 0.0], cache_path=str(target), sha256=digest))
    if not output:
        return None
    return dict(items=output, source=dict(artifact_id=topo_ref['artifact_id'], sha256=topo_ref['sha256']),
                scene_path=str(topo_path), note='显示真实接触外形。')


def prepare_geometry(client, manifest, directory, asset_loader):
    artifacts = manifest.get('artifacts', [])
    scenes = [a for a in artifacts if PurePosixPath(str(a.get('display_name', '')).replace('\\', '/')).name == 'geometry_scene.json']
    if not scenes:
        topos = [a for a in artifacts if a.get('role') == 'static-topology' or PurePosixPath(str(a.get('display_name', '')).replace('\\', '/')).name == 'static_topology.npz']
        if len(topos) == 1:
            return _prepare_unified_topology_geometry(client, topos[0], directory, asset_loader)
        return None
    if len(scenes) != 1: raise ValueError('结果中的刚体场景资产身份不唯一。')
    scene_ref = scenes[0]
    scene_path = asset_loader(client, scene_ref, directory / 'geometry-assets', '.json')
    scene = json.loads(scene_path.read_text(encoding='utf8'))
    if scene.get('version') != '1.0.0' or scene.get('units') != 'SI':
        raise ValueError('尚不支持该刚体场景表示；原始数值结果仍保留。')
    if not {'body_center', 'rigid_rotation'}.issubset(scene.get('frame_pose_keys', [])):
        raise ValueError('刚体场景缺少实际帧姿态的定义。')
    output = []
    for body in scene.get('bodies', []):
        if body.get('type') != 'rigid': continue
        body_id = body.get('body_id')
        if isinstance(body_id, bool) or not isinstance(body_id, int) or body_id < 0:
            raise ValueError('结果中的刚体身份无效。')
        center = _vector(body['local_geometry_center_m'], (3,))
        geometry = body['geometry']
        kind = geometry['shape']
        face_ids = None
        if kind == 'box':
            vertices, faces = box_triangles(geometry['bounds'])
            face_ids = np.repeat(np.arange(6, dtype=np.int32), 2)
        elif kind == 'sphere':
            import pyvista as pv
            mesh = pv.Sphere(radius=float(geometry['radius']), center=_vector(geometry['center'], (3,)),
                             theta_resolution=64, phi_resolution=48).triangulate()
            vertices, faces = np.asarray(mesh.points), np.asarray(mesh.faces).reshape((-1,4))[:,1:]
            # The public analytic sphere is one curved geometric surface;
            # its display triangles must not become unrelated selectable faces.
            face_ids = np.zeros(len(faces), dtype=np.int32)
        elif kind == 'mesh':
            relative = PurePosixPath(geometry['file'])
            if relative.is_absolute() or '..' in relative.parts or '\\' in str(relative):
                raise ValueError('结果中的刚体几何引用无效。')
            exact = [a for a in artifacts if a.get('display_name') == str(relative)]
            matches = exact or [a for a in artifacts if a.get('display_name') == relative.name]
            if len(matches) != 1: raise ValueError('无法从公开清单唯一匹配刚体几何资产。')
            path = asset_loader(client, matches[0], directory / 'geometry-assets', relative.suffix.lower())
            vertices, faces = _mesh_arrays(path)
            if path.suffix.lower() == '.npz':
                with np.load(path, allow_pickle=False) as original_mesh:
                    if 'face_ids' in original_mesh: face_ids = original_mesh['face_ids'].copy()
        else:
            raise ValueError('尚不支持该刚体显示外形；没有以其他几何替代。')
        vertices = np.asarray(vertices, dtype=np.float64)
        raw_faces = np.asarray(faces)
        if (vertices.ndim != 2 or vertices.shape[1] != 3 or not np.isfinite(vertices).all()
                or raw_faces.ndim != 2 or raw_faces.shape[1] != 3 or raw_faces.dtype.kind not in 'iu'
                or not len(vertices) or not len(raw_faces)
                or raw_faces.min() < 0 or raw_faces.max() >= len(vertices)):
            raise ValueError('刚体显示网格的坐标或面索引无效。')
        if face_ids is not None:
            face_ids = np.asarray(face_ids)
            if face_ids.shape != (len(raw_faces),) or face_ids.dtype.kind not in 'iu' or np.any(face_ids < 0):
                raise ValueError('刚体显示面的身份与三角面数量不一致。')
        # Verified originals can be read in place; the display cache must own
        # its output directory rather than relying on a download to create it.
        (directory / 'geometry-assets').mkdir(parents=True, exist_ok=True)
        temporary = directory / 'geometry-assets' / (uuid4().hex + '.tmp')
        try:
            with temporary.open('wb') as stream:
                arrays = dict(vertices=vertices, faces=raw_faces.astype(np.int32))
                if face_ids is not None: arrays['face_ids'] = face_ids
                np.savez_compressed(stream, **arrays)
            digest = hashlib.sha256(temporary.read_bytes()).hexdigest()
            target = directory / 'geometry-assets' / (digest + '.npz')
            if not target.is_file() or hashlib.sha256(target.read_bytes()).hexdigest() != digest:
                os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
        output.append(dict(body_id=body_id, name=body['name'], motion=body['motion'],
                           local_center_m=center.tolist(), cache_path=str(target),
                           sha256=digest))
    if len({b['body_id'] for b in output}) != len(output) or len({b['name'] for b in output}) != len(output):
        raise ValueError('结果中的刚体身份重复。')
    return dict(items=output, source=dict(artifact_id=scene_ref['artifact_id'], sha256=scene_ref['sha256']),
                scene_path=str(scene_path),
                note='显示真实接触外形；原始机器人视觉包尚未接入。' if scene.get('visual_robot_bundles') else '显示真实接触外形。')


def frame_poses(client, sample, scene, directory, asset_loader, source_assets):
    if not scene or not scene['items']: return []
    pose_src = sample.get('pose_source')
    if pose_src and pose_src.get('sample') and pose_src.get('representation'):
        sample = pose_src['sample']
        representations = [pose_src['representation']]
    else:
        representations = [r for r in sample.get('representations', []) if r.get('format_id') in ('mpm.native.npz', 'mpm.unified.snapshot.npz')]
    if len(representations) != 1: raise ValueError('该结果帧没有唯一的公开刚体姿态来源。')
    if representations[0].get('format_version') != '1.0.0':
        raise ValueError('尚不支持该刚体姿态表示版本。')
    reference = representations[0]['artifact']
    path = next((Path(a['path']) for a in source_assets
                 if a['artifact_id'] == reference['artifact_id'] and a['sha256'] == reference['sha256']), None)
    temporary = None
    if path is None:
        # Only a verified, owned download is temporary. Never unlink the
        # solver's result or a user file, and never share a disposable path.
        temporary = directory / 'pose-downloads' / uuid4().hex
        temporary.mkdir(parents=True, exist_ok=False)
        path = temporary / (reference['sha256'] + '.npz')
    try:
        if temporary is not None:
            path = asset_loader(client, reference, temporary, '.npz')
        with np.load(path, allow_pickle=False) as frame:
            if 'body_poses' in frame.files:
                raw_poses = _vector(frame['body_poses'], (len(frame['body_poses']), 7))
                if 'body_names' in frame.files:
                    names = [x.decode('utf-8') if isinstance(x, bytes) else str(x) for x in np.asarray(frame['body_names']).ravel().tolist()]
                else:
                    names = [b['name'] for b in sorted(scene['items'], key=lambda item: item['body_id'])]
                centers = raw_poses[:, :3]
                rotations = np.stack([_quat_wxyz_to_rot(raw_poses[k, 3:7]) for k in range(len(raw_poses))], axis=0)
                t_key = 'time_s' if 'time_s' in frame.files else 'time'
                clock = float(_vector(frame[t_key], ()))
            else:
                names_array = frame['body_names']
                if names_array.ndim != 1 or names_array.dtype.kind not in 'US':
                    raise ValueError('结果帧中的刚体名称无效。')
                names = names_array.tolist()
                if len(set(names)) != len(names):
                    raise ValueError('结果帧中的刚体名称不唯一。')
                centers = _vector(frame['body_center'], (len(names),3))
                rotations = _vector(frame['rigid_rotation'], (len(names),3,3))
                clock = float(_vector(frame['time'], ()))
            if not np.isclose(clock, sample['coordinates']['time'], rtol=1e-10, atol=1e-10):
                raise ValueError('刚体姿态与所选结果帧时间不一致。')
            poses = []
            for body in scene['items']:
                i = body['body_id']
                if i >= len(names) or names[i] != body['name']:
                    raise ValueError('刚体姿态与当前场景身份不一致。')
                rotation = rotations[i]
                if (not np.allclose(rotation.T @ rotation, np.eye(3), rtol=0., atol=1e-6)
                        or not np.isclose(np.linalg.det(rotation), 1., rtol=0., atol=1e-6)):
                    raise ValueError('结果帧中的刚体旋转无效。')
                poses.append(dict(body_id=i, name=body['name'], center_m=centers[i].tolist(), rotation=rotation.tolist()))
            return poses
    finally:
        if temporary is not None:
            # The public asset loader may reuse an authorized original file.
            # Only a download actually created in our temporary folder is ours.
            if path.resolve().is_relative_to(temporary.resolve()):
                path.unlink(missing_ok=True)
            try: temporary.rmdir()
            except OSError: pass  # Preserve unexpected partial files without masking the original diagnostic.
