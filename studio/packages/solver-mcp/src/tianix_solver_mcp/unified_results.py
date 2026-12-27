"""Read-only import of an independent unified MPM run's declared snapshots."""
import hashlib
import json
import math
from pathlib import Path
from typing import NamedTuple

import numpy as np
from tianix_solver_sdk.workspace import atomic_json, contained

from .full_results import UNIFIED_SNAPSHOT, UNIFIED_SOLVER


FIELDS = {
    'position': ('位置', 'm', ['x', 'y', 'z']),
    'velocity': ('速度', 'm/s', ['x', 'y', 'z']),
    'displacement': ('位移', 'm', ['x', 'y', 'z']),
    'stress': ('Cauchy 应力', 'Pa', ['xx', 'yy', 'zz', 'xy', 'xz', 'yz']),
    'stress_zz': ('轴向正应力', 'Pa', ['zz']),
    'strain': ('对数应变', '1', ['xx', 'yy', 'zz', 'xy', 'xz', 'yz']),
    'plastic_strain': ('塑性应变', '1', ['xx', 'yy', 'zz', 'xy', 'xz', 'yz']),
    'equiv_plastic_strain': ('等效塑性应变', '1', ['value']),
    'pressure': ('粒子压力', 'Pa', ['value']),
    'mass': ('质量', 'kg', ['value']),
    'volume': ('体积', 'm³', ['value']),
    'contact_normal_force': ('总法向接触力', 'N', ['x', 'y', 'z']),
    'contact_tangent_force': ('总切向接触力', 'N', ['x', 'y', 'z']),
    'contact_normal_traction_pa': ('总法向接触应力', 'Pa', ['value']),
    'contact_tangent_traction_pa': ('总切向接触应力', 'Pa', ['x', 'y', 'z']),
    'solid_contact_normal_force': ('固相法向接触力', 'N', ['x', 'y', 'z']),
    'solid_contact_tangent_force': ('固相切向接触力', 'N', ['x', 'y', 'z']),
    'solid_contact_normal_traction_pa': ('固相法向接触应力', 'Pa', ['value']),
    'solid_contact_tangent_traction_pa': ('固相切向接触应力', 'Pa', ['x', 'y', 'z']),
    'fluid_contact_normal_force': ('液相法向接触力', 'N', ['x', 'y', 'z']),
    'fluid_contact_tangent_force': ('液相切向接触力', 'N', ['x', 'y', 'z']),
    'fluid_contact_normal_traction_pa': ('液相法向接触应力', 'Pa', ['value']),
    'fluid_contact_tangent_traction_pa': ('液相切向接触应力', 'Pa', ['x', 'y', 'z']),
    'rigid_contact_normal_force': ('刚体间法向接触力', 'N', ['x', 'y', 'z']),
    'rigid_contact_tangent_force': ('刚体间切向接触力', 'N', ['x', 'y', 'z']),
    'rigid_contact_normal_traction_pa': ('刚体间法向接触应力', 'Pa', ['value']),
    'rigid_contact_tangent_traction_pa': ('刚体间切向接触应力', 'Pa', ['x', 'y', 'z']),
}
FACE_FIELDS = frozenset(k for k in FIELDS if 'contact_' in k)
PHASES = {'solid_state.npz': 'solid', 'water_state.npz': 'water', 'rigid_state.npz': 'rigid_surface'}
PHASE_ORDER = {'solid': 0, 'water': 1, 'rigid_surface': 2}
PHASE_LABELS = {'solid': '固相粒子', 'water': '液相粒子', 'rigid_surface': '刚体接触面'}


def _digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


class _ArrayHeader(NamedTuple):
    shape: tuple[int, ...]
    dtype: np.dtype


def _read_npy_header(npz_file, key: str, zip_members: set[str] | None = None):
    """Read (shape, dtype) from an NpzFile zip member's .npy header without decompressing the array body."""
    from numpy.lib import format as npy_format

    zf = getattr(npz_file, 'zip', None)
    if zf is None:
        return None
    if zip_members is None:
        zip_members = set(zf.namelist())
    member = f'{key}.npy' if f'{key}.npy' in zip_members else (key if key in zip_members else None)
    if member is None:
        return None
    try:
        with zf.open(member, 'r') as fp:
            version = npy_format.read_magic(fp)
            if version == (1, 0):
                shape, _fortran, dtype = npy_format.read_array_header_1_0(fp)
            elif version == (2, 0):
                shape, _fortran, dtype = npy_format.read_array_header_2_0(fp)
            elif hasattr(npy_format, '_read_array_header'):
                shape, _fortran, dtype = npy_format._read_array_header(fp, version)
            else:
                return None
            if (dtype.hasobject or any(d < 0 for d in shape)
                    or math.prod(shape) * dtype.itemsize != zf.getinfo(member).file_size - fp.tell()):
                return None
            return _ArrayHeader(tuple(int(d) for d in shape), np.dtype(dtype))
    except Exception:
        return None


def _static_topology_headers(path: Path) -> dict[str, _ArrayHeader]:
    headers = {}
    with np.load(path, allow_pickle=False) as data:
        members = set(data.zip.namelist())
        for key in data.files:
            header = _read_npy_header(data, key, members)
            if key in headers or header is None:
                raise ValueError(f'静态拓扑列头无效或重复：{key}')
            headers[key] = header
    return headers


def _snapshot(path, phase, static_topo=None):
    static_topo = static_topo or {}
    rigid = phase == 'rigid_surface'
    with np.load(path, allow_pickle=False) as data:
        names = set(data.files)
        zf = getattr(data, 'zip', None)
        zip_members = set(zf.namelist()) if zf is not None else None
        headers: dict[str, tuple[tuple[int, ...], np.dtype]] = {}
        for k in names:
            hdr = _read_npy_header(data, k, zip_members)
            if hdr is not None:
                headers[k] = hdr
            else:
                arr = data[k]
                if hasattr(arr, 'shape') and hasattr(arr, 'dtype'):
                    headers[k] = (tuple(int(d) for d in arr.shape), np.dtype(arr.dtype))

        pos_len = None
        if rigid:
            pos_key = next((k for k in ('coordinates', 'x', 'vertices') if k in names), None)
            has_coords = bool(pos_key) or ('body_poses' in names and 'rigid_vertices_local' in static_topo)
            if not has_coords:
                raise ValueError('统一 MPM 刚体快照缺少受支持的顶点坐标或位姿。')
            pos_len = int(headers[pos_key][0][0]) if pos_key else int(static_topo['rigid_vertices_local'].shape[0])
        else:
            pos_key = next((k for k in ('coordinates', 'x') if k in names), None)
            if not pos_key:
                raise ValueError('统一 MPM 快照缺少受支持的粒子坐标。')
            pos_len = int(headers[pos_key][0][0])
        time = data['time_s' if 'time_s' in names else 'time']
        if time.shape != () or not math.isfinite(float(time)) or float(time) < 0:
            raise ValueError('统一 MPM 快照的实际接受时刻无效。')
        available = (names & (FIELDS.keys() - {'position', 'velocity'})) | {'position'}
        if names.intersection({'v', 'velocity'}) or (rigid and 'body_twists' in names):
            available.add('velocity')
        if rigid and 'body_poses' in names:
            available.add('displacement')
        if phase == 'solid' and 'solid_mass' in static_topo:
            available.add('mass')
        elif phase == 'water' and 'water_mass' in static_topo:
            available.add('mass')
        if 'pressure' in available:
            p_shape = headers['pressure'][0] if 'pressure' in headers else ()
            if 'pressure_valid' in names or len(p_shape) != 1 or (pos_len is not None and int(p_shape[0]) != pos_len):
                available.discard('pressure')
        dtypes = {k: ('float32' if dt == np.float32 else 'float64') for k, (_, dt) in headers.items()}
        shapes = {k: sh for k, (sh, _) in headers.items()}
    fields = []
    for field_id, (label, unit, components) in FIELDS.items():
        if field_id in available:
            kind = ('face' if field_id in FACE_FIELDS else 'vertex') if rigid else 'particle'
            src_key = ('coordinates' if 'coordinates' in dtypes else 'x') if field_id == 'position' else (
                ('velocity' if 'velocity' in dtypes else 'v') if field_id == 'velocity' else field_id
            )
            eff_components = list(components)
            raw_shape = shapes.get(src_key)
            if raw_shape is not None:
                if len(raw_shape) == 1:
                    eff_components = ['value']
                elif len(raw_shape) == 2 and raw_shape[1] == 3 and len(eff_components) != 3:
                    eff_components = ['x', 'y', 'z']
                elif len(raw_shape) == 2 and raw_shape[1] == 6 and len(eff_components) != 6:
                    eff_components = ['xx', 'yy', 'zz', 'xy', 'xz', 'yz']
            dtype_str = dtypes.get(src_key)
            if dtype_str is None:
                if field_id == 'mass' and phase == 'solid' and 'solid_mass' in static_topo:
                    dtype_str = 'float32' if static_topo['solid_mass'].dtype == np.float32 else 'float64'
                elif field_id == 'mass' and phase == 'water' and 'water_mass' in static_topo:
                    dtype_str = 'float32' if static_topo['water_mass'].dtype == np.float32 else 'float64'
                elif rigid and 'body_poses' in dtypes:
                    dtype_str = 'float32'
                else:
                    dtype_str = 'float64'
            fields.append(dict(id=field_id, label=label, unit=unit, components=eff_components,
                shape=[len(eff_components)] if len(eff_components) > 1 else [], data_type=dtype_str,
                association=dict(kind=kind, entity_set=phase, spatial=True)))
    return float(time), fields


def _record_path(root, job_id):
    return root / '.particraft' / 'result-sources' / (job_id + '.json')


class LocalRun:
    """Only read operations; no solver process or HTTP endpoint is started."""
    def __init__(self, root, source, manifest):
        self.root, self.source, self.manifest = root, source, manifest
        self.artifacts = {entry['artifact_id']: entry for entry in manifest['artifacts']}

    def results(self, job_id, revision=None):
        if job_id != self.manifest['job_id']:
            raise ValueError('本地结果与所选作业身份不一致。')
        if revision is not None and revision != self.manifest.get('revision'):
            raise ValueError('本地结果版本与请求不一致。')
        return self.manifest

    def local_artifact_location(self, reference):
        artifact = self.artifacts[reference['artifact_id']]
        if artifact['sha256'] != reference['sha256']:
            raise ValueError('引用的统一 MPM 快照身份不一致。')
        return contained(self.root, artifact['local_path'])

    def local_artifact(self, reference):
        path = self.local_artifact_location(reference)
        if _digest(path) != reference['sha256']:
            raise ValueError('原始粒子快照已变化，请重新导入该运行结果。')
        return path


def _revision(manifest):
    return hashlib.sha256(json.dumps({key: value for key, value in manifest.items() if key != 'revision'},
                                     sort_keys=True).encode()).hexdigest()


def open_run(root, path, *, revision=None):
    root = root.resolve()
    summary = contained(root, path)
    if summary.name != 'result.json':
        raise ValueError('请选择项目内统一 MPM 运行目录的 result.json。')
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
        topo_sum = _digest(topo_path)
        static_topo = _static_topology_headers(topo_path)
        rel_topo = topo_path.relative_to(summary.parent).as_posix()
        artifacts.append(dict(artifact_id='static-topology-' + hashlib.sha256(rel_topo.encode()).hexdigest(),
                              sha256=topo_sum, role='static-topology', display_name='static_topology.npz',
                              local_path=topo_path.relative_to(root).as_posix(), size_bytes=topo_path.stat().st_size))
    csv_summary = output / 'rigid_contact_summary.csv'
    if csv_summary.is_file():
        seen.add(csv_summary)
        csv_sum = _digest(csv_summary)
        rel_csv = csv_summary.relative_to(summary.parent).as_posix()
        artifacts.append(dict(artifact_id='contact-summary-' + hashlib.sha256(rel_csv.encode()).hexdigest(),
                              sha256=csv_sum, role='contact-summary', display_name='rigid_contact_summary.csv',
                              local_path=csv_summary.relative_to(root).as_posix(), size_bytes=csv_summary.stat().st_size))
    for names in result.get('files', {}).values():
        for name in names:
            phase = PHASES.get(Path(name).name)
            if not phase:
                continue
            file = contained(summary.parent, name)
            if not file.is_relative_to(output):
                raise ValueError('粒子快照须位于所选运行的 output 目录。')
            if file in seen:
                continue
            seen.add(file)
            checksum = _digest(file)
            time, descriptors = _snapshot(file, phase, static_topo)
            if _digest(file) != checksum:
                raise ValueError('索引期间粒子快照发生变化，请稍后重试。')
            norm_name = Path(name).as_posix()
            in_snapshots = '/snapshots/' in norm_name or norm_name.startswith('output/snapshots/')
            artifact = dict(artifact_id=phase + '-' + hashlib.sha256(name.encode()).hexdigest(), sha256=checksum)
            artifacts.append(dict(artifact, display_name=name, local_path=file.relative_to(root).as_posix(),
                                  size_bytes=file.stat().st_size))
            identifiers = [field['id'] for field in descriptors]
            semantics = 'native-rigid-surface-snapshot' if phase == 'rigid_surface' else 'native-particle-snapshot'
            sample = dict(id=artifact['artifact_id'], coordinates=dict(time=time), field_ids=identifiers, topology_revision=checksum,
                representations=[dict(format_id=UNIFIED_SNAPSHOT, format_version='1.0.0', artifact=artifact,
                                      semantics=semantics, field_ids=identifiers, lossy=False)])
            samples = by_phase.setdefault(phase, {})
            prev = samples.get(time)
            if prev is None or (in_snapshots, len(identifiers)) > (prev[0], len(prev[1]['field_ids'])):
                samples[time] = (in_snapshots, sample)
                catalog = fields.setdefault(phase, {})
                catalog.update((field['id'], field) for field in descriptors)
    if not by_phase:
        raise ValueError('运行清单没有列出可读取的固相、液相或刚体快照。')
    datasets = []
    for phase, indexed in sorted(by_phase.items(), key=lambda kv: (PHASE_ORDER.get(kv[0], 9), kv[0])):
        samples = [pair[1] for _, pair in sorted(indexed.items())]
        datasets.append(dict(id=phase, label=PHASE_LABELS.get(phase, phase),
            axes=[dict(id='time', kind='time', label='物理时间', unit='s')],
            fields=list(fields[phase].values()), sample_index=dict(count=len(samples), inline=samples)))
    summary_hash = hashlib.sha256(raw).hexdigest()
    summary_path = summary.relative_to(root).as_posix()
    job_id = 'unified-local-' + hashlib.sha256(summary_path.encode()).hexdigest()
    source = dict(kind='unified-local-run', read_only=True, job_id=job_id, summary_path=summary_path,
                  summary_sha256=summary_hash, title=result.get('name'), original_state=result.get('state'))
    manifest = dict(protocol_version='1.0.0', job_id=job_id, complete=result.get('state') == 'completed', datasets=datasets, artifacts=artifacts,
        provenance=dict(solver=dict(id=UNIFIED_SOLVER, build=result.get('source_identity')),
                        source_kind='local-run', source_sha256=summary_hash))
    manifest['revision'] = _revision(manifest)
    if revision is not None and manifest['revision'] != revision:
        raise ValueError('本地运行结果与指定版本不一致，未替换原记录。')
    source['manifest_revision'] = manifest['revision']
    atomic_json(_record_path(root, job_id), dict(source=source, manifest=manifest))
    return LocalRun(root, source, manifest)


def reopen(root, job_id, revision=None):
    if (not isinstance(job_id, str) or not job_id.startswith('unified-local-')
            or len(job_id) != 78 or any(ch not in '0123456789abcdef' for ch in job_id[14:])):
        return None
    path = _record_path(root, job_id)
    if not path.is_file():
        return None
    record = json.loads(path.read_text(encoding='utf-8'))
    source, manifest = record['source'], record['manifest']
    if (source['job_id'] != job_id or manifest.get('job_id') != job_id
            or manifest.get('revision') != (revision or source['manifest_revision'])
            or _revision(manifest) != manifest['revision']
            or _digest(contained(root, source['summary_path'])) != source['summary_sha256']):
        raise ValueError('本地运行结果的版本已变化，请重新导入。')
    return LocalRun(root, source, manifest)
