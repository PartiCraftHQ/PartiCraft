"""Project-scoped tools for the independent precision modeling worker."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from importlib.util import find_spec
import tempfile
import time
import json
import os
from pathlib import Path
import subprocess
import sys
import uuid


UUID = {'type': 'string', 'format': 'uuid'}
OPERATION = dict(UUID)
SIZE = {'type': 'number', 'exclusiveMinimum': 0}
OCTREE_REFINEMENT = {'default': False, 'oneOf': [{'type': 'boolean'}, {
    'type': 'object', 'additionalProperties': False, 'properties': {
        'enable': {'type': 'boolean', 'default': True},
        'static_only': {'type': 'boolean', 'default': False},
        'curvature_angle_deg': {**SIZE, 'maximum': 180, 'default': 25.0},
        'min_cells_per_feature': {**SIZE, 'default': 2.0},
        'small_feature_ratio': {**SIZE, 'default': 0.85, 'description': '次大包围尺寸与根网格平均间距之比上限'},
        'max_boxes': {'type': 'integer', 'minimum': 1, 'default': 64},
    }}]}
REVISION = {'type': 'integer', 'minimum': 1}
VEC3 = {'type': 'array', 'items': {'type': 'number'}, 'minItems': 3, 'maxItems': 3}


def particles_per_axis_schema(*, maximum=None):
    count = {'type': 'integer', 'minimum': 1}
    if maximum is not None:
        count['maximum'] = maximum
    return {
        'oneOf': [count, {'type': 'array', 'minItems': 3, 'maxItems': 3, 'items': dict(count)}],
    }


FEATURE = {
    'type': 'object',
    'required': ['id', 'kind'],
    'properties': {
        'id': {'type': 'string'},
        'kind': {
            'type': 'string',
            'enum': [
                'box', 'cylinder', 'sphere', 'cone', 'sketch', 'extrude', 'revolve',
                'loft', 'sweep', 'boolean', 'transform', 'fillet', 'chamfer', 'assembly', 'offset_face',
            ],
        },
        'label': {'type': 'string'},
        'material': {'type': 'string'},
        'phase': {'type': 'string', 'enum': ['solid', 'fluid']},
        'width_mm': SIZE,
        'depth_mm': SIZE,
        'height_mm': SIZE,
        'radius_mm': SIZE,
        'radius1_mm': {'type': 'number', 'minimum': 0},
        'radius2_mm': {'type': 'number', 'minimum': 0},
        'origin_mm': VEC3,
        'center_mm': VEC3,
        'axis_origin_mm': VEC3,
        'axis_direction': VEC3,
        'plane': {'type': 'string', 'enum': ['xy', 'xz', 'yz']},
        'profile': {'type': 'string'},
        'points_mm': {},
        'distance_mm': {'type': 'number'},
        'angle_deg': {'type': 'number'},
        'profiles': {'type': 'array', 'items': {'type': 'string'}},
        'ruled': {'type': 'boolean'},
        'path_points_mm': {'type': 'array', 'items': VEC3},
        'operation': {'type': 'string', 'enum': ['fuse', 'cut', 'common']},
        'left': {'type': 'string'},
        'right': {'type': 'string'},
        'source': {'type': 'string'},
        'translation_mm': VEC3,
        'rotation': {
            'type': 'object',
            'properties': {
                'axis_origin_mm': VEC3,
                'axis_direction': VEC3,
                'angle_deg': {'type': 'number'},
            },
        },
        'edge_indices': {'type': 'array', 'items': {'type': 'integer', 'minimum': 1}},
        'face_index': {'type': 'integer', 'minimum': 1},
        'instances': {
            'type': 'array',
            'items': {
                'type': 'object',
                'required': ['id', 'source'],
                'properties': {
                    'id': {'type': 'string'},
                    'source': {'type': 'string'},
                    'label': {'type': 'string'},
                    'material': {'type': 'string'},
                    'phase': {'type': 'string', 'enum': ['solid', 'fluid']},
                    'translation_mm': VEC3,
                    'rotation': {'type': 'object'},
                },
            },
        },
    },
}
DOCUMENT = {'document_id': UUID, 'expected_revision': REVISION}
SUPPORT = {'boundary': {'type': 'object', 'default': {}}, 'fixed': {'type': 'boolean', 'default': False}}
PARAMETER = {'oneOf': [
    {'type': 'number'},
    {'type': 'object', 'required': ['expression'], 'additionalProperties': False,
     'properties': {'expression': {'type': 'string'}}},
]}
VARIABLES = {'type': 'object', 'additionalProperties': PARAMETER}
FEATURE_FIELDS = {
    'box': ['width_mm', 'depth_mm', 'height_mm', 'origin_mm?'],
    'cylinder': ['radius_mm', 'height_mm', 'origin_mm?', 'axis_direction?'],
    'sphere': ['radius_mm', 'center_mm?'],
    'cone': ['radius1_mm', 'radius2_mm', 'height_mm', 'origin_mm?', 'axis_direction?'],
    'sketch': [
        'profile:"rectangle"|"circle"|"polygon"|"constrained"（字符串；几何字段平铺在特征对象顶层，勿嵌套在 profile 中）',
        'width_mm,depth_mm（rectangle 必填）',
        'radius_mm（circle 必填）',
        'points_mm:[[u,v],...]（polygon 必填）',
        'plane?:"xy"|"xz"|"yz"',
        'origin_mm?:[x,y,z]',
    ],
    'extrude': ['profile:"草图特征id"', 'distance_mm'],
    'revolve': ['profile:"草图特征id"', 'angle_deg', 'axis_origin_mm?', 'axis_direction?'],
    'loft': ['profiles:["草图特征id",...]', 'ruled?'],
    'sweep': ['profile:"草图特征id"', 'path_points_mm:[[x,y,z],...]'],
    'boolean': ['operation:"fuse"|"cut"|"common"', 'left:"实体id"', 'right:"实体id"'],
    'transform': ['source:"实体id"', 'translation_mm?:[dx,dy,dz]', 'rotation?:{axis,angle_deg,origin_mm?}'],
    'fillet': ['source:"实体id"', 'edge_indices:[int,...]', 'radius_mm'],
    'chamfer': ['source:"实体id"', 'edge_indices:[int,...]', 'distance_mm'],
    'assembly': ['instances:[{id,source,label?,material?,phase?,translation_mm?,rotation?}]'],
    'offset_face': ['source:"实体id"', 'face_index:int', 'distance_mm'],
}


def _tool(name, description, action, properties=None, optional=()):
    properties = {} if properties is None else properties
    return name, description, action, {
        'type': 'object',
        'properties': properties,
        'required': [key for key in properties if key not in optional],
        'additionalProperties': False,
    }


_TOOLS = (
    _tool('get_precision_cad_capabilities', '读取精确建模能力与单位。', 'capabilities'),
    _tool('list_precision_cad_documents', '列出当前对话精确建模文档与修订。', 'list_documents'),
    _tool('get_precision_cad_selection', '读取视口当前选中面、文档 ID 与修订。', 'get_selection'),
    _tool('get_precision_cad_document', '读取精确模型修订与测量结果。', 'get_document', {'document_id': UUID}),
    _tool('create_precision_cad_plate', '创建带居中圆孔的矩形板（mm）。', 'create_plate', {
        'operation_id': OPERATION,
        'width_mm': SIZE,
        'depth_mm': SIZE,
        'thickness_mm': SIZE,
        'hole_radius_mm': SIZE,
    }, optional=('operation_id',)),
    _tool('move_precision_cad_face', '沿外法线移动选中平面（mm，先核对 movable_face_ids）。', 'move_face', {
        'operation_id': OPERATION,
        'document_id': UUID,
        'expected_revision': {'type': 'integer', 'minimum': 1},
        'face_id': {'type': 'string'},
        'distance_mm': {'type': 'number'},
    }, optional=('operation_id',)),
    _tool('create_precision_cad_model', '创建有序特征精确模型（mm，字段平铺顶层；复杂装配优先用 run_project_python + publish_parts）。', 'create_model', {
        'operation_id': OPERATION,
        'features': {'type': 'array', 'minItems': 1, 'items': FEATURE},
        'variables': VARIABLES,
    }, optional=('operation_id', 'variables')),
    _tool('append_precision_cad_feature', '追加单个特征并重算（末尾特征决定最终几何，多件须以 boolean/assembly 结尾）。', 'append_feature', {
        'operation_id': OPERATION, **DOCUMENT, 'feature': FEATURE,
    }, optional=('operation_id',)),
    _tool('replace_precision_cad_feature', '按特征 ID 替换单个特征并重算修订。', 'replace_feature', {
        'operation_id': OPERATION, **DOCUMENT, 'feature': FEATURE,
    }, optional=('operation_id',)),
    _tool('set_precision_cad_parameter', '更新模型参数或算术表达式并重算。', 'set_parameter', {
        'operation_id': OPERATION, **DOCUMENT, 'name': {'type': 'string'}, 'value': PARAMETER,
    }, optional=('operation_id',)),
    _tool('replace_precision_cad_model', '原子替换完整特征图。', 'replace_model', {
        'operation_id': OPERATION, **DOCUMENT, 'features': {'type': 'array', 'minItems': 1, 'items': FEATURE},
        'variables': VARIABLES,
    }, optional=('operation_id', 'variables')),
    _tool('import_precision_cad_geometry', '导入 STEP/IGES/BREP 精确几何或 STL/OBJ 三角面，网格直接登记米制刚体 NPZ。', 'import_model', {
        'operation_id': OPERATION, 'source_path': {'type': 'string'},
        'unit': {'type': 'string', 'enum': ['mm', 'm'], 'default': 'mm'},
        'scale': {'type': 'number', 'exclusiveMinimum': 0, 'description': '单位换算后的倍率'},
        'surface_mode': {'type': 'string', 'enum': ['auto', 'closed', 'open']},
        'role_tag': {'type': 'string'},
    }, optional=('operation_id', 'unit', 'scale', 'surface_mode', 'role_tag')),
    _tool('export_precision_cad_geometry', '导出文档修订为 STEP/IGES/BREP 文件。', 'export_model', {
        **DOCUMENT, 'format': {'type': 'string', 'enum': ['step', 'iges', 'brep']},
        'step_mode': {'type': 'string', 'enum': ['assembly', 'flattened']},
    }, optional=('step_mode',)),
    _tool('discretize_precision_cad_geometry', '生成闭合实体网格与内部粒子。八叉树 spacing_mm 为最细间距，未指定 refinement 时默认按曲率与横截面加密。', 'discretize_model', {
        'operation_id': OPERATION, **DOCUMENT, 'spacing_mm': SIZE,
        **SUPPORT, 'shape_ids': {'type': 'array', 'minItems': 1, 'items': {'type': 'string'}},
        'particles_per_axis': particles_per_axis_schema(),
        'grid_mode': {'type': 'string', 'enum': ['uniform', 'octree'], 'default': 'uniform'},
        'max_level': {'type': 'integer', 'minimum': 0, 'maximum': 12, 'default': 2},
        'root_spacing_mm': {**SIZE, 'default': None},
        'refinement': {'type': 'array', 'items': {'type': 'object'}, 'default': []},
        'octree_refinement': {**OCTREE_REFINEMENT, 'default': {}},
    }, optional=('operation_id', 'particles_per_axis', 'grid_mode', 'max_level', 'refinement',
                 'root_spacing_mm', 'octree_refinement', 'shape_ids', *SUPPORT)),
    _tool('mesh_precision_cad_geometry', '对精确实体生成 Gmsh 三维体网格（mm）。', 'mesh_model', {
        'operation_id': OPERATION, **DOCUMENT, 'spacing_mm': SIZE,
    }, optional=('operation_id',)),
    _tool('prepare_precision_cad_solver_assets', '导出 SI 米制刚体水密网格或固液粒子 NPZ（默认挖除刚体内部粒子）并返回 discretization_guide。', 'prepare_solver_assets', {
        'operation_id': OPERATION,
        **DOCUMENT, **SUPPORT,
        'role': {'type': 'string', 'enum': ['deformable', 'fluid', 'rigid']},
        'feature_ids': {'type': 'array', 'minItems': 1, 'items': {'type': 'string'}},
        'allow_analytic': {'type': 'boolean'},
        'spacing_mm': {'type': 'number', 'exclusiveMinimum': 0},
        'particles_per_axis': {**particles_per_axis_schema(maximum=8), 'default': 2},
        'density_kg_m3': {'type': 'number', 'exclusiveMinimum': 0},
        'domain_origin_m': VEC3,
        'deflection_mm': {'type': 'number', 'exclusiveMinimum': 0},
        'exclude_rigid_overlap': {'type': 'boolean'},
        'exclude_feature_ids': {'type': 'array', 'minItems': 1, 'items': {'type': 'string'}},
        'role_tag': {'type': 'string', 'minLength': 1, 'maxLength': 64},
    }, optional=('operation_id', 'feature_ids', 'allow_analytic', 'spacing_mm', 'particles_per_axis', 'density_kg_m3', 'domain_origin_m', 'deflection_mm', 'exclude_rigid_overlap', 'exclude_feature_ids', 'role_tag', *SUPPORT)),
    _tool('query_solver_contact_forces', '按刚体/部件/CAD面/包围盒/法向筛选提取法切向接触力与应力（summary_time_series/face_breakdown/point_probe/profile）并导出 CSV。', 'query_contact_forces', {
        'source_path': {'type': 'string'},
        'face_meta_path': {'type': 'string'},
        'mode': {'type': 'string', 'enum': ['summary_time_series', 'face_breakdown', 'point_probe', 'profile']},
        'phase': {'type': 'string', 'enum': ['total', 'solid', 'fluid', 'rigid']},
        'resolution': {'type': 'string', 'enum': ['snapshots', 'every_step']},
        'group_by': {'type': 'string', 'enum': ['body', 'part_label', 'face_id', 'selection']},
        'bodies': {'type': 'array', 'minItems': 1, 'items': {'oneOf': [{'type': 'string'}, {'type': 'integer', 'minimum': 0}]}},
        'part_labels': {'type': 'array', 'minItems': 1, 'items': {'type': 'string'}},
        'face_ids': {'type': 'array', 'minItems': 1, 'items': {'type': 'integer', 'minimum': 0}},
        'box_m': {'type': 'array', 'items': {'type': 'number'}, 'minItems': 6, 'maxItems': 6},
        'box_frame': {'type': 'string', 'enum': ['world', 'local']},
        'normal_filter': {
            'type': 'object',
            'required': ['direction'],
            'properties': {
                'direction': VEC3,
                'max_angle_deg': {'type': 'number', 'minimum': 0, 'maximum': 180},
            },
        },
        'point_m': dict(VEC3),
        'follow_body': {'type': 'boolean'},
        'probe_radius_m': {'type': 'number', 'minimum': 0},
        'axis': {'type': 'string', 'enum': ['x', 'y', 'z', 'radial', 'custom']},
        'axis_vector': dict(VEC3),
        'axis_origin_m': dict(VEC3),
        'bins': {'type': 'integer', 'minimum': 1, 'maximum': 256},
        'step': {'type': 'integer', 'minimum': 0},
        'time_s': {'type': 'number', 'minimum': 0},
        'moment_center_m': dict(VEC3),
        'output_name': {'type': 'string'},
    }, optional=(
        'source_path', 'face_meta_path', 'mode', 'phase', 'resolution', 'group_by', 'bodies', 'part_labels',
        'face_ids', 'box_m', 'box_frame', 'normal_filter', 'point_m', 'follow_body',
        'probe_radius_m', 'axis', 'axis_vector', 'axis_origin_m', 'bins', 'step', 'time_s',
        'moment_center_m', 'output_name',
    )),
)
TOOL_DEFINITIONS = [(name, description, schema) for name, description, _, schema in _TOOLS]
_ACTIONS = {name: (action, schema) for name, _, action, schema in _TOOLS}
NAMES = frozenset(_ACTIONS)


def available():
    return find_spec('particraft_cad') is not None and find_spec('OCP') is not None


def independent():
    runtime = os.environ.get('PARTICRAFT_RUNTIME_ROOT')
    if not runtime:
        return False
    distribution = Path(runtime) / 'particraft-distribution.json'
    return distribution.is_file() and 'precision_cad' in json.loads(distribution.read_text('utf-8'))['included']


def _resolve_cache_run_dir(root_path: Path, job_id: str, revision: str, *, indexed=False) -> Path:
    import hashlib
    from particraft_cad.result_preview import SNAPSHOT_INDEX_VERSION

    rev_short = str(revision or 'latest')[:16]
    legacy = root_path / '.particraft' / 'contact-sources' / f'{job_id}-{rev_short}'
    if not indexed and legacy.is_dir():
        from . import native_geometry
        binding = legacy / 'snapshot-origin.json'
        if not binding.is_file() or native_geometry.read_json(binding) == dict(job_id=job_id, revision=revision):
            return legacy
    key = f'{job_id}:{revision}'
    if indexed:
        key = f'unified-v{SNAPSHOT_INDEX_VERSION}:' + key
    short_key = hashlib.sha256(key.encode('utf-8')).hexdigest()[:16]
    return root_path / '.particraft' / 'cs' / short_key


def _snapshot_stamp(path):
    stat = path.stat()
    return [stat.st_size, stat.st_mtime_ns, stat.st_ino]


def _fetch_snapshot(client, ref, dest):
    """Publish only checked bytes. Avoid loading or hashing a second copy of an HTTP asset."""
    import hashlib
    import time
    from tianix_solver_sdk.workspace import path_lock, atomic_bytes, is_transient_fs_error
    from tianix_solver_sdk.integration import copy_stream_sha256
    from . import native_geometry

    aid, digest = ref.get('artifact_id'), ref.get('sha256')
    if not aid or not isinstance(digest, str) or len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
        raise ValueError('快照缺少公开资产引用或摘要。')
    target = native_geometry.fs_path(dest)
    with path_lock(target):
        if target.is_file():
            with target.open('rb') as stream:
                if hashlib.file_digest(stream, 'sha256').hexdigest() == digest:
                    return dest
        target.parent.mkdir(parents=True, exist_ok=True)
        locate = getattr(client, 'local_artifact_location', None)
        local = locate(ref) if callable(locate) else None
        if not local and dest.parent.parent.name == 'snapshots':
            local = dest.parents[3] / 'unlocated' / (digest + '.npz')
        if local and native_geometry.fs_path(local).is_file():
            temporary = target.with_name(target.name + '.' + uuid.uuid4().hex + '.part')
            try:
                with native_geometry.fs_path(local).open('rb') as source, temporary.open('xb') as output:
                    actual = copy_stream_sha256(source, output)
                if actual != digest:
                    raise ValueError('本地结果快照资产 SHA-256 校验失败。')
                for attempt in range(8):
                    try:
                        os.replace(temporary, target)
                        break
                    except OSError as exc:
                        if attempt == 7 or not is_transient_fs_error(exc):
                            raise
                        time.sleep(0.005 * 2 ** attempt)
            finally:
                temporary.unlink(missing_ok=True)
        elif hasattr(client, 'download_artifact'):
            client.download_artifact(aid, target, digest)
        else:
            raw = client.artifact_content(aid)
            if hashlib.sha256(raw).hexdigest() != digest:
                raise ValueError('结果快照资产 SHA-256 校验失败。')
            atomic_bytes(target, raw)
        return dest


def _ready_snapshot(cache_run, relative, ref, previous):
    from . import native_geometry

    stamp = previous.get(relative) or {}
    path = native_geometry.fs_path(cache_run / relative)
    return (stamp.get('sha256') == ref['sha256'] and path.is_file()
            and stamp.get('stat') == _snapshot_stamp(path))


def _target_frame_index(root, relative, job_id, revision):
    """Validate the local binding even when no snapshot has been fetched yet."""
    from particraft_cad.errors import CadError
    from particraft_cad.result_preview import _source_path, read_frame_index

    try:
        source, kind = _source_path(root, relative)
        if kind != 'dual_phase':
            raise ValueError('按需补取仅适用于已登记的双相帧。')
        return read_frame_index(source, relative, (job_id, revision))
    except (CadError, OSError) as exc:
        raise ValueError('目标帧与本地作业、版本或路径不一致。') from exc


def _series_folder(job_id, revision):
    from particraft_cad.result_preview import SNAPSHOT_INDEX_VERSION
    key = f'unified-v{SNAPSHOT_INDEX_VERSION}:{job_id}:{revision}'
    return 'imported-' + str(uuid.uuid5(uuid.NAMESPACE_URL, key))


def _snapshot_coordinates(sample, meta):
    import math
    import re

    coords = sample.get('coordinates') or {}
    steps = set()
    if 'step' in coords:
        if type(coords['step']) is not int or coords['step'] < 0:
            raise ValueError('样本物理步号无效。')
        steps.add(coords['step'])
    # Match only a complete snapshot directory or a legacy step ID.
    parts = str(meta.get('display_name') or '').replace('\\', '/').split('/')
    for token in [*parts[:-1], str(sample['id'])]:
        match = re.fullmatch(r'step[-_]([0-9]+)', token)
        if match:
            steps.add(int(match.group(1)))
    times = []
    for key in ('time', 'time_s'):
        if key in coords:
            value = coords[key]
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                raise ValueError('样本物理时间无效。')
            times.append(float(value))
    if len(steps) > 1 or len(set(times)) > 1:
        raise ValueError('样本物理步号或时间的来源不一致。')
    return next(iter(steps), None), next(iter(times), None)


def _unlocated_clock(client, ref, cache_run):
    """An unlabelled checkpoint needs its own evidence, never an ordinal."""
    import hashlib
    from particraft_cad.result_preview import snapshot_clock
    from . import native_geometry

    locate = getattr(client, 'local_artifact_location', None)
    source = locate(ref) if callable(locate) else None
    if not source:
        source = cache_run / 'unlocated' / (ref['sha256'] + '.npz')
        _fetch_snapshot(client, ref, source)
    source = native_geometry.fs_path(source)
    with source.open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != ref['sha256']:
            raise ValueError('无法核实缺少步号的快照摘要。')
    return snapshot_clock(source)


def _snapshot_samples(client, manifest, keys, *, legacy_contact_cache=None):
    from collections import Counter
    from . import native_results

    legacy_assets = manifest.get('artifacts', []) if legacy_contact_cache is not None else ()
    counts = Counter(a['artifact_id'] for a in legacy_assets if isinstance(a, dict) and a.get('artifact_id'))
    metadata = {a['artifact_id']: a for a in manifest.get('artifacts', []) if isinstance(a, dict) and a.get('artifact_id')}
    for dataset in manifest.get('datasets', []):
        ds_id = dataset.get('id')
        if ds_id not in keys:
            continue
        for sample in native_results.samples(client, dataset):
            reps = [r for r in sample.get('representations', []) if not r.get('lossy')
                    and isinstance(r.get('artifact'), dict) and str(r.get('format_id', '')).endswith('.npz')]
            # Older contact exports omitted format_id. Only trust a unique,
            # lossless native artifact whose own clock corroborates the manifest.
            untyped = not reps and legacy_contact_cache is not None and ds_id == 'rigid_surface'
            if untyped:
                reps = [r for r in sample.get('representations', []) if r.get('lossy') is False
                        and 'format_id' not in r and isinstance(r.get('artifact'), dict)]
            if not reps or (untyped and len(reps) != 1):
                raise ValueError('结果样本缺少无损 NPZ 快照，未跳过该样本。')
            rep = next((r for r in reps if r.get('format_id') == 'mpm.unified.snapshot.npz'), reps[0])
            ref = rep['artifact']
            if untyped and counts[ref.get('artifact_id')] != 1:
                raise ValueError('旧版接触快照必须对应唯一的清单资产。')
            meta = metadata.get(ref.get('artifact_id'), {})
            digest = ref.get('sha256')
            if (not ref.get('artifact_id') or not isinstance(digest, str) or len(digest) != 64
                    or any(c not in '0123456789abcdef' for c in digest) or meta.get('sha256', digest) != digest):
                raise ValueError('样本与清单的资产摘要不一致。')
            step, time = _snapshot_coordinates(sample, meta)
            if untyped:
                if meta.get('role') != 'native-output' or meta.get('sha256') != digest:
                    raise ValueError('旧版接触快照缺少可核验的原生资产。')
                raw_step, raw_time = _unlocated_clock(client, ref, legacy_contact_cache)
                if (raw_step is None or raw_time is None or step not in (None, raw_step)
                        or time not in (None, raw_time)):
                    raise ValueError('旧版接触快照的物理步号或时间无法核实。')
                step, time = raw_step, raw_time
            fields = sample.get('field_ids', rep.get('field_ids'))
            if fields is not None and 'field_ids' in rep:
                fields = [key for key in fields if key in rep['field_ids']]
            yield ds_id, sample, ref, step, time, fields


def _matches_selection(selection, sample, fields):
    requested_id = selection.get('selected_sample_id')
    coords = selection.get('selected_coordinates')
    if requested_id is not None:
        if sample['id'] != requested_id:
            return False
        if coords is not None and coords != sample.get('coordinates'):
            raise ValueError('所选样本与目标坐标不一致。')
    elif not coords or coords != sample.get('coordinates'):
        return False
    if selection.get('field_id') and selection['field_id'] not in (fields or []):
        raise ValueError('所选场在当前样本中不存在，未替换为其他场。')
    return True


_SNAPSHOT_SPECS = {'solid': ('solid', 'solid_state.npz'), 'water': ('water', 'water_state.npz'),
                   'rigid_surface': ('rigid', 'rigid_state.npz')}


def indexed_display_fields(args, catalog):
    """Keep explicit scalar choices only. The prepared catalog also contains restored and default layers."""
    primary = catalog['dataset']['id']
    patches = {p['dataset_id']: p for p in args.get('layers', [])}
    fields = []
    for layer in catalog.get('layers') or [dict(catalog=catalog)]:
        child = layer['catalog']
        dataset = child['dataset']
        key = dataset['id']
        patch = patches.get(key, {})
        requested = patch.get('field_id')
        if key == primary and args.get('field_id'):
            requested = args['field_id']
        if (not requested or key not in _SNAPSHOT_SPECS or patch.get('coloring') == 'solid'
                or patch.get('visible') is False):
            continue
        if requested != child['selected_field_id']:
            raise ValueError('显式字段与所选图层不一致。')
        # Position and topology are geometry. Only transfer quantities with
        # actual scalar columns in the independent snapshot reader.
        if requested in ('velocity', 'displacement'):
            width = 3
        elif requested in ('stress', 'strain', 'plastic_strain'):
            width = 6
        elif requested in ('mass', 'pressure', 'volume', 'equiv_plastic_strain', 'stress_zz',
                           'body_id', 'region_id', 'material_id', 'body_index'):
            width = 1
        elif key == 'rigid_surface' and requested == 'contact_normal_traction_pa':
            width = 1
        elif key == 'rigid_surface' and requested in (
                'contact_normal_force', 'contact_tangent_force', 'contact_tangent_traction_pa'):
            width = 3
        else:
            continue
        component = child['component']
        if component != 'magnitude' and (type(component) is not int or not 0 <= component < width):
            raise ValueError('所选分量不在当前字段的可显示范围内。')
        if width == 6 and component == 'magnitude':
            continue  # A derived tensor invariant is not a vector magnitude.
        if not any(f['id'] == requested and f.get('association', {}).get('spatial') for f in dataset['fields']):
            raise ValueError('所选字段不是空间场。')
        fields.append(dict(datasetId=key, phase=_SNAPSHOT_SPECS[key][0], sampleId=child['selected_sample_id'],
                           fieldId=requested, component=component))
    return fields


def _snapshot_frames(client, manifest, cache_run, selection=None, *, legacy_contact=False):
    """Join phases by physical step and corroborated time, independent of dataset ordering."""
    specs = _SNAPSHOT_SPECS
    samples = list(_snapshot_samples(client, manifest, specs, legacy_contact_cache=cache_run if legacy_contact else None))
    anchors = {}
    times = {}
    for _, _, _, step, time, _ in samples:
        if step is not None and time is not None:
            anchors.setdefault(time, set()).add(step)
            times[step] = time

    # A checkpoint can be the only step witness at a sparse time. Resolve those
    # witnesses before joining any phases, regardless of dataset enumeration.
    unresolved = {t for _, _, _, s, t, _ in samples if s is None and len(anchors.get(t, ())) != 1}
    for i, (ds_id, sample, ref, step, time, fields) in enumerate(samples):
        if (step is None and time in unresolved) or (time is None and step not in times):
            saved_step, saved_time = _unlocated_clock(client, ref, cache_run)
            if ((time is not None and saved_time is not None and time != saved_time)
                    or (step is not None and saved_step is not None and step != saved_step)):
                raise ValueError('快照物理步号或时间与样本索引不一致。')
            step = saved_step if step is None else step
            time = saved_time if time is None else time
            if step is not None and time is not None:
                anchors.setdefault(time, set()).add(step)
                times[step] = time
            samples[i] = ds_id, sample, ref, step, time, fields

    frames = {}
    selected = []
    for ds_id, sample, ref, step, time, fields in samples:
        if step is None:
            matches = anchors.get(time, set())
            if len(matches) != 1:
                raise ValueError('无法核实样本的物理步号，未按序号合并。')
            step = next(iter(matches))
        if time is None:
            time = times.get(step)
        phase, filename = specs[ds_id]
        entry = frames.setdefault(step, dict(step=step, time=time, phases={}, refs={}, phase_fields={}, sample_ids={}))
        if entry['time'] != time:
            raise ValueError('同一物理步的各相时间不一致。')
        if phase in entry['phases']:
            raise ValueError('同一时间步存在多个同相样本，未覆盖已有帧。')
        relative = f'output/snapshots/step-{step:06d}/{filename}'
        entry['phases'][phase] = relative
        entry['refs'][relative] = ref
        entry['sample_ids'][phase] = sample['id']
        if fields is not None:
            entry['phase_fields'][phase] = fields
        if selection and ds_id == selection.get('dataset_id') and _matches_selection(selection, sample, fields):
            selected.append(step)

    # Grid samples can point to either a phase's dynamic topology or a static
    # asset shared across times. They never contribute a second particle frame.
    if selection and selection.get('dataset_id') == 'octree_topology':
        static = [a for a in manifest.get('artifacts', []) if a.get('role') == 'static-topology']
        for _, sample, ref, step, time, fields in _snapshot_samples(client, manifest, {'octree_topology'}):
            if not _matches_selection(selection, sample, fields):
                continue
            for key, entry in frames.items():
                if (time is None or entry['time'] == time) and (step is None or step == key):
                    if any(a['artifact_id'] == ref['artifact_id'] and a['sha256'] == ref['sha256']
                           for a in [*entry['refs'].values(), *static]):
                        selected.append(key)
    if selection and len(selected) != 1:
        raise ValueError('无法在快照索引中唯一确定所选样本。')
    for field in (selection or {}).get('_indexed_fields', []):
        target = frames[selected[0]]
        phase = field['phase']
        if (target['sample_ids'].get(phase) != field['sampleId']
                or field['fieldId'] not in target['phase_fields'].get(phase, ())):
            raise ValueError('所选图层在该物理时刻没有对应样本或可显示字段。')
    ordered = [frames[k]['time'] for k in sorted(frames) if frames[k]['time'] is not None]
    if any(b < a for a, b in zip(ordered, ordered[1:])):
        raise ValueError('物理步号与样本时间顺序冲突。')
    return frames, selected[0] if selected else None


def _verify_phase_clock(path, info):
    from particraft_cad.result_preview import snapshot_clock
    step, time = snapshot_clock(path)
    if ((step is not None and step != info['step'])
            or (time is not None and info['time'] is not None and time != info['time'])):
        raise ValueError('快照物理步号或时间与样本索引不一致。')


def materialize_unified_dual_phase_series(root: Path, client, job_id: str, manifest: dict, *,
                                          title: str | None = None, target_frame_path: str | None = None,
                                          all_frames: bool = False, selection: dict | None = None) -> dict | None:
    """Materialize /solver/v1 unified snapshots into a cached run dir + results/imported-<uuid>/series.json for IndependentResultPreview."""
    from particraft_cad.result_preview import SNAPSHOT_INDEX_VERSION
    from . import native_geometry

    root_path = Path(root).resolve()
    if target_frame_path is not None and (manifest.get('job_id') != job_id or not manifest.get('revision') or all_frames):
        raise ValueError('补帧需要包含作业与版本的单帧清单。')
    if manifest.get('job_id', job_id) != job_id:
        raise ValueError('结果作业身份与请求不一致。')
    revision = str(manifest.get('revision') or 'latest')
    cache_run = _resolve_cache_run_dir(root_path, job_id, revision, indexed=True)
    out_dir = cache_run / 'output'
    snap_root = out_dir / 'snapshots'
    native_geometry.fs_path(out_dir).mkdir(parents=True, exist_ok=True)
    native_geometry.fs_path(snap_root).mkdir(parents=True, exist_ok=True)

    shared = {}
    artifacts = manifest.get('artifacts', [])
    for art in artifacts:
        if not isinstance(art, dict):
            continue
        role = art.get('role')
        disp = str(art.get('display_name') or '').replace('\\', '/')
        if role == 'static-topology' or disp.endswith('static_topology.npz'):
            shared['output/static_topology.npz'] = art
        elif all_frames:
            for role_name, name in (('contact-summary', 'rigid_contact_summary.csv'),
                                    ('contact-face-summary', 'rigid_face_group_forces.csv'), ('history', 'history.csv')):
                if role == role_name or disp.endswith(name):
                    shared['output/' + name] = art

    frames_by_step, selected_step = _snapshot_frames(client, manifest, cache_run, selection)
    if not frames_by_step:
        return None
    seen_phases = {phase for info in frames_by_step.values() for phase in info['phases']}
    folder_name = _series_folder(job_id, revision)
    import_dir = root_path / 'results' / folder_name
    frames_dir = import_dir / 'frames'
    frames_dir.mkdir(parents=True, exist_ok=True)

    summary_domain = (
        manifest.get('summary', {}).get('computational_domain')
        if isinstance(manifest.get('summary'), dict)
        else None
    )
    series_path = import_dir / 'series.json'
    series_frames = []
    fetched = {}
    ready = 0
    def target_index():
        descriptor, active = _target_frame_index(root_path, target_frame_path, job_id, revision)
        if active.get('source_run_dir') != str(cache_run.resolve()):
            raise ValueError('目标帧缓存目录与作业版本不一致。')
        return descriptor, active

    for pos, step_num in enumerate(sorted(frames_by_step)):
        info = frames_by_step[step_num]
        rel_frame = f'frames/{pos:06d}.json'
        full_path = f'results/{folder_name}/{rel_frame}'
        if target_frame_path is not None and target_frame_path != full_path:
            continue
        frame_doc = {
            'job_id': job_id, 'manifest_revision': revision,
            'schema': 'particraft.unified-dual-phase-frame/1',
            'snapshot_index_version': SNAPSHOT_INDEX_VERSION,
            'sample_ids': info['sample_ids'],
            'phase_fields': info['phase_fields'],
            'step': info['step'],
            'phases': info['phases'],
        }
        if info['time'] is not None:
            frame_doc['time'] = info['time']
        if isinstance(summary_domain, dict):
            frame_doc['computational_domain'] = summary_domain
        path = import_dir / rel_frame
        if target_frame_path is not None:
            existing, active = target_index()
            if any(existing.get(key) != frame_doc.get(key) for key in ('phases', 'step', 'time', 'sample_ids', 'phase_fields')):
                raise ValueError('目标帧描述与清单不一致。')
        else:
            existing = native_geometry.read_json(path) if path.is_file() else {}
        stamps = {}
        if (existing.get('job_id') == job_id and existing.get('manifest_revision') == revision
                and all(existing.get(key) == frame_doc.get(key) for key in
                        ('snapshot_index_version', 'phases', 'step', 'time', 'sample_ids', 'phase_fields'))):
            stamps = existing.get('snapshot_stamps') or {}
        assets = {**shared, **info['refs']}
        available = all(_ready_snapshot(cache_run, rel, ref, stamps) for rel, ref in assets.items())
        if available or all_frames or target_frame_path is not None or pos == 0 or step_num == selected_step:
            verified = {}
            for rel, ref in assets.items():
                if rel not in fetched:
                    dest = cache_run / rel
                    if not _ready_snapshot(cache_run, rel, ref, stamps):
                        _fetch_snapshot(client, ref, dest)
                        if rel in info['refs']:
                            _verify_phase_clock(dest, info)
                    fetched[rel] = dict(sha256=ref['sha256'], stat=_snapshot_stamp(native_geometry.fs_path(dest)))
                verified[rel] = fetched[rel]
            frame_doc['snapshot_stamps'] = verified
            ready += 1
        else:
            frame_doc['snapshot_stamps'] = {rel: fetched[rel] for rel in shared}
        if target_frame_path is not None:
            # Downloads run outside the locks. Re-check both documents before
            # publishing, then verify the actual on-disk receipt for the retry.
            with native_geometry._ng_path_lock(series_path), native_geometry._ng_path_lock(path):
                current, index = target_index()
                if index != active or current not in (existing, frame_doc):
                    raise ValueError('补帧期间索引或描述已变更。')
                if current != frame_doc:
                    native_geometry.atomic_json(path, frame_doc)
                published, index = target_index()
                if published != frame_doc or index != active:
                    raise ValueError('补帧回执与当前索引不一致。')
                return dict(series_dir=f'results/{folder_name}', series_path=str(series_path),
                            job_id=index['job_id'], manifest_revision=index['manifest_revision'],
                            frame_path=full_path, materialization='on_demand')
        if frame_doc != existing:
            native_geometry.atomic_json(path, frame_doc)

        label = f"step-{info['step']:06d}" + (f" ({info['time']:.4f} s)" if info['time'] is not None else '')
        item = {
            'name': label,
            'path': f'results/{folder_name}/{rel_frame}',
            'step': info['step'],
        }
        if info['time'] is not None:
            item['time'] = info['time']
            item['time_unit'] = 's'
        series_frames.append(item)

    if target_frame_path is not None:
        raise ValueError('请求的帧与权威索引不一致。')
    # Remove stale extra frame files if re-materialized with fewer frames
    for extra in frames_dir.glob('*.json'):
        if extra.stem.isdigit() and int(extra.stem) >= len(series_frames):
            extra.unlink(missing_ok=True)

    series_doc = {
        'kind': 'unified-dual-phase',
        'snapshot_index_version': SNAPSHOT_INDEX_VERSION,
        'materialization': 'complete' if ready == len(series_frames) else 'on_demand',
        'frame_count': len(series_frames),
        'ready_frame_count': ready,
        'manifest_complete': manifest.get('complete'),
        'title': str(title or job_id),
        'job_id': job_id,
        'manifest_revision': revision,
        'source_run_dir': str(cache_run.resolve()),
        'frames': series_frames,
    }
    if selected_step is not None:
        series_doc['selected_frame_path'] = next(item['path'] for item in series_frames if item['step'] == selected_step)
    elif series_path.is_file():
        previous = native_geometry.read_json(series_path)
        if (previous.get('snapshot_index_version') == SNAPSHOT_INDEX_VERSION
                and previous.get('job_id') == job_id and previous.get('manifest_revision') == revision
                and previous.get('frames') == series_frames
                and any(item['path'] == previous.get('selected_frame_path') for item in series_frames)):
            series_doc['selected_frame_path'] = previous['selected_frame_path']
    guard = getattr(client, 'view_guard', None)
    if guard is not None and selection:
        guard()
    native_geometry.atomic_json(series_path, series_doc)
    try:
        os.utime(series_path, None)
    except OSError:
        pass
    return {
        'series_dir': f'results/{folder_name}',
        'series_path': str(series_path),
        'source_run_dir': str(cache_run.resolve()),
        'frame_count': len(series_frames),
        'phases': sorted(seen_phases),
        'job_id': job_id,
        'manifest_revision': revision,
        'ready_frame_count': ready,
        'materialization': series_doc['materialization'],
        'manifest_complete': series_doc['manifest_complete'],
        'selected_frame_path': series_doc.get('selected_frame_path'),
    }


def ensure_workspace_job_results(root: Path, *, target_job_id: str | None = None,
                                 target_manifest_revision: str | None = None,
                                 target_frame_path: str | None = None, all_frames: bool = False) -> dict | None:
    """Ensure a workspace's bound/completed solver job has a materialized results/imported-*/series.json."""
    from particraft_cad.result_preview import SNAPSHOT_INDEX_VERSION
    from . import integration_tools, native_geometry

    root_path = Path(root).resolve()
    if target_frame_path is not None and (not target_job_id or not target_manifest_revision or all_frames):
        raise ValueError('按帧读取需要明确作业、版本和单帧路径。')
    if target_frame_path is not None:
        _target_frame_index(root_path, target_frame_path, target_job_id, target_manifest_revision)
    state = integration_tools._load(root_path)
    studio_state_file = root_path / '.mpm-studio' / 'state.json'
    studio_job_id = None
    if studio_state_file.is_file():
        studio_doc = native_geometry.read_json(studio_state_file)
        if isinstance(studio_doc, dict) and isinstance(studio_doc.get('job_id'), str) and studio_doc['job_id']:
            studio_job_id = studio_doc['job_id']

    candidate_ids: list[str] = []
    for cand in (target_job_id, studio_job_id, state.get('job_id')):
        if isinstance(cand, str) and cand and cand not in candidate_ids:
            candidate_ids.append(cand)
    jobs_map = state.get('jobs') if isinstance(state.get('jobs'), dict) else {}
    for jid in reversed(list(jobs_map.keys())):
        if isinstance(jid, str) and jid and jid not in candidate_ids:
            candidate_ids.append(jid)
    if not candidate_ids:
        return None

    for jid in ([target_job_id] if target_job_id else candidate_ids):
        try:
            context = {'job_id': jid}
            if target_manifest_revision:
                context['manifest_revision'] = target_manifest_revision
            client, _, resolved_jid, _ = integration_tools._result_context(root_path, context)
            if resolved_jid != jid:
                raise ValueError('结果引用与请求作业不一致。')
            manifest = client.results(resolved_jid, revision=target_manifest_revision) if target_manifest_revision else client.results(resolved_jid)
            if target_manifest_revision and manifest.get('revision') != target_manifest_revision:
                raise ValueError('结果清单版本已变化，未替换目标帧。')
            if manifest.get('job_id', resolved_jid) != resolved_jid:
                raise ValueError('结果清单与请求作业不一致。')
        except Exception:
            if target_job_id:
                raise
            continue
        if not isinstance(manifest, dict) or not manifest.get('datasets'):
            continue
        revision = str(manifest.get('revision') or 'latest')
        folder_name = _series_folder(resolved_jid, revision)
        series_path = root_path / 'results' / folder_name / 'series.json'
        if target_frame_path is None and not all_frames and native_geometry.fs_path(series_path).is_file():
            existing = native_geometry.read_json(series_path)
            src_run = existing.get('source_run_dir') if isinstance(existing, dict) else None
            if (isinstance(existing, dict) and existing.get('frames')
                    and existing.get('snapshot_index_version') == SNAPSHOT_INDEX_VERSION
                    and existing.get('job_id') == resolved_jid and existing.get('manifest_revision') == revision
                    and src_run == str(_resolve_cache_run_dir(root_path, resolved_jid, revision, indexed=True).resolve())
                    and native_geometry.fs_path(src_run).is_dir()
                    and existing.get('ready_frame_count', 0) >= 1):
                return {
                    'job_id': resolved_jid,
                    'manifest_revision': revision,
                    'series_dir': f'results/{folder_name}',
                    'series_path': str(series_path),
                    'materialized': False,
                    'materialization': existing.get('materialization'),
                    'ready_frame_count': existing['ready_frame_count'],
                }
        job_title = ((jobs_map.get(resolved_jid) or {}).get('title') if isinstance(jobs_map.get(resolved_jid), dict) else None) or resolved_jid
        dual = materialize_unified_dual_phase_series(
            root_path, client, resolved_jid, manifest, title=job_title,
            target_frame_path=target_frame_path, all_frames=all_frames)
        if dual is not None:
            return {
                'job_id': resolved_jid,
                'manifest_revision': revision,
                **dual,
                'materialized': True,
            }
    return None


def capture_dual_phase_result_png(root: Path, *, presentation: str = 'diagnostic', filename: str | None = None) -> dict | None:
    """Render the active unified-dual-phase MPB1 frame to PNG for capture_view(kind='result') in independent mode."""
    import io
    import numpy as np
    from particraft_cad.result_preview import SNAPSHOT_INDEX_VERSION
    from . import image_delivery, native_geometry

    root_path = Path(root).resolve()
    results_dir = root_path / 'results'
    if not results_dir.is_dir():
        return None
    candidates = sorted(
        results_dir.glob('imported-*/series.json'),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    saved = native_geometry.read_json(native_geometry.provider_paths(root_path, 'native') / 'result-view.json')
    catalog_path = Path(saved.get('catalog_path') or '').resolve()
    active = {}
    if catalog_path.is_relative_to((root_path / '.particraft/results').resolve()) and catalog_path.is_file():
        active = native_geometry.read_json(catalog_path)
    series_doc = None
    for cand in candidates:
        try:
            doc = json.loads(cand.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if isinstance(doc, dict) and doc.get('kind') == 'unified-dual-phase' and doc.get('frames'):
            if doc.get('job_id') and doc.get('snapshot_index_version') != SNAPSHOT_INDEX_VERSION:
                continue
            if active and (active.get('job_id') != doc.get('job_id')
                           or active.get('manifest_revision') != doc.get('manifest_revision')):
                continue
            series_doc = doc
            break
    if series_doc is None:
        return None

    frames = series_doc['frames']
    selected_path = series_doc.get('selected_frame_path')
    frame_idx = next((i for i, item in enumerate(frames) if item['path'] == selected_path), len(frames) - 1)
    preferred_field = active.get('selected_field_id')
    if active and not selected_path:
        sample = next((row for row in active.get('samples', []) if row.get('id') == active.get('selected_sample_id')), {})
        t_coord = sample.get('coordinates', {}).get('time')
        if isinstance(t_coord, (int, float)):
            match = next((i for i, item in enumerate(frames) if item.get('time') == t_coord), None)
            if match is None:
                raise ValueError('当前显示时刻与结果索引不一致。')
            frame_idx = match

    rel_frame = frames[frame_idx]['path']
    from particraft_cad.result_preview import load_result_frame_binary

    from particraft_cad.errors import CadError
    selected = str(preferred_field or '').split('.')[-1]
    if selected in ('velocity', 'displacement'):
        selected += '_' + str(active.get('component') or 'magnitude')
    phase = (active.get('dataset') or {}).get('id')
    if series_doc.get('job_id'):
        fields = {}
        if phase in ('solid', 'water') and selected:
            fields[phase] = selected
    else:
        fields = {'solid': selected or 'stress_zz', 'water': selected or 'pressure'}
    identity = {key: series_doc[key] for key in ('job_id', 'manifest_revision') if key in series_doc}
    try:
        header, payload = load_result_frame_binary(root_path, rel_frame, phase_fields=fields, **identity)
    except CadError as error:
        if error.code != 'frame_not_materialized':
            raise
        ensure_workspace_job_results(root_path, target_job_id=series_doc['job_id'],
                                     target_manifest_revision=series_doc['manifest_revision'], target_frame_path=rel_frame)
        header, payload = load_result_frame_binary(root_path, rel_frame, phase_fields=fields, **identity)
    phases = header.get('phases') or {}
    if not phases:
        return None

    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from mpl_toolkits.mplot3d.art3d import Poly3DCollection

    plt.rcParams['font.sans-serif'] = ['Microsoft YaHei', 'SimHei', 'DejaVu Sans']
    plt.rcParams['axes.unicode_minus'] = False

    fig = plt.figure(figsize=(10.0, 7.2), dpi=120)
    ax = fig.add_subplot(111, projection='3d')
    bounds_min = np.array([np.inf, np.inf, np.inf], dtype=np.float64)
    bounds_max = np.array([-np.inf, -np.inf, -np.inf], dtype=np.float64)
    cbar_mappable = None
    cbar_label = ''

    rng = np.random.default_rng(42)

    for p_key, cmap_name, fallback_fields in (
        ('solid', 'viridis', ('stress_zz', 'pressure', 'displacement_magnitude', 'velocity_magnitude')),
        ('water', 'coolwarm', ('pressure', 'velocity_magnitude', 'displacement_magnitude')),
    ):
        p_meta = phases.get(p_key)
        if not p_meta:
            continue
        views = p_meta.get('binary_views') or {}
        pos_view = views.get('positions')
        if not pos_view or pos_view[1] < 3:
            continue
        pts = np.frombuffer(payload, dtype='<f4', count=int(pos_view[1]), offset=int(pos_view[0])).reshape(-1, 3)
        if pts.shape[0] == 0:
            continue
        bounds_min = np.minimum(bounds_min, pts.min(axis=0))
        bounds_max = np.maximum(bounds_max, pts.max(axis=0))

        scalars_map = views.get('scalars') or {}
        chosen_f = None
        if preferred_field and preferred_field in scalars_map:
            chosen_f = preferred_field
        else:
            for cand_f in fallback_fields:
                if cand_f in scalars_map:
                    chosen_f = cand_f
                    break
            if chosen_f is None and scalars_map:
                chosen_f = next(iter(scalars_map))

        vals = None
        f_label = p_meta.get('label', p_key)
        if chosen_f and chosen_f in scalars_map:
            sv = scalars_map[chosen_f]
            vals = np.frombuffer(payload, dtype='<f4', count=int(sv[1]), offset=int(sv[0]))
            f_info = next((f for f in (p_meta.get('fields') or []) if f.get('key') == chosen_f), {})
            unit_s = f" ({f_info.get('unit')})" if f_info.get('unit') else ''
            f_label = f"{p_meta.get('label', p_key)} {f_info.get('label') or chosen_f}{unit_s}"

        max_pts = 18000
        if pts.shape[0] > max_pts:
            idx = rng.choice(pts.shape[0], size=max_pts, replace=False)
            pts = pts[idx]
            if vals is not None and vals.shape[0] > max_pts:
                vals = vals[idx]

        alpha_v = 0.78 if p_key == 'solid' else 0.52
        pt_size = 3.5 if pts.shape[0] < 6000 else 1.8
        if vals is not None and vals.shape[0] == pts.shape[0]:
            sc = ax.scatter(pts[:, 0], pts[:, 1], pts[:, 2], c=vals, cmap=cmap_name, s=pt_size, alpha=alpha_v, linewidths=0)
            if cbar_mappable is None:
                cbar_mappable = sc
                cbar_label = f_label
        else:
            color = '#b45309' if p_key == 'solid' else '#0284c7'
            ax.scatter(pts[:, 0], pts[:, 1], pts[:, 2], c=color, s=pt_size, alpha=alpha_v, linewidths=0, label=p_meta.get('label', p_key))

    r_meta = phases.get('rigid')
    if r_meta:
        views = r_meta.get('binary_views') or {}
        pos_view = views.get('positions')
        tri_view = views.get('triangles')
        if pos_view and pos_view[1] >= 9 and tri_view and tri_view[1] >= 3:
            verts = np.frombuffer(payload, dtype='<f4', count=int(pos_view[1]), offset=int(pos_view[0])).reshape(-1, 3)
            tris = np.frombuffer(payload, dtype='<u4', count=int(tri_view[1]), offset=int(tri_view[0])).reshape(-1, 3)
            bounds_min = np.minimum(bounds_min, verts.min(axis=0))
            bounds_max = np.maximum(bounds_max, verts.max(axis=0))
            valid_mask = np.all(tris < verts.shape[0], axis=1)
            tris = tris[valid_mask]
            if tris.shape[0] > 12000:
                tris = tris[:: max(1, tris.shape[0] // 12000)]
            poly = Poly3DCollection(
                verts[tris],
                facecolor='#cbd5e1',
                edgecolor='#334155',
                linewidths=0.35,
                alpha=0.88,
            )
            ax.add_collection3d(poly)

    if np.all(np.isfinite(bounds_min)) and np.all(np.isfinite(bounds_max)):
        span = np.maximum(bounds_max - bounds_min, 1e-3)
        center = 0.5 * (bounds_min + bounds_max)
        half = 0.55 * float(np.max(span))
        ax.set_xlim(center[0] - half, center[0] + half)
        ax.set_ylim(center[1] - half, center[1] + half)
        ax.set_zlim(center[2] - half, center[2] + half)
        try:
            ax.set_box_aspect((span[0], span[1], span[2]))
        except Exception:
            pass

    t_val = header.get('time')
    step_val = header.get('step', frame_idx)
    t_str = f"t = {float(t_val):.4f} s (step {step_val})" if isinstance(t_val, (int, float)) else f"step {step_val}"
    ax.set_title(f"{series_doc.get('title') or series_doc.get('job_id')} — {t_str}", fontsize=11, pad=10)
    ax.set_xlabel('X (m)')
    ax.set_ylabel('Y (m)')
    ax.set_zlabel('Z (m)')
    ax.view_init(elev=24, azim=-52)
    if cbar_mappable is not None:
        cb = fig.colorbar(cbar_mappable, ax=ax, shrink=0.68, pad=0.06)
        cb.set_label(cbar_label, fontsize=9)

    buf = io.BytesIO()
    fig.tight_layout()
    fig.savefig(buf, format='png', dpi=120)
    plt.close(fig)
    png_bytes = buf.getvalue()

    details = {
        'kind': 'result',
        'presenter': 'precision_cad_dual_phase',
        'width': 1200,
        'height': 864,
        'view': {
            'kind': 'result',
            'jobId': str(series_doc.get('job_id') or ''),
            'frame': str(frame_idx),
            'phases': sorted(phases.keys()),
        },
    }
    return {
        'ok': True,
        'summary': '已截取当前独立三维结果视口云图，图片已附加给视觉模型。',
        'vision_context': details,
        **image_delivery.capture_result(
            root_path,
            png_bytes,
            purpose=image_delivery.presentation(presentation),
            filename=filename,
            result_view=True,
            mime='image/png',
        ),
    }


def _materialize_http_contact_source(root: Path, arguments: dict) -> str | None:
    """Resolve a /solver/v1 job manifest into a cached local output directory for contact_analysis."""
    root_path = Path(root).resolve()
    source_path = arguments.get('source_path')
    if source_path:
        candidate = Path(str(source_path))
        target = (root_path / candidate).resolve() if not candidate.is_absolute() else candidate.resolve()
        if target.is_dir() and (
            (target / 'output').is_dir()
            or (target / 'snapshots').is_dir()
            or (target / 'rigid_contact_summary.csv').is_file()
        ):
            return None
        if target.is_file() and target.name == 'result.json':
            return None
        if not (target.is_file() and target.name.startswith('result-manifest') and target.suffix == '.json'):
            return None
        manifest_arg = {'manifest_path': str(target)}
    else:
        from . import integration_tools
        state = integration_tools._load(root_path)
        if not state.get('job_id'):
            return None
        manifest_arg = {'job_id': state['job_id']}

    from . import integration_tools
    try:
        client, _, job_id, _ = integration_tools._result_context(root_path, manifest_arg)
        manifest = client.results(job_id)
    except Exception:
        return None
    if manifest.get('job_id', job_id) != job_id:
        raise ValueError('接触分析清单与请求作业不一致。')

    revision = str(manifest.get('revision') or 'latest')
    cache_run = _resolve_cache_run_dir(root_path, job_id, revision, indexed=True)
    out_dir = cache_run / 'output'
    snap_root = out_dir / 'snapshots'
    from . import native_geometry
    native_geometry.fs_path(out_dir).mkdir(parents=True, exist_ok=True)
    native_geometry.fs_path(snap_root).mkdir(parents=True, exist_ok=True)

    artifacts = manifest.get('artifacts', [])
    materialized_any = False

    for art in artifacts:
        role = art.get('role')
        disp = str(art.get('display_name') or '').replace('\\', '/')
        if role == 'static-topology' or disp.endswith('static_topology.npz'):
            if _fetch_snapshot(client, art, out_dir / 'static_topology.npz'):
                materialized_any = True
        elif role == 'contact-summary' or disp.endswith('rigid_contact_summary.csv'):
            if _fetch_snapshot(client, art, out_dir / 'rigid_contact_summary.csv'):
                materialized_any = True

    frames, _ = _snapshot_frames(client, manifest, cache_run, legacy_contact=True)
    for info in frames.values():
        relative = info['phases'].get('rigid')
        if relative:
            path = _fetch_snapshot(client, info['refs'][relative], cache_run / relative)
            _verify_phase_clock(path, info)
            materialized_any = True

    return cache_run.relative_to(root_path).as_posix() if materialized_any else None


_CAD_WAIT = ContextVar('cad_wait', default=None)
_HEAVY = {'import_model', 'export_model', 'discretize_model', 'mesh_model', 'prepare_solver_assets'}


@contextmanager
def wait_scope(metadata):
    wait = metadata.get('cadWait')
    token = _CAD_WAIT.set(wait)
    try:
        yield
    finally:
        _CAD_WAIT.reset(token)


def _contact_coverage(root, request, result):
    """Distinguish the returned table or grouping from the requested sampling mode."""
    table = result.get('source') == 'rigid_contact_summary_csv'
    local = (result.get('mode') != 'summary_time_series' or result.get('group_by') != 'body'
             or any(request.get(key) is not None for key in ('face_ids', 'part_labels', 'box_m', 'normal_filter')))
    if table:
        import csv
        from tianix_solver_sdk.workspace import contained
        # Multiple bodies can contribute rows at the same physical step.
        with contained(root, result['csv_path']).open(encoding='utf-8-sig', newline='') as stream:
            steps = {row['step'] for row in csv.DictReader(stream) if row.get('step')}
        count = len(steps) if steps else None
    else:
        count = result.get('frame_count', 1 if 'step' in result else None)
    whole = table or not local
    result.update(spatial_scope='rigid_body_total_reaction' if whole else 'face_group_local_contact',
                  sampled_step_count=count, temporal_sampling='every_step' if table else 'snapshots')
    scope = '整刚体总反力' if whole else '局部面组接触力'
    source = '逐步反力表' if table else '快照'
    result['summary'] = f"{scope}，来源为{source}，采样步数 {count if count is not None else '未知'}。"


def invoke(
    root,
    name,
    arguments,
    *,
    defer_particles=False,
    particle_grid=None,
    assembly=None,
    initial_pose=None,
    recenter_to_centroid=False,
    pivot_world_m=None,
):
    if not available():
        raise RuntimeError('当前运行环境没有安装 PartiCraft 精确建模组件。')
    action, schema = _ACTIONS[name]
    missing = sorted(set(schema['required']) - set(arguments))
    unexpected = sorted(set(arguments) - set(schema['properties']))
    if missing or unexpected:
        details = []
        if missing:
            details.append('缺少必填字段：' + ', '.join(missing))
        if unexpected:
            details.append('包含未定义字段：' + ', '.join(unexpected))
        allowed = ', '.join(sorted(schema['properties']))
        raise ValueError(f"精确建模参数与操作契约不一致（{'；'.join(details)}；允许字段：{allowed}）。")
    if action == 'get_document':
        arguments = {**arguments, 'include_mesh': False}
    # Compose-only planning context, never accepted from unvalidated MCP arguments.
    if action == 'prepare_solver_assets':
        if assembly is not None:
            arguments = {**arguments, 'assembly': assembly}
        if initial_pose:
            arguments = {**arguments, 'initial_pose': initial_pose}
        if defer_particles:
            if (arguments.get('allow_analytic') is False and not arguments.get('feature_ids')
                    and arguments.get('spacing_mm') and not assembly):
                from particraft_cad.preprocess import cached_distribution_plan
                plan = cached_distribution_plan(Path(root), arguments)
                if plan:
                    return dict(plan, ok=True)
            arguments = {**arguments, 'defer_particles': True}
        if particle_grid is not None:
            arguments = {**arguments, 'particle_grid': particle_grid}
        if recenter_to_centroid:
            arguments = {**arguments, 'recenter_to_centroid': True}
        if pivot_world_m is not None:
            arguments = {**arguments, 'pivot_world_m': list(pivot_world_m)}
    if 'operation_id' in schema['properties'] and not arguments.get('operation_id'):
        arguments = {**arguments, 'operation_id': str(uuid.uuid4())}
    has_explicit_source_arg = bool(arguments.get('source_path'))
    if action == 'query_contact_forces':
        materialized = _materialize_http_contact_source(Path(root), arguments)
        if materialized is not None:
            arguments = {**arguments, 'source_path': materialized}
    env = {key: os.environ[key] for key in ('SystemRoot', 'TEMP', 'TMP') if key in os.environ}
    if 'CUDA_VISIBLE_DEVICES' in os.environ:
        env['CUDA_VISIBLE_DEVICES'] = os.environ['CUDA_VISIBLE_DEVICES']
    for blas_key in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS'):
        env.setdefault(blas_key, '1')
    prefix_path = Path(sys.prefix).resolve()
    extra_py_paths: list[str] = []
    for mod_name in ('particraft_cad', 'particraft_preprocessing', 'tianix_solver_sdk', 'OCP'):
        spec = find_spec(mod_name)
        origin = getattr(spec, 'origin', None) if spec is not None else None
        if isinstance(origin, str) and origin:
            origin_path = Path(origin).resolve()
            if not origin_path.is_relative_to(prefix_path):
                pkg_root = str(origin_path.parent.parent)
                if pkg_root not in extra_py_paths:
                    extra_py_paths.append(pkg_root)
    if extra_py_paths:
        env['PYTHONPATH'] = os.pathsep.join(extra_py_paths)
        command = [sys.executable, '-s', '-B', '-X', 'utf8', '-m', 'particraft_cad', str(root)]
    else:
        command = [sys.executable, '-I', '-B', '-X', 'utf8', '-m', 'particraft_cad', str(root)]
    timeout = 180 if action in _HEAVY or action == 'query_contact_forces' else 30
    operation = arguments.get('operation_id')
    payload = json.dumps({'action': action, **arguments}, allow_nan=False)
    if action in _HEAVY:
        wait = _CAD_WAIT.get()
        if wait is not None:
            token = uuid.UUID(wait['token']).hex
            lease = Path(tempfile.gettempdir()) / ('particraft-cad-' + token)
            available_lease = lease.is_dir()
            now = time.monotonic()
            timeout = float(wait['deadline']) - now
            if not available_lease or timeout <= 0:
                return {'ok': False, 'code': 'cad_cancelled', 'outcome': 'cancelled',
                        'operation_id': operation, 'reason': 'deadline' if timeout <= 0 else 'lease_lost',
                        'summary': '已取消，本次未启动 CAD 子进程。'}
            env['PARTICRAFT_CAD_LEASE'] = str(lease)
        else:
            now = time.monotonic()
        # Keep the existing cooperative cleanup reserve inside the caller's budget.
        env['PARTICRAFT_CAD_DEADLINE'] = str(now + timeout * 0.98)

    def with_preview_policy(result):
        if action == 'discretize_model':
            result.setdefault('preview_policy', 'on_demand')
            result.setdefault('visible_layers', [])
        return result

    def reconcile(reason, **details):
        from particraft_cad.errors import CadError
        from particraft_cad.preprocess import publication_receipt

        try:
            saved = publication_receipt(Path(root).resolve(), {'action': action, **arguments})
        except (CadError, OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            details['receipt_error'] = getattr(exc, 'code', type(exc).__name__)
            saved = None
        if saved is not None:
            return {**with_preview_policy(saved), 'ok': True, 'outcome': 'committed', 'operation_id': operation, **details}
        return {'ok': False, 'status': 'tool_error', 'code': 'cad_outcome_unknown',
                'operation_id': operation, 'outcome': 'unknown', 'reason': reason, **details,
                'summary': f'CAD {action} 未收到有效结果，提交状态未知，请核对回执。'
                           + (f'恢复同一操作请沿用 operation_id={operation}' if operation else '')}

    try:
        output = subprocess.run(
            command, input=payload,
            capture_output=True, encoding='utf-8', errors='replace',
            timeout=timeout, env=env,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), check=False,
        )
    except subprocess.TimeoutExpired as error:
        if action in _HEAVY:
            return reconcile('timeout')
        raise RuntimeError(f'精确建模进程执行 {action} 超时（{error.timeout}s）。') from error
    except OSError as error:
        from tianix_solver_sdk.error_sanitize import sanitize_public_error_text

        raise RuntimeError(f'无法启动精确建模进程：{sanitize_public_error_text(str(error))}') from error
    from tianix_solver_sdk.error_sanitize import (
        sanitize_public_error_payload,
        sanitize_public_error_text,
    )

    stdout_text = (output.stdout or '').strip()
    raw_stderr = (output.stderr or '').strip()
    stderr_tail = sanitize_public_error_text(raw_stderr[-2000:], max_chars=600) if raw_stderr else ''
    try:
        reply = json.loads(stdout_text) if stdout_text else None
    except json.JSONDecodeError:
        reply = None
    if action in _HEAVY and not (
        isinstance(reply, dict) and (
            (reply.get('ok') is False and isinstance(reply.get('error'), dict)
             and 'code' in reply['error'] and 'message' in reply['error'])
            or (output.returncode == 0 and reply.get('ok') is True and isinstance(reply.get('result'), dict))
        )
    ):
        return reconcile('child_exit', exit_code=int(output.returncode), stderr_tail=stderr_tail)
    if not isinstance(reply, dict):
        rc = int(output.returncode)
        rc_hex = f'0x{rc & 0xFFFFFFFF:08X}'
        fallback_out = sanitize_public_error_text(stdout_text[-600:], max_chars=300) if stdout_text else ''
        diag = stderr_tail or fallback_out or '无标准错误输出'
        raise RuntimeError(
            f'精确建模进程异常退出（exit={rc} / {rc_hex}，action={action}）：{diag}'
        )
    if output.returncode != 0 and reply.get('ok') is not False:
        rc = int(output.returncode)
        rc_hex = f'0x{rc & 0xFFFFFFFF:08X}'
        diag = stderr_tail or '子进程返回非零退出码'
        raise RuntimeError(
            f'精确建模进程非零退出（exit={rc} / {rc_hex}，action={action}）：{diag}'
        )
    if reply.get('ok') is True and output.returncode == 0:
        result = with_preview_policy(reply['result'])
        if defer_particles and result.get('representation') == 'pending_distribution':
            return {'ok': True, **result}
        # Display triangles go to Studio over IPC. The model receives precise
        # measurements and stable geometry identifiers.
        mesh = result.pop('mesh', None)
        if mesh:
            result['face_ids'] = sorted(set(mesh['face_ids']))
        doc = result.get('document') if isinstance(result.get('document'), dict) else {}
        geometry_edit = action in (
            'create_plate', 'create_model', 'append_feature', 'replace_feature',
            'set_parameter', 'move_face', 'replace_model', 'import_step', 'import_model',
        )
        if geometry_edit and doc.get('id') and doc.get('revision'):
            from . import integration_tools
            integration_tools.mark_validation_stale(Path(root), name, document=doc, parameter=arguments.get('name'))
        if (geometry_edit and action not in ('import_step', 'import_model')
                and doc.get('id') and doc.get('revision') and not result.get('export_path')):
            from particraft_cad.errors import CadError
            from particraft_cad.sdk import _auto_export_step

            try:
                result['export_path'] = _auto_export_step(Path(root).resolve(), doc['id'], doc['revision'])
            except CadError as error:
                result['export_error'] = {
                    'code': error.code, 'message': str(error),
                    'operation_id': str(uuid.UUID(arguments['operation_id'])),
                    'document_id': doc['id'], 'revision': doc['revision'],
                }
        if geometry_edit or action in ('discretize_model', 'mesh_model', 'prepare_solver_assets'):
            try:
                from particraft_cad.service import append_live_step

                step_labels = {
                    'create_plate': '创建带孔矩形板模型',
                    'create_model': '创建特征参数化模型',
                    'append_feature': f"添加特征：{(arguments.get('feature') or {}).get('id', '新特征')}",
                    'replace_feature': f"更新特征：{(arguments.get('feature') or {}).get('id', '特征')}",
                    'set_parameter': f"调整参数：{arguments.get('name', '')} = {arguments.get('value', '')}",
                    'move_face': f"偏移面：{arguments.get('face_id', '')} ({arguments.get('distance_mm', '')} mm)",
                    'replace_model': '更新完整特征模型',
                    'import_step': f"导入 STEP 模型：{arguments.get('path', '')}",
                    'import_model': '导入外部三维几何',
                    'discretize_model': '生成粒子离散数据',
                    'mesh_model': '生成四面体网格数据',
                    'prepare_solver_assets': f"准备求解器几何资产 ({arguments.get('role', 'asset')})",
                }
                append_live_step(
                    root,
                    step_labels.get(action, f'执行建模操作：{action}'),
                    status='completed',
                    document_id=doc.get('id'),
                    revision=doc.get('revision'),
                    reset=action in ('create_plate', 'create_model', 'import_step', 'import_model'),
                )
            except Exception:
                pass
        deliverables: list[dict] = []
        root_path = Path(root).resolve()
        for path_key, d_kind in (('export_path', 'geometry'), ('mesh_path', 'geometry'), ('csv_path', 'table')):
            rel_val = result.get(path_key)
            if isinstance(rel_val, str) and rel_val:
                full = (root_path / rel_val).resolve()
                if full.is_file():
                    deliverables.append({
                        'path': full.relative_to(root_path).as_posix(),
                        'name': full.name,
                        'kind': d_kind,
                        'format': full.suffix.lstrip('.').upper(),
                        'size_bytes': full.stat().st_size,
                    })
        if deliverables:
            result['deliverable_files'] = deliverables
        if action == 'capabilities':
            result['feature_fields'] = {
                kind: FEATURE_FIELDS[kind] for kind in result.get('feature_kinds', []) if kind in FEATURE_FIELDS
            }
            result['feature_reference'] = (
                '特征按顺序求值，所有字段直接平铺在特征字典顶层（例如 profile 为字符串，points_mm/width_mm/depth_mm 为同级字段）。'
                '引用已有特征的 id；多部件场景推荐使用 assembly 特征或 particraft_cad.sdk.Scene 显式组织所有实体，未被引用的独立实体也会自动合并保留而不会丢失。标量字段可绑定 {"parameter":"name"}。'
            )
            result['feature_examples'] = {
                'box': {'id': 'water', 'kind': 'box', 'width_mm': 2000, 'depth_mm': 800, 'height_mm': 200, 'origin_mm': [-1000, -400, -200]},
                'sketch_polygon': {'id': 'hull_profile', 'kind': 'sketch', 'plane': 'xy', 'profile': 'polygon', 'points_mm': [[0, 0], [800, 0], [950, 150], [800, 300], [0, 300]]},
                'extrude': {'id': 'hull', 'kind': 'extrude', 'profile': 'hull_profile', 'distance_mm': 180},
                'assembly': {'id': 'scene', 'kind': 'assembly', 'instances': [{'id': 'c1', 'source': 'box1', 'translation_mm': [100, 50, 180]}]},
            }
            result['project_python'] = (
                '多部件装配、阵列或曲面放样场景，推荐直接在 run_project_python 中使用 particraft_cad.sdk 高层 API：'
                'from particraft_cad.sdk import Scene, box, cylinder, cone, sphere, extrude_polygon, loft_sections, fuse, cut；'
                '通过 scene = Scene("场景名称")（后续阶段增量添加用 Scene("场景名称", resume=True)），scene.add("id", shape, label="...", material="...", phase="solid"|"fluid", color="#...", step="阶段说明") 分阶段实时刷新右侧 3D 视图，'
                '重复零件可用 scene.add("inst_i", source="base_id", translation_mm=[dx, dy, dz], color=...) 零拷贝实例化，最后调用 scene.publish("完成装配")（自动保存并导出 STEP 几何文件）。'
                '数值包围盒：bb = shape.Bounds()（mm）支持 bb.xmin/bb.zmax/bb.size/bb.center/bb.bounds_m（米）及 xmin,ymin,zmin,xmax,ymax,zmax = bb 解包。'
                '不同 Scene 标题或 publish_parts(name=...) 会各自保留为独立文档（最新发布为活动文档），同名或同 document_id 原地更新。'
            )
            if result.get('constraint_types'):
                result['constrained_sketch_fields'] = {
                    'points_mm': '{point_id:[u,v]}',
                    'lines': '[{id,start,end,construction?}]',
                    'circles': '[{id,center,radius_mm,construction?}]',
                    'constraints': '[{id,type,...}]',
                }
        if action == 'query_contact_forces':
            _contact_coverage(root_path, arguments, result)
        if action == 'query_contact_forces' and not has_explicit_source_arg:
            try:
                from . import integration_tools

                st_now = integration_tools._load(root_path)
                cur_jid = st_now.get('job_id')
                if isinstance(cur_jid, str) and cur_jid:
                    integration_tools._complete_in_turn_continuation(root_path, st_now, cur_jid)
            except Exception:
                pass
        if (
            result.get('representation') == 'rigid_surface_npz'
            and (
                action == 'import_model'
                or (
                    action == 'prepare_solver_assets'
                    and isinstance(result.get('source'), dict)
                    and result['source'].get('model_type') == 'surface_mesh'
                )
            )
        ):
            from particraft_cad.surface_import import register_surface_asset
            from . import integration_tools

            register_surface_asset(root_path, result, integration_tools.invoke)
        if action in _HEAVY:
            result['outcome'] = 'completed' if result.get('representation') == 'analytic' else 'committed'
            if operation:
                result['operation_id'] = operation
        return {'ok': True, **result}
    if reply.get('ok') is False and isinstance(reply.get('error'), dict):
        failure = {
            'ok': False, 'status': 'tool_error',
            'code': reply['error']['code'],
            'summary': sanitize_public_error_text(str(reply['error']['message'])),
        }
        if failure['code'] == 'cad_cancelled':
            failure.update(outcome='cancelled', operation_id=operation)
        err_details = reply['error'].get('details')
        if isinstance(err_details, dict):
            failure.update(sanitize_public_error_payload(err_details, _in_error_context=True))
        if output.returncode:
            failure['exit_code'] = int(output.returncode)
        return failure
    raise RuntimeError('精确建模进程返回了无法识别的操作状态。')
