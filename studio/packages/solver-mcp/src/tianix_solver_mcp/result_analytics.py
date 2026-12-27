"""On-demand quantitative analytics using source arrays and float64 arithmetic."""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import ExitStack
from decimal import Decimal
import csv
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import tempfile
import time
from zipfile import BadZipFile

import numpy as np
from tianix_solver_sdk.workspace import contained

from . import image_delivery, unified_results


MAX_PROBE_PARTICLE_IDS = 32
MAX_K_NEAREST = 16
MAX_INLINE_SERIES_POINTS = 120
MAX_RAW_SNAPSHOT_BYTES = 512 * 1024 * 1024


def _parse_max_sync_eval_frames(raw: str | None, default: int = 600) -> int:
    try:
        val = int(raw) if raw not in (None, '') else default
    except (TypeError, ValueError):
        val = default
    return max(MAX_INLINE_SERIES_POINTS, val)


DEFAULT_MAX_SYNC_EVAL_FRAMES = _parse_max_sync_eval_frames(os.environ.get('PARTICRAFT_SERIES_MAX_EVAL_FRAMES'))


def _max_sync_eval_frames() -> int:
    raw = os.environ.get('PARTICRAFT_SERIES_MAX_EVAL_FRAMES')
    if raw not in (None, ''):
        return _parse_max_sync_eval_frames(raw, DEFAULT_MAX_SYNC_EVAL_FRAMES)
    return max(MAX_INLINE_SERIES_POINTS, int(DEFAULT_MAX_SYNC_EVAL_FRAMES))

_PHASE_ALIASES = {
    'solid': 'solid',
    'mpm': 'solid',
    'deformable': 'solid',
    'water': 'water',
    'fluid': 'water',
    'liquid': 'water',
    'rigid': 'rigid_surface',
    'rigid_surface': 'rigid_surface',
}

_FIELD_UNITS = {
    'position': 'm',
    'displacement': 'm',
    'displacement_magnitude': 'm',
    'displacement_x': 'm',
    'displacement_y': 'm',
    'displacement_z': 'm',
    'velocity': 'm/s',
    'v': 'm/s',
    'velocity_magnitude': 'm/s',
    'velocity_x': 'm/s',
    'velocity_y': 'm/s',
    'velocity_z': 'm/s',
    'stress': 'Pa',
    'stress_von_mises': 'Pa',
    'stress_mean': 'Pa',
    'stress_xx': 'Pa',
    'stress_yy': 'Pa',
    'stress_zz': 'Pa',
    'stress_xy': 'Pa',
    'stress_xz': 'Pa',
    'stress_yz': 'Pa',
    'strain': '1',
    'strain_equivalent': '1',
    'strain_volumetric': '1',
    'strain_xx': '1',
    'strain_yy': '1',
    'strain_zz': '1',
    'strain_xy': '1',
    'strain_xz': '1',
    'strain_yz': '1',
    'plastic_strain': '1',
    'equiv_plastic_strain': '1',
    'plastic_strain_xx': '1',
    'plastic_strain_yy': '1',
    'plastic_strain_zz': '1',
    'plastic_strain_xy': '1',
    'plastic_strain_xz': '1',
    'plastic_strain_yz': '1',
    'pressure': 'Pa',
    'mass': 'kg',
    'volume': 'm³',
    'contact_normal_traction': 'Pa',
    'contact_normal_traction_pa': 'Pa',
    'contact_tangent_traction': 'Pa',
    'contact_tangent_traction_pa': 'Pa',
    'contact_tangent_traction_magnitude': 'Pa',
    'contact_tangent_traction_x': 'Pa',
    'contact_tangent_traction_y': 'Pa',
    'contact_tangent_traction_z': 'Pa',
    'contact_normal_force': 'N',
    'contact_normal_force_magnitude': 'N',
    'contact_normal_force_x': 'N',
    'contact_normal_force_y': 'N',
    'contact_normal_force_z': 'N',
    'contact_tangent_force': 'N',
    'contact_tangent_force_magnitude': 'N',
    'contact_tangent_force_x': 'N',
    'contact_tangent_force_y': 'N',
    'contact_tangent_force_z': 'N',
}

_AXIS_INDEX = {'x': 0, 'y': 1, 'z': 2}
_VOIGT_INDEX = {'xx': 0, 'yy': 1, 'zz': 2, 'xy': 3, 'xz': 4, 'yz': 5}


def _project_root_for(root: Path) -> Path:
    root = Path(root).resolve()
    record = root / 'conversation.json'
    if record.is_file():
        try:
            owner = json.loads(record.read_text(encoding='utf-8'))
            candidate = Path(owner.get('project', {}).get('rootPath', root)).resolve()
            if root.parent == (candidate / 'conversations').resolve() or (
                root != candidate and root.parent == candidate
            ):
                return candidate
        except Exception:
            pass
    return root


def open_isolated_run(root: Path, raw_path: str, *, revision: str | None = None):
    """Open an offline unified MPM result.json with strict conversation/project isolation."""
    root = Path(root).resolve()
    project = _project_root_for(root)
    raw = str(raw_path or '').strip().strip('"\'')
    if not raw:
        raise ValueError('请提供有效的统一 MPM 运行结果路径（result.json）。')

    candidate = Path(raw)
    if candidate.is_absolute():
        resolved = candidate.resolve()
    else:
        in_root = (root / raw).resolve()
        if in_root.exists() or project == root:
            resolved = in_root
        else:
            resolved = (project / raw).resolve()

    if not resolved.is_relative_to(project):
        raise ValueError('run_result_path 超出当前项目根目录，已拒绝越界读取。')
    if image_delivery._is_sibling_conversation_path(resolved, root, project):
        raise ValueError('run_result_path 位于其他对话私有目录，当前对话无权跨会话读取。')

    if resolved.is_dir() and (resolved / 'result.json').is_file():
        resolved = (resolved / 'result.json').resolve()
        if not resolved.is_relative_to(project) or image_delivery._is_sibling_conversation_path(resolved, root, project):
            raise ValueError('run_result_path 指向越界链接，已拒绝读取。')

    if resolved.name != 'result.json' or not resolved.is_file():
        raise ValueError('run_result_path 必须指向当前项目内真实存在的统一 MPM result.json。')

    if resolved.is_relative_to(root):
        rel = resolved.relative_to(root).as_posix()
        return unified_results.open_run(root, rel, revision=revision)

    # Shared project directory outside current conversation (verified non-sibling):
    # open read-only without writing .particraft state into the shared project root.
    rel = resolved.relative_to(project).as_posix()
    return _open_shared_project_run_readonly(project, rel, revision=revision)


def _open_shared_project_run_readonly(project: Path, rel_path: str, *, revision: str | None = None):
    summary = contained(project, rel_path)
    raw = summary.read_bytes()
    result = json.loads(raw.decode('utf-8-sig'))
    schema_ver = result.get('schema_version')
    valid_ver = (not isinstance(schema_ver, bool)) and schema_ver in (1, '1', '1.0', 1.1, '1.1')
    if result.get('solver') != 'coupled' or not valid_ver:
        raise ValueError('该文件不是受支持的统一 MPM 运行结果。')
    output = contained(summary.parent, 'output')
    static_topo = {}
    by_phase, artifacts, fields, seen = {}, [], {}, set()
    topo_path = output / 'static_topology.npz'
    if topo_path.is_file():
        seen.add(topo_path)
        topo_sum = unified_results._digest(topo_path)
        static_topo = unified_results._static_topology_headers(topo_path)
        rel_topo = topo_path.relative_to(summary.parent).as_posix()
        artifacts.append(dict(
            artifact_id='static-topology-' + hashlib.sha256(rel_topo.encode()).hexdigest(),
            sha256=topo_sum, role='static-topology', display_name='static_topology.npz',
            local_path=topo_path.relative_to(project).as_posix(), size_bytes=topo_path.stat().st_size,
        ))
    for names in result.get('files', {}).values():
        for name in names:
            phase = unified_results.PHASES.get(Path(name).name)
            if not phase:
                continue
            file = contained(summary.parent, name)
            if not file.is_relative_to(output):
                raise ValueError('粒子快照须位于所选运行的 output 目录。')
            if file in seen:
                continue
            seen.add(file)
            checksum = unified_results._digest(file)
            time_val, descriptors = unified_results._snapshot(file, phase, static_topo)
            if unified_results._digest(file) != checksum:
                raise ValueError('索引期间粒子快照发生变化，请稍后重试。')
            norm_name = Path(name).as_posix()
            in_snapshots = '/snapshots/' in norm_name or norm_name.startswith('output/snapshots/')
            artifact = dict(artifact_id=phase + '-' + hashlib.sha256(name.encode()).hexdigest(), sha256=checksum)
            artifacts.append(dict(
                artifact, display_name=name, local_path=file.relative_to(project).as_posix(),
                size_bytes=file.stat().st_size,
            ))
            identifiers = [field['id'] for field in descriptors]
            semantics = 'native-rigid-surface-snapshot' if phase == 'rigid_surface' else 'native-particle-snapshot'
            sample = dict(
                id=artifact['artifact_id'], coordinates=dict(time=time_val),
                field_ids=identifiers, topology_revision=checksum,
                representations=[dict(
                    format_id=unified_results.UNIFIED_SNAPSHOT, format_version='1.0.0',
                    artifact=artifact, semantics=semantics, field_ids=identifiers, lossy=False,
                )],
            )
            samples = by_phase.setdefault(phase, {})
            prev = samples.get(time_val)
            if prev is None or (in_snapshots, len(identifiers)) > (prev[0], len(prev[1]['field_ids'])):
                samples[time_val] = (in_snapshots, sample)
                catalog = fields.setdefault(phase, {})
                catalog.update((field['id'], field) for field in descriptors)
    if not by_phase:
        raise ValueError('运行清单没有列出可读取的固相、液相或刚体快照。')
    datasets = []
    for phase, indexed in sorted(by_phase.items(), key=lambda kv: (unified_results.PHASE_ORDER.get(kv[0], 9), kv[0])):
        samples = [pair[1] for _, pair in sorted(indexed.items())]
        datasets.append(dict(
            id=phase, label=unified_results.PHASE_LABELS.get(phase, phase),
            axes=[dict(id='time', kind='time', label='物理时间', unit='s')],
            fields=list(fields[phase].values()), sample_index=dict(count=len(samples), inline=samples),
        ))
    summary_hash = hashlib.sha256(raw).hexdigest()
    summary_path = summary.relative_to(project).as_posix()
    job_id = 'unified-local-' + hashlib.sha256(summary_path.encode()).hexdigest()
    source = dict(
        kind='unified-local-run', read_only=True, job_id=job_id, summary_path=summary_path,
        summary_sha256=summary_hash, title=result.get('name'), original_state=result.get('state'),
    )
    manifest = dict(
        protocol_version='1.0.0', job_id=job_id, complete=result.get('state') == 'completed',
        datasets=datasets, artifacts=artifacts,
        provenance=dict(
            solver=dict(id=unified_results.UNIFIED_SOLVER, build=result.get('source_identity')),
            source_kind='local-run', source_sha256=summary_hash,
        ),
    )
    manifest['revision'] = unified_results._revision(manifest)
    if revision is not None and manifest['revision'] != revision:
        raise ValueError('本地运行结果与指定版本不一致，未替换原记录。')
    source['manifest_revision'] = manifest['revision']
    return unified_results.LocalRun(project, source, manifest)


def _quat_to_rot(q) -> np.ndarray:
    w, x, y, z = float(q[0]), float(q[1]), float(q[2]), float(q[3])
    n = math.sqrt(w * w + x * x + y * y + z * z)
    if n > 0.0:
        w, x, y, z = w / n, x / n, y / n, z / n
    return np.array(
        [
            [1.0 - 2.0 * (y * y + z * z), 2.0 * (x * y - z * w), 2.0 * (x * z + y * w)],
            [2.0 * (x * y + z * w), 1.0 - 2.0 * (x * x + z * z), 2.0 * (y * z - x * w)],
            [2.0 * (x * z - y * w), 2.0 * (y * z + x * w), 1.0 - 2.0 * (x * x + y * y)],
        ],
        dtype=np.float64,
    )


def _apply_rigid_pose(v_local, point_body_idx, data_map: dict) -> np.ndarray:
    vl = np.asarray(v_local, dtype=np.float64)
    n_verts = len(vl)
    if point_body_idx is not None and len(point_body_idx) == n_verts:
        b_idx = np.asarray(point_body_idx, dtype=np.int64).ravel()
    else:
        b_idx = np.zeros(n_verts, dtype=np.int64)
    n_bodies = int(b_idx.max()) + 1 if b_idx.size else 0
    world_v = np.empty_like(vl)
    for bi in range(n_bodies):
        sel = b_idx == bi
        if not np.any(sel):
            continue
        if 'body_poses' in data_map:
            pose = np.asarray(data_map['body_poses'], dtype=np.float64)[bi]
            pos_b = pose[:3]
            rot_b = _quat_to_rot(pose[3:7])
        elif 'body_positions' in data_map and 'body_rotations' in data_map:
            pos_b = np.asarray(data_map['body_positions'], dtype=np.float64)[bi]
            rot_b = np.asarray(data_map['body_rotations'], dtype=np.float64)[bi]
        else:
            raise ValueError('刚体快照缺少 body_poses 或 body_positions+body_rotations。')
        world_v[sel] = vl[sel] @ rot_b.T + pos_b
    return world_v


def _canonical_phase(dataset: dict) -> str:
    ds_id = str(dataset.get('id') or '').strip()
    if ds_id in _PHASE_ALIASES:
        return _PHASE_ALIASES[ds_id]
    explicit = str(dataset.get('phase') or '').strip()
    if explicit in _PHASE_ALIASES:
        return _PHASE_ALIASES[explicit]
    for f in dataset.get('fields') or []:
        eset = str((f.get('association') or {}).get('entity_set') or '').strip()
        if eset in _PHASE_ALIASES:
            return _PHASE_ALIASES[eset]
    return ds_id or 'unknown'


def _select_dataset(manifest: dict, *, phase: str | None, dataset_id: str | None, field_id: str | None) -> dict:
    datasets = manifest.get('datasets') or []
    spatial = [
        ds for ds in datasets
        if ds.get('id') != 'octree_topology'
        and any((f.get('association') or {}).get('spatial') for f in (ds.get('fields') or []))
    ]
    pool = spatial or datasets
    if dataset_id:
        matches = [ds for ds in datasets if ds.get('id') == dataset_id]
        if len(matches) == 1:
            return matches[0]
        avail = [ds.get('id') for ds in pool]
        raise ValueError(f'未找到数据集 {dataset_id}。可用数据集：{avail}')

    if phase:
        norm_phase = _PHASE_ALIASES.get(phase.strip().lower(), phase.strip().lower())
        matches = [
            ds for ds in pool
            if ds.get('id') == phase
            or _canonical_phase(ds) == norm_phase
            or str(ds.get('phase') or '').strip().lower() == norm_phase
        ]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1 and field_id:
            field_matches = [ds for ds in matches if _dataset_has_field(ds, field_id)]
            if len(field_matches) == 1:
                return field_matches[0]
        avail = [dict(dataset_id=ds.get('id'), phase=_canonical_phase(ds)) for ds in pool]
        raise ValueError(f'未唯一定位材料相 {phase}。可用相：{json.dumps(avail, ensure_ascii=False)}')

    if len(pool) == 1:
        return pool[0]
    if field_id:
        field_matches = [ds for ds in pool if _dataset_has_field(ds, field_id)]
        if len(field_matches) == 1:
            return field_matches[0]
    avail = [
        dict(dataset_id=ds.get('id'), phase=_canonical_phase(ds), fields=[f.get('id') for f in (ds.get('fields') or [])])
        for ds in pool
    ]
    raise ValueError('多相结果请明确指定 phase 或 dataset_id。可用选项：' + json.dumps(avail, ensure_ascii=False))


_STRESS_TENSOR_ALIASES = ('stress', 'sigma', 'cauchy_stress', 'effective_stress', 'total_stress', 'kirchhoff_stress')
_STRAIN_TENSOR_ALIASES = ('strain', 'eps', 'epsilon', 'total_strain', 'hencky_strain', 'logarithmic_strain', 'log_strain', 'green_strain')
_PLASTIC_SCALAR_ALIASES = ('equiv_plastic_strain', 'ep_eq', 'accumulated_plastic_strain')


def _strip_phase_prefix(field_id: str) -> str:
    s = field_id.strip()
    if '.' in s:
        head, tail = s.split('.', 1)
        if head.lower() in ('solid', 'water', 'fluid', 'liquid', 'mpm', 'deformable', 'rigid', 'rigid_surface', 'points') and tail:
            return tail
    return s


def _classify_voigt6_family(field_id: str) -> str | None:
    """Case-insensitively classify a 6-component symmetric Voigt tensor into 'stress' or 'strain' (or None if unknown)."""
    core = _strip_phase_prefix(field_id)
    camel_split = re.sub(r'([a-z0-9])([A-Z])', r'\1_\2', core).lower()
    tokens = [t for t in re.split(r'[^a-z0-9]+', camel_split) if t]
    joined = '_'.join(tokens)
    if 'stress' in joined or 'sigma' in joined or any(t in ('stress', 'sigma', 'sxx', 'cauchystress') for t in tokens):
        return 'stress'
    if (
        'strain' in joined
        or 'epsilon' in joined
        or any(t in ('strain', 'eps', 'epsilon', 'epsp', 'epse', 'hencky') for t in tokens)
    ):
        return 'strain'
    return None


def _split_tensor_alias_and_suffix(field_id: str) -> tuple[str | None, str, str]:
    """Return (canonical_family, matched_prefix_lower, suffix_lower) for stress/strain/plastic_strain fields."""
    low = _strip_phase_prefix(field_id).lower()
    if low in _PLASTIC_SCALAR_ALIASES:
        return 'equiv_plastic_strain', low, ''
    if low == 'plastic_strain' or low.startswith('plastic_strain_'):
        suf = low[len('plastic_strain_'):] if low.startswith('plastic_strain_') else ''
        return 'plastic_strain', 'plastic_strain', suf
    for alias in sorted(_STRESS_TENSOR_ALIASES, key=len, reverse=True):
        if low == alias:
            return 'stress', alias, ''
        if low.startswith(alias + '_'):
            suf = low[len(alias) + 1:]
            if suf in ('von_mises', 'mean', 'magnitude') or suf in _VOIGT_INDEX:
                return 'stress', alias, suf
    for alias in sorted(_STRAIN_TENSOR_ALIASES, key=len, reverse=True):
        if low == alias:
            return 'strain', alias, ''
        if low.startswith(alias + '_'):
            suf = low[len(alias) + 1:]
            if suf in ('equivalent', 'volumetric', 'magnitude') or suf in _VOIGT_INDEX:
                return 'strain', alias, suf
    return None, low, ''


def _is_face_domain_field(field_id: str, dataset: dict | None = None) -> bool:
    """Identify face/cell-associated surface fields so V == F meshes (e.g. tetrahedron 4V/4F) bind to triangle centroids."""
    low = _strip_phase_prefix(field_id).lower()
    base_low = _base_field_name(field_id).lower()
    if dataset is not None:
        for f in dataset.get('fields') or ():
            fid = str(f.get('id') or '').lower()
            fid_core = _strip_phase_prefix(fid)
            if fid in (low, base_low) or fid_core in (low, base_low):
                assoc_kind = str((f.get('association') or {}).get('kind') or '').lower()
                if assoc_kind in ('face', 'cell', 'triangle'):
                    return True
                if assoc_kind in ('vertex', 'point', 'particle'):
                    return False
    if 'contact_' in low or low.startswith(('contact_', 'face_', 'triangle_', 'cell_')):
        return True
    return False


def _base_field_name(field_id: str) -> str:
    low = _strip_phase_prefix(field_id).lower()
    if low in ('v', 'velocity') or low.startswith('velocity_'):
        return 'velocity'
    if low == 'displacement' or low.startswith('displacement_'):
        return 'displacement'
    fam, _pref, _suf = _split_tensor_alias_and_suffix(low)
    if fam == 'stress':
        return 'stress'
    if fam == 'strain':
        return 'strain'
    if fam in ('equiv_plastic_strain', 'plastic_strain'):
        return 'plastic_strain'
    for pfx in ('', 'solid_', 'fluid_', 'rigid_'):
        if low.startswith(pfx + 'contact_normal_traction'):
            return pfx + 'contact_normal_traction_pa'
        if low.startswith(pfx + 'contact_tangent_traction'):
            return pfx + 'contact_tangent_traction_pa'
        if low.startswith(pfx + 'contact_normal_force'):
            return pfx + 'contact_normal_force'
        if low.startswith(pfx + 'contact_tangent_force'):
            return pfx + 'contact_tangent_force'
    return field_id


def _dataset_has_field(dataset: dict, field_id: str) -> bool:
    declared = {str(f.get('id') or '') for f in (dataset.get('fields') or [])}
    declared_low = {_strip_phase_prefix(d).lower() for d in declared if d}
    declared_low.update(d.lower() for d in declared if d)
    low = _strip_phase_prefix(field_id).lower()
    if field_id in declared or field_id.lower() in declared_low or low in declared_low:
        return True
    base = _base_field_name(field_id)
    base_low = base.lower()
    if base in declared or base_low in declared_low:
        return True
    if base_low == 'stress' and any(a in declared_low for a in _STRESS_TENSOR_ALIASES):
        return True
    if base_low == 'strain' and any(a in declared_low for a in _STRAIN_TENSOR_ALIASES):
        return True
    if low in _PLASTIC_SCALAR_ALIASES and (
        any(a in declared_low for a in _PLASTIC_SCALAR_ALIASES) or 'plastic_strain' in declared_low
    ):
        return True
    for pfx in ('', 'solid_', 'fluid_', 'rigid_'):
        if low.startswith(pfx + 'contact_normal_traction') and (pfx + 'contact_normal_force') in declared_low:
            return True
        if low.startswith(pfx + 'contact_tangent_traction') and (pfx + 'contact_tangent_force') in declared_low:
            return True
    return False


def _dataset_samples(reader, dataset: dict) -> list[dict]:
    index = dataset.get('sample_index') or {}
    if isinstance(index.get('artifact'), dict):
        doc = reader.artifact_json(index['artifact'])
        samples = doc.get('samples')
        if isinstance(samples, list):
            return samples
    return list(index.get('inline') or [])


def _resolve_artifact_path(root: Path, client, artifact_ref: dict, suffix_hint: str = '.npz') -> Path:
    if hasattr(client, 'local_artifact'):
        return Path(client.local_artifact(artifact_ref)).resolve()
    sha = str(artifact_ref.get('sha256') or '')
    aid = str(artifact_ref.get('artifact_id') or '')
    if not aid or not re.fullmatch(r'[0-9a-fA-F]{64}', sha):
        raise ValueError('结果样本资产引用缺少有效 artifact_id 或 sha256。')
    safe_aid = re.sub(r'[^A-Za-z0-9_.-]+', '_', aid)[:64]
    cache_dir = Path(root).resolve() / '.particraft' / 'results' / 'analytics-cache'
    cache_dir.mkdir(parents=True, exist_ok=True)
    target = cache_dir / f'{sha[:16]}_{safe_aid}{suffix_hint}'
    if target.is_file():
        with target.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() == sha:
                return target
    client.download_artifact(aid, target, sha)
    with target.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != sha:
            raise ValueError('下载原始结果快照摘要校验失败。')
    return target


class _StaticColumns(Mapping):
    """Keep requested arrays across frames, but only hold the archive open within a frame."""

    def __init__(self, path: Path):
        self.path = path
        self.archive = np.load(path, allow_pickle=False)
        self.names = tuple(self.archive.files)
        self.columns = {}

    def __contains__(self, key):
        return key in self.names

    def __iter__(self):
        return iter(self.names)

    def __len__(self):
        return len(self.names)

    def __getitem__(self, key):
        if key not in self.names:
            raise KeyError(key)
        if key not in self.columns:
            if self.archive is None:
                self.archive = np.load(self.path, allow_pickle=False)
            self.columns[key] = self.archive[key]
        return self.columns[key]

    def close(self):
        if self.archive is not None:
            self.archive.close()
            self.archive = None


def _load_static_topology(root: Path, client, manifest: dict, snap_path: Path, cache: dict) -> Mapping:
    dir_key = ('dir', str(snap_path.parent))
    if dir_key in cache:
        return cache[dir_key]
    candidates = [snap_path.parent / 'static_topology.npz']
    if snap_path.parent.name.startswith(('step_', 'step-')):
        candidates.append(snap_path.parent.parent / 'static_topology.npz')
        if snap_path.parent.parent.name == 'snapshots':
            candidates.append(snap_path.parent.parent.parent / 'static_topology.npz')
    for cand in candidates:
        if cand.is_file() and cand.stat().st_size <= MAX_RAW_SNAPSHOT_BYTES:
            file_key = ('file', str(cand.resolve()))
            loaded = cache.get(file_key)
            if loaded is None:
                loaded = _StaticColumns(cand)
                cache[file_key] = loaded
            cache[dir_key] = loaded
            return loaded
    for art in manifest.get('artifacts') or []:
        if art.get('role') == 'static-topology' and art.get('artifact_id') and art.get('sha256'):
            art_key = ('artifact', str(art['artifact_id']), str(art['sha256']))
            loaded = cache.get(art_key)
            if loaded is not None:
                cache[dir_key] = loaded
                return loaded
            try:
                topo_p = _resolve_artifact_path(root, client, art, '.npz')
                loaded = _StaticColumns(topo_p)
                cache[art_key] = loaded
                cache[dir_key] = loaded
                return loaded
            except Exception:
                break
    empty: dict = {}
    cache[dir_key] = empty
    return empty


class _LazyStaticTopology:
    """Defer static_topology.npz disk load until a field or rigid mesh actually queries it."""

    def __init__(self, root: Path, client, manifest: dict, snap_path: Path, cache: dict) -> None:
        self._args = (root, client, manifest, snap_path, cache)
        self._loaded: Mapping | None = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        if isinstance(self._loaded, _StaticColumns):
            self._loaded.close()

    def _get(self) -> Mapping:
        if self._loaded is None:
            self._loaded = _load_static_topology(*self._args)
        return self._loaded

    def __contains__(self, key: object) -> bool:
        return key in self._get()

    def __getitem__(self, key: str):
        return self._get()[key]

    def __iter__(self):
        return iter(self._get())

    def get(self, key: str, default=None):
        return self._get().get(key, default)


def _read_npz_member_shape(npz_data, key: str) -> tuple[int, ...] | None:
    """Inspect .npy array shape from NpzFile header without decompressing full coordinate payload."""
    header = unified_results._read_npy_header(npz_data, key)
    return header.shape if header is not None else None


def _select_lossless_representation(sample: dict) -> tuple[dict, str]:
    reps = sample.get('representations') or []
    npz_formats = ('mpm.native.npz', unified_results.UNIFIED_SNAPSHOT)
    npz_rep = next(
        (r for r in reps if r.get('format_id') in npz_formats and r.get('lossy') is not True and isinstance(r.get('artifact'), dict)),
        None,
    )
    if npz_rep is not None:
        return npz_rep, '.npz'
    vtu_rep = next(
        (r for r in reps if r.get('format_id') == 'mpm.native.vtu' and r.get('lossy') is not True and isinstance(r.get('artifact'), dict)),
        None,
    )
    if vtu_rep is not None:
        return vtu_rep, '.vtu'
    raise ValueError('当前结果样本没有无损原始精度数据（mpm.native.npz / mpm.unified.snapshot.npz / mpm.native.vtu），拒绝使用抽稀缓冲计算科学统计。')


def _normalize_component(component) -> str | int:
    if component is None:
        return 'magnitude'
    if isinstance(component, bool):
        raise ValueError('component 必须为 "magnitude" 或非负整数分量索引。')
    if isinstance(component, int):
        if component < 0:
            raise ValueError('component 分量索引不能为负数。')
        return component
    if isinstance(component, str):
        low = component.strip().lower()
        if low == 'magnitude':
            return 'magnitude'
        if low in _AXIS_INDEX:
            return _AXIS_INDEX[low]
        if low in _VOIGT_INDEX:
            return _VOIGT_INDEX[low]
        if low.isdigit():
            return int(low)
    raise ValueError(f'不支持的 component 参数：{component!r}。请使用 "magnitude" 或非负整数。')


def _reduce_array_component(raw_arr: np.ndarray, field_id: str, component: str | int) -> tuple[np.ndarray, np.ndarray | None, str | int]:
    """Reduce a float64 field array according to component, preserving exact float64 arithmetic."""
    arr = np.asarray(raw_arr, dtype=np.float64)
    if arr.ndim == 1:
        if component not in ('magnitude', 0):
            raise ValueError(f'标量场 {field_id} 仅包含 1 个分量，不支持 component={component!r}。')
        return arr, None, 0 if component == 0 else 'scalar'
    if arr.ndim != 2:
        raise ValueError(f'字段 {field_id} 的维度 {arr.shape} 不受支持。')
    ncols = int(arr.shape[1])
    if component == 'magnitude':
        if ncols == 1:
            return arr[:, 0], None, 'scalar'
        if ncols in (2, 3):
            mag = np.sqrt(np.sum(arr ** 2, axis=1))
            return mag, arr, 'magnitude'
        if ncols >= 6:
            family = _classify_voigt6_family(field_id)
            if family == 'stress':
                sxx, syy, szz = arr[:, 0], arr[:, 1], arr[:, 2]
                sxy, sxz, syz = arr[:, 3], arr[:, 4], arr[:, 5]
                vm = np.sqrt(
                    np.maximum(
                        0.0,
                        0.5 * ((sxx - syy) ** 2 + (syy - szz) ** 2 + (szz - sxx) ** 2 + 6.0 * (sxy ** 2 + sxz ** 2 + syz ** 2)),
                    )
                )
                return vm, arr[:, :6], 'magnitude'
            if family == 'strain':
                exx, eyy, ezz = arr[:, 0], arr[:, 1], arr[:, 2]
                exy, exz, eyz = arr[:, 3], arr[:, 4], arr[:, 5]
                eq = np.sqrt(
                    np.maximum(
                        0.0,
                        (2.0 / 9.0) * ((exx - eyy) ** 2 + (eyy - ezz) ** 2 + (ezz - exx) ** 2 + 6.0 * (exy ** 2 + exz ** 2 + eyz ** 2)),
                    )
                )
                return eq, arr[:, :6], 'magnitude'
            raise ValueError(
                f'{ncols} 分量字段 {field_id!r} 无法判定为对称应力或应变张量，禁止回退到非旋转客观的原始欧氏范数；请显式指定分量索引 component=0..{ncols - 1}（或 xx/yy/zz/xy/xz/yz）。'
            )
        raise ValueError(
            f'{ncols} 分量字段 {field_id!r} 不支持默认 magnitude 归约；请显式指定具体分量索引 component=0..{ncols - 1}。'
        )
    if not isinstance(component, int) or not 0 <= component < ncols:
        raise ValueError(f'字段 {field_id} 共 {ncols} 个分量，component={component!r} 越界。')
    return arr[:, component], arr, component


_INITIAL_RIGID_POSE_CACHE: dict[tuple[str, int], tuple[tuple[str, int, int], dict]] = {}


def _read_initial_rigid_pose_npz(init_path: Path, *, require_zero_stamp: bool) -> dict | None:
    try:
        if not init_path.is_file() or init_path.stat().st_size > MAX_RAW_SNAPSHOT_BYTES:
            return None
        with np.load(init_path, allow_pickle=False) as z:
            ci = {k.lower(): k for k in z.files}
            has_step = 'step' in ci and np.asarray(z[ci['step']]).shape == ()
            step_zero = has_step and int(z[ci['step']]) == 0
            has_time = False
            time_zero = False
            for tk in ('time_s', 'time'):
                if tk in ci and np.asarray(z[ci[tk]]).shape == ():
                    tv = float(z[ci[tk]])
                    if math.isfinite(tv):
                        has_time = True
                        if tv == 0.0:
                            time_zero = True
                        break
            if require_zero_stamp:
                if not (step_zero or time_zero):
                    return None
            else:
                if (has_step or has_time) and not (step_zero or time_zero):
                    return None
            for pk in ('body_poses', 'rigid_body_poses', 'initial_body_poses', 'rigid_initial_body_poses'):
                if pk in ci:
                    arr = np.asarray(z[ci[pk]], dtype=np.float64)
                    if arr.ndim == 2 and arr.shape[1] >= 7 and np.all(np.isfinite(arr)):
                        return {'body_poses': arr}
            for pos_k, rot_k in (
                ('body_positions', 'body_rotations'),
                ('rigid_body_positions', 'rigid_body_rotations'),
                ('initial_body_positions', 'initial_body_rotations'),
                ('rigid_initial_body_positions', 'rigid_initial_body_rotations'),
            ):
                if pos_k in ci and rot_k in ci:
                    pos_a = np.asarray(z[ci[pos_k]], dtype=np.float64)
                    rot_a = np.asarray(z[ci[rot_k]], dtype=np.float64)
                    if np.all(np.isfinite(pos_a)) and np.all(np.isfinite(rot_a)):
                        return {'body_positions': pos_a, 'body_rotations': rot_a}
    except Exception:
        return None
    return None


def _find_initial_rigid_pose_for_snapshot(snap_path: Path | None) -> dict | None:
    import re

    if snap_path is None:
        return None
    try:
        resolved_snap = snap_path.resolve()
        snapshots_dir = resolved_snap.parent.parent
        if not snapshots_dir.is_dir():
            return None
        dir_mtime = int(snapshots_dir.stat().st_mtime_ns)
    except OSError:
        return None

    dir_key = (str(snapshots_dir), dir_mtime)
    cached_entry = _INITIAL_RIGID_POSE_CACHE.get(dir_key)
    if cached_entry is not None:
        file_sig, cached_pose = cached_entry
        try:
            st = Path(file_sig[0]).stat()
            if (int(st.st_mtime_ns), int(st.st_size)) == (file_sig[1], file_sig[2]):
                return cached_pose
        except OSError:
            pass

    cand_names = ('rigid_state.npz',) if resolved_snap.name == 'rigid_state.npz' else ('rigid_state.npz', resolved_snap.name)
    chosen_file: Path | None = None
    pose_dict: dict | None = None

    step0_dir = snapshots_dir / 'step-000000'
    if step0_dir.is_dir():
        for cname in cand_names:
            cand = step0_dir / cname
            pose_dict = _read_initial_rigid_pose_npz(cand, require_zero_stamp=False)
            if pose_dict is not None:
                chosen_file = cand
                break

    if pose_dict is None:
        step_dirs: list[tuple[int, str, Path]] = []
        try:
            for child in snapshots_dir.iterdir():
                if not child.is_dir():
                    continue
                m = re.match(r'^step-(\d+)$', child.name, re.IGNORECASE)
                if m:
                    step_dirs.append((int(m.group(1)), child.name, child))
        except OSError:
            step_dirs = []
        step_dirs.sort(key=lambda item: (item[0], item[1]))
        for _, _, sdir in step_dirs:
            present = [sdir / cname for cname in cand_names if (sdir / cname).is_file()]
            if not present:
                continue
            for cand in present:
                pose_dict = _read_initial_rigid_pose_npz(cand, require_zero_stamp=True)
                if pose_dict is not None:
                    chosen_file = cand
                    break
            break

    if chosen_file is not None and pose_dict is not None:
        if len(_INITIAL_RIGID_POSE_CACHE) >= 64:
            _INITIAL_RIGID_POSE_CACHE.pop(next(iter(_INITIAL_RIGID_POSE_CACHE)), None)
        try:
            st = chosen_file.stat()
            _INITIAL_RIGID_POSE_CACHE[dir_key] = ((str(chosen_file), int(st.st_mtime_ns), int(st.st_size)), pose_dict)
        except OSError:
            pass
    return pose_dict


def _extract_field_from_npz(
    data,
    static_topo,
    sibling_contact: dict,
    phase: str,
    field_id: str,
    component: str | int,
    raw_positions: np.ndarray | None,
    active_mask: np.ndarray | None,
    raw_count: int,
    triangles: np.ndarray | None,
    *,
    dataset: dict | None = None,
    need_pids: bool = True,
    need_vectors: bool = True,
    step_val: int | None = None,
    time_val: float | None = None,
    snap_path: Path | None = None,
    source_dtypes: set[str] | None = None,
    position_dtypes: set[str] | None = None,
) -> tuple[np.ndarray, np.ndarray | None, np.ndarray, np.ndarray, str | int]:
    """Read only the required column(s) in exact float64 and return (values, vectors_or_None, positions, entity_ids, eff_comp)."""
    names = set(data.files)
    ci_names = {k.lower(): k for k in names}
    ci_sibling = {k.lower(): k for k in sibling_contact}
    _ci_topo_cache: dict[str, str] | None = None

    def _ci_topo() -> dict[str, str]:
        nonlocal _ci_topo_cache
        if _ci_topo_cache is None:
            _ci_topo_cache = {k.lower(): k for k in static_topo}
        return _ci_topo_cache

    if raw_positions is None:
        positions = np.empty((0, 3), dtype=np.float64)
    elif active_mask is not None:
        positions = raw_positions[active_mask]
    else:
        positions = raw_positions

    if not need_pids:
        entity_ids = np.empty(0, dtype=np.int64)
    else:
        if 'particle_id' in ci_names:
            raw_pids = np.asarray(data[ci_names['particle_id']], dtype=np.int64).ravel()
        elif 'particle_ids' in ci_names:
            raw_pids = np.asarray(data[ci_names['particle_ids']], dtype=np.int64).ravel()
        else:
            raw_pids = np.arange(raw_count, dtype=np.int64)
        if raw_pids.shape != (raw_count,):
            raw_pids = np.arange(raw_count, dtype=np.int64)
        entity_ids = raw_pids[active_mask] if active_mask is not None else raw_pids

    def _get_col_raw(key: str):
        for cand in (key, _strip_phase_prefix(key)):
            if cand in names:
                return np.asarray(data[cand])
            low_c = cand.lower()
            if low_c in ci_names:
                return np.asarray(data[ci_names[low_c]])
            if cand in sibling_contact:
                return np.asarray(sibling_contact[cand])
            if low_c in ci_sibling:
                return np.asarray(sibling_contact[ci_sibling[low_c]])
            ci_t = _ci_topo()
            if phase == 'solid' and f'solid_{low_c}' in ci_t:
                return np.asarray(static_topo[ci_t[f'solid_{low_c}']])
            if phase == 'water' and f'water_{low_c}' in ci_t:
                return np.asarray(static_topo[ci_t[f'water_{low_c}']])
            if phase == 'rigid_surface':
                for alias in (low_c, f'rigid_{low_c}'):
                    if alias in ci_t:
                        return np.asarray(static_topo[ci_t[alias]])
        return None

    def _get_col(key: str):
        raw = _get_col_raw(key)
        if raw is None:
            return None
        if source_dtypes is not None and (key not in ('body_index', 'point_body_index')
                                          or low_id in ('body_index', 'point_body_index')):
            source_dtypes.add(raw.dtype.name)
        return np.asarray(raw, dtype=np.float64)

    def _get_col_any(*keys: str):
        for k in keys:
            found = _get_col(k)
            if found is not None:
                return found
        return None

    def _uses_geometry():
        if source_dtypes is not None and position_dtypes:
            source_dtypes.update(position_dtypes)

    prefer_face_domain = _is_face_domain_field(field_id, dataset)

    def _apply_entity(arr: np.ndarray, *, prefer_faces: bool | None = None):
        use_face_first = prefer_face_domain if prefer_faces is None else prefer_faces
        if use_face_first and triangles is not None and arr.ndim >= 1 and arr.shape[0] == len(triangles):
            if raw_positions is not None:
                centroids = (
                    raw_positions[triangles[:, 0]]
                    + raw_positions[triangles[:, 1]]
                    + raw_positions[triangles[:, 2]]
                ) / 3.0
            else:
                centroids = np.empty((0, 3), dtype=np.float64)
            face_ids = np.arange(len(triangles), dtype=np.int64) if need_pids else np.empty(0, dtype=np.int64)
            return arr, centroids, face_ids
        if arr.ndim >= 1 and arr.shape[0] == raw_count:
            return (arr[active_mask] if active_mask is not None else arr), positions, entity_ids
        if triangles is not None and arr.ndim >= 1 and arr.shape[0] == len(triangles):
            # Face-associated contact data on rigid surface mesh: exact triangle centroids in float64.
            if raw_positions is not None:
                centroids = (
                    raw_positions[triangles[:, 0]]
                    + raw_positions[triangles[:, 1]]
                    + raw_positions[triangles[:, 2]]
                ) / 3.0
            else:
                centroids = np.empty((0, 3), dtype=np.float64)
            face_ids = np.arange(len(triangles), dtype=np.int64) if need_pids else np.empty(0, dtype=np.int64)
            return arr, centroids, face_ids
        raise ValueError(f'字段 {field_id} 的长度 {arr.shape} 与当前相实体数不匹配。')

    def _triangle_normals_and_areas() -> tuple[np.ndarray, np.ndarray]:
        assert triangles is not None and raw_positions is not None
        _uses_geometry()
        p0 = raw_positions[triangles[:, 0]]
        p1 = raw_positions[triangles[:, 1]]
        p2 = raw_positions[triangles[:, 2]]
        cross = np.cross(p1 - p0, p2 - p0)
        areas = np.maximum(0.5 * np.linalg.norm(cross, axis=1), 1e-30)
        normals = cross / (2.0 * areas[:, None])
        return normals, areas

    core_id = _strip_phase_prefix(field_id)
    low_id = core_id.lower()

    # Special aliases & derived quantities
    if low_id == 'position':
        _uses_geometry()
        vals, vecs, eff = _reduce_array_component(positions, 'position', component)
        return vals, vecs, positions, entity_ids, eff

    if low_id == 'displacement' or low_id.startswith('displacement_'):
        if low_id != 'displacement':
            direct = _get_col(core_id)
            if direct is not None and direct.ndim == 1:
                direct, pos_out, ids_out = _apply_entity(direct)
                vals, vecs, eff = _reduce_array_component(direct, field_id, component)
                return vals, vecs, pos_out, ids_out, eff
        arr = _get_col('displacement')
        if arr is None and phase == 'rigid_surface' and raw_positions is not None:
            _uses_geometry()
            ref_raw = _get_col_raw('reference_coordinates')
            ref = None
            is_low_prec_large = (
                ref_raw is not None
                and np.issubdtype(ref_raw.dtype, np.floating)
                and ref_raw.dtype.itemsize < 8
                and raw_positions.size > 0
                and float(np.max(np.abs(raw_positions))) > 10_000.0
            )
            if ref_raw is not None and not is_low_prec_large:
                if source_dtypes is not None:
                    source_dtypes.add(ref_raw.dtype.name)
                ref = np.asarray(ref_raw, dtype=np.float64)
            elif is_low_prec_large or ref_raw is None:
                v_local = _get_col('vertices_local')
                b_idx_raw = _get_col_any('body_index', 'point_body_index')
                b_idx = np.asarray(b_idx_raw, dtype=np.int64).ravel() if b_idx_raw is not None else None
                if v_local is not None:
                    ci_t = _ci_topo()
                    for pk in (
                        'rigid_initial_body_poses', 'initial_body_poses',
                        'rigid_reference_body_poses', 'reference_body_poses',
                        'rigid_body_poses', 'body_poses',
                    ):
                        if pk in ci_t:
                            try:
                                cand = _apply_rigid_pose(v_local, b_idx, {'body_poses': static_topo[ci_t[pk]]})
                                if cand.shape == raw_positions.shape and np.all(np.isfinite(cand)):
                                    ref = cand
                                    break
                            except Exception:
                                pass
                    if ref is None:
                        for pos_k, rot_k in (
                            ('rigid_initial_body_positions', 'rigid_initial_body_rotations'),
                            ('initial_body_positions', 'initial_body_rotations'),
                            ('rigid_reference_body_positions', 'rigid_reference_body_rotations'),
                            ('reference_body_positions', 'reference_body_rotations'),
                            ('rigid_body_positions', 'rigid_body_rotations'),
                            ('body_positions', 'body_rotations'),
                        ):
                            if pos_k in ci_t and rot_k in ci_t:
                                try:
                                    cand = _apply_rigid_pose(
                                        v_local,
                                        b_idx,
                                        {'body_positions': static_topo[ci_t[pos_k]], 'body_rotations': static_topo[ci_t[rot_k]]},
                                    )
                                    if cand.shape == raw_positions.shape and np.all(np.isfinite(cand)):
                                        ref = cand
                                        break
                                except Exception:
                                    pass
                    if ref is None and snap_path is not None:
                        init_pose = _find_initial_rigid_pose_for_snapshot(snap_path)
                        if init_pose is not None:
                            try:
                                cand = _apply_rigid_pose(v_local, b_idx, init_pose)
                                if cand.shape == raw_positions.shape and np.all(np.isfinite(cand)):
                                    ref = cand
                            except Exception:
                                pass
                if ref is None and (step_val == 0 or (time_val is not None and float(time_val) == 0.0)):
                    ref = raw_positions.copy()
                if ref is None and ref_raw is not None:
                    ref = np.asarray(ref_raw, dtype=np.float64)
            if ref is None:
                ref = _get_col('vertices_local')
            if ref is not None and ref.shape == raw_positions.shape:
                arr = raw_positions - ref
        if arr is None:
            raise ValueError(f'当前 {phase} 快照不包含位移场 {field_id}。')
        arr, pos_out, ids_out = _apply_entity(arr)
        if low_id == 'displacement':
            vals, vecs, eff = _reduce_array_component(arr, field_id, component)
            return vals, vecs, pos_out, ids_out, eff
        suffix = low_id[len('displacement_'):]
        sub_comp = 'magnitude' if suffix == 'magnitude' else _AXIS_INDEX.get(suffix)
        if sub_comp is None:
            raise ValueError(f'未知位移分量字段：{field_id}')
        vals, vecs, eff = _reduce_array_component(arr, 'displacement', sub_comp)
        return vals, vecs, pos_out, ids_out, eff

    if low_id in ('velocity', 'v') or low_id.startswith('velocity_'):
        if low_id not in ('velocity', 'v'):
            direct = _get_col(core_id)
            if direct is not None and direct.ndim == 1:
                direct, pos_out, ids_out = _apply_entity(direct)
                vals, vecs, eff = _reduce_array_component(direct, field_id, component)
                return vals, vecs, pos_out, ids_out, eff
        arr = _get_col_any('velocity', 'v')
        if arr is None and phase == 'rigid_surface' and ('body_twists' in ci_names or 'body_velocities' in ci_names):
            _uses_geometry()
            b_idx_raw = _get_col_any('body_index', 'point_body_index')
            b_idx = np.asarray(b_idx_raw, dtype=np.int64).ravel() if b_idx_raw is not None else np.zeros(raw_count, dtype=np.int64)
            tw_key = ci_names['body_twists'] if 'body_twists' in ci_names else ci_names['body_velocities']
            tw_all = _get_col(tw_key)
            vel_v = np.zeros_like(raw_positions)
            n_bodies = int(b_idx.max()) + 1 if b_idx.size else 0
            for bi in range(n_bodies):
                sel = b_idx == bi
                if not np.any(sel):
                    continue
                pos_b = (
                    np.asarray(data[ci_names['body_poses']], dtype=np.float64)[bi, :3]
                    if 'body_poses' in ci_names
                    else np.asarray(data[ci_names['body_positions']], dtype=np.float64)[bi]
                )
                tw = tw_all[bi]
                vel_v[sel] = tw[:3] + np.cross(tw[3:6], raw_positions[sel] - pos_b)
            arr = vel_v
        if arr is None:
            raise ValueError(f'当前 {phase} 快照不包含速度场 {field_id}。')
        arr, pos_out, ids_out = _apply_entity(arr)
        if low_id in ('velocity', 'v'):
            vals, vecs, eff = _reduce_array_component(arr, 'velocity', component)
            return vals, vecs, pos_out, ids_out, eff
        suffix = low_id[len('velocity_'):]
        sub_comp = 'magnitude' if suffix == 'magnitude' else _AXIS_INDEX.get(suffix)
        if sub_comp is None:
            raise ValueError(f'未知速度分量字段：{field_id}')
        vals, vecs, eff = _reduce_array_component(arr, 'velocity', sub_comp)
        return vals, vecs, pos_out, ids_out, eff

    tensor_fam, matched_pref, tensor_suf = _split_tensor_alias_and_suffix(low_id)

    if tensor_fam == 'stress':
        if tensor_suf:
            direct = _get_col(core_id)
            if direct is not None and direct.ndim == 1:
                direct, pos_out, ids_out = _apply_entity(direct)
                vals, vecs, eff = _reduce_array_component(direct, field_id, component)
                return vals, vecs, pos_out, ids_out, eff
        arr = _get_col_any(matched_pref, *_STRESS_TENSOR_ALIASES)
        if arr is None:
            direct = _get_col(core_id)
            if direct is not None:
                direct, pos_out, ids_out = _apply_entity(direct)
                vals, vecs, eff = _reduce_array_component(direct, field_id, component)
                return vals, vecs, pos_out, ids_out, eff
            raise ValueError(f'当前 {phase} 快照不包含应力场 {field_id}。')
        arr, pos_out, ids_out = _apply_entity(arr)
        if not tensor_suf:
            vals, vecs, eff = _reduce_array_component(arr, 'stress', component)
            return vals, vecs, pos_out, ids_out, eff
        if tensor_suf in ('von_mises', 'magnitude'):
            vals, vecs, eff = _reduce_array_component(arr, 'stress', 'magnitude')
            return vals, vecs, pos_out, ids_out, ('von_mises' if tensor_suf == 'von_mises' else eff)
        if tensor_suf == 'mean':
            return (arr[:, 0] + arr[:, 1] + arr[:, 2]) / 3.0, arr[:, :6], pos_out, ids_out, 'mean'
        if tensor_suf in _VOIGT_INDEX:
            idx = _VOIGT_INDEX[tensor_suf]
            return arr[:, idx], arr[:, :6], pos_out, ids_out, idx
        raise ValueError(f'未知应力分量字段：{field_id}')

    if tensor_fam == 'strain':
        if tensor_suf:
            direct = _get_col(core_id)
            if direct is not None and direct.ndim == 1:
                direct, pos_out, ids_out = _apply_entity(direct)
                vals, vecs, eff = _reduce_array_component(direct, field_id, component)
                return vals, vecs, pos_out, ids_out, eff
        arr = _get_col_any(matched_pref, *_STRAIN_TENSOR_ALIASES)
        if arr is None:
            direct = _get_col(core_id)
            if direct is not None:
                direct, pos_out, ids_out = _apply_entity(direct)
                vals, vecs, eff = _reduce_array_component(direct, field_id, component)
                return vals, vecs, pos_out, ids_out, eff
            raise ValueError(f'当前 {phase} 快照不包含应变场 {field_id}。')
        arr, pos_out, ids_out = _apply_entity(arr)
        if not tensor_suf:
            vals, vecs, eff = _reduce_array_component(arr, 'strain', component)
            return vals, vecs, pos_out, ids_out, eff
        if tensor_suf in ('equivalent', 'magnitude'):
            vals, vecs, eff = _reduce_array_component(arr, 'strain', 'magnitude')
            return vals, vecs, pos_out, ids_out, ('equivalent' if tensor_suf == 'equivalent' else eff)
        if tensor_suf == 'volumetric':
            return arr[:, 0] + arr[:, 1] + arr[:, 2], arr[:, :6], pos_out, ids_out, 'volumetric'
        if tensor_suf in _VOIGT_INDEX:
            idx = _VOIGT_INDEX[tensor_suf]
            return arr[:, idx], arr[:, :6], pos_out, ids_out, idx
        raise ValueError(f'未知应变分量字段：{field_id}')

    if tensor_fam == 'equiv_plastic_strain':
        for alias in _PLASTIC_SCALAR_ALIASES:
            cand = _get_col(alias)
            if cand is not None and cand.ndim == 1:
                cand, pos_out, ids_out = _apply_entity(cand)
                vals, vecs, eff = _reduce_array_component(cand, field_id, component)
                return vals, vecs, pos_out, ids_out, eff
        pstrain = _get_col('plastic_strain')
        if pstrain is not None:
            pstrain, pos_out, ids_out = _apply_entity(pstrain)
            vals, vecs, eff = _reduce_array_component(pstrain, 'plastic_strain', 'magnitude')
            return vals, vecs, pos_out, ids_out, 'equivalent'
        raise ValueError(f'当前 {phase} 快照不包含等效塑性应变场 {field_id}。')

    if tensor_fam == 'plastic_strain':
        if tensor_suf:
            direct = _get_col(core_id)
            if direct is not None and direct.ndim == 1:
                direct, pos_out, ids_out = _apply_entity(direct)
                vals, vecs, eff = _reduce_array_component(direct, field_id, component)
                return vals, vecs, pos_out, ids_out, eff
        pstrain = _get_col('plastic_strain')
        if pstrain is None:
            raise ValueError(f'当前 {phase} 快照不包含塑性应变场 {field_id}。')
        pstrain, pos_out, ids_out = _apply_entity(pstrain)
        if not tensor_suf:
            vals, vecs, eff = _reduce_array_component(pstrain, 'plastic_strain', component)
            return vals, vecs, pos_out, ids_out, eff
        if tensor_suf in ('equivalent', 'magnitude'):
            vals, vecs, eff = _reduce_array_component(pstrain, 'plastic_strain', 'magnitude')
            return vals, vecs, pos_out, ids_out, ('equivalent' if tensor_suf == 'equivalent' else eff)
        if tensor_suf == 'volumetric':
            return pstrain[:, 0] + pstrain[:, 1] + pstrain[:, 2], pstrain[:, :6], pos_out, ids_out, 'volumetric'
        if tensor_suf in _VOIGT_INDEX:
            idx = _VOIGT_INDEX[tensor_suf]
            return pstrain[:, idx], pstrain[:, :6], pos_out, ids_out, idx
        raise ValueError(f'未知塑性应变分量字段：{field_id}')

    for c_pfx in ('', 'solid_', 'fluid_', 'rigid_'):
        norm_trac_names = (f'{c_pfx}contact_normal_traction', f'{c_pfx}contact_normal_traction_pa')
        if low_id in norm_trac_names:
            arr = _get_col_any(f'{c_pfx}contact_normal_traction_pa', f'{c_pfx}contact_normal_traction')
            if arr is None and triangles is not None:
                fn = _get_col(f'{c_pfx}contact_normal_force')
                if fn is not None and fn.ndim == 2 and fn.shape == (len(triangles), 3):
                    normals, areas = _triangle_normals_and_areas()
                    arr = -np.sum(fn * normals, axis=1) / areas
            if arr is None:
                raise ValueError(f'当前 {phase} 快照不包含法向接触应力场 {field_id}。')
            arr, pos_out, ids_out = _apply_entity(arr, prefer_faces=True)
            vals, vecs, eff = _reduce_array_component(arr, field_id, component)
            return vals, vecs, pos_out, ids_out, eff

        tan_trac_base_names = (f'{c_pfx}contact_tangent_traction', f'{c_pfx}contact_tangent_traction_pa')
        tan_trac_prefix = f'{c_pfx}contact_tangent_traction_'
        if low_id in tan_trac_base_names or (low_id.startswith(tan_trac_prefix) and low_id not in tan_trac_base_names):
            arr = _get_col_any(f'{c_pfx}contact_tangent_traction_pa', f'{c_pfx}contact_tangent_traction')
            if arr is None and triangles is not None:
                ft = _get_col(f'{c_pfx}contact_tangent_force')
                if ft is not None and ft.ndim == 2 and ft.shape == (len(triangles), 3):
                    _, areas = _triangle_normals_and_areas()
                    arr = ft / areas[:, None]
            if arr is None:
                raise ValueError(f'当前 {phase} 快照不包含切向接触应力场 {field_id}。')
            arr, pos_out, ids_out = _apply_entity(arr, prefer_faces=True)
            if low_id in tan_trac_base_names:
                vals, vecs, eff = _reduce_array_component(arr, f'{c_pfx}contact_tangent_traction_pa', component)
                return vals, vecs, pos_out, ids_out, eff
            suffix = low_id[len(tan_trac_prefix):]
            sub_comp = 'magnitude' if suffix == 'magnitude' else _AXIS_INDEX.get(suffix)
            if sub_comp is None:
                raise ValueError(f'未知接触分量字段：{field_id}')
            vals, vecs, eff = _reduce_array_component(arr, f'{c_pfx}contact_tangent_traction_pa', sub_comp)
            return vals, vecs, pos_out, ids_out, eff

        for f_kind in ('contact_normal_force', 'contact_tangent_force'):
            raw_col = f'{c_pfx}{f_kind}'
            f_prefix = f'{raw_col}_'
            if low_id == raw_col or low_id.startswith(f_prefix):
                arr = _get_col(raw_col)
                if arr is None:
                    raise ValueError(f'当前 {phase} 快照不包含接触场 {field_id}。')
                arr, pos_out, ids_out = _apply_entity(arr, prefer_faces=True)
                if low_id == raw_col:
                    vals, vecs, eff = _reduce_array_component(arr, raw_col, component)
                    return vals, vecs, pos_out, ids_out, eff
                suffix = low_id[len(f_prefix):]
                sub_comp = 'magnitude' if suffix == 'magnitude' else _AXIS_INDEX.get(suffix)
                if sub_comp is None:
                    raise ValueError(f'未知接触分量字段：{field_id}')
                vals, vecs, eff = _reduce_array_component(arr, raw_col, sub_comp)
                return vals, vecs, pos_out, ids_out, eff

    # Direct column lookup (pressure, mass, volume, contact_*, custom scalar/vector)
    arr = _get_col(field_id)
    if arr is None and low_id == 'body_index':
        arr = _get_col('point_body_index')
    if arr is None:
        raise ValueError(f'当前 {phase} 快照不包含物理场 {field_id}。')
    if low_id == 'pressure' and arr.ndim != 1:
        raise ValueError('当前快照中的 pressure 为欧拉背景网格数组而非粒子压力场。')
    arr, pos_out, ids_out = _apply_entity(arr)
    vals, vecs, eff = _reduce_array_component(arr, field_id, component)
    return vals, vecs, pos_out, ids_out, eff


def _load_frame_vtu(
    path: Path,
    field_id: str,
    component: str | int,
    sample: dict,
    *,
    need_positions: bool = True,
    need_pids: bool = True,
    need_vectors: bool = True,
) -> dict:
    """Lossless float64 VTU reader decoding only Points, particle_id, active, and target DataArray."""
    import xml.etree.ElementTree as ET
    from particraft_cad.result_preview import _decode_vtu_data_array

    raw = path.read_bytes()
    appended_idx = raw.find(b'<AppendedData')
    appended_raw = None
    appended_encoding = 'raw'
    if appended_idx >= 0:
        header_xml = raw[:appended_idx].decode('utf-8', errors='replace')
        if '</VTKFile>' not in header_xml:
            header_xml += '</VTKFile>'
        tag_end = raw.find(b'>', appended_idx)
        tag_text = raw[appended_idx:tag_end + 1].decode('utf-8', errors='replace')
        if 'encoding="base64"' in tag_text or "encoding='base64'" in tag_text:
            appended_encoding = 'base64'
        marker_idx = raw.find(b'_', tag_end + 1)
        end_tag_idx = raw.rfind(b'</AppendedData>')
        appended_raw = raw[marker_idx + 1:end_tag_idx] if end_tag_idx > marker_idx else raw[marker_idx + 1:]
    else:
        header_xml = raw.decode('utf-8', errors='replace')

    root_el = ET.fromstring(header_xml)
    endian = '>' if root_el.attrib.get('byte_order') == 'BigEndian' else '<'
    header_type = root_el.attrib.get('header_type', 'UInt32')
    header_fmt = f"{endian}{'Q' if header_type == 'UInt64' else 'I'}"
    compressed = 'zlib' in (root_el.attrib.get('compressor') or '').lower()

    grid = root_el.find('UnstructuredGrid')
    piece = grid.find('Piece') if grid is not None else None
    if piece is None:
        raise ValueError(f'VTU 文件结构无效：{path.name}')

    time_s = (sample.get('coordinates') or {}).get('time')
    field_data = grid.find('FieldData')
    if field_data is not None:
        for da in field_data.findall('DataArray'):
            if (da.attrib.get('Name') or '').lower() in {'timevalue', 'time', 'time_s'}:
                t_arr = _decode_vtu_data_array(da, appended_raw, appended_encoding, endian, header_fmt, compressed)
                if t_arr.size >= 1 and math.isfinite(float(t_arr.ravel()[0])):
                    time_s = float(t_arr.ravel()[0])
                break

    points_da = piece.find('Points/DataArray')
    if points_da is None:
        raise ValueError(f'VTU 缺少 Points 坐标：{path.name}')
    core_id = _strip_phase_prefix(field_id)
    low_id = core_id.lower()
    raw_positions: np.ndarray | None = None
    source_dtype = None
    piece_npts = piece.attrib.get('NumberOfPoints')
    if need_positions or low_id == 'position' or not (piece_npts and piece_npts.strip().isdigit()):
        raw_positions = _decode_vtu_data_array(points_da, appended_raw, appended_encoding, endian, header_fmt, compressed)
        source_dtype = raw_positions.dtype.name
        raw_positions = np.asarray(raw_positions, dtype=np.float64)
        if raw_positions.ndim == 1 and raw_positions.size % 3 == 0:
            raw_positions = raw_positions.reshape(-1, 3)
        raw_count = int(raw_positions.shape[0])
    else:
        raw_count = int(piece_npts.strip())

    base_name = _base_field_name(core_id)
    base_low = base_name.lower()
    tensor_fam, matched_pref, tensor_suf = _split_tensor_alias_and_suffix(low_id)

    target_names = {field_id.lower(), low_id, base_low}
    if base_low == 'velocity':
        target_names.add('v')
    elif tensor_fam == 'stress' or base_low == 'stress':
        target_names.update(_STRESS_TENSOR_ALIASES)
    elif tensor_fam == 'strain' or base_low == 'strain':
        target_names.update(_STRAIN_TENSOR_ALIASES)
    if tensor_fam in ('equiv_plastic_strain', 'plastic_strain') or low_id in _PLASTIC_SCALAR_ALIASES:
        target_names.update((*_PLASTIC_SCALAR_ALIASES, 'plastic_strain'))

    aux_names = ('particle_id', 'particle_ids', 'active') if need_pids else ('active',)
    decoded: dict[str, np.ndarray] = {}
    point_data = piece.find('PointData')
    if point_data is not None:
        for da in point_data.findall('DataArray'):
            dname = (da.attrib.get('Name') or '').strip()
            low = dname.lower()
            low_core = _strip_phase_prefix(low)
            if low in aux_names or low in target_names or low_core in target_names:
                arr_dec = _decode_vtu_data_array(da, appended_raw, appended_encoding, endian, header_fmt, compressed)
                decoded[low] = arr_dec
                if low_core != low and low_core not in decoded:
                    decoded[low_core] = arr_dec

    active_mask = None
    if 'active' in decoded and decoded['active'].shape == (raw_count,):
        keep = np.asarray(decoded['active']) > 0
        if not keep.all():
            active_mask = keep

    if raw_positions is None:
        positions = np.empty((0, 3), dtype=np.float64)
    else:
        positions = raw_positions[active_mask] if active_mask is not None else raw_positions
    if not need_pids:
        pids = np.empty(0, dtype=np.int64)
    else:
        raw_pids = decoded.get('particle_id', decoded.get('particle_ids'))
        if raw_pids is not None and raw_pids.shape == (raw_count,):
            pids = np.asarray(raw_pids, dtype=np.int64)[active_mask] if active_mask is not None else np.asarray(raw_pids, dtype=np.int64)
        else:
            pids = np.arange(raw_count, dtype=np.int64)
            if active_mask is not None:
                pids = pids[active_mask]

    def _mask_vtu_arr(raw_a) -> np.ndarray:
        nonlocal source_dtype
        source_dtype = raw_a.dtype.name
        a = np.asarray(raw_a, dtype=np.float64)
        return a[active_mask] if active_mask is not None else a

    if low_id == 'position':
        vals, vecs, eff = _reduce_array_component(positions, 'position', component)
    else:
        direct_raw = decoded.get(field_id.lower())
        if direct_raw is None:
            direct_raw = decoded.get(low_id)

        if direct_raw is not None and np.asarray(direct_raw).ndim == 1:
            # Already-split 1D scalar/component column in VTU (e.g. stress_zz, strain_volumetric, ep_eq, pressure):
            # never rewrite sub_comp to 1/2 and slice a 1D array!
            arr_1d = _mask_vtu_arr(direct_raw)
            vals, vecs, eff = _reduce_array_component(arr_1d, field_id, component)
        elif tensor_fam == 'equiv_plastic_strain':
            ep_found = None
            for alias in _PLASTIC_SCALAR_ALIASES:
                cand = decoded.get(alias)
                if cand is not None and np.asarray(cand).ndim == 1:
                    ep_found = _mask_vtu_arr(cand)
                    break
            if ep_found is not None:
                vals, vecs, eff = _reduce_array_component(ep_found, field_id, component)
            elif 'plastic_strain' in decoded:
                arr_ps = _mask_vtu_arr(decoded['plastic_strain'])
                vals, vecs, _ = _reduce_array_component(arr_ps, 'plastic_strain', 'magnitude')
                eff = 'equivalent'
            else:
                raise ValueError(f'VTU 快照不包含物理场 {field_id}。')
        elif direct_raw is not None and (not tensor_suf and low_id == base_low):
            arr = _mask_vtu_arr(direct_raw)
            vals, vecs, eff = _reduce_array_component(arr, field_id, component)
        elif direct_raw is not None and tensor_fam in ('stress', 'strain', 'plastic_strain') and not tensor_suf:
            arr = _mask_vtu_arr(direct_raw)
            vals, vecs, eff = _reduce_array_component(arr, tensor_fam, component)
        else:
            raw_arr = direct_raw if (direct_raw is not None and not tensor_suf and low_id == field_id.lower() and base_low == low_id) else None
            if raw_arr is None:
                raw_arr = decoded.get(base_low)
            if raw_arr is None:
                if base_low == 'velocity':
                    raw_arr = decoded.get('v')
                elif tensor_fam == 'stress' or base_low == 'stress':
                    for alias in (matched_pref, *_STRESS_TENSOR_ALIASES):
                        if alias in decoded:
                            raw_arr = decoded[alias]
                            break
                elif tensor_fam == 'strain' or base_low == 'strain':
                    for alias in (matched_pref, *_STRAIN_TENSOR_ALIASES):
                        if alias in decoded:
                            raw_arr = decoded[alias]
                            break
            if raw_arr is None and direct_raw is not None:
                raw_arr = direct_raw
            if raw_arr is None:
                raise ValueError(f'VTU 快照不包含物理场 {field_id}。')
            arr = _mask_vtu_arr(raw_arr)
            if tensor_fam == 'stress':
                if not tensor_suf:
                    vals, vecs, eff = _reduce_array_component(arr, 'stress', component)
                elif tensor_suf in ('von_mises', 'magnitude'):
                    vals, vecs, eff = _reduce_array_component(arr, 'stress', 'magnitude')
                    if tensor_suf == 'von_mises':
                        eff = 'von_mises'
                elif tensor_suf == 'mean':
                    if arr.ndim != 2 or arr.shape[1] < 6:
                        raise ValueError(f'计算 {field_id} 需要至少 6 分量的对称应力张量，实际形状为 {arr.shape}。')
                    vals = (arr[:, 0] + arr[:, 1] + arr[:, 2]) / 3.0
                    vecs = arr[:, :6]
                    eff = 'mean'
                elif tensor_suf in _VOIGT_INDEX:
                    vals, vecs, eff = _reduce_array_component(arr, 'stress', _VOIGT_INDEX[tensor_suf])
                else:
                    raise ValueError(f'未知应力分量字段：{field_id}')
            elif tensor_fam in ('strain', 'plastic_strain'):
                sem_name = 'plastic_strain' if tensor_fam == 'plastic_strain' else 'strain'
                if not tensor_suf:
                    vals, vecs, eff = _reduce_array_component(arr, sem_name, component)
                elif tensor_suf in ('equivalent', 'magnitude'):
                    vals, vecs, eff = _reduce_array_component(arr, sem_name, 'magnitude')
                    if tensor_suf == 'equivalent':
                        eff = 'equivalent'
                elif tensor_suf == 'volumetric':
                    if arr.ndim != 2 or arr.shape[1] < 6:
                        raise ValueError(f'计算 {field_id} 需要至少 6 分量的对称应变张量，实际形状为 {arr.shape}。')
                    vals = arr[:, 0] + arr[:, 1] + arr[:, 2]
                    vecs = arr[:, :6]
                    eff = 'volumetric'
                elif tensor_suf in _VOIGT_INDEX:
                    vals, vecs, eff = _reduce_array_component(arr, sem_name, _VOIGT_INDEX[tensor_suf])
                else:
                    raise ValueError(f'未知应变分量字段：{field_id}')
            elif low_id != base_low and low_id.startswith(base_low + '_'):
                suffix = low_id[len(base_low) + 1:]
                if suffix == 'magnitude':
                    sub_comp: str | int = 'magnitude'
                elif suffix in _AXIS_INDEX:
                    sub_comp = _AXIS_INDEX[suffix]
                elif suffix in _VOIGT_INDEX:
                    sub_comp = _VOIGT_INDEX[suffix]
                else:
                    raise ValueError(f'未知派生或分量字段：{field_id}')
                vals, vecs, eff = _reduce_array_component(arr, base_name, sub_comp)
            else:
                vals, vecs, eff = _reduce_array_component(arr, field_id, component)

    return dict(
        values=vals,
        source_dtypes={source_dtype} if source_dtype else set(),
        raw_count=raw_count,
        vectors=vecs if need_vectors else None,
        positions_m=positions,
        particle_ids=pids,
        effective_component=eff,
        step=None,
        time_s=float(time_s) if time_s is not None else None,
        active_count=int(len(vals)),
    )


def _load_frame_lossless(
    root: Path,
    client,
    manifest: dict,
    dataset: dict,
    sample: dict,
    field_id: str,
    component: str | int,
    topo_cache: dict,
    *,
    need_positions: bool = True,
    need_pids: bool = True,
    need_vectors: bool = True,
) -> dict:
    phase = _canonical_phase(dataset)
    rep, suffix = _select_lossless_representation(sample)
    snap_path = _resolve_artifact_path(root, client, rep['artifact'], suffix)
    if not snap_path.is_file():
        raise ValueError(f'原始结果快照文件不存在：{snap_path.name}')
    if snap_path.stat().st_size > MAX_RAW_SNAPSHOT_BYTES:
        raise ValueError('原始结果快照超过单文件 512 MB 上限。')
    if suffix == '.vtu':
        return _load_frame_vtu(
            snap_path,
            field_id,
            component,
            sample,
            need_positions=need_positions,
            need_pids=need_pids,
            need_vectors=need_vectors,
        )

    static_topo = _LazyStaticTopology(root, client, manifest, snap_path, topo_cache)
    sibling_contact: dict = {}
    if phase == 'rigid_surface' and 'contact_' in field_id.lower():
        contact_path = snap_path.parent / 'contact_state.npz'
        if contact_path.is_file() and contact_path.stat().st_size <= MAX_RAW_SNAPSHOT_BYTES:
            try:
                with np.load(contact_path, allow_pickle=False) as cdata:
                    needed_c = {field_id.lower(), _strip_phase_prefix(field_id).lower(), _base_field_name(field_id).lower()}
                    if 'traction' in field_id.lower():
                        needed_c.update((
                            'contact_normal_force', 'contact_tangent_force',
                            'solid_contact_normal_force', 'solid_contact_tangent_force',
                            'fluid_contact_normal_force', 'fluid_contact_tangent_force',
                            'rigid_contact_normal_force', 'rigid_contact_tangent_force',
                        ))
                    sibling_contact = {
                        k: cdata[k]
                        for k in cdata.files
                        if k.lower() in needed_c
                    }
            except Exception:
                sibling_contact = {}

    low_core_id = _strip_phase_prefix(field_id).lower()
    source_dtypes: set[str] = set()
    position_dtypes: set[str] = set()
    geom_required = (
        need_positions
        or phase == 'rigid_surface'
        or low_core_id == 'position'
        or ('traction' in low_core_id and 'contact_' in low_core_id)
    )

    try:
        with static_topo, np.load(snap_path, allow_pickle=False) as data:
            names = set(data.files)
            pos_key = 'coordinates' if 'coordinates' in names else ('x' if 'x' in names else ('vertices' if 'vertices' in names else None))
            raw_positions: np.ndarray | None = None
            raw_shape: tuple[int, ...] | None = None
            if pos_key is not None:
                if not geom_required:
                    raw_shape = _read_npz_member_shape(data, pos_key)
                if raw_shape is None:
                    raw_positions = data[pos_key]
                    position_dtypes.add(raw_positions.dtype.name)
                    raw_positions = np.asarray(raw_positions, dtype=np.float64)
                    raw_shape = raw_positions.shape
            elif phase == 'rigid_surface':
                v_local = None
                for k in ('vertices_local', 'rigid_vertices_local'):
                    if k in names:
                        v_local = data[k]
                        break
                    if k in static_topo:
                        v_local = static_topo[k]
                        break
                if v_local is None:
                    raise ValueError(f'刚体快照缺少顶点坐标：{snap_path.name}')
                b_idx = None
                for k in ('body_index', 'point_body_index', 'rigid_point_body_index', 'rigid_body_index'):
                    if k in names:
                        b_idx = np.asarray(data[k], dtype=np.int64)
                        break
                    if k in static_topo:
                        b_idx = np.asarray(static_topo[k], dtype=np.int64)
                        break
                pose_map = {k: data[k] for k in ('body_poses', 'body_positions', 'body_rotations') if k in names}
                position_dtypes.add(v_local.dtype.name)
                position_dtypes.update(arr.dtype.name for arr in pose_map.values())
                raw_positions = _apply_rigid_pose(v_local, b_idx, pose_map)
                raw_shape = raw_positions.shape
            else:
                raise ValueError(f'快照缺少粒子坐标：{snap_path.name}')

            if len(raw_shape) != 2 or raw_shape[1] != 3:
                raise ValueError(f'粒子坐标维度无效：{raw_shape}')
            raw_count = int(raw_shape[0])

            active_mask = None
            if 'active' in names:
                active = np.asarray(data['active'])
                if active.shape == (raw_count,):
                    keep = active > 0
                    if not keep.all():
                        active_mask = keep

            triangles = None
            if 'triangles' in names:
                triangles = np.asarray(data['triangles'], dtype=np.int64)
            elif phase == 'rigid_surface':
                for tk in ('triangles', 'rigid_triangles'):
                    if tk in static_topo:
                        triangles = np.asarray(static_topo[tk], dtype=np.int64)
                        break
            if triangles is not None and raw_positions is None and pos_key is not None and 'traction' in low_core_id:
                raw_positions = np.asarray(data[pos_key], dtype=np.float64)

            step_val = None
            if 'step' in names and np.asarray(data['step']).shape == ():
                step_val = int(data['step'])
            if step_val is None:
                coord_s = (sample.get('coordinates') or {}).get('step')
                if isinstance(coord_s, int):
                    step_val = int(coord_s)
            time_val = None
            for tk in ('time_s', 'time'):
                if tk in names and np.asarray(data[tk]).shape == ():
                    tf = float(data[tk])
                    if math.isfinite(tf):
                        time_val = tf
                    break
            if time_val is None:
                coord_t = (sample.get('coordinates') or {}).get('time')
                if coord_t is not None and math.isfinite(float(coord_t)):
                    time_val = float(coord_t)

            values, vectors, positions_m, entity_ids, eff_comp = _extract_field_from_npz(
                data,
                static_topo,
                sibling_contact,
                phase,
                field_id,
                component,
                raw_positions,
                active_mask,
                raw_count,
                triangles,
                dataset=dataset,
                need_pids=need_pids,
                need_vectors=need_vectors,
                step_val=step_val,
                time_val=time_val,
                snap_path=snap_path,
                source_dtypes=source_dtypes,
                position_dtypes=position_dtypes,
            )
    except (BadZipFile, OSError) as exc:
        raise ValueError(f'无法读取原始 NPZ 快照 {snap_path.name}：{exc}') from exc

    return dict(
        values=values,
        source_dtypes=source_dtypes,
        raw_count=raw_count,
        vectors=vectors if need_vectors else None,
        positions_m=positions_m if need_positions else np.empty((0, 3), dtype=np.float64),
        particle_ids=entity_ids if need_pids else np.empty(0, dtype=np.int64),
        effective_component=eff_comp,
        step=step_val,
        time_s=time_val,
        active_count=int(len(values)),
    )


def _resolve_frame_index(frame_arg, frame_count: int) -> int:
    if frame_count < 1:
        raise ValueError('当前数据集没有任何结果帧。')
    if frame_arg is None:
        return frame_count - 1
    if isinstance(frame_arg, str):
        norm_s = frame_arg.strip().lower()
        if norm_s in ('', 'last'):
            return frame_count - 1
        if norm_s == 'first':
            return 0
        if re.fullmatch(r'[+-]?\d+', norm_s):
            frame_arg = int(norm_s)
    if isinstance(frame_arg, bool) or not isinstance(frame_arg, int):
        raise ValueError('frame 参数必须为 "first"、"last" 或从 0 开始的整数帧号。')
    if not 0 <= frame_arg < frame_count:
        raise ValueError(f'帧序号 {frame_arg} 越界（共 {frame_count} 帧，范围 0..{frame_count - 1}）。')
    return frame_arg


def _field_unit(dataset: dict, field_id: str) -> str:
    low = _strip_phase_prefix(field_id).lower()
    base_low = _base_field_name(field_id).lower()
    for f in dataset.get('fields') or []:
        fid = str(f.get('id') or '')
        fid_low = _strip_phase_prefix(fid).lower()
        if fid == field_id or fid.lower() in (field_id.lower(), low, base_low) or fid_low in (low, base_low):
            u = f.get('unit')
            if isinstance(u, str):
                return u
    return _FIELD_UNITS.get(low, _FIELD_UNITS.get(base_low, ''))


def _quantile_levels(requested):
    levels = dict(p05=0.05, p50=0.5, p95=0.95)
    if requested is not None:
        if not isinstance(requested, list) or not requested:
            raise ValueError('quantiles 必须是非空分位点数组。')
        for q in requested:
            if type(q) not in (int, float) or not 0 <= q <= 1:
                raise ValueError('quantiles 必须是 0 到 1 之间的有限数值。')
            # Decimal formatting avoids labels such as p28.999999999999996.
            percent = format((Decimal(str(q)) * 100).normalize(), 'f')
            label = percent.zfill(2) if '.' not in percent else percent
            levels['p' + label] = float(q)
    return levels


def _compute_stats_dict(frame_data: dict, quantiles=None) -> dict:
    levels = _quantile_levels(quantiles)
    values = frame_data['values']
    positions = frame_data['positions_m']
    pids = frame_data['particle_ids']
    active_count = int(len(values))
    finite_mask = np.isfinite(values)
    finite_count = int(np.count_nonzero(finite_mask))
    if finite_count == 0:
        return dict(
            active_count=active_count,
            finite_count=0,
            min=None,
            max=None,
            mean=None,
            std=None,
            l2_norm=None,
            quantiles=None,
            argmin=None,
            argmax=None,
        )
    f_indices = np.flatnonzero(finite_mask)
    f_vals = values[f_indices]
    min_val = float(np.min(f_vals))
    max_val = float(np.max(f_vals))
    min_ties = f_indices[f_vals == min_val]
    max_ties = f_indices[f_vals == max_val]
    min_idx = int(min_ties[int(np.argmin(pids[min_ties]))])
    max_idx = int(max_ties[int(np.argmin(pids[max_ties]))])
    values_at_levels = np.quantile(f_vals, list(levels.values()))
    return dict(
        active_count=active_count,
        finite_count=finite_count,
        min=min_val,
        max=max_val,
        mean=float(np.mean(f_vals, dtype=np.float64)),
        std=float(np.std(f_vals, dtype=np.float64)),
        l2_norm=float(np.linalg.norm(f_vals)),
        quantiles=dict(zip(levels, values_at_levels.tolist())),
        argmin=dict(
            particle_id=int(pids[min_idx]),
            position_m=[float(c) for c in positions[min_idx]],
            value=min_val,
        ),
        argmax=dict(
            particle_id=int(pids[max_idx]),
            position_m=[float(c) for c in positions[max_idx]],
            value=max_val,
        ),
    )


def _validate_particle_ids(raw_ids) -> list[int]:
    if not isinstance(raw_ids, list) or not raw_ids or len(raw_ids) > MAX_PROBE_PARTICLE_IDS:
        raise ValueError(f'particle_ids 须为 1..{MAX_PROBE_PARTICLE_IDS} 个非负整数构成的数组。')
    out: list[int] = []
    seen: set[int] = set()
    for item in raw_ids:
        if isinstance(item, bool) or not isinstance(item, int) or item < 0:
            raise ValueError('particle_ids 中的每个元素必须是非负整数。')
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _validate_point_m(raw_point) -> np.ndarray:
    if not isinstance(raw_point, list) or len(raw_point) != 3:
        raise ValueError('point_m 必须为 3 元素有限实数数组 [x, y, z]（m）。')
    coords: list[float] = []
    for item in raw_point:
        if isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(float(item)):
            raise ValueError('point_m 坐标必须为有限数值。')
        coords.append(float(item))
    return np.asarray(coords, dtype=np.float64)


def _probe_frame(frame_data: dict, *, particle_ids: list[int] | None, point_m: np.ndarray | None,
                 k_nearest: int, radius_m: float | None) -> dict:
    values = frame_data['values']
    vectors = frame_data['vectors']
    positions = frame_data['positions_m']
    pids = frame_data['particle_ids']
    out: dict = {}

    if particle_ids is not None:
        id_to_idx: dict[int, int] = {}
        wanted = set(particle_ids)
        # Vectorized filter before Python dict build for large N.
        mask = np.isin(pids, particle_ids)
        for idx in np.flatnonzero(mask).tolist():
            pid = int(pids[idx])
            if pid in wanted and pid not in id_to_idx:
                id_to_idx[pid] = idx
        rows = []
        for pid in particle_ids:
            idx = id_to_idx.get(pid)
            if idx is None:
                rows.append(dict(particle_id=pid, found=False, finite=False, position_m=None, value=None))
            else:
                val = float(values[idx])
                is_fin = math.isfinite(val)
                entry = dict(
                    particle_id=pid,
                    found=True,
                    finite=is_fin,
                    position_m=[float(c) for c in positions[idx]],
                    value=val if is_fin else None,
                )
                if vectors is not None and np.all(np.isfinite(vectors[idx])):
                    entry['vector'] = [float(c) for c in vectors[idx]]
                rows.append(entry)
        out['particles'] = rows

    if point_m is not None:
        valid_pos = np.all(np.isfinite(positions), axis=1)
        valid_idx = np.flatnonzero(valid_pos)
        if valid_idx.size == 0:
            out['spatial_probe'] = dict(point_m=point_m.tolist(), nearest=[])
            if radius_m is not None:
                out['spatial_probe']['neighborhood'] = dict(
                    radius_m=radius_m, sample_count=0, mean=None, idw_value=None, min=None, max=None)
        else:
            diff = positions[valid_idx] - point_m[None, :]
            dists = np.sqrt(diff[:, 0] ** 2 + diff[:, 1] ** 2 + diff[:, 2] ** 2)
            k = min(k_nearest, int(valid_idx.size))
            if k < int(valid_idx.size):
                part_idx = np.argpartition(dists, k - 1)
                kth_dist = float(dists[part_idx[k - 1]])
                tie_tol = 1e-12 * max(1.0, kth_dist)
                cand_local = np.flatnonzero(dists <= kth_dist + tie_tol)
            else:
                kth_dist = float(np.max(dists))
                tie_tol = 1e-12 * max(1.0, kth_dist)
                cand_local = np.arange(valid_idx.size)
            # Permutation-independent deterministic ordering:
            # 1) include all candidates within kth_dist + 1e-12 tolerance;
            # 2) group sub-1e-12 floating-point distance ties into equivalence clusters;
            # 3) break ties strictly by ascending int(particle_id), then slice [:k].
            raw_cands = sorted(
                ((float(dists[li]), int(pids[valid_idx[li]]), int(valid_idx[li])) for li in cand_local.tolist()),
                key=lambda item: (item[0], item[1]),
            )
            clustered_cands: list[tuple[int, int, float, int]] = []
            cluster_id = 0
            anchor_dist = raw_cands[0][0]
            for dist_m, pid, g_idx in raw_cands:
                if dist_m - anchor_dist > 1e-12 * max(1.0, anchor_dist):
                    cluster_id += 1
                    anchor_dist = dist_m
                clustered_cands.append((cluster_id, pid, dist_m, g_idx))
            clustered_cands.sort(key=lambda item: (item[0], item[1]))
            cand_pairs = [(dist_m, pid, g_idx) for _cid, pid, dist_m, g_idx in clustered_cands[:k]]
            nearest_rows = []
            for rank, (dist_m, pid, g_idx) in enumerate(cand_pairs, start=1):
                if radius_m is not None and dist_m > radius_m:
                    continue
                val = float(values[g_idx])
                is_fin = math.isfinite(val)
                row = dict(
                    rank=rank,
                    particle_id=pid,
                    position_m=[float(c) for c in positions[g_idx]],
                    distance_m=dist_m,
                    finite=is_fin,
                    value=val if is_fin else None,
                )
                if vectors is not None and np.all(np.isfinite(vectors[g_idx])):
                    row['vector'] = [float(c) for c in vectors[g_idx]]
                nearest_rows.append(row)
            spatial_info: dict = dict(point_m=point_m.tolist(), nearest=nearest_rows)
            if radius_m is not None:
                in_ball = valid_idx[dists <= radius_m]
                in_dists = dists[dists <= radius_m]
                if in_ball.size > 0:
                    ball_vals = values[in_ball]
                    fin_ball = np.isfinite(ball_vals)
                    ball_vals = ball_vals[fin_ball]
                    ball_dists = in_dists[fin_ball]
                else:
                    ball_vals = np.empty(0, dtype=np.float64)
                    ball_dists = np.empty(0, dtype=np.float64)
                if ball_vals.size == 0:
                    spatial_info['neighborhood'] = dict(
                        radius_m=float(radius_m), sample_count=0, mean=None, idw_value=None, min=None, max=None,
                    )
                else:
                    zero_mask = ball_dists == 0.0
                    if np.any(zero_mask):
                        idw = float(np.mean(ball_vals[zero_mask], dtype=np.float64))
                    else:
                        weights = 1.0 / ball_dists
                        idw = float(np.sum(weights * ball_vals, dtype=np.float64) / np.sum(weights, dtype=np.float64))
                    spatial_info['neighborhood'] = dict(
                        radius_m=float(radius_m),
                        sample_count=int(ball_vals.size),
                        mean=float(np.mean(ball_vals, dtype=np.float64)),
                        idw_value=idw,
                        min=float(np.min(ball_vals)),
                        max=float(np.max(ball_vals)),
                    )
            out['spatial_probe'] = spatial_info
        spatial = out['spatial_probe']
        count = (spatial['neighborhood']['sample_count'] if radius_m is not None
                 else sum(row['finite'] for row in spatial['nearest']))
        spatial['valid_sample_count'] = count
        if count == 0:
            spatial['status'] = 'no_samples_at_probe'
        out['valid_sample_count'] = count
        if count == 0:
            out['status'] = 'no_samples_at_probe'
    return out


def _select_series_frame_indices(frame_count: int, frames_arg, stride_arg) -> tuple[list[int], list[int]]:
    """Return (all_selected_indices, inline_indices<=MAX_INLINE_SERIES_POINTS)."""
    if frame_count < 1:
        raise ValueError('当前数据集没有任何结果帧。')
    if frames_arg is not None:
        if not isinstance(frames_arg, list) or not frames_arg or len(frames_arg) > MAX_INLINE_SERIES_POINTS:
            raise ValueError(f'frames 参数须为 1..{MAX_INLINE_SERIES_POINTS} 个整数帧号列表。')
        seen: set[int] = set()
        indices: list[int] = []
        for idx in frames_arg:
            if isinstance(idx, str) and re.fullmatch(r'[+-]?\d+', idx.strip()):
                idx = int(idx.strip())
            if isinstance(idx, bool) or not isinstance(idx, int) or not 0 <= idx < frame_count:
                raise ValueError(f'frames 中包含越界或非法帧序号：{idx!r}')
            if idx not in seen:
                seen.add(idx)
                indices.append(idx)
        indices.sort()
        return indices, indices

    if stride_arg is not None:
        if isinstance(stride_arg, bool) or not isinstance(stride_arg, int) or stride_arg < 1:
            raise ValueError('stride 必须为正整数。')
        indices = list(range(0, frame_count, stride_arg))
    else:
        indices = list(range(frame_count))

    if len(indices) <= MAX_INLINE_SERIES_POINTS:
        return indices, indices
    # Uniformly cover [0 .. len(indices)-1] including exact first & last frames.
    picks = sorted({int(round(pos)) for pos in np.linspace(0, len(indices) - 1, MAX_INLINE_SERIES_POINTS)})
    inline = [indices[p] for p in picks]
    return indices, inline


def _prepare_series_csv_target(root: Path, save_csv_path: str) -> tuple[Path, str]:
    raw = str(save_csv_path or '').strip().replace('\\', '/')
    if not raw or ':' in raw or raw.startswith('/'):
        raise ValueError('save_csv_path 必须为当前会话 results/ 下的相对路径。')
    if raw.startswith('results/'):
        raw = raw[len('results/'):]
    parts = PurePosixPath(raw).parts
    if not parts or any(p in ('', '.', '..') for p in parts):
        raise ValueError('save_csv_path 包含非法路径段。')
    if not raw.lower().endswith('.csv'):
        raw = raw + '.csv'
    resolved_root = Path(root).resolve()
    results_dir = contained(resolved_root, 'results')
    results_dir.mkdir(parents=True, exist_ok=True)
    target = contained(results_dir, raw)
    target.parent.mkdir(parents=True, exist_ok=True)
    return target, target.relative_to(resolved_root).as_posix()


class _StreamingSeriesCsv:
    """Stream CSV rows directly to a temp file and atomically replace target without full-series RAM residency."""

    def __init__(self, root: Path, save_csv_path: str, headers: list[str]) -> None:
        self.target, self.rel_path = _prepare_series_csv_target(root, save_csv_path)
        self._headers = headers
        self._tmp_path: Path | None = None
        self._fh = None
        self._writer = None

    def __enter__(self) -> '_StreamingSeriesCsv':
        fd, tmp_name = tempfile.mkstemp(
            prefix=f'.{self.target.name}.',
            suffix='.tmp',
            dir=str(self.target.parent),
        )
        self._tmp_path = Path(tmp_name)
        self._fh = os.fdopen(fd, 'w', encoding='utf-8', newline='')
        self._writer = csv.writer(self._fh, lineterminator='\n')
        self._writer.writerow(self._headers)
        return self

    def write_row(self, row: list) -> None:
        assert self._writer is not None
        self._writer.writerow(['' if v is None else repr(v) if isinstance(v, float) else v for v in row])

    def commit(self) -> str:
        if self._fh is not None:
            self._fh.flush()
            self._fh.close()
            self._fh = None
        assert self._tmp_path is not None
        for attempt in range(6):
            try:
                os.replace(self._tmp_path, self.target)
                self._tmp_path = None
                return self.rel_path
            except PermissionError:
                if attempt == 5:
                    raise
                time.sleep(0.01 * (2 ** attempt))
        return self.rel_path

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._fh is not None:
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None
        if self._tmp_path is not None:
            try:
                self._tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            self._tmp_path = None


def _save_series_csv(root: Path, save_csv_path: str, headers: list[str], rows: list[list]) -> str:
    with _StreamingSeriesCsv(root, save_csv_path, headers) as stream:
        for r in rows:
            stream.write_row(r)
        return stream.commit()


def _anchor_inline_series(inline_rows: list[list], anchor_rows: list[list | None], max_points: int) -> list[list]:
    """Merge extremum rows into bounded inline series in chronological order without exceeding max_points."""
    if not inline_rows and not any(row is not None for row in anchor_rows):
        return []
    by_frame: dict[int, list] = {int(row[1]): row for row in inline_rows}
    pinned: set[int] = set()
    if inline_rows:
        pinned.add(int(inline_rows[0][1]))
        pinned.add(int(inline_rows[-1][1]))
    added_anchors: list[int] = []
    for row in anchor_rows:
        if row is None:
            continue
        fidx = int(row[1])
        if fidx not in by_frame:
            added_anchors.append(fidx)
        by_frame[fidx] = row
        pinned.add(fidx)

    frames = sorted(by_frame.keys())
    while len(frames) > max_points:
        removable = [pos for pos, f in enumerate(frames) if f not in pinned]
        if not removable:
            break
        # Drop the non-pinned interior point with tightest local span (tie-breaking closest to newly anchored extrema).
        def _drop_key(pos: int) -> tuple[int, int, int]:
            f = frames[pos]
            span = frames[pos + 1] - frames[pos - 1] if 0 < pos < len(frames) - 1 else 10**9
            anchor_dist = min((abs(f - a) for a in added_anchors), default=10**9)
            return (span, anchor_dist, pos)

        drop_pos = min(removable, key=_drop_key)
        frames.pop(drop_pos)
    return [by_frame[f] for f in frames]


def _extract_tracked_particle_scalars(values: np.ndarray, pids: np.ndarray, wanted_pids: list[int]) -> list[float | None]:
    """Extract float64 scalar values for wanted_pids without allocating per-particle position/vector dicts."""
    id_to_idx: dict[int, int] = {}
    wanted = set(wanted_pids)
    mask = np.isin(pids, wanted_pids)
    for idx in np.flatnonzero(mask).tolist():
        pid = int(pids[idx])
        if pid in wanted and pid not in id_to_idx:
            id_to_idx[pid] = idx
    out: list[float | None] = []
    for pid in wanted_pids:
        idx = id_to_idx.get(pid)
        if idx is None:
            out.append(None)
        else:
            val = float(values[idx])
            out.append(val if math.isfinite(val) else None)
    return out


def _compute_series_aggregate_metrics(values: np.ndarray, metric: str) -> dict[str, float | int | None]:
    """Compute only the scalar aggregate metric(s) requested by time_series without O(N log N) quantile copies."""
    finite_mask = np.isfinite(values)
    f_vals = values if bool(np.all(finite_mask)) else values[finite_mask]
    if f_vals.size == 0:
        return dict(finite_count=0, min=None, max=None, mean=None, l2_norm=None)
    result = dict(finite_count=int(f_vals.size))
    if metric in ('min', 'all'):
        result['min'] = float(np.min(f_vals))
    if metric in ('max', 'all'):
        result['max'] = float(np.max(f_vals))
    if metric in ('mean', 'all'):
        result['mean'] = float(np.mean(f_vals, dtype=np.float64))
    if metric in ('l2_norm', 'all'):
        result['l2_norm'] = float(np.linalg.norm(f_vals))
    return result


class _QueryCoverage:
    """Count active field samples separately from frames with a usable query result."""

    def __init__(self):
        self.dtypes = set()
        self.raw_count = self.active_count = self.finite_count = self.valid_frames = 0

    def add(self, frame, valid, *, finite_count=None):
        self.dtypes.update(frame['source_dtypes'])
        self.raw_count += frame['raw_count']
        self.active_count += frame['active_count']
        if finite_count is None:
            finite_count = np.count_nonzero(np.isfinite(frame['values']))
        self.finite_count += int(finite_count)
        self.valid_frames += int(valid)

    def report(self, payload):
        dtypes = sorted(self.dtypes)
        source = dtypes[0] if len(dtypes) == 1 else ('mixed' if dtypes else 'unknown')
        # No viewport data or downcast. The precision of the stored input is
        # independent of the arithmetic used for reductions.
        payload.update(active_count=self.active_count, finite_count=self.finite_count,
                       valid_frame_count=self.valid_frames, has_valid_samples=self.valid_frames > 0,
                       source_dtype=source, source_dtypes=dtypes, precision=source, computation_dtype='float64',
                       lossy=False)
        detail = f"源数据 {'、'.join(dtypes) or '精度未知'}，按 float64 计算"
        if self.valid_frames == 0:
            if not self.raw_count:
                reason = '空相'
            elif not self.active_count:
                reason = '全部失活'
            elif not self.finite_count:
                reason = '活跃样本均为非有限值'
            else:
                reason = '所选测点或粒子未命中有限值'
            detail += f'，无有效有限样本（{reason}）'
        return detail


def _save_frame_csv(root, path, payload):
    """Write a single stats row or one row per requested probe, including misses."""
    common = {k: payload[k] for k in ('time_s', 'frame_index', 'step', 'phase', 'field_id', 'component', 'unit',
                                     'source_dtype', 'active_count', 'finite_count')}
    if payload['query'] == 'stats':
        row = {**common, **{k: payload[k] for k in ('min', 'max', 'mean', 'std', 'l2_norm')}}
        for key in payload['quantiles'] or _quantile_levels(payload.get('requested_quantiles')):
            row[key] = (payload['quantiles'] or {}).get(key)
        for key in ('argmin', 'argmax'):
            extreme = payload[key] or {}
            row[f'{key}_particle_id'] = extreme.get('particle_id')
            for axis, value in zip('xyz', extreme.get('position_m', [None] * 3)):
                row[f'{key}_{axis}_m'] = value
        return _save_series_csv(root, path, list(row), [list(row.values())])

    headers = [*common, 'probe', 'particle_id', 'found', 'finite', 'value', 'x_m', 'y_m', 'z_m',
               'distance_m', 'rank', 'vector', 'point_x_m', 'point_y_m', 'point_z_m',
               'radius_m', 'sample_count', 'min', 'max', 'mean', 'idw_value']
    rows = []
    spatial = payload.get('spatial_probe')
    for kind, entries in (('particle', payload.get('particles', [])),
                          ('nearest', (spatial['nearest'] or [dict(found=False, finite=False)]) if spatial else [])):
        for entry in entries:
            vector = entry.get('vector')
            row = [*common.values(), kind, entry.get('particle_id'), entry.get('found', True), entry['finite'],
                   entry.get('value'), *(entry.get('position_m') or [None] * 3), entry.get('distance_m'),
                   entry.get('rank'), json.dumps(vector) if vector is not None else None]
            if kind == 'nearest':
                row.extend(spatial['point_m'])
                neighborhood = spatial.get('neighborhood', {})
                row.extend(neighborhood.get(k) for k in ('radius_m', 'sample_count', 'min', 'max', 'mean', 'idw_value'))
            rows.append(row + [None] * (len(headers) - len(row)))
    return _save_series_csv(root, path, headers, rows)


def _contact_scope(payload):
    if payload['phase'] != 'rigid_surface' or 'contact_' not in payload['field_id'].lower():
        return ''
    # These are values on triangles, not the resultant from the per-body force table.
    payload.update(spatial_scope='face_group_local_contact', temporal_sampling='snapshots',
                   sampled_step_count=payload['evaluated_count'])
    return f" 刚体局部面接触场，采样 {payload['sampled_step_count']} 个快照步。"


def execute_query(root: Path, client, reader, manifest: dict, args: dict, *, source: dict | None = None) -> dict:
    """Execute a quantitative query on the original, unsampled data."""
    query = str(args.get('query') or '')
    if query not in ('stats', 'probe', 'time_series'):
        raise ValueError(f'未知定量查询类型：{query}')
    if 'quantiles' in args:
        if query != 'stats' or args['quantiles'] is None:
            raise ValueError('quantiles 仅适用于 stats，必须提供非空数组。')
        _quantile_levels(args['quantiles'])

    field_id = str(args.get('field_id') or '').strip()
    if not field_id:
        raise ValueError(f'query={query} 必须指定 field_id（如 velocity、stress_von_mises、pressure）。')

    component = _normalize_component(args.get('component'))
    dataset = _select_dataset(
        manifest,
        phase=args.get('phase'),
        dataset_id=args.get('dataset_id'),
        field_id=field_id,
    )
    phase = _canonical_phase(dataset)
    unit = _field_unit(dataset, field_id)
    samples = _dataset_samples(reader, dataset)
    frame_count = len(samples)
    job_id = str(manifest.get('job_id') or '')
    manifest_revision = str(manifest.get('revision') or '')
    topo_cache: dict = {}
    coverage = _QueryCoverage()
    save_csv = args.get('save_csv_path')
    if save_csv is not None and (not isinstance(save_csv, str) or not save_csv.strip()):
        raise ValueError('save_csv_path 必须为当前会话 results/ 下的相对路径。')

    if query == 'probe':
        raw_pids = args.get('particle_ids')
        raw_point = args.get('point_m')
        if raw_pids is None and raw_point is None:
            raise ValueError('query=probe 必须提供 particle_ids 或 point_m（至少一项）。')
        pids_list = _validate_particle_ids(raw_pids) if raw_pids is not None else None
        point_arr = _validate_point_m(raw_point) if raw_point is not None else None
        k_nearest = args.get('k_nearest', 1)
        if isinstance(k_nearest, bool) or not isinstance(k_nearest, int) or not 1 <= k_nearest <= MAX_K_NEAREST:
            raise ValueError(f'k_nearest 必须为 1..{MAX_K_NEAREST} 的整数。')
        radius_m = args.get('radius_m')
        if radius_m is not None:
            if isinstance(radius_m, bool) or not isinstance(radius_m, (int, float)) or not math.isfinite(float(radius_m)) or float(radius_m) <= 0:
                raise ValueError('radius_m 必须为正有限实数（单位 m）。')
            radius_m = float(radius_m)

    if query in ('stats', 'probe'):
        frame_idx = _resolve_frame_index(args.get('frame'), frame_count)
        frame_data = _load_frame_lossless(root, client, manifest, dataset, samples[frame_idx], field_id, component, topo_cache)
        payload = dict(
            ok=True,
            query=query,
            job_id=job_id,
            manifest_revision=manifest_revision,
            phase=phase,
            dataset_id=dataset.get('id'),
            field_id=field_id,
            component=frame_data['effective_component'],
            unit=unit,
            frame_index=frame_idx,
            frame_count=frame_count,
            step=frame_data['step'],
            time_s=frame_data['time_s'],
            evaluated_count=1,
        )
        if query == 'stats':
            stats = _compute_stats_dict(frame_data, args.get('quantiles'))
            if 'quantiles' in args:
                payload['requested_quantiles'] = args['quantiles']
            payload.update(stats)
            coverage.add(frame_data, stats['finite_count'] > 0, finite_count=stats['finite_count'])
        else:
            probed = _probe_frame(frame_data, particle_ids=pids_list, point_m=point_arr,
                                  k_nearest=k_nearest, radius_m=radius_m)
            payload.update(probed)
            spatial = probed.get('spatial_probe', {})
            valid = any(row['finite'] for row in probed.get('particles', [])) or bool(spatial.get('valid_sample_count'))
            coverage.add(frame_data, valid)
        detail = coverage.report(payload)
        label = '统计' if query == 'stats' else '探针'
        summary = (f"{phase}.{field_id} {label}（帧 {frame_idx}/{frame_count - 1}，t={frame_data['time_s']} s，"
                   f"活跃样本中有限值 {coverage.finite_count}/{coverage.active_count}）。{detail}。")
        if query == 'stats' and payload['has_valid_samples']:
            summary += f"min={payload['min']}, max={payload['max']}, mean={payload['mean']} {unit}".strip()
        if save_csv:
            payload['csv_path'] = _save_frame_csv(root, save_csv, payload)
            summary += f" 已保存至 {payload['csv_path']}。"
        if payload.get('status') == 'no_samples_at_probe':
            summary += ' 空间测点无有效样本。'
        payload['summary'] = summary + _contact_scope(payload)
        return payload

    # query == 'time_series'
    raw_pids = args.get('particle_ids')
    raw_point = args.get('point_m')
    if raw_pids is not None and raw_point is not None:
        raise ValueError('time_series 请在 particle_ids 粒子追踪与 point_m 空间定点探针之间二选一。')
    pids_list = _validate_particle_ids(raw_pids) if raw_pids is not None else None
    point_arr = _validate_point_m(raw_point) if raw_point is not None else None
    radius_m = args.get('radius_m')
    if radius_m is not None:
        if isinstance(radius_m, bool) or not isinstance(radius_m, (int, float)) or not math.isfinite(float(radius_m)) or float(radius_m) <= 0:
            raise ValueError('radius_m 必须为正有限实数（单位 m）。')
        radius_m = float(radius_m)
    metric = str(args.get('metric') or 'max').strip().lower()
    if metric not in ('max', 'min', 'mean', 'l2_norm', 'all'):
        raise ValueError('metric 必须为 max、min、mean、l2_norm 或 all。')

    has_explicit_selection = args.get('frames') is not None or args.get('stride') is not None
    all_indices, inline_indices = _select_series_frame_indices(frame_count, args.get('frames'), args.get('stride'))
    # Stream O(1) per-frame memory over ALL user-selected frames so global extrema never miss transient spikes.
    eval_indices = all_indices
    inline_set = set(inline_indices)
    inline_truncated = len(eval_indices) > len(inline_indices)
    selection_extra = {'selected_count': len(all_indices)} if has_explicit_selection else {}

    eff_component: str | int = component
    csv_headers: list[str]
    if pids_list is not None:
        csv_headers = ['time_s', 'frame_index', *[f'pid_{pid}' for pid in pids_list]]
    elif point_arr is not None:
        csv_headers = ['time_s', 'frame_index', 'value', 'distance_m', 'particle_id']
    elif metric == 'all':
        csv_headers = ['time_s', 'frame_index', 'min', 'max', 'mean', 'l2_norm']
    else:
        csv_headers = ['time_s', 'frame_index', f'{field_id}_{metric}']

    with ExitStack() as stack:
        csv_stream = stack.enter_context(_StreamingSeriesCsv(root, save_csv, csv_headers)) if save_csv else None

        if pids_list is not None:
            mode = 'particle_track'
            by_pid_inline: dict[str, list[list]] = {str(pid): [] for pid in pids_list}
            pid_keys = [str(pid) for pid in pids_list]
            extrema: dict[str, dict] = {pkey: dict(min=None, max=None) for pkey in pid_keys}
            extrema_rows: dict[str, dict[str, list | None]] = {pkey: dict(min=None, max=None) for pkey in pid_keys}
            for fidx in eval_indices:
                fdata = _load_frame_lossless(
                    root,
                    client,
                    manifest,
                    dataset,
                    samples[fidx],
                    field_id,
                    component,
                    topo_cache,
                    need_positions=False,
                    need_pids=True,
                    need_vectors=False,
                )
                eff_component = fdata['effective_component']
                t_val = fdata['time_s']
                row_vals = _extract_tracked_particle_scalars(fdata['values'], fdata['particle_ids'], pids_list)
                coverage.add(fdata, any(v is not None for v in row_vals))
                del fdata
                is_inline = fidx in inline_set
                for pkey, val in zip(pid_keys, row_vals):
                    pt_row = [t_val, fidx, val]
                    if val is not None:
                        ex = extrema[pkey]
                        if ex['min'] is None or val < ex['min']['value']:
                            ex['min'] = dict(time_s=t_val, frame_index=fidx, value=val)
                            extrema_rows[pkey]['min'] = pt_row
                        if ex['max'] is None or val > ex['max']['value']:
                            ex['max'] = dict(time_s=t_val, frame_index=fidx, value=val)
                            extrema_rows[pkey]['max'] = pt_row
                    if is_inline:
                        by_pid_inline[pkey].append(pt_row)
                if csv_stream is not None:
                    csv_stream.write_row([t_val, fidx, *row_vals])

            for pkey in pid_keys:
                by_pid_inline[pkey] = _anchor_inline_series(
                    by_pid_inline[pkey],
                    [extrema_rows[pkey]['min'], extrema_rows[pkey]['max']],
                    MAX_INLINE_SERIES_POINTS,
                )

            sampled_count = len(by_pid_inline[pid_keys[0]]) if pid_keys else len(inline_indices)
            payload: dict = dict(
                ok=True,
                query='time_series',
                mode=mode,
                job_id=job_id,
                manifest_revision=manifest_revision,
                phase=phase,
                dataset_id=dataset.get('id'),
                field_id=field_id,
                component=eff_component,
                unit=unit,
                frame_count=frame_count,
                **selection_extra,
                sampled_count=sampled_count,
                evaluated_count=len(eval_indices),
                inline_truncated=inline_truncated,
                columns=['time_s', 'frame_index', 'value'],
                series_by_particle=by_pid_inline,
                extrema_by_particle=extrema,
            )
            if len(pids_list) == 1:
                only_key = pid_keys[0]
                payload['series'] = by_pid_inline[only_key]
                payload['global_min'] = extrema[only_key]['min']
                payload['global_max'] = extrema[only_key]['max']

        elif point_arr is not None:
            mode = 'spatial_probe'
            series_inline: list[list] = []
            g_min = None
            g_max = None
            min_row: list | None = None
            max_row: list | None = None
            for fidx in eval_indices:
                fdata = _load_frame_lossless(
                    root,
                    client,
                    manifest,
                    dataset,
                    samples[fidx],
                    field_id,
                    component,
                    topo_cache,
                    need_positions=True,
                    need_pids=True,
                    need_vectors=False,
                )
                eff_component = fdata['effective_component']
                t_val = fdata['time_s']
                probed = _probe_frame(fdata, particle_ids=None, point_m=point_arr, k_nearest=1, radius_m=radius_m)
                sp = probed['spatial_probe']
                nearest = sp['nearest'][0] if sp['nearest'] else None
                if radius_m is not None and sp.get('neighborhood') is not None:
                    val = sp['neighborhood']['idw_value']
                else:
                    val = nearest['value'] if nearest else None
                if val is not None and not math.isfinite(val):
                    val = None
                coverage.add(fdata, val is not None)
                del fdata
                dist_m = nearest['distance_m'] if nearest else None
                pid = nearest['particle_id'] if nearest else None
                sp_row = [t_val, fidx, val]
                if val is not None:
                    rec = dict(time_s=t_val, frame_index=fidx, value=val, distance_m=dist_m, particle_id=pid)
                    if g_min is None or val < g_min['value']:
                        g_min = rec
                        min_row = sp_row
                    if g_max is None or val > g_max['value']:
                        g_max = rec
                        max_row = sp_row
                if fidx in inline_set:
                    series_inline.append(sp_row)
                if csv_stream is not None:
                    csv_stream.write_row([t_val, fidx, val, dist_m, pid])

            series_inline = _anchor_inline_series(series_inline, [min_row, max_row], MAX_INLINE_SERIES_POINTS)
            payload = dict(
                ok=True,
                query='time_series',
                mode=mode,
                job_id=job_id,
                manifest_revision=manifest_revision,
                phase=phase,
                dataset_id=dataset.get('id'),
                field_id=field_id,
                component=eff_component,
                unit=unit,
                point_m=point_arr.tolist(),
                **({'radius_m': radius_m} if radius_m is not None else {}),
                frame_count=frame_count,
                **selection_extra,
                sampled_count=len(series_inline),
                evaluated_count=len(eval_indices),
                inline_truncated=inline_truncated,
                columns=['time_s', 'frame_index', 'value'],
                series=series_inline,
                global_min=g_min,
                global_max=g_max,
            )

        else:
            mode = 'aggregate'
            series_inline = []
            g_min = None
            g_max = None
            min_row = None
            max_row = None
            metric_keys = ('min', 'max', 'mean', 'l2_norm')
            extrema_by_metric: dict[str, dict] | None = (
                {mk: dict(min=None, max=None) for mk in metric_keys} if metric == 'all' else None
            )
            cols = ['time_s', 'frame_index', 'min', 'max', 'mean', 'l2_norm'] if metric == 'all' else ['time_s', 'frame_index', 'value']
            for fidx in eval_indices:
                fdata = _load_frame_lossless(
                    root,
                    client,
                    manifest,
                    dataset,
                    samples[fidx],
                    field_id,
                    component,
                    topo_cache,
                    need_positions=False,
                    need_pids=False,
                    need_vectors=False,
                )
                eff_component = fdata['effective_component']
                t_val = fdata['time_s']
                st = _compute_series_aggregate_metrics(fdata['values'], metric)
                coverage.add(fdata, st['finite_count'] > 0, finite_count=st['finite_count'])
                del fdata
                if metric == 'all':
                    row = [t_val, fidx, st['min'], st['max'], st['mean'], st['l2_norm']]
                    if st['min'] is not None and (g_min is None or st['min'] < g_min['value']):
                        g_min = dict(time_s=t_val, frame_index=fidx, value=st['min'])
                        min_row = row
                    if st['max'] is not None and (g_max is None or st['max'] > g_max['value']):
                        g_max = dict(time_s=t_val, frame_index=fidx, value=st['max'])
                        max_row = row
                    assert extrema_by_metric is not None
                    for mk in metric_keys:
                        mval = st[mk]
                        if mval is not None:
                            mex = extrema_by_metric[mk]
                            if mex['min'] is None or mval < mex['min']['value']:
                                mex['min'] = dict(time_s=t_val, frame_index=fidx, value=mval)
                            if mex['max'] is None or mval > mex['max']['value']:
                                mex['max'] = dict(time_s=t_val, frame_index=fidx, value=mval)
                else:
                    val = st[metric]
                    row = [t_val, fidx, val]
                    if val is not None:
                        if g_min is None or val < g_min['value']:
                            g_min = dict(time_s=t_val, frame_index=fidx, value=val)
                            min_row = row
                        if g_max is None or val > g_max['value']:
                            g_max = dict(time_s=t_val, frame_index=fidx, value=val)
                            max_row = row
                if fidx in inline_set:
                    series_inline.append(row)
                if csv_stream is not None:
                    csv_stream.write_row(row)

            series_inline = _anchor_inline_series(series_inline, [min_row, max_row], MAX_INLINE_SERIES_POINTS)
            payload = dict(
                ok=True,
                query='time_series',
                mode=mode,
                metric=metric,
                job_id=job_id,
                manifest_revision=manifest_revision,
                phase=phase,
                dataset_id=dataset.get('id'),
                field_id=field_id,
                component=eff_component,
                unit=unit,
                frame_count=frame_count,
                **selection_extra,
                sampled_count=len(series_inline),
                evaluated_count=len(eval_indices),
                inline_truncated=inline_truncated,
                columns=cols,
                series=series_inline,
                global_min=g_min,
                global_max=g_max,
                **({'extrema_by_metric': extrema_by_metric} if extrema_by_metric is not None else {}),
            )

        if csv_stream is not None:
            payload['csv_path'] = csv_stream.commit()

    detail = coverage.report(payload)
    if mode == 'spatial_probe':
        payload['valid_sample_count'] = coverage.valid_frames
        if coverage.valid_frames == 0:
            payload['status'] = 'no_samples_at_probe'
    scope_note = f"已遍历 {len(eval_indices)}/{frame_count} 帧，有效 {coverage.valid_frames}/{len(eval_indices)} 帧"
    if inline_truncated:
        scope_note += f"，内联展示 {payload['sampled_count']} 帧"
        tail_note = (
            f"，完整 {payload['evaluated_count']} 帧已保存至 {payload['csv_path']}。"
            if payload.get('csv_path')
            else '（如需完整逐帧序列可传 save_csv_path 导出 CSV）。'
        )
    else:
        tail_note = f"，已保存至 {payload['csv_path']}。" if payload.get('csv_path') else '。'
    payload['summary'] = f"{phase}.{field_id} 时间历程（{mode}，{scope_note}）。{detail}{tail_note}" + _contact_scope(payload)
    return payload
