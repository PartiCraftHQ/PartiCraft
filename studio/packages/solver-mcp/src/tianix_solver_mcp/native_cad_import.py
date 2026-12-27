"""A file-oriented CAD import convenience tool over unrestricted native tasks.

The accepted source bytes and operation receipt are independent of stdout and
native function return values. This module does not own engine/process routing.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
from uuid import uuid4

from . import native_geometry
from .native_geometry_summary import NATIVE_SOURCE as MEASUREMENT_SOURCE
from tianix_solver_sdk.workspace import atomic_json


NAME = 'import_native_geometry'
FORMATS = frozenset({'.step', '.stp', '.iges', '.igs', '.brep', '.brp'})

# Ordinary upstream Python; no rewriting or interpretation of caller scripts.
NATIVE_SOURCE = MEASUREMENT_SOURCE + r'''
import hashlib, json, os, time
from pathlib import Path

request = _native_cad_import_request
source = Path(request['snapshot_path'])
receipt_path = Path(request['result_path'])
receipt = dict(operation_id=request['id'], kind='import',
               source_ref=request['source_ref'], snapshot_path=str(source),
               snapshot_scope='primary-file', preserve_assembly=request['preserve_assembly'],
               import_status='not_started', phase='source_verified',
               created_objects=[], updated_objects=[], partial=False)
if request.get('solver_surface_delivery'):
    receipt['solver_surface_delivery'] = request['solver_surface_delivery']
doc = None

def import_io_path(path):
    value = os.path.abspath(os.fspath(path))
    if os.name == 'nt' and not value.startswith('\\\\?\\'):
        value = '\\\\?\\UNC\\' + value[2:] if value.startswith('\\\\') else '\\\\?\\' + value
    return Path(value)

def import_phase(code, **progress):
    callback = globals().get('native_task_phase')
    if callable(callback):
        callback(code, operation_id=request['id'], **progress)

def object_refs():
    if doc is None:
        return []
    return [dict(document=doc.Name, object=obj.Name, label=obj.Label, type=obj.TypeId)
            for obj in doc.Objects]

def record():
    receipt['updated_at'] = time.time()
    receipt['created_objects'] = object_refs()
    receipt['created_count'] = len(receipt['created_objects'])
    receipt['updated_count'] = 0
    if doc is not None:
        receipt['document'] = dict(name=doc.Name, label=doc.Label, path=doc.FileName or None)
    destination = import_io_path(receipt_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix('.tmp')
    temporary.write_text(json.dumps(receipt, ensure_ascii=False), encoding='utf-8')
    os.replace(temporary, destination)

try:
    digest = hashlib.sha256(import_io_path(source).read_bytes()).hexdigest()
    if digest != request['source_ref']['sha256']:
        raise ValueError('CAD导入源副本与已接受的文件摘要不一致。')
    import_phase('source_verified', source=request['source_ref'])
    record()
    receipt.update(import_status='importing', phase='importing')
    import_phase('importing', source=request['source_ref'])
    native_source = request.get('native_snapshot_path', str(source))
    doc = App.newDocument('ImportedCAD')
    doc.Label = request['title']
    record()
    if source.suffix.lower() in ('.step', '.stp', '.iges', '.igs') and request['preserve_assembly']:
        import Import
        Import.insert(native_source, doc.Name)
    else:
        Part.insert(native_source, doc.Name)
    receipt.update(import_status='imported', phase='imported')
    record()
    import_phase('imported', completed=receipt['created_count'], unit='objects')
    doc.recompute()
    receipt.update(phase='saving')
    import_phase('saving', completed=receipt['created_count'], unit='objects')
    publish(request['title'])
    try:
        receipt['geometry_measurements'] = measured_document_summary(doc)
    except Exception as measurement_error:
        receipt['geometry_measurement_error'] = str(measurement_error)
    model = Path(doc.FileName) if doc.FileName else None
    if model is not None and import_io_path(model).is_file():
        receipt['saved_artifact'] = dict(path=str(model), sha256=hashlib.sha256(import_io_path(model).read_bytes()).hexdigest())
    receipt.update(phase='saved', partial=False)
    record()
except BaseException as error:
    partial = bool(object_refs())
    status = receipt['import_status']
    if status != 'imported':
        status = 'partial' if partial else 'failed'
    receipt.update(error=str(error), partial=partial, import_status=status)
    try:
        record()
    except BaseException as receipt_error:
        # The native task still records the original upstream failure. A
        # secondary disk/permission problem must not replace that exception.
        print('CAD导入回执未能保存：', str(receipt_error))
    raise
'''


def _source(args: dict) -> tuple[str, str | None]:
    source_path = args.get('source_path')
    source_ref = args.get('source_ref')
    if bool(source_path) == bool(source_ref):
        raise ValueError('请提供 source_path 或 source_ref 中的一项。')
    if source_ref is None:
        if not isinstance(source_path, str) or not source_path.strip():
            raise ValueError('source_path 应为真实文件路径。')
        return source_path, None
    if (not isinstance(source_ref, dict) or set(source_ref) - {'path', 'sha256'}
            or not isinstance(source_ref.get('path'), str) or not source_ref['path'].strip()):
        raise ValueError('source_ref 应包含真实文件 path，可附带 sha256。')
    expected = source_ref.get('sha256')
    if expected is not None and (not isinstance(expected, str) or not re.fullmatch(r'[0-9a-fA-F]{64}', expected)):
        raise ValueError('source_ref.sha256 应为64位SHA256。')
    return source_ref['path'], expected.lower() if expected else None


def launch(root: Path, args: dict, resolve_source) -> dict:
    """Queue one verified file import through the normal native task contract."""
    detail = args.get('detail', 'summary')
    if detail not in ('summary', 'full'):
        raise ValueError('几何回执 detail 应为 summary 或 full。')
    # Validate the polling contract before accepting bytes or creating a task.
    wait = args.get('wait_seconds', 0)
    try:
        wait = float(wait)
    except (TypeError, ValueError) as error:
        raise ValueError('等待时间应为0到30之间的有限数值。') from error
    import math
    if not math.isfinite(wait) or not 0 <= wait <= 30:
        raise ValueError('等待时间应为0到30之间的有限数值。')
    raw, expected = _source(args)
    source = Path(resolve_source(raw)).resolve()
    if not source.is_file():
        raise ValueError('CAD导入源文件不存在：' + str(source))
    if source.suffix.lower() not in FORMATS:
        raise ValueError('此文件导入入口支持 STEP、IGES 和 BREP；其他格式可通过精确建模接口处理。')
    preserve = args.get('preserve_assembly', True)
    if not isinstance(preserve, bool):
        raise ValueError('preserve_assembly 应为布尔值。')
    content = source.read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    if expected is not None and digest != expected:
        raise ValueError('CAD源文件与引用的SHA256不一致，未提交导入。')
    root = Path(root).resolve()
    operation_id = 'cad-import-' + uuid4().hex
    base = root / '.particraft' / 'geometry' / 'imports' / operation_id
    base.mkdir(parents=True, exist_ok=False)
    snapshot = base / 'source' / source.name
    snapshot.parent.mkdir()
    snapshot.write_bytes(content)
    request = dict(id=operation_id, kind='import',
                   source_ref=dict(path=str(source), sha256=digest),
                   snapshot_path=str(snapshot), result_path=str(base / 'result.json'),
                   preserve_assembly=preserve, title=str(args.get('title') or source.stem))
    request['solver_surface_delivery'] = dict(
        helper_path=str(Path(native_geometry.__file__).resolve()),
        reference_path=str(native_geometry.runtime_root() / 'skills/particraft-unified/SKILL.md'),
        execution_environment='native CAD Python',
        entrypoint='mesh_topology_report', quality_status='not_generated',
        description='可选的原生米制曲面交付辅助，含拓扑、体积、单位和来源回执；导入成功不代表已生成合格求解资产。')
    if os.name == 'nt' and len(str(snapshot)) >= 240:
        # The GUI executable cannot open long paths, even with an extended
        # prefix. This checked junction targets the exact frozen snapshot.
        # Public receipt identities retain their ordinary project paths.
        native_base = native_geometry._ascii_alias(base, force=True)
        request['native_snapshot_path'] = str(native_base / 'source' / source.name)
    atomic_json(base / 'request.json', request)
    source_code = '_native_cad_import_request = ' + repr(request) + '\n' + NATIVE_SOURCE
    result = native_geometry.run_task(root, dict(source=source_code, provider='native',
        title=request['title'], wait_seconds=wait, operation=request))
    # Older hosts may omit machine operation metadata; retain it in this ACK
    # without rewriting their persisted task or changing raw task semantics.
    if isinstance(result.get('task'), dict) and not result['task'].get('operation'):
        result = dict(result, task=dict(result['task'], operation=request))
    return native_geometry.agent_result(enrich_result(root, result), detail, directory=root)


def enrich_result(root: Path, result: dict) -> dict:
    """Read the exact operation's small receipt, never infer success from stdout."""
    task = result.get('task')
    operation = task.get('operation') if isinstance(task, dict) else None
    if not isinstance(operation, dict) or operation.get('kind') != 'import':
        return result
    operation_id = operation.get('id')
    if not isinstance(operation_id, str) or not re.fullmatch(r'cad-import-[0-9a-f]{32}', operation_id):
        return result
    expected = Path(root).resolve() / '.particraft' / 'geometry' / 'imports' / operation_id / 'result.json'
    if operation.get('result_path') != str(expected):
        return result
    try:
        data_bytes = expected.read_bytes()
        data = json.loads(data_bytes.decode('utf-8'))
    except (OSError, ValueError):
        return result
    if (not isinstance(data, dict) or data.get('operation_id') != operation_id
            or data.get('source_ref') != operation.get('source_ref')):
        return result
    enriched_task = dict(task, operation_result=data, operation_result_path=str(expected),
                         operation_result_sha256=hashlib.sha256(data_bytes).hexdigest())
    return dict(result, task=enriched_task)
