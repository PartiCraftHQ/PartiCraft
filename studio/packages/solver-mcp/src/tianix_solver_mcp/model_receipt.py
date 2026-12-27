"""Bounded reads of native CAD receipts and persisted discretization manifests."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

from . import discretization, native_cad_import, native_geometry


PAGE_BYTES = 4096
ENCODER = json.JSONEncoder(ensure_ascii=False, separators=(',', ':'), sort_keys=True)


def _bytes_if_fits(value, maximum):
    size = 0
    for chunk in ENCODER.iterencode(value):
        size += len(chunk.encode('utf-8'))
        if size > maximum:
            return None
    return size


def _resolve_pointer(value, pointer):
    if not isinstance(pointer, str) or len(pointer) > 512 or (pointer and not pointer.startswith('/')):
        raise ValueError('请用最长512字符的标准 JSON pointer 选择回执字段。')
    try:
        for component in pointer[1:].split('/') if pointer else ():
            if re.search(r'~(?![01])', component):
                raise ValueError('JSON pointer 包含无效的转义。')
            key = component.replace('~1', '/').replace('~0', '~')
            if isinstance(value, list) and re.fullmatch(r'0|[1-9][0-9]*', key):
                value = value[int(key)]
            elif isinstance(value, dict):
                value = value[key]
            else:
                raise KeyError(key)
    except (IndexError, KeyError) as error:
        raise ValueError('当前版本中找不到所选字段，请从上级目录重新定位。') from error
    return value


def _revision(value):
    digest = hashlib.sha256()
    for chunk in ENCODER.iterencode(value):
        digest.update(chunk.encode('utf-8'))
    return digest.hexdigest()


def _page(value, pointer, offset, limit):
    if isinstance(value, (dict, list)):
        keys = sorted(value) if isinstance(value, dict) else range(len(value))
        if offset > len(keys):
            raise ValueError('读取起点超过该字段的总项数。')
        items, remaining = [], PAGE_BYTES
        for key in keys[offset:offset + limit]:
            child = value[key]
            escaped = str(key).replace('~', '~0').replace('/', '~1')
            item = dict(key=key, value=child)
            if _bytes_if_fits(item, 768) is None:
                item = dict(key=key, pointer=f'{pointer}/{escaped}',
                            type=type(child).__name__)
                if isinstance(child, (dict, list, str)):
                    item['length'] = len(child)
                if isinstance(child, dict):
                    identity = {field: child[field] for field in ('name', 'label', 'id', 'kind', 'status', 'units')
                                if isinstance(child.get(field), str) and _bytes_if_fits(child[field], 160) is not None}
                    if identity:
                        item['identity'] = identity
                    counts = {field: len(child[field]) for field in ('node_tags', 'element_tags', 'features', 'documents')
                              if isinstance(child.get(field), list)}
                    if counts:
                        item['counts'] = counts
            size = _bytes_if_fits(item, remaining - 1)
            if size is None:
                if not items:
                    raise ValueError('字段名超过回执读取预算，请直接指定其子字段。')
                break
            items.append(item)
            remaining -= size + 1
        end = offset + len(items)
        return dict(items=items, total_count=len(keys), next_offset=end if end < len(keys) else None)
    if isinstance(value, str):
        if offset > len(value):
            raise ValueError('读取起点超过该字段的字符数。')
        # At most 6 encoded bytes for a single escaped control character.
        end = min(len(value), offset + (PAGE_BYTES - 2) // 6)
        return dict(text=value[offset:end], total_characters=len(value),
                    next_offset=end if end < len(value) else None)
    if offset:
        raise ValueError('单个字段值不支持分页。')
    return dict(value=value, next_offset=None)


def read(root: Path, args: dict) -> dict:
    source = args.get('source')
    pointer = args.get('pointer', '')
    offset = args.get('offset', 0)
    limit = args.get('limit', 12)
    expected = args.get('expected_revision')
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 32:
        raise ValueError('offset 必须非负，limit 必须是1到32之间的整数。')
    if offset and not expected:
        raise ValueError('继续读下一页时须提供上一页的 revision。')
    if source in ('discretization', 'gmsh_mesh'):
        if args.get('task_id') or not args.get('manifest_path'):
            raise ValueError('网格回执读取需要当前对话的 manifest_path。')
        if source == 'discretization':
            path, value = discretization._manifest(root, args['manifest_path'])
            identity = dict(path=str(path), schema=value['schema_version'], units=value['units'])
        else:
            path = discretization._root_path(root, args['manifest_path'])
            if path.parent != (root / 'models').resolve() or not path.name.endswith('.mesh.json'):
                raise ValueError('请选择当前对话 models/ 下已保存的 Gmsh .mesh.json 工件。')
            value = discretization._read(path)
            if not isinstance(value, dict) or not all(isinstance(value.get(field), list)
                                                       for field in ('nodes', 'physical_groups', 'element_blocks')):
                raise ValueError('该工件不是可读取的 Gmsh 网格数据。')
            identity = dict(path=str(path), feature_revision=value.get('feature_revision'), units=value.get('units'))
    elif source in ('document', 'task', 'references', 'selected_references'):
        if args.get('manifest_path'):
            raise ValueError('原生几何回执使用任务 ID 或当前文档。')
        receipt = native_geometry.task_result(root, args.get('task_id'))
        if source == 'task':
            receipt = native_cad_import.enrich_result(root, receipt)
        value = receipt.get(source)
        task = receipt.get('task') or {}
        document = receipt.get('document') or {}
        identity = dict(task_id=task.get('task_id'), document_revision=document.get('revision'),
                        active_document=document.get('active_document'))
        if value is None:
            raise ValueError('当前没有已发布的所选原生几何回执。')
    else:
        raise ValueError('请选择已发布的原生几何回执、离散清单或 Gmsh 网格工件。')
    selected = _resolve_pointer(value, pointer)
    revision = _revision([source, pointer, identity, selected])
    if expected is not None and expected != revision:
        return dict(ok=False, status='stale_revision', source=source, pointer=pointer,
                    revision=revision, identity=identity, summary='所选回执已变化；请从新版本首段重新读取。')
    return dict(ok=True, summary='已读取当前工程的指定回执字段。', source=source, pointer=pointer,
                identity=identity, revision=revision, offset=offset, **_page(selected, pointer, offset, limit))
