"""Agent-authored appearance and kinematics, explicitly separate from physics.

Meshes use SI reference coordinates. Every sample supplies a rigid transform
for every item; the host neither solves a robot nor invents missing motion.
"""
from pathlib import Path
import hashlib
import json
import shutil

import numpy as np


def prepare(root, path, manifest, dataset, samples, directory, *, motion_only=False):
    path = Path(path)
    if not path.is_absolute(): path = root / path
    path = path.resolve()
    # Project scripts may read authorized external assets, but the display
    # attachment itself is a project-owned deliverable with frozen copies.
    if not path.is_relative_to(root.resolve()):
        raise ValueError('请先将整机展示包保存到当前项目中。')
    raw = path.read_bytes()
    bundle = json.loads(raw)
    expected_schema = 'particraft-motion-preview/v1' if motion_only else 'particraft-result-appearance/v1'
    if (bundle.get('schema') != expected_schema or bundle.get('units') != 'm'
            or bundle.get('motion_kind') != 'kinematic_visualization'
            or not motion_only and (bundle.get('job_id') != manifest['job_id']
                or bundle.get('manifest_revision') != manifest['revision']
                or bundle.get('dataset_id') != dataset['id'])):
        raise ValueError('整机展示包的格式、单位或计算来源不一致。')
    if not isinstance(bundle.get('description'), str) or not bundle['description'].strip():
        raise ValueError('整机展示包需要说明运动来源及物理范围。')
    folder = directory / 'appearance' / hashlib.sha256(raw).hexdigest()
    folder.mkdir(parents=True, exist_ok=True)

    def freeze(reference):
        src = (path.parent / reference['path']).resolve()
        if not src.is_relative_to(root.resolve()):
            raise ValueError('整机展示资产须在当前项目中。')
        digest = hashlib.sha256(src.read_bytes()).hexdigest()
        if digest != reference['sha256']:
            raise ValueError('整机展示资产已改变，未使用过期外观。')
        dest = folder / (digest + src.suffix.lower())
        if not dest.is_file() or hashlib.sha256(dest.read_bytes()).hexdigest() != digest:
            shutil.copyfile(src, dest)
        return dest, digest

    sources = bundle.get('sources') or []
    if not sources: raise ValueError('整机展示包缺少可核对的原生模型来源。')
    source_files = [dict(path=str(p), sha256=d) for p, d in map(freeze, sources)]
    items, keys = [], set()
    for item in bundle.get('items', []):
        key = item['id']
        if not isinstance(key, str) or not key or key in keys:
            raise ValueError('整机展示对象的身份为空或重复。')
        keys.add(key)
        mesh_path, digest = freeze(item['mesh'])
        with np.load(mesh_path, allow_pickle=False) as mesh:
            vertices, faces = mesh['vertices'], mesh['faces']
            if (vertices.ndim != 2 or vertices.shape[1] != 3 or not np.isfinite(vertices).all()
                    or faces.ndim != 2 or faces.shape[1] != 3 or faces.dtype.kind not in 'iu'
                    or not len(vertices) or not len(faces) or faces.min() < 0 or faces.max() >= len(vertices)):
                raise ValueError('整机展示网格无效。')
        color = np.asarray(item.get('color', [.6, .65, .7]), dtype=float)
        if color.shape != (3,) or not np.isfinite(color).all() or np.any(color < 0) or np.any(color > 1):
            raise ValueError('整机展示颜色无效。')
        items.append(dict(body_id=key, name=item['label'], cache_path=str(mesh_path), sha256=digest,
                          local_center_m=[0., 0., 0.], motion='visual', color=color.tolist()))
    if not items: raise ValueError('整机展示包没有实际几何。')
    frames = bundle.get('frames', [])
    if motion_only:
        times = np.asarray([frame.get('time') for frame in frames], dtype=float)
        ids = [frame.get('sample_id') for frame in frames]
        if (not len(times) or not np.isfinite(times).all() or np.any(np.diff(times) <= 0)
                or any(not isinstance(key, str) or not key for key in ids) or len(set(ids)) != len(ids)):
            raise ValueError('独立运动预览需要唯一帧身份及严格递增的有限时间。')
        samples = [dict(id=key, coordinates=dict(time=float(clock))) for key, clock in zip(ids, times)]
    if len(frames) != len(samples): raise ValueError('整机展示运动必须覆盖完整结果帧。')
    for frame, sample in zip(frames, samples):
        if (frame.get('sample_id') != sample['id'] or not np.isclose(frame['time'], sample['coordinates']['time'], atol=1e-10, rtol=1e-10)):
            raise ValueError('整机展示运动与实际计算帧或时间不一致。')
        poses = frame.get('poses', [])
        if len(poses) != len(keys) or {p['body_id'] for p in poses} != keys:
            raise ValueError('整机展示帧缺少对象姿态，未沿用旧帧。')
        names = {i['body_id']: i['name'] for i in items}
        for pose in poses:
            r, c = np.asarray(pose['rotation'], dtype=float), np.asarray(pose['center_m'], dtype=float)
            if (r.shape != (3, 3) or c.shape != (3,) or not np.isfinite(r).all() or not np.isfinite(c).all()
                    or not np.allclose(r.T @ r, np.eye(3), atol=1e-6, rtol=0.)
                    or not np.isclose(np.linalg.det(r), 1., atol=1e-6, rtol=0.)):
                raise ValueError('整机展示姿态不是有效的刚体变换。')
            pose['name'] = names[pose['body_id']]
    return dict(items=items, frames=frames, sources=source_files,
                description=bundle['description'],
                motion_kind='kinematic_visualization', sha256=hashlib.sha256(raw).hexdigest())


def motion_catalog(root, path):
    """Frozen, independent kinematic display; no solver job or particle data."""
    from .native_geometry import atomic_json
    directory = root / '.particraft' / 'motion-previews'
    scene = prepare(root, path, None, None, None, directory, motion_only=True)
    directory = directory / scene['sha256']
    directory.mkdir(parents=True, exist_ok=True)
    identity = 'motion-' + scene['sha256']
    manifest = dict(schema='particraft-motion-preview-source/v1', job_id=identity,
                    revision=scene['sha256'], motion_kind=scene['motion_kind'], sources=scene['sources'])
    atomic_json(directory / 'manifest.json', manifest)
    samples = [dict(id=frame['sample_id'], coordinates=dict(time=frame['time']), field_ids=[])
               for frame in scene['frames']]
    catalog = dict(schema='particraft-native-result-cache/v1', job_id=identity,
        manifest_revision=scene['sha256'], manifest_path=str(directory / 'manifest.json'),
        units='m', display_mode='kinematic', dataset=dict(id='motion', fields=[]),
        selected_sample_id=samples[0]['id'], selected_field_id='', component='magnitude',
        samples=samples, visual_scene=scene, source_provenance=manifest,
        note=scene['description'], motion_kind='kinematic_visualization')
    target = directory / 'catalog.json'
    atomic_json(target, catalog)
    return target, catalog, dict(source_assets=scene['sources'],
        preview=dict(source_count=0, display_count=0, reduction=dict(method='none', range_scope='none')))
