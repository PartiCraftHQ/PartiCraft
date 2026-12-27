"""Isolated installed CPU SDK / VTK adapter; no solve or private-core imports."""
import hashlib
import json
import os
from pathlib import Path
import sys
import time
from uuid import uuid4


def local_path(path):
    value = os.path.abspath(os.fspath(path))
    if os.name == 'nt' and not value.startswith('\\\\?\\'):
        value = '\\\\?\\UNC\\' + value[2:] if value.startswith('\\\\') else '\\\\?\\' + value
    return Path(value)


def digest(path):
    with local_path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def atomic(path, value):
    path = local_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.' + uuid4().hex + '.tmp')
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False), encoding='utf-8')
        retry_sharing(lambda: os.replace(temporary, path))
    finally:
        temporary.unlink(missing_ok=True)


def retry_sharing(operation):
    for delay in (.01, .025, .05, .1, .2, .4, None):
        try:
            return operation()
        except PermissionError as error:
            if delay is None or getattr(error, 'winerror', None) not in (5, 32, 33):
                raise
            time.sleep(delay)


def read_json(path):
    return json.loads(retry_sharing(lambda: local_path(path).read_text(encoding='utf-8')))


def activate_public_sdk(installation_path):
    installation = read_json(installation_path)
    if installation.get('format') == 'particraft.result-reader/1':
        reader = Path(installation_path).resolve().parent
        if Path(sys.executable).resolve() != (reader.parent / 'python/python.exe').resolve():
            raise ValueError('请使用产品捆绑的CPU结果读取环境。')
        if set(installation.get('members', {})) != {'mpm_integration/' + name for name in ('common.py', 'vtu_reader.py', 'result_reader.py')}:
            raise ValueError('独立结果读取器清单无效。')
        for name, expected in installation['members'].items():
            if digest(reader / name) != expected:
                raise ValueError('独立结果读取器摘要不匹配。')
        sys.path.insert(0, str(reader))
        sys.dont_write_bytecode = True
        return
    if Path(sys.executable).resolve() != Path(installation['python']).resolve():
        raise ValueError('请使用独立求解器安装记录中的CPU读取运行时。')
    packages = Path(installation['package_alias'])
    if packages.resolve() != Path(installation['installation_root']).resolve() / 'packages':
        raise ValueError('公开SDK安装位置不一致。')
    sys.path[:] = [p for p in sys.path if 'site-packages' not in p.lower() and 'dist-packages' not in p.lower()]
    sys.path.insert(0, str(packages))
    sys.dont_write_bytecode = True


def source_metadata(request):
    """Public XML headers only; never import numerical config/implementation."""
    from copy import deepcopy
    activate_public_sdk(request['installation'])
    from mpm_integration.vtu_reader import point_metadata, READER_REVISION
    header = point_metadata(local_path(request['source_path']))
    phase = request['phase']
    published = {field['id']: field for field in request['published_fields']}
    used = {phase + '.position', *(phase + '.' + name for name in header['point_arrays'] if name != 'position')}
    fields = []
    for association, key, spec in [('Points', 'position', header['points']),
            *(('PointData', name, value) for name, value in header['point_arrays'].items())]:
        field_id = phase + '.' + key
        if association == 'PointData' and key == 'position':
            base = phase + '.point_data.position'
            field_id, suffix = base, 2
            while field_id in used: field_id, suffix = base + '.' + str(suffix), suffix + 1
            used.add(field_id)
        shape = [] if spec['components'] == 1 else [spec['components']]
        original = published.get(field_id, {})
        compatible = original.get('shape') == shape
        field = deepcopy(original) if compatible else dict(id=field_id, label=field_id, unit='native:unspecified', semantics={})
        field.update(id=field_id, data_type=spec['data_type'], shape=shape,
            components=spec.get('component_names') or (original.get('components') if compatible else None)
                or (['value'] if not shape else [str(i) for i in range(shape[0])]),
            association=dict(kind='point', entity_set=phase, spatial=True))
        if association == 'Points': field['unit'] = 'm'
        field.setdefault('semantics', {}).update(source_key='Points' if association == 'Points' else key,
            source_association=association, entity_identity='sample-local saved VTU point row; native particle_id is separate')
        fields.append(field)
    # A published magnitude can be evaluated from its real same-unit vector.
    # Keep native scalars authoritative; do not infer new quantities, tensor
    # invariants, units or reference positions from a similar array name.
    available = {field['id']: field for field in fields}
    for field_id, original in published.items():
        if field_id in available or not field_id.endswith('_magnitude') or original.get('shape') != []:
            continue
        vector_id = field_id[:-len('_magnitude')]
        vector, declared = available.get(vector_id), published.get(vector_id)
        if not vector or not declared or vector.get('shape') != [3] or declared.get('shape') != [3]:
            continue
        unit = original.get('unit')
        if not unit or unit == 'native:unspecified' or vector.get('unit') != unit or declared.get('unit') != unit:
            continue
        scalar_source, declared_source = original.get('semantics', {}), declared.get('semantics', {})
        vector_source = vector['semantics']
        if (scalar_source.get('source_key') not in (vector_source.get('source_key'), declared_source.get('source_key'))
                or vector_source.get('source_association') != 'PointData'):
            continue
        derivation = scalar_source.get('derivation')
        norm_description = 'Euclidean norm of ' + vector_id.rsplit('.', 1)[-1]
        if derivation and derivation != norm_description:
            continue
        field = deepcopy(original)
        field.update(data_type='float64', association=dict(kind='point', entity_set=phase, spatial=True))
        field.setdefault('semantics', {}).update(source_key=vector_source['source_key'], source_association='PointData',
            derivation=norm_description, derivation_kind='vector_magnitude', derived_from_field_id=vector_id,
            source_shape=[3], entity_identity=vector_source['entity_identity'])
        fields.append(field)
    return dict(entity_count=header['count'], fields=fields, reader=READER_REVISION)


def selection_current(selection):
    if not selection:
        return True
    try:
        return read_json(selection['path']).get('token') == selection['token']
    except (OSError, KeyError, ValueError):
        return False


def layer_source_catalog(current_path, current, request, request_path):
    """Resolve one frozen layer without accepting another cache or revision."""
    cache = Path(request['cache_directory']).resolve()
    layers = [layer for layer in current.get('layers', [])
              if layer.get('dataset_id') == request['dataset']['id']]
    if (current_path.parent != cache.parent / 'layers' or len(layers) != 1
            or current.get('job_id') != request['job_id']
            or current.get('manifest_revision') != request['manifest_revision']):
        raise ValueError('当前多图层目录没有唯一匹配的冻结读取来源。')
    layer = layers[0]
    path = Path(layer.get('catalog_path') or '').resolve()
    catalog = layer.get('catalog') or {}
    if (path.parent != cache or catalog.get('job_id') != request['job_id']
            or catalog.get('manifest_revision') != request['manifest_revision']
            or catalog.get('display_mode') != 'full'
            or (catalog.get('dataset') or {}).get('id') != request['dataset']['id']
            or not any(sample.get('id') == request['sample']['id']
                       and Path(sample.get('full_source_request') or '').resolve() == Path(request_path).resolve()
                       for sample in catalog.get('samples', []))):
        raise ValueError('当前图层目录或冻结来源已切换，较早的原始帧读取已停止。')
    return path, catalog


def ensure_original(request, request_path, timeout=75):
    """Ask the already authenticated host for one missing public asset.

    Native/reader processes receive no service URL or credential. The existing
    host queue handles only the requested immutable AssetRef, asynchronously
    from Qt; changing context or selecting another frame cancels this wait.
    """
    source = Path(request['source_path']) if request.get('source_path') else None
    pose = request.get('pose_source')
    pose_ready = not pose or (pose.get('source_path') and local_path(pose['source_path']).is_file())
    topo = request.get('topology_source')
    topo_ready = not topo or (topo.get('source_path') and local_path(topo['source_path']).is_file())
    if source is not None and local_path(source).is_file() and pose_ready and topo_ready:
        return source
    bridge = request.get('fetch_bridge') or {}
    if not bridge.get('base') or not bridge.get('directory'):
        raise ValueError('所选原始资产未缓存，且缺少已认证的原生读取通道。')
    base, directory = Path(bridge['base']), Path(bridge['directory']).resolve()
    expected = directory / '.particraft/geometry/providers' / ('native-' + hashlib.sha256(b'native').hexdigest()[:8])
    if base.resolve() != expected.resolve():
        raise ValueError('原始资产读取通道不属于当前工程。')
    def context():
        engine = read_json(base / 'engine.json')
        if engine.get('runtime_base'):
            physical = read_json(Path(engine['runtime_base']) / 'engine.json')
            if physical.get('runtime_id') != engine.get('runtime_id'):
                raise ValueError('原生结果读取进程已更新。')
            engine = physical
        view = read_json(base / 'result-view.json')
        if engine.get('status') != 'ready' or Path(engine.get('active_directory') or '').resolve() != directory:
            raise ValueError('当前对话或结果目录已切换，较早的原始帧读取已停止。')
        current_path = Path(view.get('catalog_path') or '').resolve()
        cache = Path(request['cache_directory']).resolve()
        if current_path.parent != cache:
            if current_path.parent != cache.parent / 'layers':
                raise ValueError('当前对话或结果目录已切换，较早的原始帧读取已停止。')
            layer_source_catalog(current_path, read_json(current_path), request, request_path)
        if not selection_current(request.get('_read_selection')):
            raise ValueError('已选择其他帧或字段，较早的原始帧读取已取消。')
        return {key: engine.get(key) for key in ('runtime_id', 'pid', 'context_generation', 'process_identity')}
    identity = context()
    request_id = uuid4().hex
    action = dict(type='read_result_original', source_request=str(Path(request_path).resolve()),
                  job_id=request['job_id'], manifest_revision=request['manifest_revision'],
                  sample_id=request['sample']['id'], field_id=request['_selected_field'])
    if request.get('_read_selection'):
        action['read_selection'] = request['_read_selection']
    receipt_path = base / 'engineering-request-results' / (request_id + '.json')
    atomic(base / 'engineering-requests' / (request_id + '.json'),
           dict(schema='particraft-engineering-request/v1', request_id=request_id, status='pending',
                directory=str(directory), runtime_id=identity['runtime_id'], pid=identity['pid'],
                action=action, created_at=time.time()))
    deadline = time.monotonic() + min(max(timeout, 0), 90)
    try:
        while True:
            if context() != identity:
                raise ValueError('原生进程或对话代次已变化，较早的原始帧读取已取消。')
            if local_path(receipt_path).is_file():
                receipt = read_json(receipt_path)
                if (receipt.get('request_id') != request_id or receipt.get('directory') != str(directory)
                        or receipt.get('runtime_id') != identity['runtime_id'] or receipt.get('pid') != identity['pid']):
                    raise ValueError('原始资产读取回执的工程或原生进程身份不一致。')
                if receipt.get('finished'):
                    if not receipt.get('ok'):
                        raise ValueError(receipt.get('error') or '已认证原始资产读取失败。')
                    if (receipt.get('source_artifact') != request['representation']['artifact']
                            or receipt.get('sample_id') != request['sample']['id']
                            or receipt.get('job_id') != request['job_id']
                            or receipt.get('manifest_revision') != request['manifest_revision']):
                        raise ValueError('读取回执与所选原始资产来源不一致。')
                    source = Path(receipt['source_path'])
                    if not local_path(source).is_file():
                        raise ValueError('读取回执中的原始资产不存在。')
                    return source
            if time.monotonic() >= deadline:
                raise TimeoutError('等待已认证原始资产读取超时；当前显示保留，未回退为抽样。')
            time.sleep(.05)
    except Exception:
        atomic(base / 'engineering-request-results' / (request_id + '.cancel.json'),
               dict(request_id=request_id, cancelled=True, directory=str(directory)))
        raise


def load_vtu(path, dataset, sample, selected, solver_id=None):
    """VTK handles ASCII/binary/appended; load only selected PointData arrays."""
    import numpy as np
    from vtkmodules.vtkIOXML import vtkXMLUnstructuredGridReader
    from vtkmodules.util.numpy_support import vtk_to_numpy
    field = next(item for item in dataset['fields'] if item['id'] == selected)
    source = field.get('semantics') or {}
    association, key = source.get('source_association'), source.get('source_key')
    # The original public SolidMPM catalog provided the array name but omitted
    # its association. Resolve only the published fields of that adapter.
    if association is None and solver_id == 'mpm.implicit.solid' and key == selected:
        if key == 'position':
            association = 'Points'
        elif key in ('displacement', 'stress_zz', 'volume'):
            association = 'PointData'

    if association not in ('Points', 'PointData') or not isinstance(key, str):
        raise ValueError('所选VTU字段缺少公开来源关联，未猜测原始数组。')
    reader = vtkXMLUnstructuredGridReader()
    errors = []
    reader.AddObserver('ErrorEvent', lambda *_: errors.append('VTK ErrorEvent'))
    reader.SetFileName(str(local_path(path)))
    reader.UpdateInformation()
    reader.GetPointDataArraySelection().DisableAllArrays()
    reader.GetCellDataArraySelection().DisableAllArrays()
    if association == 'PointData': reader.GetPointDataArraySelection().EnableArray(key)
    reader.Update()
    grid = reader.GetOutput()
    if errors or reader.GetErrorCode() or grid.GetPoints() is None:
        raise ValueError('成熟VTK读取器无法读取所选原始结果。')
    positions = vtk_to_numpy(grid.GetPoints().GetData()).copy()
    native = grid.GetPointData().GetArray(key) if association == 'PointData' else grid.GetPoints().GetData()
    if native is None: raise ValueError('所选PointData字段未保存，未以CellData或零值代替。')
    values = vtk_to_numpy(native).copy()
    if len(values) != len(positions) or not np.isfinite(positions).all() or not np.isfinite(values).all():
        raise ValueError('所选完整结果坐标、场数量或有限值无效。')
    if source.get('derivation_kind') == 'vector_magnitude':
        if (field.get('shape') != [] or source.get('source_shape') != [3]
                or source.get('derived_from_field_id') != selected[:-len('_magnitude')]
                or not selected.endswith('_magnitude') or values.shape != (len(positions), 3)):
            raise ValueError('公开向量模长的来源或维数不一致。')
        values = np.linalg.norm(values.astype(np.float64, copy=False), axis=1)
    return positions, values


def load_npz(path, dataset, sample, selected, representation, cache):
    from mpm_integration.result_reader import ResultReader
    positions = [f for f in dataset['fields'] if f['id'] in sample['field_ids']
                 and f['id'].endswith('.position') and f.get('shape') == [3]]
    if len(positions) != 1: raise ValueError('公开粒子数据集没有唯一的坐标字段。')
    position_id = positions[0]['id']
    manifest = dict(datasets=[dict(dataset, sample_index=dict(count=1, inline=[dict(sample, representations=[representation])]))])
    reader = ResultReader.from_manifest(manifest, cache=cache, artifact_paths={representation['artifact']['artifact_id']: path})
    fields = reader.particles(dataset['id'], sample['id'], fields=list(dict.fromkeys([position_id, selected])))['fields']
    return fields[position_id], fields[selected]


def _quat_wxyz_to_rot(q):
    import math
    import numpy as np
    w, x, y, z = float(q[0]), float(q[1]), float(q[2]), float(q[3])
    n = math.sqrt(w * w + x * x + y * y + z * z)
    if n > 0.0:
        w, x, y, z = w / n, x / n, y / n, z / n
    return np.array([
        [1.0 - 2.0 * (y * y + z * z), 2.0 * (x * y - z * w), 2.0 * (x * z + y * w)],
        [2.0 * (x * y + z * w), 1.0 - 2.0 * (x * x + z * z), 2.0 * (y * z - x * w)],
        [2.0 * (x * z - y * w), 2.0 * (y * z + x * w), 1.0 - 2.0 * (x * x + y * y)],
    ], dtype=np.float64)


def _load_static_topology(snapshot_path, topology_source=None, *, keys=None):
    import numpy as np
    if topology_source and topology_source.get('source_path'):
        tp = Path(topology_source['source_path'])
        if local_path(tp).is_file():
            expected = (topology_source.get('artifact') or {}).get('sha256')
            if expected and digest(tp) != expected:
                raise ValueError('静态拓扑资产SHA-256不匹配。')
            with np.load(local_path(tp), allow_pickle=False) as st:
                return {k: np.array(st[k], copy=True) for k in st.files if keys is None or k in keys}
    p = Path(snapshot_path)
    base = p if local_path(p).is_dir() else p.parent
    for cand in (base / 'static_topology.npz', base.parent / 'static_topology.npz', base.parent.parent / 'static_topology.npz'):
        if local_path(cand).is_file():
            with np.load(local_path(cand), allow_pickle=False) as st:
                return {k: np.array(st[k], copy=True) for k in st.files if keys is None or k in keys}
    return {}


def load_unified_snapshot(path, dataset, sample, selected, topology_source=None):
    """Decode mpm.unified.snapshot.npz v1 particle or rigid surface rows using public field IDs."""
    import numpy as np

    aliases = {'position': ('coordinates', 'x', 'vertices'), 'velocity': ('velocity', 'v')}
    particle_fields = {
        'position', 'velocity', 'displacement', 'stress', 'stress_zz',
        'strain', 'plastic_strain', 'equiv_plastic_strain', 'pressure', 'mass', 'volume',
    }
    contact_fields = {
        'contact_normal_force', 'contact_tangent_force', 'contact_normal_traction_pa', 'contact_tangent_traction_pa',
        'solid_contact_normal_force', 'solid_contact_tangent_force', 'solid_contact_normal_traction_pa', 'solid_contact_tangent_traction_pa',
        'fluid_contact_normal_force', 'fluid_contact_tangent_force', 'fluid_contact_normal_traction_pa', 'fluid_contact_tangent_traction_pa',
        'rigid_contact_normal_force', 'rigid_contact_tangent_force', 'rigid_contact_normal_traction_pa', 'rigid_contact_tangent_traction_pa',
    }
    field = next((item for item in dataset['fields'] if item['id'] == selected), {})
    association = field.get('association', {})
    ds_id = dataset['id']
    keys = {'rigid_vertices_local', 'rigid_point_body_index', 'rigid_triangles', 'rigid_reference_coordinates'} \
        if ds_id == 'rigid_surface' else ({ds_id + '_mass'} if selected == 'mass' else set())
    static_topo = _load_static_topology(path, topology_source, keys=keys)
    if ds_id == 'rigid_surface':
        allowed_kinds = {'vertex', 'face', 'particle', 'point'}
        if (selected not in ({'position', 'velocity', 'displacement'} | contact_fields)
                or association.get('kind') not in allowed_kinds or association.get('entity_set') != 'rigid_surface'
                or association.get('spatial') is not True):
            raise ValueError('统一 MPM 刚体快照没有声明所选字段。')
        with np.load(local_path(path), allow_pickle=False) as data:
            time_key = 'time_s' if 'time_s' in data.files else 'time'
            time = data[time_key]
            if time.shape != () or not np.isclose(float(time), sample['coordinates']['time'], rtol=1e-10, atol=1e-10):
                raise ValueError('统一 MPM 快照的实际保存时间与清单不一致。')
            pos_key = next((k for k in aliases['position'] if k in data.files), None)
            if pos_key:
                verts = np.asarray(data[pos_key], dtype=np.float64)
            elif 'body_poses' in data.files and 'rigid_vertices_local' in static_topo:
                v_local = np.asarray(static_topo['rigid_vertices_local'], dtype=np.float64)
                b_idx = np.asarray(static_topo.get('rigid_point_body_index', np.zeros(len(v_local), dtype=np.int32)), dtype=np.int64)
                poses = np.asarray(data['body_poses'], dtype=np.float64)
                verts = np.empty_like(v_local)
                for bi in range(len(poses)):
                    sel = b_idx == bi
                    if np.any(sel):
                        verts[sel] = v_local[sel] @ _quat_wxyz_to_rot(poses[bi, 3:7]).T + poses[bi, :3]
            else:
                raise ValueError('统一 MPM 刚体快照缺少顶点坐标与静态拓扑。')
            tris = np.asarray(data['triangles'] if 'triangles' in data.files else static_topo['rigid_triangles'], dtype=np.int64)
            if selected in contact_fields or association.get('kind') == 'face':
                if selected not in data.files:
                    raise ValueError('统一 MPM 刚体快照缺少所选接触力字段。')
                positions = verts[tris].mean(axis=1)
                values = np.asarray(data[selected])
                rows = np.arange(len(positions), dtype=np.int64)
                return positions, values, rows.tolist()
            positions = verts
            if selected == 'position':
                values = verts
            elif selected == 'displacement':
                if 'displacement' in data.files:
                    values = np.asarray(data['displacement'])
                else:
                    ref_c = np.asarray(static_topo.get('rigid_reference_coordinates', verts), dtype=np.float64)
                    values = verts - ref_c
            elif selected == 'velocity':
                v_key = next((k for k in aliases['velocity'] if k in data.files), None)
                if v_key:
                    values = np.asarray(data[v_key])
                elif 'body_twists' in data.files and 'body_poses' in data.files:
                    twists = np.asarray(data['body_twists'], dtype=np.float64)
                    poses = np.asarray(data['body_poses'], dtype=np.float64)
                    b_idx = np.asarray(static_topo.get('rigid_point_body_index', np.zeros(len(verts), dtype=np.int32)), dtype=np.int64)
                    values = np.zeros_like(verts)
                    for bi in range(min(len(twists), len(poses))):
                        sel = b_idx == bi
                        if np.any(sel):
                            values[sel] = twists[bi, :3] + np.cross(twists[bi, 3:6], verts[sel] - poses[bi, :3])
                else:
                    raise ValueError('统一 MPM 刚体快照缺少速度数据。')
            rows = np.arange(len(positions), dtype=np.int64)
            return positions, values, rows.tolist()

    if (ds_id not in ('solid', 'water') or selected not in particle_fields
            or association.get('kind') != 'particle' or association.get('entity_set') != ds_id
            or association.get('spatial') is not True):
        raise ValueError('统一 MPM 快照没有声明所选的相与粒子字段。')
    with np.load(local_path(path), allow_pickle=False) as data:
        if selected == 'pressure' and 'pressure_valid' in data.files:
            raise ValueError('该压力属于背景网格，需要按单元显示。')
        time_key = 'time_s' if 'time_s' in data.files else 'time'
        time = data[time_key]
        if time.shape != () or not np.isclose(float(time), sample['coordinates']['time'], rtol=1e-10, atol=1e-10):
            raise ValueError('统一 MPM 快照的实际保存时间与清单不一致。')
        position_key = next((key for key in aliases['position'] if key in data.files), None)
        field_key = next((key for key in aliases.get(selected, (selected,)) if key in data.files), None)
        if not position_key:
            raise ValueError('统一 MPM 快照缺少已声明的粒子坐标。')
        positions = data[position_key]
        if field_key:
            values = data[field_key]
        elif selected == 'mass' and ds_id == 'solid' and 'solid_mass' in static_topo:
            values = static_topo['solid_mass']
        elif selected == 'mass' and ds_id == 'water' and 'water_mass' in static_topo:
            values = static_topo['water_mass']
        else:
            raise ValueError('统一 MPM 快照缺少已声明的粒子数据。')
        count = len(positions)
        if positions.shape != (count, 3) or values.shape != (count, *(field.get('shape') or [])):
            raise ValueError('统一 MPM 快照的数组维数与已声明字段不一致。')
        rows = np.arange(count, dtype=np.int64)
        if 'active' in data.files:
            active = data['active']
            if ds_id != 'water' or active.shape != (count,) or active.dtype.kind not in 'biu':
                raise ValueError('液相活动粒子标记与粒子数组不一致。')
            rows = np.flatnonzero(active)
            positions, values = positions[rows], values[rows]
        return positions, values, rows.tolist()


def rigid_poses(path, request):
    import numpy as np
    from mpm_integration.result_reader import ResultReader
    scene = request.get('rigid_scene')
    if not scene or not scene.get('items'): return []
    pose = request.get('pose_source')
    dataset, sample, representation = ((pose['dataset'], pose['sample'], pose['representation']) if pose
                                      else (request['dataset'], request['sample'], request['representation']))
    if pose:
        path = Path(pose.get('source_path') or '')
        if not local_path(path).is_file() or digest(path) != representation['artifact']['sha256']:
            raise ValueError('完整VTU的公开刚体姿态资产不存在或摘要不一致。')
        if not np.isclose(sample['coordinates']['time'], request['sample']['coordinates']['time'], rtol=1e-10, atol=1e-10):
            raise ValueError('完整VTU与独立公开刚体姿态的时间不一致。')
    if representation.get('format_id') == 'mpm.unified.snapshot.npz':
        static_topo = _load_static_topology(path, request.get('topology_source'), keys={'rigid_body_names'})
        with np.load(local_path(path), allow_pickle=False) as zf:
            t_key = 'time_s' if 'time_s' in zf.files else 'time'
            if not np.isclose(float(zf[t_key]), sample['coordinates']['time'], rtol=1e-10, atol=1e-10):
                raise ValueError('公开刚体姿态与所选真实帧时间不一致。')
            raw_poses = np.asarray(zf['body_poses'], dtype=np.float64)
            raw_names = zf['body_names'] if 'body_names' in zf.files else static_topo.get('rigid_body_names')
        if raw_names is not None:
            names = [x.decode('utf-8') if isinstance(x, bytes) else str(x) for x in np.asarray(raw_names).ravel().tolist()]
        else:
            names = [b['name'] for b in sorted(scene['items'], key=lambda item: item['body_id'])]
        centers = raw_poses[:, :3]
        rotations = np.stack([_quat_wxyz_to_rot(raw_poses[k, 3:7]) for k in range(len(raw_poses))], axis=0)
    else:
        manifest = dict(datasets=[dict(dataset, sample_index=dict(count=1, inline=[dict(sample, representations=[representation])]))])
        reader = ResultReader.from_manifest(manifest, cache=request['cache_directory'], artifact_paths={representation['artifact']['artifact_id']: path})
        arrays = reader.arrays(dataset['id'], sample['id'], fields=['body_names', 'body_center', 'rigid_rotation', 'time'])
        names, centers, rotations = arrays['body_names'].tolist(), arrays['body_center'], arrays['rigid_rotation']
        if not np.isclose(float(arrays['time']), sample['coordinates']['time'], rtol=1e-10, atol=1e-10):
            raise ValueError('公开刚体姿态与所选真实帧不一致。')
    if (len(set(names)) != len(names) or centers.shape != (len(names), 3) or rotations.shape != (len(names), 3, 3)
            or not np.isfinite(centers).all() or not np.isfinite(rotations).all()
            ):
        raise ValueError('公开刚体姿态与所选真实帧不一致。')
    poses = []
    for body in scene['items']:
        i = body['body_id']
        if i >= len(names) or names[i] != body['name']: raise ValueError('刚体来源身份不一致。')
        rotation = rotations[i]
        if not np.allclose(rotation.T @ rotation, np.eye(3), rtol=0., atol=1e-6) or not np.isclose(np.linalg.det(rotation), 1., rtol=0., atol=1e-6):
            raise ValueError('公开刚体旋转无效。')
        poses.append(dict(body_id=i, name=body['name'], center_m=centers[i].tolist(), rotation=rotation.tolist()))
    return poses


def decode(request, selected, request_path=None):
    # The worker is short-lived and isolated. Do not mix solver dependencies
    # into the MCP interpreter or an incompatible host Python/Qt runtime.
    unified = request['representation']['format_id'] == 'mpm.unified.snapshot.npz'
    if unified and (request.get('solver_id') != 'mpm.unified.implicit'
                    or request['representation'].get('format_version') != '1.0.0'):
        raise ValueError('该原始表示与统一 MPM 求解器和格式版本不匹配。')
    activate_public_sdk(request['installation'])
    import numpy as np
    dataset, sample, representation = request['dataset'], request['sample'], request['representation']
    if 'source_fields' in request:
        dataset = dict(dataset, fields=request['source_fields'])
    if selected not in sample['field_ids']: raise ValueError('所选真实样本没有该字段。')
    source = ensure_original(dict(request, _selected_field=selected), request_path) if request_path else (
        Path(request['source_path']) if request.get('source_path') else None)
    if source is None or not local_path(source).is_file():
        raise ValueError('所选帧的公开原始资产不存在。')
    if request_path and request.get('pose_source'):
        updated = read_json(request_path).get('pose_source')
        if updated and updated['representation'] == request['pose_source']['representation']:
            request['pose_source'] = updated
    stamp = lambda stat: (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    before = stamp(local_path(source).stat())
    if digest(source) != representation['artifact']['sha256']: raise ValueError('原始结果资产SHA-256不匹配。')
    rows = None
    if request_path and request.get('topology_source'):
        updated_topo = read_json(request_path).get('topology_source')
        if updated_topo and updated_topo.get('artifact') == request['topology_source'].get('artifact'):
            request['topology_source'] = updated_topo
    if unified:
        positions, values, rows = load_unified_snapshot(source, dataset, sample, selected, request.get('topology_source'))
    elif representation['format_id'] == 'mpm.native.vtu':
        positions, values = load_vtu(source, dataset, sample, selected, request.get('solver_id'))
    elif representation['format_id'] == 'mpm.native.npz':
        positions, values = load_npz(source, dataset, sample, selected, representation, request['cache_directory'])
    else:
        raise ValueError('不支持该公开原始表示。')
    poses = rigid_poses(source, request)
    if not selection_current(request.get('_read_selection')):
        raise ValueError('已选择其他帧或字段，较早的原始帧读取已取消。')
    if stamp(local_path(source).stat()) != before: raise ValueError('读取期间原始结果发生变化。')
    positions, values = np.asarray(positions), np.asarray(values)
    count = len(positions)
    expected = representation.get('metadata', {}).get('entity_count')
    if expected is not None and expected != count: raise ValueError('全量粒子数量与公开清单不一致。')
    field = next(item for item in dataset['fields'] if item['id'] == selected)
    if positions.shape != (count, 3) or values.shape != (count, *(field.get('shape') or [])):
        raise ValueError('原始坐标或字段维数与公开清单不一致。')
    if values.dtype.kind not in 'biuf' or not np.isfinite(positions).all() or not np.isfinite(values).all():
        raise ValueError('所选完整结果不是有限数值数组。')
    cloud = dict(format='particraft-full-source-points/v1', dataset_id=dataset['id'], sample_id=sample['id'],
                 topology_revision=sample.get('topology_revision'), entity_ids=list(range(count)) if rows is None else rows,
                 entity_id_scope='sample-local source point-row within topology_revision; not native particle_id', ranges={})
    if count:
        flat = values.reshape((count, -1))
        low, high = flat.min(axis=0).tolist(), flat.max(axis=0).tolist()
        cloud['ranges'][selected] = dict(min=low if field.get('shape') else low[0], max=high if field.get('shape') else high[0])
    directory = Path(request['cache_directory']) / 'frames' / hashlib.sha256(sample['id'].encode()).hexdigest()
    local_path(directory).mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(selected.encode()).hexdigest()
    header = dict(schema='particraft-decoded-point-cloud/v1', source_sha256=representation['artifact']['sha256'],
                  cloud=cloud, field_arrays={selected: 'field_0'}, other_fields={})
    binary = directory / (key + '.npz')
    temporary = binary.with_name(binary.name + '.' + uuid4().hex + '.tmp')
    try:
        with local_path(temporary).open('wb') as stream:
            np.savez(stream, positions=positions, field_0=values, _metadata=np.asarray(json.dumps(header)))
        os.replace(local_path(temporary), local_path(binary))
    finally:
        local_path(temporary).unlink(missing_ok=True)
    # The small source receipt is a local cache descriptor, never a claimed
    # server-generated JSON preview or a replacement for the original asset.
    receipt = directory / (key + '.source.json')
    atomic(receipt, dict(schema='particraft-full-source-receipt/v1', source_artifact=representation['artifact']))
    frame = dict(status='ready', display_mode='full', sample_id=sample['id'], coordinates=sample['coordinates'],
                 topology_revision=sample.get('topology_revision'), source_artifact=representation['artifact'],
                 preview=dict(source_count=count, display_count=count, reduction=dict(method='none', range_scope='full', extrema_preserved=True)),
                 point_cloud_path=str(receipt), point_cloud_sha256=digest(receipt),
                 decoded_point_cloud_path=str(binary), decoded_point_cloud_sha256=digest(binary),
                 decoded_source_sha256=representation['artifact']['sha256'],
                 rigid_poses=poses,
                 source_assets=[dict(**representation['artifact'], path=str(source), format_id=representation['format_id'])])
    if request.get('pose_source'):
        pose = request['pose_source']
        frame['rigid_pose_source'] = dict(sample_id=pose['sample']['id'], coordinates=pose['sample']['coordinates'],
            artifact=pose['representation']['artifact'], path=pose['source_path'])
    atomic(directory / (key + '.json'), frame)
    return frame


if __name__ == '__main__':
    try:
        if sys.argv[1] == '--metadata':
            print(json.dumps(source_metadata(read_json(sys.argv[2])), ensure_ascii=False))
            raise SystemExit(0)
        request = json.loads(local_path(sys.argv[1]).read_text(encoding='utf-8'))
        if len(sys.argv) > 3:
            request['_read_selection'] = json.loads(sys.argv[3])
        frame = decode(request, sys.argv[2], sys.argv[1])
        print(json.dumps(dict(ok=True, source_count=frame['preview']['source_count'])))
    except Exception as error:
        print(type(error).__name__ + ': ' + str(error), file=sys.stderr)
        raise SystemExit(1)
