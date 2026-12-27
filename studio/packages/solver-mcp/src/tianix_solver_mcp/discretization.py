"""Solver-independent Cartesian preprocessing and native view publication.

Exact CAD classification runs in a task-owned headless worker process, never
on the embedded application's UI thread. The shared numerical package contains
no solver, Studio, Agent, CAD GUI, or task lifecycle dependency.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
from uuid import uuid4

from . import engineering, native_geometry, project_python, source_identity


SCHEMA = 'particraft-discretization/v1'
SNAPSHOT_BINDING = 'particraft-native-snapshot-binding/v1'


def _file_sha256(path: Path) -> str:
    with Path(path).open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def _copy_and_sha256(source: Path, destination: Path) -> str:
    digest = hashlib.sha256()
    with Path(source).open('rb') as src, Path(destination).open('wb') as dst:
        while chunk := src.read(1024 * 1024):
            digest.update(chunk)
            dst.write(chunk)
    return digest.hexdigest()


def _read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def _root_path(root: Path, value: str) -> Path:
    path = Path(value)
    path = (path if path.is_absolute() else root / path).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError('请选择当前对话中的离散产物；共享数据可先按用户授权复制到本对话。')
    return path


def _manifest(root: Path, value: str) -> tuple[Path, dict]:
    path = _root_path(root, value)
    data = _read(path)
    if data.get('schema_version') != SCHEMA or data.get('units') != 'm':
        raise ValueError('不是受支持的正交离散产物；原始数据已保留。')
    if data.get('role') == 'solver_input_preview' or data.get('dataset_role') == 'solver_input_preview':
        from particraft_preprocessing import preview_cache
        preview_cache.check_display(root, path, data)
    return path, data


def _freeze_document(root: Path, args: dict, output: Path) -> dict:
    state = native_geometry.task_result(root)
    if (state.get('task') or {}).get('status') in ('queued', 'running'):
        raise ValueError('当前几何任务尚未结束，请等待并保存最终模型后再离散；未使用旧检查点。')
    documents = (state.get('document') or {}).get('documents') or []
    name = args.get('source_document') or (state.get('document') or {}).get('active_document')
    selected = [item for item in documents if item.get('name') == name]
    if not selected and isinstance(name, str) and name:
        # Resolve only published documents. An exact saved filename/path is an
        # identity alias, not a reason to reopen a document or scan the disk.
        reference = Path(name)
        if reference.suffix.lower() in ('.brep', '.step', '.stp'):
            if reference.name == name:
                selected = [item for item in documents if item.get('path')
                            and os.path.normcase(Path(item['path']).name) == os.path.normcase(name)]
            else:
                expected = (reference if reference.is_absolute() else root / reference).resolve()
                selected = [item for item in documents if item.get('path')
                            and Path(item['path']).resolve() == expected]
    if not selected and args.get('_expected_source_path'):
        expected = Path(args['_expected_source_path']).resolve()
        selected = [item for item in documents if item.get('path') and Path(item['path']).resolve() == expected]
    if len(selected) != 1:
        available = [dict(name=item.get('name'), path=item.get('path'), saved_current=item.get('saved_current'))
                     for item in documents]
        raise ValueError('来源不能唯一匹配当前已发布文档。请使用当前文档名，或唯一的已保存原生几何文件名/路径；'
                         '不要重复打开已加载文件。当前文档：' + json.dumps(available, ensure_ascii=False))
    document = json.loads(json.dumps(selected[0]))
    if (args.get('_expected_source_path') and (not document.get('path')
            or Path(document['path']).resolve() != Path(args['_expected_source_path']).resolve())):
        raise ValueError('原网格与当前文档的保存文件来源不一致，请核对来源；未借用同名文档。')
    if document.get('saved_current') is not True:
        raise ValueError('尚未证明当前原生几何已保存，请保存当前模型后再离散；未使用旧磁盘版本。')
    source = Path(document.get('path') or '')
    if not source.is_file() or source.suffix.lower() not in ('.brep', '.step', '.stp'):
        raise ValueError('当前模型尚未保存为原生文件，请先保存。')
    digest = _file_sha256(source)
    if digest != document.get('sha256'):
        raise ValueError('磁盘模型与当前发布版本不一致，请先核对并保存最新几何；未使用旧文件。')
    names = args.get('source_objects')
    if names is None:
        # Native worker verifies actual solid topology; these metadata flags
        # only identify intended visible source objects without exporting a mesh.
        candidates = [item for item in document.get('features', [])
                      if item.get('visible') and item.get('valid') and item.get('volume', 0) > 0]
        if not candidates:
            candidates = [item for item in document.get('features', [])
                          if item.get('valid') and item.get('volume', 0) > 0]
            parents = {item['name'] for item in candidates}
            candidates = [item for item in candidates if not (set(item.get('parents') or []) & parents)]
            if len(candidates) != 1:
                raise ValueError('原几何目前隐藏，且存在多个候选实体；请明确指定本次离散的实体。')
        parents = {item['name'] for item in candidates}
        names = [item['name'] for item in candidates if not (set(item.get('parents') or []) & parents)]
    if not isinstance(names, list) or not names or any(not isinstance(name, str) for name in names):
        raise ValueError('请选择至少一个真实封闭实体；曲面、点云和包围盒不能替代实体内部。')
    available = {item['name'] for item in document.get('features', [])}
    if len(set(names)) != len(names) or any(name not in available for name in names):
        raise ValueError('实体引用重复或已变化，请读取当前文档后重新选择。')
    def check_sources(current):
        for feature in current.get('features', []):
            if feature['name'] in names and (feature.get('native_error')
                    or 'Invalid' in (feature.get('native_state') or ()) or feature.get('source_native_errors')):
                detail = feature.get('source_native_errors') or feature.get('native_error') or feature['native_state']
                raise ValueError('所选来源含未完成的原生特征更新，未冻结或生成；保留的旧实体不能代表本轮修改：'
                                 + feature['name'] + '：' + str(detail))
    check_sources(document)
    identity = engineering.geometry_sources(root, [dict(document=document['name'], objects=names)],
                                           dict(documents=[document]))[0]
    fingerprints = {item['name']: item['shape_fingerprint'] for item in document.get('features', [])
                    if item['name'] in names and item.get('shape_fingerprint')}
    if len(fingerprints) != len(names):
        raise ValueError('当前发布缺少完整的真实几何身份，请重新读取并保存原生模型。')
    # A publication revision can advance during a harmless read. Prove the
    # actual saved version and selected geometry, rather than the counter.
    latest = native_geometry.task_result(root)
    latest_documents = (latest.get('document') or {}).get('documents') or []
    latest_document = next((item for item in latest_documents
                            if item.get('name') == document['name']), None)
    if (latest.get('task') or {}).get('status') != (state.get('task') or {}).get('status') \
            or (latest.get('task') or {}).get('status') in ('queued', 'running'):
        raise ValueError('冻结期间原生任务状态已变化，请等待当前任务结束；未使用旧检查点。')
    if (latest_document is None or latest_document.get('saved_current') is not True
            or not latest_document.get('path')
            or Path(latest_document['path']).resolve() != source.resolve()
            or latest_document.get('sha256') != digest
            or _file_sha256(source) != digest):
        raise ValueError('冻结期间已保存模型版本已变化，请读取当前版本后再离散。')
    latest_identity = engineering.geometry_sources(root,
        [dict(document=document['name'], objects=names, placement_basis=identity['placement_basis'])], latest.get('document'))[0]
    if latest_identity['identities'] != identity['identities']:
        raise ValueError('冻结期间来源实体或位姿已变化，请读取当前版本后再离散。')
    check_sources(latest_document)
    snapshot = output / ('source' + (source.suffix or '.brep'))
    copied_digest = _copy_and_sha256(source, snapshot)
    if copied_digest != digest:
        raise ValueError('冻结期间已保存模型版本已变化，请读取当前版本后再离散。')
    # Native document serialization can normalize doubles and signed zero. The worker
    # measures the exact saved BRep independently; retain the complete live
    # identity separately so current-model checks do not conflate the two.
    binding = dict(schema=SNAPSHOT_BINDING, saved_current=True,
        document=document['name'], path=str(source.resolve()), objects=sorted(names),
        document_sha256=digest, geometry_identities=identity['identities'],
        geometry_signature=identity.get('signature'), placement_basis=identity['placement_basis'])
    return dict(document=document['name'], document_label=document.get('label'),
                objects=names, path=str(source.resolve()), snapshot_path=str(snapshot), sha256=digest,
                **(dict(shape_fingerprints=fingerprints) if len(fingerprints) == len(names) else {}),
                geometry_signature=identity.get('signature'), geometry_identities=identity.get('identities'),
                native_snapshot_binding=binding, placement_basis=identity['placement_basis'],
                **(dict(document_uid=identity['document_uid']) if identity.get('document_uid') else {}),
                revision=(state.get('document') or {}).get('revision'))


def _launch(root: Path, output: Path, request: dict, args: dict) -> dict:
    request_file = output / 'request.json'
    if request.get('grid_manifest'):
        request['grid_manifest_sha256'] = _file_sha256(Path(request['grid_manifest']))
    native_geometry.atomic_json(request_file, request)
    # This source contains orchestration only. User/model geometry is frozen in
    # the request, not interpolated as Python expressions or shell commands.
    request_sha256 = _file_sha256(request_file)
    source = ('from tianix_solver_mcp.discretization import execute_request\n'
              f'execute_request({str(request_file)!r}, {request_sha256!r})\n')
    result = project_python.run_task(root, dict(source=source, title=request['title'],
                                               desktop_bound=True,
                                               wait_seconds=args.get('wait_seconds', 3)))
    task_id = result['task']['task_id']
    pointer = dict(task_id=task_id, output_directory=str(output), request_path=str(request_file),
                   operation=request['operation'], title=request['title'], request_sha256=request_sha256)
    native_geometry.atomic_json(root / '.particraft/discretization/tasks' / (task_id + '.json'), pointer)
    native_geometry.atomic_json(root / '.particraft/discretization/current.json', pointer)
    return task_result(root, task_id)


def _validate_grid_bounds(bounds) -> None:
    """Reject malformed ranges before freezing CAD or creating a task.

    The worker converts these values with NumPy's float dtype. Validate the
    same shape/finite contract using scalars here, without importing NumPy or
    rewriting accepted input values. Unit-scaled axis checks stay in the worker.
    """
    if bounds is None:
        return
    message = ('bounds 必须为两个三维有限坐标 [[xmin,ymin,zmin],[xmax,ymax,zmax]]，'
               '长度按 units（默认 m）；覆盖整个源实体时可省略 bounds。')
    if (not isinstance(bounds, (list, tuple)) or len(bounds) != 2
            or any(not isinstance(point, (list, tuple)) or len(point) != 3 for point in bounds)):
        raise ValueError(message)
    try:
        finite = all(math.isfinite(float(value)) for point in bounds for value in point)
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError(message) from error
    if not finite:
        raise ValueError(message)


def create_grid(root: Path, args: dict) -> dict:
    _validate_grid_bounds(args.get('bounds'))
    root = root.resolve()
    output = root / 'discretization' / uuid4().hex
    output.mkdir(parents=True)
    try:
        source = _freeze_document(root, args, output)
        request = dict(operation='grid', title=str(args.get('title') or '渐变正交网格'),
                       source=source, output_directory=str(output), identity_proof_root=str(root), units=args.get('units', 'm'),
                       spacing=args.get('spacing'), axes=args.get('axes') or {}, bounds=args.get('bounds'))
        return _launch(root, output, request, args)
    except Exception as error:
        native_geometry.atomic_json(output / 'failure.json', dict(error=str(error), phase='prepare'))
        raise


def fill_particles(root: Path, args: dict) -> dict:
    root = root.resolve()
    manifest_path, grid = _manifest(root, str(args['grid_manifest']))
    source = dict(grid['source'])
    output = root / 'discretization' / uuid4().hex
    output.mkdir(parents=True)
    try:
        frozen_grid = output / 'grid-input'
        frozen_grid.mkdir()
        original_manifest = manifest_path.read_bytes()
        if json.loads(original_manifest) != grid:
            raise ValueError('网格清单正在变化，请读取稳定版本后再生成粒子。')
        frozen = dict(grid, grid=dict(grid['grid'], axes={}))
        axis_hashes = {}
        for axis in ('x', 'y', 'z'):
            original = (manifest_path.parent / grid['grid']['axes'][axis]).resolve()
            if not original.is_relative_to(manifest_path.parent.resolve()):
                raise ValueError('网格轴数组引用超出产物目录，未读取其他文件。')
            filename = f'{axis}_nodes.npy'
            axis_hashes[axis] = _copy_and_sha256(original, frozen_grid / filename)
            frozen['grid']['axes'][axis] = filename
        native_geometry.atomic_json(frozen_grid / 'manifest.json', frozen)
        explicit_target = args.get('source_document') is not None or args.get('source_objects') is not None
        grid_source_output = output / 'grid-source' if explicit_target else output
        grid_source_output.mkdir(exist_ok=True)
        current_grid_source = _freeze_document(root, dict(source_document=source['document'],
                                                         source_objects=source['objects'],
                                                         _expected_source_path=source['path']), grid_source_output)
        # The accepted background grid retains its own geometric identity. It is
        # checked independently from the selected particle target in the worker.
        current_grid_source['shape_fingerprints'] = source.get('shape_fingerprints')
        current_grid_source['expected_frozen_shape_fingerprints'] = source.get('shape_fingerprints')
        if source.get('frozen_geometry_identities'):
            current_grid_source['expected_frozen_geometry_identities'] = source['frozen_geometry_identities']
        if (source.get('native_snapshot_binding') or {}).get('schema') == SNAPSHOT_BINDING:
            current_grid_source['expected_native_source'] = {key: source.get(key) for key in (
                'document', 'path', 'objects', 'sha256', 'shape_fingerprints', 'geometry_signature',
                'geometry_identities', 'frozen_geometry_identities', 'native_snapshot_binding', 'placement_basis',
                'snapshot_path', 'fingerprint_method')}
        if explicit_target:
            target = dict(source_document=args.get('source_document') or current_grid_source['document'])
            if args.get('source_objects') is not None:
                target['source_objects'] = args['source_objects']
            current_source = _freeze_document(root, target, output)
        else:
            current_source = current_grid_source
        reference = None
        if not source.get('shape_fingerprints'):
            snapshot = Path(source['snapshot_path'])
            reference = output / ('reference-source' + (snapshot.suffix or '.brep'))
            if _copy_and_sha256(snapshot, reference) != source['sha256']:
                raise ValueError('缺少几何签名，且原始冻结文件已变化；无法证明网格来源，未生成粒子。')
        current_source['grid_source'] = dict(path=str(manifest_path),
                                            manifest_sha256=hashlib.sha256(original_manifest).hexdigest(),
                                            axes_sha256=axis_hashes)
        request = dict(operation='particles', title=str(args.get('title') or '几何内部粒子'),
                       source=current_source, grid_manifest=str(frozen_grid / 'manifest.json'),
                       grid_geometry_source=current_grid_source if explicit_target else None,
                       target_source_explicit=explicit_target,
                       grid_axes_sha256=axis_hashes, reference_snapshot_path=str(reference) if reference else None,
                       reference_snapshot_sha256=source['sha256'] if reference else None,
                       output_directory=str(output),
                       identity_proof_root=str(root),
                       particles_per_axis=args.get('particles_per_axis', [2, 2, 2]))
        return _launch(root, output, request, args)
    except Exception as error:
        native_geometry.atomic_json(output / 'failure.json', dict(error=str(error), phase='prepare'))
        raise


def _pointer(root: Path, task_id: str | None) -> dict:
    current = native_geometry.read_json(root / '.particraft/discretization/current.json')
    task_id = task_id or current.get('task_id')
    if not isinstance(task_id, str) or not re.fullmatch(r'python-[0-9a-f]{32}', task_id):
        raise ValueError('请提供当前对话的离散任务引用。')
    pointer = native_geometry.read_json(root / '.particraft/discretization/tasks' / (task_id + '.json'))
    if pointer.get('task_id') != task_id:
        raise ValueError('找不到本对话的离散任务；不会查询其他项目或后台任务。')
    return pointer


def _is_english_locale() -> bool:
    raw = os.environ.get('PARTICRAFT_LOCALE') or 'zh-CN'
    return raw.lower().startswith('en')


def _mesh_particle_warnings(manifest):
    if not manifest.get('particles'):
        return []
    def legacy(certificate):
        if not isinstance(certificate, dict):
            return False
        if certificate.get('method') == 'native_closed_triangle_surface':
            return not certificate.get('algorithm_revision')
        return any(legacy(source) for source in (certificate.get('sources') or []) if isinstance(source, dict))
    if not legacy((manifest.get('method') or {}).get('containment_certificate')):
        return []
    english = _is_english_locale()
    return [('Legacy Mesh particles have not been checked by the current classifier; '
             'regenerating them is recommended. Existing data is preserved.') if english else
            '旧版 Mesh 粒子未经新版分类复核，建议重新生成；现有数据保留。']


def _with_mesh_warnings(result, warnings):
    if warnings:
        existing = result.get('warnings') or []
        existing = existing if isinstance(existing, list) else [existing]
        result['warnings'] = existing + [warning for warning in warnings if warning not in existing]
        result['summary'] = result.get('summary', '') + '\n' + '\n'.join(warnings)
    return result


def _brief(path: Path, manifest: dict) -> dict:
    from particraft_preprocessing.units import field_units
    native_mm = (manifest.get('method') or {}).get('native_length_units') == 'mm'
    guidance = ('离散坐标、网格尺寸和粒子尺寸按 m 保存；体积及体积绝对误差为 m³，'
                '相对误差无单位（转百分数需乘 100）。源身份元数据保留原生单位，不能一并视为米制。')
    conversion = None
    if native_mm:
        conversion = dict(from_length='mm', to_length='m', length_factor=.001,
                          area_factor=1.e-6, volume_factor=1.e-9)
        guidance += ('原生几何保持 mm：1 mm = 0.001 m，1 mm² = 10⁻⁶ m²，1 mm³ = 10⁻⁹ m³。'
                     '显示回原生视口仅转换显示坐标，不重复缩放几何或工程数组。')
    warnings = _mesh_particle_warnings(manifest)
    return dict(manifest_path=str(path), units=manifest['units'], source=manifest['source'],
                field_units=field_units(), native_unit_conversion=conversion, unit_guidance=guidance,
                available_layers=[kind for kind in ('grid', 'particles') if manifest.get(kind)],
                grid=manifest.get('grid'), particles=manifest.get('particles'),
                preview=manifest.get('preview'), validation=manifest.get('validation'),
                method=manifest.get('method'),
                **(dict(warnings=warnings) if warnings else {}),
                resource_estimate=manifest.get('resource_estimate'),
                artifact_identity=manifest.get('artifact_identity'), timings=manifest.get('timings'),
                solver_handoff=dict(
                    dataset_role='independent_discretization',
                    array_consumption='not_established_by_discretization_or_analysis_binding',
                    solver_initialization='separate_geometry_and_effective_parameters',
                    current_mpm_route='closed_mesh_deformable_material_domain',
                    required_comparison=['geometry_sha256_and_revision', 'units_and_transform',
                                         'grid_axis_nodes', 'particles_per_axis', 'effective_parameters',
                                         'initial_positions_and_cell_ids'],
                    note='当前 MPM 2.1 profile 没有通用外部粒子数组输入角色。可按实际 profile 交付闭合 mesh 变形体材料域；'
                         '求解器按冻结几何与有效参数重新初始化，须另核对资产 SHA、单位/变换、轴节点及 npp。'
                         '登记离散清单、绑定分析或点数接近均不证明消费了这些数组。'),
                note='网格是轴向渐变的正交背景六面体；曲面边界由内部粒子占据近似，不是贴体六面体网格。完整数据不因显示抽样而减少。')


def _task_reference(task):
    english = _is_english_locale()
    label = 'Task' if english else '任务'
    status = task['status'] if english else {
        'queued': '等待执行', 'running': '进行中', 'completed': '进程已结束',
        'failed': '失败', 'cancelled': '已取消',
    }.get(task['status'], task['status'])
    return f"{label} task_id: {task['task_id']} ({status})"


def _completed_summary(task, data, operation, root=None):
    """Keep actionable version references in the compact model-visible text.

    The full structured receipt remains separate. A request-budget projection
    may retain only this text, so the next operation must not need a shell scan
    to rediscover which immutable dataset was actually produced.
    """
    english = _is_english_locale()
    title = ('Rectilinear grid generated.' if operation == 'grid' else 'Interior particles generated.') if english else (
        '正交网格已生成。' if operation == 'grid' else '真实几何内部粒子已生成。')
    manifest_path = data['manifest_path']
    reference = manifest_path
    if root is not None:
        # Relative references are exact tool arguments bound to this conversation.
        # Keep them before the long absolute spelling so a bounded string preview
        # still carries the complete version, counts and units together.
        reference = Path(manifest_path).relative_to(root).as_posix()
    lines = [title, 'manifest_path: ' + reference, 'task_id: ' + task['task_id']]
    grid, particles, preview = data.get('grid') or {}, data.get('particles') or {}, data.get('preview') or {}
    values = []
    for value, en, zh in ((grid.get('cell_count'), 'cells', '单元'),
                          (grid.get('node_count'), 'nodes', '节点'),
                          (preview.get('grid_total_edge_count'), 'edges', '网格边')):
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            values.append(f'{value} {en if english else zh}')
    if values:
        lines.append(('Grid: ' if english else '网格：') + ', '.join(values))
    values = []
    for key, en, zh in (('count', 'retained particles', '实际内部粒子'),
                        ('candidate_count', 'candidates', '候选粒子')):
        value = particles.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            values.append(f'{value} {en if english else zh}')
    if values:
        lines.append(('Particles: ' if english else '粒子：') + ', '.join(values))
    if data.get('units') == 'm':
        native_units = ('native mm; ' if english else '原生 mm；') if data.get('native_unit_conversion') else ''
        lines.append(('Units: ' + native_units + 'lengths m; volumes/absolute errors m³; relative errors dimensionless.')
            if english else ('单位：' + native_units + '离散长度 m；体积/绝对误差 m³；相对误差无量纲。'))
    lines.extend(data.get('warnings') or [])
    if reference != manifest_path:
        lines.append('absolute_manifest_path: ' + manifest_path)
    validation = data.get('validation') or {}
    for key, en, zh, unit in (
            ('represented_volume', 'Particle volume', '粒子总体积', 'm³'),
            ('volume_absolute_error', 'Absolute volume error', '体积绝对误差', 'm³'),
            ('volume_relative_error', 'Relative volume error', '体积相对误差', 'dimensionless' if english else '无量纲')):
        value = validation.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            lines.append(f'{en if english else zh}: {value:.12g} ({unit})')
    return '\n'.join(lines)


def task_result(root: Path, task_id: str | None = None, wait_seconds: float = 0) -> dict:
    root = root.resolve()
    pointer = _pointer(root, task_id)
    try:
        wait = float(wait_seconds)
    except (TypeError, ValueError) as error:
        raise ValueError('查询等待时间必须是有限秒数。') from error
    if not math.isfinite(wait):
        raise ValueError('查询等待时间必须是有限秒数。')
    deadline = time.monotonic() + min(30., max(0., wait))
    while True:
        result = project_python.task_result(root, pointer['task_id'])
        remaining = deadline - time.monotonic()
        waiting = native_geometry.read_json(Path(pointer['output_directory']) / 'resource-wait.json')
        control = native_geometry.read_json(Path(pointer['output_directory']) / 'resource-resume.json')
        if (waiting.get('state') == 'awaiting_confirmation' and control.get('wait_id') == waiting.get('wait_id')
                and control.get('request_sha256') == waiting.get('request_sha256') and control.get('resume_id')):
            waiting = dict(waiting, state='resume_requested')
        if (result['task']['status'] not in ('queued', 'running') or remaining <= 0
                or waiting.get('state') in ('awaiting_confirmation', 'monitoring', 'checking', 'resume_requested')):
            break
        # Bounded long polling uses no extra task or native GUI operation.
        # Return immediately on completion/failure/cancellation, otherwise the
        # latest real progress when the caller's wait expires.
        time.sleep(min(.25, remaining))
    result['task']['kind'] = 'discretization'
    result['task']['operation'] = pointer['operation']
    output = Path(pointer['output_directory'])
    result['progress'] = native_geometry.read_json(output / 'progress.json')
    result['resource_estimate'] = native_geometry.read_json(output / 'preflight.json')
    if result['task']['status'] in ('queued', 'running') and waiting.get('state') in ('awaiting_confirmation', 'monitoring', 'checking', 'resume_requested'):
        result['resource_wait'] = waiting
        result['needs_resource_confirmation'] = waiting['state'] == 'awaiting_confirmation'
    manifest_file = output / 'manifest.json'
    if result['task']['status'] == 'completed':
        if not manifest_file.is_file():
            result.update(ok=False, summary='任务退出但未生成完整离散产物，请检查日志。')
        else:
            result['discretization'] = _brief(manifest_file, _read(manifest_file))
            result['summary'] = _completed_summary(result['task'], result['discretization'], pointer['operation'], root)
            from .integration_tools import _view_links
            layers = ['grid'] + (['particles'] if result['discretization'].get('particles') else [])
            result['view_links'] = _view_links('task-' + pointer['task_id'], layers)
            result['summary'] += '\n' + ' · '.join(result['view_links'])
            if result['discretization'].get('warnings'):
                result['warnings'] = result['discretization']['warnings']
            engineering.reconcile(root)
    elif result['task']['status'] in ('queued', 'running'):
        if result.get('resource_wait'):
            result['summary'] = (waiting['reason'] + (' 是否监测资源并在足够时继续此任务？未自动重试，原始输入已保留。'
                if result['needs_resource_confirmation'] else ' 资源恢复请求已接受，原生后台已释放，可随时停止；实际进展以任务状态为准。'))
        else:
            result['summary'] = '离散正在后台进行，原生几何界面可继续使用；请查询已有任务，不要重复提交。'
    if not result.get('discretization'):
        reference = _task_reference(result['task'])
        if isinstance(result.get('summary'), str):
            result['summary'] += '\n' + reference
        else:
            result['task_reference'] = reference
    return result


def view_selection(root, args):
    """Verify a view link and resolve its exact native display dataset."""
    from . import integration_tools
    identity, kind = args.get('identity', ''), args.get('layer', '')
    match = re.fullmatch(r'(validation|task)-([a-zA-Z0-9_-]{1,125})', identity)
    if not match or kind not in ('grid', 'particles'):
        raise ValueError('无效的网格或粒子链接。')
    source, key = match.groups()
    if source == 'validation':
        preview = integration_tools._show_input_preview(root, {'validation_id': key}, show=False)
        if not preview.get('ok'):
            raise ValueError(preview.get('error') or '求解输入预览不可用。')
        path, manifest = _manifest(root, preview['manifest_path'])
    else:
        task = task_result(root, key)
        if task.get('task', {}).get('task_id') != key or task['task'].get('status') != 'completed':
            raise ValueError('该离散任务尚未生成可查看的结果。')
        path, manifest = _manifest(root, task['discretization']['manifest_path'])
    if not manifest.get(kind):
        raise ValueError('该输入没有可显示的' + ('粒子。' if kind == 'particles' else '网格。'))
    result = dict(ok=True, manifest_path=str(path), layer=kind)
    if source == 'validation' and preview.get('cad_diagnostics'):
        result['cad_diagnostics'] = preview['cad_diagnostics']
    if source == 'validation' and preview.get('warnings'):
        result['warnings'] = preview['warnings']
    return result


def cancel_task(root: Path, task_id: str | None = None) -> dict:
    pointer = _pointer(root.resolve(), task_id)
    return project_python.cancel_task(root, pointer['task_id'])


def resume_task(root: Path, args: dict) -> dict:
    """An explicit user decision, bound to the original accepted task/version."""
    from .discretization_resources import verify_request, verify_resume_inputs
    accepted_at = time.time()
    root = root.resolve()
    pointer = _pointer(root, args.get('task_id'))
    result = task_result(root, pointer['task_id'])
    waiting = result.get('resource_wait')
    if not waiting or waiting.get('state') != 'awaiting_confirmation':
        raise ValueError('该任务目前没有等待资源恢复确认；请读取当前状态，不要重复生成。')
    monitor = args.get('monitor_when_available')
    if type(monitor) is not bool:
        raise ValueError('请明确选择仅检查并恢复一次，或监测资源足够后继续。')
    request_file = _root_path(root, pointer['request_path'])
    output = _root_path(root, pointer['output_directory'])
    if request_file.parent != output:
        raise ValueError('冻结请求与当前离散任务目录不一致，未恢复。')
    digest = pointer.get('request_sha256')
    if not digest or digest != waiting.get('request_sha256'):
        raise ValueError('任务缺少完整冻结请求身份，不能自动恢复旧版本。')
    verify_request(request_file, digest)
    verify_resume_inputs(root, _read(request_file))
    # Keep the creation identity intact, but include this new acceptance in
    # this user's turn cancellation interval, including a concurrent Stop.
    project_python.mark_resumed(root, pointer['task_id'], accepted_at=accepted_at, resume_wait_id=waiting['wait_id'])
    native_geometry.atomic_json(output / 'resource-resume.json', dict(
        wait_id=waiting['wait_id'], request_sha256=digest, resume_id=uuid4().hex,
        monitor_when_available=monitor, accepted_at=accepted_at))
    result.update(resume_accepted=True, monitor_when_available=monitor, needs_resource_confirmation=False,
        resource_wait=dict(waiting, state='resume_requested'),
        summary='已接受资源监测请求，可随时停止。' if monitor else '已接受一次资源检查及恢复请求。')
    return result


def ensure_source_identities(root: Path, manifest: dict) -> dict | None:
    """Migrate eligible immutable sources on explicit display, never on status.

    New discretizations create these receipts inside their existing worker.
    An older completed dataset only gains separate immutable proof files;
    its manifest, frozen source and complete arrays are not rewritten.
    """
    source = manifest.get('source') or {}
    sources = [source, (source.get('grid_source') or {}).get('geometry_source')]
    pending = {}
    for item in sources:
        if not isinstance(item, dict) or source_identity.read_proof(item) is not None:
            continue
        try:
            identity = source_identity.descriptor(item)
        except (ValueError, TypeError, KeyError):
            continue  # Older incomplete provenance retains its original rules.
        if not Path(identity['source_snapshot_path']).is_relative_to(root.resolve()):
            continue  # Display can read an authorized source, but never writes beside an external original.
        pending[source_identity.digest(identity)] = item
    if not pending:
        return None
    runtime = native_geometry.runtime_root()
    producer = runtime / 'studio/native_source_identity_io.py'
    spec = native_geometry.providers().get('native') or {}
    kernel = Path(spec['headless_command']) if spec.get('headless_command') else (runtime / 'studio/missing-kernel')
    version = dict(protocol=source_identity.PROTOCOL,
                   producer=source_identity.sha(producer) if producer.is_file() else None,
                   kernel=source_identity.sha(kernel) if kernel.is_file() else None)
    key = source_identity.digest(dict(sources=sorted(pending), runtime=version))
    output = root / '.particraft/discretization/identity-tasks' / key
    pointer_path = output / 'task.json'
    pointer = native_geometry.read_json(pointer_path)
    result = project_python.task_result(root, pointer['task_id']) if pointer.get('task_id') else None
    # Reuse an active task. A new explicit display request may retry missing
    # evidence after a failed/interrupted attempt; no permanent failure cap.
    if result is None or (result.get('task') or {}).get('status') not in ('queued', 'running'):
        output.mkdir(parents=True, exist_ok=True)
        request_file = output / 'request.json'
        native_geometry.atomic_json(request_file, dict(operation='identity', sources=list(pending.values()),
            output_directory=str(output), identity_proof_root=str(root), title='核对旧离散的原生保存身份'))
        script = ('from tianix_solver_mcp.discretization import execute_request\n'
                  f'execute_request({str(request_file)!r})\n')
        result = project_python.run_task(root, dict(source=script, title='核对旧离散的原生保存身份', wait_seconds=20))
        native_geometry.atomic_json(pointer_path, dict(task_id=result['task']['task_id']))
    running = (result.get('task') or {}).get('status') in ('queued', 'running')
    verified = all(source_identity.read_proof(item) is not None for item in pending.values()) if not running else False
    return dict(task=result.get('task'), ok=bool(result.get('ok') and (running or verified)),
                pending=running, result=native_geometry.read_json(output / 'identity-proof-result.json'))


def _manifest_phase_availability(manifest: dict) -> tuple[bool, bool]:
    particles_meta = manifest.get('particles') if isinstance(manifest.get('particles'), dict) else {}
    has_any = bool(particles_meta) and int(particles_meta.get('count', 0) or len(particles_meta.get('positions') or '')) > 0
    if not has_any and bool(manifest.get('particles')):
        has_any = True
    solid_cnt = particles_meta.get('solid_particle_count')
    fluid_cnt = particles_meta.get('fluid_particle_count')
    phase_sets = particles_meta.get('phase_sets') if isinstance(particles_meta.get('phase_sets'), list) else []
    phases_dict = manifest.get('phases') if isinstance(manifest.get('phases'), dict) else {}

    has_solid = False
    has_fluid = False
    if isinstance(solid_cnt, int) and solid_cnt > 0:
        has_solid = True
    if isinstance(fluid_cnt, int) and fluid_cnt > 0:
        has_fluid = True
    for entry in phase_sets:
        if isinstance(entry, dict) and int(entry.get('count', 0) or entry.get('true_count', 0) or 0) > 0:
            p_name = entry.get('phase')
            if p_name == 'solid':
                has_solid = True
            elif p_name in ('fluid', 'water'):
                has_fluid = True
    if isinstance(phases_dict.get('solid'), dict):
        has_solid = True
    if isinstance(phases_dict.get('fluid'), dict) or isinstance(phases_dict.get('water'), dict):
        has_fluid = True
    if has_any and not has_solid and not has_fluid:
        has_solid = True
    return has_solid, has_fluid


def show(root: Path, args: dict, layers: dict | None = None) -> dict:
    from . import precision_cad
    root = root.resolve()
    manifest_path, manifest = _manifest(root, str(args['manifest_path']))
    warnings = _mesh_particle_warnings(manifest)
    raw_layers = layers if layers is not None else args.get('layers')
    has_solid, has_fluid = _manifest_phase_availability(manifest)
    if isinstance(raw_layers, dict) and raw_layers:
        eff_layers = dict(raw_layers)
        if 'particles' not in eff_layers and ('solid_particles' in eff_layers or 'fluid_particles' in eff_layers):
            eff_layers.setdefault('solid_particles', False)
            eff_layers.setdefault('fluid_particles', False)
            eff_layers['particles'] = eff_layers['solid_particles'] is True or eff_layers['fluid_particles'] is True
    else:
        if manifest.get('particles'):
            eff_layers = dict(grid=bool(manifest.get('grid')), particles=True)
        else:
            eff_layers = dict(grid=True, particles=False)
    for kind, label in (('grid', '网格'), ('particles', '粒子')):
        if eff_layers.get(kind) is True and not manifest.get(kind):
            raise ValueError(f'当前清单不含{label}；请使用包含所需图层的生成结果清单，未改变当前视图。')
    if precision_cad.available():
        show_grid = eff_layers.get('grid') is True and bool(manifest.get('grid'))
        show_particles = eff_layers.get('particles') is True
        show_solid = show_particles and has_solid and eff_layers.get('solid_particles', True) is True
        show_fluid = show_particles and has_fluid and eff_layers.get('fluid_particles', True) is True

        resolved_manifest = manifest_path.resolve()
        if resolved_manifest.is_relative_to(root):
            manifest_rel = resolved_manifest.relative_to(root).as_posix()
        else:
            manifest_rel = str(manifest_path)
        view_request = dict(
            nonce=uuid4().hex,
            created_at_ms=int(time.time() * 1000),
            manifest_path=manifest_rel,
            show_domain=True,
            show_grid=show_grid,
            show_solid_particles=show_solid,
            show_fluid_particles=show_fluid,
        )
        visible: list[str] = []
        if show_grid:
            visible.append('grid')
        if show_solid or show_fluid:
            visible.append('particles')
        names = dict(grid='网格', particles='粒子')
        label_str = '、'.join(names[k] for k in visible) if visible else '计算域'
        result = _with_mesh_warnings(dict(
            ok=True,
            presenter='precision_cad',
            manifest_path=str(manifest_path),
            visible_layers=visible,
            view_request=view_request,
            discretization=_brief(manifest_path, manifest),
            summary=f'已在右侧独立三维前处理视口显式请求加载并显示{label_str}图层，无需启动外部几何引擎。',
        ), warnings)
        if manifest.get('role') == 'solver_input_preview' and manifest.get('cad_diagnostics'):
            result['cad_diagnostics'] = manifest['cad_diagnostics']
        native_geometry.atomic_json(root / '.particraft' / 'precision-cad' / 'view-request.json', view_request)
        return result
    state = native_geometry.task_result(root)
    if (state.get('task') or {}).get('status') in ('queued', 'running'):
        raise ValueError('原生几何任务仍在执行，请完成后再加载离散显示层。')
    identities = ensure_source_identities(root, manifest)
    if identities and identities['pending']:
        return _with_mesh_warnings(dict(ok=True, task=identities['task'], source_identity=identities,
                    summary='旧离散的冻结来源正在后台核对原生保存身份，原数组未改写；可查询此已有Python任务。',
                    pending=True, manifest_path=str(manifest_path)), warnings)
    engine = native_geometry.start_engine(root)
    base = native_geometry.provider_paths(root, 'native')
    request_id = uuid4().hex
    native_geometry.atomic_json(base / 'commands' / (request_id + '.json'),
                                dict(action='load_discretization', manifest_path=str(manifest_path),
                                     request_id=request_id, layers=eff_layers))
    receipt = base / 'command-results' / (request_id + '.json')
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if receipt.is_file():
            result = _read(receipt)
            result['discretization'] = _brief(manifest_path, manifest)
            if manifest.get('role') == 'solver_input_preview' and manifest.get('cad_diagnostics'):
                result['cad_diagnostics'] = manifest['cad_diagnostics']
            if result.get('ok') and isinstance(result.get('layers'), list):
                actual = [item for item in result['layers'] if isinstance(item, dict)]
                visible = [kind for kind in ('grid', 'particles') if any(
                    item.get('kind') == kind and item.get('active') is True and item.get('visible') is True
                    for item in actual)]
                result['visible_layers'] = visible
                names = dict(grid='网格', particles='粒子')
                result['summary'] = ('当前清单可见图层：' + '、'.join(names[kind] for kind in visible) + '。'
                                     if visible else '当前清单没有已确认可见的网格或粒子图层。')
                if not manifest.get('particles'):
                    result['summary'] += '此清单仅含网格，不含粒子。'
            if identities:
                result['source_identity'] = identities
            return _with_mesh_warnings(result, warnings)
        if not native_geometry.engine_process_alive(engine):
            raise ValueError('原生界面已停止，离散数据仍保留；请先恢复界面。')
        time.sleep(.1)
    return _with_mesh_warnings(dict(ok=False, summary='显示请求仍在原生界面排队，完整数据已保留；请查询当前原生状态，勿重新生成粒子。',
                request_id=request_id, manifest_path=str(manifest_path), pending=True), warnings)


def execute_request(request_file: str, request_sha256: str | None = None):
    from .discretization_resources import ResourceCapacityBlocked, verify_request, wait_for_resources
    request_file = Path(request_file).resolve()
    digest = request_sha256 or _file_sha256(request_file)
    while True:
        verify_request(request_file, digest)
        request = _read(request_file)
        try:
            return _execute_request_once(str(request_file))
        except ResourceCapacityBlocked as blocked:
            if request.get('operation') not in ('grid', 'particles'):
                raise
            wait_for_resources(Path(request['identity_proof_root']), request_file, request, digest, blocked)


def _execute_request_once(request_file: str):
    """Called by the existing supervised Python runner, which owns children."""
    request_file = Path(request_file).resolve()
    request = _read(request_file)
    output = Path(request['output_directory'])
    runtime = native_geometry.runtime_root()
    spec = native_geometry.providers().get('native') or {}
    command_raw = spec.get('headless_command')
    command = Path(command_raw) if command_raw else (runtime / 'studio/missing-headless')
    if not command.is_file():
        raise RuntimeError('内置几何后台尚未准备好，未用近似网格或包围盒替代实体。')
    for folder in ('native-config', 'native-data'):
        (output / folder).mkdir(exist_ok=True)
    worker = runtime / 'studio/native_discretization_worker.py'
    error_file = output / 'error.json'
    if error_file.is_file():
        archive = output / 'resource-attempts'
        archive.mkdir(exist_ok=True)
        error_file.replace(archive / (uuid4().hex + '.json'))
    flags = dict(creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)) if os.name == 'nt' else {}
    # Send the maintained worker through the headless console stdin protocol.
    # ASCII Python literals preserve Unicode paths without ANSI argv decoding.
    filename = ascii(str(worker))
    bootstrap = (f"exec(compile(open({filename}, encoding='utf-8-sig').read(), {filename}, 'exec'), "
                 f"{{'__name__': '__main__', '__file__': {filename}}})\n")
    scratch, child = None, None
    scratch_receipt = output / 'native-scratch.json'
    try:
        # Only transient native files live here; final data and frozen sources
        # remain in output. The synchronous child exits before normal cleanup.
        with tempfile.TemporaryDirectory(prefix='particraft-discrete-', ignore_cleanup_errors=True) as native_temp:
            scratch = dict(schema='particraft-native-scratch/v1', path=native_temp,
                           owner_pid=os.getpid(), request_path=str(request_file),
                           output_directory=str(output), created_at=time.time(), state='active')
            native_geometry.atomic_json(scratch_receipt, scratch)
            env = dict(os.environ, PARTICRAFT_DISCRETIZATION_REQUEST=str(request_file),
                       PARTICRAFT_DISCRETIZATION_RUNTIME=str(runtime),
                       PARTICRAFT_NATIVE_HOME=str(output / 'native-config'),
                       PARTICRAFT_NATIVE_DATA=str(output / 'native-data'), PARTICRAFT_NATIVE_TEMP=native_temp)
            try:
                child = subprocess.run([native_geometry._native_argument(command), '-c'],
                                       input=bootstrap.encode('ascii'), cwd=output, env=env, **flags)
            except BaseException as error:
                scratch['child_error_type'] = type(error).__name__
                raise
            finally:
                scratch.update(state='finishing', child_finished_at=time.time(),
                               child_exit_code=child.returncode if child is not None else None)
                native_geometry.atomic_json(scratch_receipt, scratch)
    finally:
        if scratch is not None:
            # A forced supervisor Job cancellation can kill this interpreter
            # before finally runs. Its last active receipt identifies the
            # retained scratch; never delete history or reap by an unverified PID.
            scratch.update(state='retained' if Path(scratch['path']).exists() else 'cleaned',
                           cleanup_observed_at=time.time())
            native_geometry.atomic_json(scratch_receipt, scratch)
    completed_file = output / ('identity-proof-result.json' if request.get('operation') == 'identity' else 'manifest.json')
    if child.returncode or not completed_file.is_file():
        error = native_geometry.read_json(output / 'error.json')
        blocked = error.get('resource_blocked')
        if (not completed_file.is_file() and isinstance(blocked, dict)
                and blocked.get('estimated_peak_memory_bytes') is not None):
            from .discretization_resources import ResourceCapacityBlocked
            raise ResourceCapacityBlocked(error['error'], blocked)
        raise RuntimeError(error.get('error') or f'后台离散未完成（退出状态 {child.returncode}），请查看完整任务日志。')
    # VTK is loaded in the product Python only, never mixed into an external CAD ABI.
    print(json.dumps(dict(**({'identity_proof_result': str(completed_file)} if request.get('operation') == 'identity'
                           else {'manifest_path': str(completed_file)}), status='completed'), ensure_ascii=False))
