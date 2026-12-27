"""Evidence-based engineering projection shared with the native CAD process.

Only the Python standard library is used. This is a view of real receipts and
immutable submission sources, never a replacement geometry/solver language.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import time
from uuid import uuid4

from . import source_identity

SCHEMA = 'particraft-engineering/v1'
_HASH_CACHE = {}


def _schema(properties, required=()):
    return dict(type='object', properties=properties, required=list(required), additionalProperties=False)


GEOMETRY_SCHEMA = dict(type='array', items=_schema({
    'document': dict(type='string'), 'objects': dict(type='array', minItems=1, items=dict(type='string')),
}, ['document', 'objects']))
TOOLS = [
    ('get_engineering_state', '读取并整理真实工程树、来源及freshness/reasons。无参返回轻量analysis_records索引；analysis_id返回该记录的完整parameters、relations、discretizations和stage_history。未知来源保持unknown，不启动求解。', _schema({
        'analysis_id': dict(type='string', minLength=1, description='索引返回的真实分析引用；指定后完整返回该分析，不回落到其他分析。'),
    })),
    ('register_analysis_plan', '登记或更新分析名称、完整原生parameters与真实来源。source_geometry引用当前document/objects，discretization_manifests为实际离散清单。返回可选供validation绑定的analysis_id；只改元数据，不建模或求解。', _schema({
        'label': dict(type='string', minLength=1), 'analysis_id': dict(type='string'),
        'source_geometry': GEOMETRY_SCHEMA,
        'discretization_manifests': dict(type='array', items=dict(type='string')),
        'parameters': dict(type='object'),
        'relations': dict(type='array', items=dict(type='object', properties=dict(
            label=dict(type='string'), kind=dict(type='string'), source_geometry=GEOMETRY_SCHEMA,
            parameter_path=dict(type='string')), required=['label', 'kind', 'source_geometry'], additionalProperties=True)),
    }, ['label'])),
    ('register_engineering_artifact', '将已有曲线、表格、报告或视频登记到工程树并保存摘要。可选job_id关联本对话作业；缺来源标unknown。path支持已授权资产，不按results目录名限制。', _schema({
        'path': dict(type='string'), 'label': dict(type='string', minLength=1),
        'job_id': dict(type='string'), 'category': dict(type='string', description='自然语言类别，如曲线、表格、报告、视频。'),
    }, ['path', 'label'])),
]
NAMES = frozenset(item[0] for item in TOOLS)


import copy
import errno
import threading

_ENG_LOCKS_GUARD = threading.Lock()
_ENG_PATH_LOCKS: dict[str, threading.RLock] = {}
_ENG_RETRY_DELAYS_S = (0.005, 0.01, 0.015, 0.025, 0.04, 0.06, 0.08, 0.11, 0.15, 0.20, 0.25, 0.25)


def _normal(path):
    value = str(path)
    if value.startswith('\\\\?\\UNC\\'):
        return '\\\\' + value[8:]
    return value[4:] if value.startswith('\\\\?\\') else value


def _eng_path_lock(path) -> threading.RLock:
    key = os.path.normcase(os.path.abspath(_normal(path)))
    with _ENG_LOCKS_GUARD:
        lock = _ENG_PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _ENG_PATH_LOCKS[key] = lock
        return lock


def _is_transient_eng_io(exc: BaseException) -> bool:
    if isinstance(exc, PermissionError):
        return True
    if isinstance(exc, OSError):
        winerr = getattr(exc, 'winerror', None)
        if winerr in (5, 32, 33):
            return True
        err = getattr(exc, 'errno', None)
        if err in (errno.EACCES, errno.EBUSY, errno.EPERM):
            return True
    return False


def _path(path):
    value = str(Path(_normal(path)).absolute())
    if os.name == 'nt' and not value.startswith('\\\\?\\'):
        return Path('\\\\?\\UNC\\' + value[2:] if value.startswith('\\\\') else '\\\\?\\' + value)
    return Path(value)


def _read(path, default=None):
    target = _path(path)
    lock = _eng_path_lock(path)
    max_retries = len(_ENG_RETRY_DELAYS_S)
    with lock:
        for attempt in range(max_retries + 1):
            try:
                value = json.loads(target.read_text(encoding='utf-8'))
                if isinstance(value, dict):
                    return value
                return {} if default is None else copy.deepcopy(default)
            except FileNotFoundError:
                break
            except OSError as error:
                if _is_transient_eng_io(error) and attempt < max_retries:
                    time.sleep(_ENG_RETRY_DELAYS_S[attempt])
                    continue
                break
            except ValueError:
                if attempt < 3:
                    time.sleep(_ENG_RETRY_DELAYS_S[attempt])
                    continue
                break
    return {} if default is None else copy.deepcopy(default)


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')).hexdigest()


def _file_hash(path):
    target = _path(path)
    lock = _eng_path_lock(path)
    max_retries = len(_ENG_RETRY_DELAYS_S)
    with lock:
        for attempt in range(max_retries + 1):
            try:
                stat = target.stat()
                key = (str(path), stat.st_size, stat.st_mtime_ns)
                if key in _HASH_CACHE:
                    return _HASH_CACHE[key]
                digest = hashlib.sha256()
                with target.open('rb') as stream:
                    for block in iter(lambda: stream.read(1024 * 1024), b''):
                        digest.update(block)
                if len(_HASH_CACHE) > 1024:
                    _HASH_CACHE.clear()
                _HASH_CACHE[key] = digest.hexdigest()
                return _HASH_CACHE[key]
            except OSError as error:
                if not _is_transient_eng_io(error) or attempt >= max_retries:
                    raise
                time.sleep(_ENG_RETRY_DELAYS_S[attempt])


def _atomic(path, value):
    target = _path(path)
    lock = _eng_path_lock(path)
    max_retries = len(_ENG_RETRY_DELAYS_S)
    with lock:
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f"{target.name}.{os.getpid()}.{uuid4().hex[:12]}.tmp")
        try:
            temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
            for attempt in range(max_retries + 1):
                try:
                    os.replace(temporary, target)
                    return
                except OSError as error:
                    if not _is_transient_eng_io(error) or attempt >= max_retries:
                        raise
                    time.sleep(_ENG_RETRY_DELAYS_S[attempt])
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def _base(root):
    return Path(root).resolve() / '.particraft/engineering'


def _identifier(value):
    value = str(value)
    if not value or any(character not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_' for character in value):
        raise ValueError('工程引用格式无效，请使用工具返回的真实引用。')
    return value


@contextmanager
def _lock(root):
    path = _path(_base(root) / '.projection.lock')
    inproc = _eng_path_lock(path)
    with inproc:
        path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + 2.5
        while True:
            try:
                handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
                os.close(handle)
                break
            except FileExistsError:
                try:
                    if time.time() - path.stat().st_mtime > 30:
                        path.unlink(missing_ok=True)
                        continue
                except OSError:
                    pass
                if time.monotonic() >= deadline:
                    raise RuntimeError('工程状态正在更新，请稍后读取；没有改变计算数据。')
                time.sleep(.015)
            except OSError as exc:
                if not _is_transient_eng_io(exc) or time.monotonic() >= deadline:
                    raise
                time.sleep(.015)
        try:
            yield
        finally:
            for attempt in range(6):
                try:
                    path.unlink(missing_ok=True)
                    break
                except OSError as exc:
                    if not _is_transient_eng_io(exc) or attempt == 5:
                        break
                    time.sleep(.01 * (attempt + 1))


def _precision_cad_document(root):
    """Project saved Precision CAD workspace state (.particraft/cad/workspace-v1.json) into canonical engineering documents."""
    cad_file = _path(Path(root) / '.particraft/cad/workspace-v1.json')
    if not cad_file.is_file():
        return {}
    state = _read(cad_file)
    raw_docs = state.get('documents')
    if not isinstance(raw_docs, dict) or not raw_docs:
        return {}
    snap_dir = _base(root) / 'precision-cad-docs'
    documents = []
    for doc_id, raw_doc in sorted(raw_docs.items()):
        if not isinstance(raw_doc, dict):
            continue
        head = raw_doc.get('head')
        revisions = raw_doc.get('revisions') or {}
        rev = revisions.get(str(head)) if head is not None else None
        if not isinstance(rev, dict):
            continue
        raw_features = [f for f in (rev.get('features') or []) if isinstance(f, dict) and f.get('id')]
        if not raw_features:
            continue
        doc_key = _identifier(str(doc_id))
        doc_snap = snap_dir / f'{doc_key}.json'
        payload = dict(
            schema='particraft-precision-cad-doc/1.0',
            document_id=str(doc_id),
            head=head,
            unit=str(raw_doc.get('unit') or 'mm'),
            parameters=raw_doc.get('parameters') or {},
            features=raw_features,
        )
        if _read(doc_snap) != payload:
            _atomic(doc_snap, payload)
        doc_sha = _file_hash(doc_snap)
        has_non_assembly = any(str(f.get('kind') or '') not in ('assembly', 'sketch') for f in raw_features)
        features = []
        for feat in raw_features:
            fid = str(feat['id'])
            kind = str(feat.get('kind') or 'feature')
            placement = {
                k: feat[k]
                for k in ('origin_mm', 'axis_origin_mm', 'axis_direction', 'center_mm', 'translation_mm', 'rotation_deg', 'plane')
                if k in feat
            }
            is_physical = (kind != 'sketch') and (kind != 'assembly' or not has_non_assembly)
            features.append(dict(
                name=fid,
                label=str(feat.get('label') or fid),
                type=f'PrecisionCAD::{kind}',
                shape_fingerprint=_digest(feat),
                placement=placement,
                physical_geometry=is_physical,
                valid=True,
                visible=feat.get('visible', True) is not False,
            ))
        doc_label = str(
            raw_doc.get('label')
            or next((f.get('label') for f in reversed(raw_features) if f.get('kind') == 'assembly' and f.get('label')), None)
            or raw_features[-1].get('label')
            or doc_id
        )
        documents.append(dict(
            name=str(doc_id),
            uid=str(doc_id),
            label=doc_label,
            units=str(raw_doc.get('unit') or 'mm'),
            path=str(doc_snap),
            sha256=doc_sha,
            saved_current=True,
            revision=head,
            features=features,
        ))
    if not documents:
        return {}
    return dict(
        provider='precision_cad',
        revision=_digest([(d['uid'], d['sha256']) for d in documents]),
        documents=documents,
    )


def _document(root, document=None):
    if document is not None:
        unwrapped = document.get('document', document)
        if unwrapped.get('documents') or not _path(Path(root) / '.particraft/cad/workspace-v1.json').is_file():
            return unwrapped
    providers = _path(Path(root) / '.particraft/geometry/providers')
    values = [(path.stat().st_mtime_ns, _read(path)) for path in providers.glob('*/document.json')]
    native_doc = max(values, default=(0, {}), key=lambda item: item[0])[1]
    if native_doc.get('documents'):
        return native_doc
    return _precision_cad_document(root)


def _source_document(root, reference, document):
    """Resolve current native ownership without rewriting historical identity.

    A native Name may change on restoring the very same document. The saved
    source's unique exact path, or a verified native restore record, binds that
    reference to the current document. Object/geometry freshness is separate.
    """
    documents = document.get('documents', [])
    def same_path(first, second):
        if not first or not second:
            return False
        def absolute(value):
            path = Path(_normal(value))
            return (path if path.is_absolute() else Path(root) / path).resolve()
        return absolute(first) == absolute(second)
    source_path = reference.get('path')
    if source_path:
        matches = [item for item in documents if same_path(source_path, item.get('path'))]
    else:
        matches = [item for item in documents if item.get('name') == reference.get('document')]
        if not matches:
            restored = (document.get('restored_document_sources') or {}).get(reference.get('document'))
            if not isinstance(restored, dict) or restored.get('verified') is not True:
                return None
            matches = [item for item in documents if item.get('name') == restored.get('document')
                       and same_path(restored.get('path'), item.get('path'))
                       and ((restored.get('uid') and restored.get('uid') == item.get('uid'))
                            or (not restored.get('uid') and restored.get('sha256')
                                and restored.get('sha256') == item.get('sha256')))]
    if len(matches) != 1:
        return None
    current = matches[0]
    if reference.get('document_uid') and current.get('uid') != reference['document_uid']:
        return None
    return current


def _current_source_references(root, references, document):
    """Current UI references only; keep captured source records immutable."""
    if isinstance(references, dict):
        references = [references]
    current = []
    for reference in references or []:
        doc = _source_document(root, reference, document)
        objects = reference.get('objects')
        if (doc is None or not isinstance(objects, (list, tuple)) or not objects
                or len(set(objects)) != len(objects)
                or not set(objects).issubset({item.get('name') for item in doc.get('features', [])})):
            return []
        current.append(dict(document=doc['name'], objects=list(objects)))
    return current


def geometry_sources(root, references, document=None):
    current = _document(root, document)
    sources = []
    for reference in references or []:
        doc = _source_document(root, reference, current)
        if doc is None:
            raise ValueError('找不到所引用的当前原生文档，请读取工程或几何状态后重新选择。')
        features = {item['name']: item for item in doc.get('features', [])}
        objects = reference.get('objects')
        if not isinstance(objects, list) or not objects or len(set(objects)) != len(objects):
            raise ValueError('几何来源需明确指定不重复的真实对象。')
        if any(item not in features for item in objects):
            raise ValueError('所引用的几何对象已不存在，请核对当前模型。')
        basis = reference.get('placement_basis')
        if basis is None:
            basis = 'global' if any('global_placement' in features[item]
                or 'global_placement_error' in features[item] for item in objects) else 'local'
        if basis not in ('local', 'global'):
            raise ValueError('无法识别来源几何的原生坐标系。')
        if basis == 'global' and any(not features[item].get('global_placement') for item in objects):
            raise ValueError('所选来源缺少完整的原生全局位姿，未使用局部坐标替代。')
        identities = {item: dict(shape_fingerprint=features[item].get('shape_fingerprint'),
                                 placement=features[item].get('global_placement' if basis == 'global' else 'placement'))
                      for item in sorted(objects)}
        known = all(item['shape_fingerprint'] for item in identities.values())
        source = dict(document=doc['name'], objects=sorted(objects), path=doc.get('path'),
                      identities=identities, signature=_digest(identities) if known else None,
                      saved_current=doc.get('saved_current') is True, document_sha256=doc.get('sha256'),
                      units=doc.get('units'), association='explicitly_declared',
                      placement_basis=basis,
                      provenance='verified' if known else 'unknown')
        if doc.get('uid'):
            source['document_uid'] = doc['uid']
        sources.append(source)
    return sources


def simulation_geometry(root, document):
    """Identify saved physical objects, independent of their current visibility."""
    references = []
    for doc in _document(root, document).get('documents', []):
        path = doc.get('path')
        if not path or doc.get('saved_current') is not True or not doc.get('sha256'):
            continue
        if not _path(Path(path)).is_file():
            continue
        objects = [
            item['name'] for item in doc.get('features', [])
            if item.get('name') and item.get('shape_fingerprint')
            and item.get('physical_geometry') is not False
            and item.get('valid') is not False and not item.get('native_error')
            and not item.get('discretization')
        ]
        if objects:
            references.append(dict(document=doc['name'], objects=objects))
    return geometry_sources(root, references, document)


def validation_geometry_is_current(root, validation_id, document):
    frozen = _read(_base(root) / 'validations' / (_identifier(validation_id) + '.json'))
    return _frozen_model_is_current(root, frozen, document)


def _frozen_model_is_current(root, frozen, document):
    sources = frozen.get('geometry') or []
    if not sources and frozen.get('provenance') == 'imported_solver_case':
        return bool(frozen.get('validation_id') and frozen.get('input_sha256'))
    status, _ = _source_freshness(root, sources, document)
    # Postprocessing can dirty display properties without changing geometry.
    return status == 'current' and all(
        source.get('snapshot_geometry_available') and _path(Path(source['path'])).is_file()
        and _path(Path(source['frozen_document_path'])).is_file()
        for source in sources
    )


def _freeze_geometry(root, sources):
    """Only archive documents explicitly proven saved by the native publisher."""
    result = []
    for item in sources:
        source = dict(item, snapshot_geometry_available=False)
        path = Path(item.get('path') or '')
        path = (path if path.is_absolute() else Path(root) / path).resolve()
        digest = item.get('document_sha256')
        if not item.get('saved_current') or not digest:
            source['snapshot_geometry_unavailable'] = '未证明磁盘文件与当前原生几何一致，仅保留真实对象身份。'
            result.append(source)
            continue
        temporary = None
        try:
            if _file_hash(path) != digest:
                raise ValueError('磁盘文件与原生保存回执不一致。')
            suffix = path.suffix if path.suffix else '.brep'
            target = _base(root) / 'geometry' / (digest + suffix)
            if not _path(target).is_file() or _file_hash(target) != digest:
                _path(target.parent).mkdir(parents=True, exist_ok=True)
                temporary = _path(target.with_name(target.name + '.' + uuid4().hex + '.tmp'))
                checksum = hashlib.sha256()
                with _path(path).open('rb') as original, temporary.open('wb') as frozen:
                    for block in iter(lambda: original.read(1024 * 1024), b''):
                        checksum.update(block)
                        frozen.write(block)
                if checksum.hexdigest() != digest:
                    raise ValueError('复制时原生文件发生变化。')
                for attempt in range(len(_ENG_RETRY_DELAYS_S) + 1):
                    try:
                        os.replace(temporary, _path(target))
                        break
                    except OSError as error:
                        if not _is_transient_eng_io(error) or attempt >= len(_ENG_RETRY_DELAYS_S):
                            raise
                        time.sleep(_ENG_RETRY_DELAYS_S[attempt])
            source.update(snapshot_geometry_available=True, frozen_document_path=str(target), frozen_document_sha256=digest)
        except (OSError, ValueError) as error:
            source['snapshot_geometry_unavailable'] = str(error)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        result.append(source)
    return result


def _registered_io_match(root, source, actual, discretizations):
    """Use only this record's explicitly frozen/registered discrete sources."""
    def absolute(value):
        path = Path(_normal(value))
        return (path if path.is_absolute() else Path(root) / path).resolve()
    for item in discretizations or []:
        path = item.get('manifest_path')
        if not path or not item.get('sha256'):
            continue
        try:
            if _file_hash(path) != item['sha256']:
                continue
            original = _read(path).get('source') or {}
            for candidate in (original, (original.get('grid_source') or {}).get('geometry_source')):
                if (not isinstance(candidate, dict) or not source.get('path') or not candidate.get('path')
                        or absolute(source['path']) != absolute(candidate['path'])
                        or sorted(source.get('objects') or []) != sorted(candidate.get('objects') or [])
                        or source.get('placement_basis', 'local') != candidate.get('placement_basis', 'local')
                        or not source.get('identities')
                        or _digest(source['identities']) != source.get('signature')
                        or (source.get('document_uid') and candidate.get('document_uid')
                            and source['document_uid'] != candidate['document_uid'])
                        or source['identities'] not in (candidate.get('geometry_identities'), candidate.get('frozen_geometry_identities'))):
                    continue
                if any(actual['identities'] == group for group in source_identity.groups(candidate)):
                    return True
        except (OSError, ValueError, TypeError):
            continue
    return False


def _source_freshness(root, sources, document, discretizations=()):
    if not sources:
        return 'unknown', ['未记录几何关联；不能推断其属于当前模型。']
    unknown = False
    for source in sources:
        if _source_document(root, source, document) is None:
            unknown = True
            continue
        try:
            actual = geometry_sources(root, [dict(source, placement_basis=source.get('placement_basis', 'local'))], document)[0]
        except ValueError:
            return 'stale', ['来源对象已删除或文档尚未打开，需要核对。']
        if not source.get('signature') or not actual.get('signature'):
            unknown = True
        elif source['signature'] != actual['signature'] and not _registered_io_match(root, source, actual, discretizations):
            return 'stale', ['来源几何或装配位置已修改。']
    return ('unknown', ['缺少可核验的原生几何签名。']) if unknown else ('current', [])


def _discrete_geometry_freshness(root, source, document):
    refs = dict(document=source.get('document'), objects=source.get('objects') or [])
    binding = source.get('native_snapshot_binding')
    if binding is None and source.get('placement_basis') == 'global':
        return 'unknown', ['全局坐标离散数据缺少完整的已保存版本身份绑定。']
    refs['placement_basis'] = binding.get('placement_basis', 'local') if isinstance(binding, dict) else 'local'
    current_document = _document(root, document)
    restored = _source_document(root, source, current_document)
    if restored is not None:
        refs['document'] = restored['name']
    try:
        actual = geometry_sources(root, [dict(source, **refs)], document)[0]
    except ValueError:
        names = {item.get('name') for item in _document(root, document).get('documents', [])}
        return ('stale', ['来源对象已删除，需要核对。']) if refs['document'] in names else (
            'unknown', ['来源文档未打开，暂不能比较当前模型。'])
    signature = source.get('geometry_signature')
    expected = source.get('shape_fingerprints') or {}
    if binding is not None:
        live = source.get('geometry_identities') or {}
        frozen = source.get('frozen_geometry_identities') or {}
        names = source.get('objects') or []
        if (not isinstance(binding, dict) or binding.get('schema') != 'particraft-native-snapshot-binding/v1'
                or binding.get('saved_current') is not True
                or binding.get('verified_frozen_identity') is not True
                or binding.get('document') != source.get('document')
                or binding.get('path') != source.get('path')
                or binding.get('document_sha256') != source.get('sha256')
                or binding.get('objects') != sorted(names)
                or binding.get('geometry_identities') != live
                or binding.get('geometry_signature') != source.get('geometry_signature')
                or binding.get('placement_basis', 'local') not in ('local', 'global')
                or binding.get('placement_basis', 'local') != source.get('placement_basis', 'local')
                or set(live) != set(names) or set(frozen) != set(names)):
            return 'unknown', ['缺少完整的已保存版本与真实几何身份绑定。']
        if (not actual.get('path') or not source.get('path')
                or Path(actual['path']).resolve() != Path(source['path']).resolve()):
            return 'stale', ['来源原生文件已变化，需要核对。']
        match = (actual['identities'] == live or actual['identities'] == frozen
                 or any(actual['identities'] == group for group in source_identity.groups(source)))
        return ('current', []) if match else ('stale', ['来源几何或位姿已修改。'])
    if signature and actual.get('signature'):
        return ('current', []) if signature == actual['signature'] else ('stale', ['来源几何或位置已修改。'])
    if expected and all(identity.get('shape_fingerprint') for identity in actual['identities'].values()):
        match = expected == {name: identity['shape_fingerprint'] for name, identity in actual['identities'].items()}
        return ('current', []) if match else ('stale', ['来源几何已修改。'])
    return 'unknown', ['缺少可核验的几何来源。']


def _array_files(path, value):
    references = [('grid.axes.' + axis, name) for axis, name in (value.get('grid', {}).get('axes') or {}).items()]
    for key, relative in (value.get('particles') or {}).items():
        if isinstance(relative, str):
            candidate = path.parent / relative
            if relative.lower().endswith(('.npy', '.npz', '.bin', '.dat', '.h5', '.hdf5', '.csv', '.vtk', '.vtu')) or _path(candidate).is_file():
                references.append(('particles.' + key, relative))
    files = {}
    for key, relative in references:
        target = (path.parent / relative).resolve()
        if not relative or not target.is_relative_to(path.parent.resolve()) or not _path(target).is_file():
            raise ValueError('离散完整数据缺失或超出产物目录，未用预览替代。')
        files[key] = target
    return files


def _verified_data_signature(root, path, value, manifest_sha256, verify=False):
    files = _array_files(path, value)
    target = _base(root) / 'data-identities' / (_digest(dict(path=str(path), sha256=manifest_sha256)) + '.json')
    previous = _read(target)
    recorded = previous.get('files') or {}
    current = {}
    matching = set(recorded) == set(files) and bool(recorded)
    for key, filename in files.items():
        stat = _path(filename).stat()
        current[key] = dict(path=str(filename), size=stat.st_size, mtime_ns=stat.st_mtime_ns)
        matching = matching and all(current[key].get(field) == recorded[key].get(field) for field in ('path', 'size', 'mtime_ns'))
    if matching and previous.get('manifest_sha256') == manifest_sha256:
        return previous.get('data_signature')
    if not verify:
        return None
    for key, filename in files.items():
        current[key]['sha256'] = _file_hash(filename)
        after = _path(filename).stat()
        if (after.st_size, after.st_mtime_ns) != (current[key]['size'], current[key]['mtime_ns']):
            raise ValueError('离散数据在核验期间变化，未把不稳定数据归为同一版本。')
    source = value.get('source') or {}
    identity = dict(arrays={key: item['sha256'] for key, item in current.items()},
                    units=value.get('units'), role=value.get('role') or source.get('role'),
                    geometry=dict(signature=source.get('geometry_signature'), fingerprints=source.get('shape_fingerprints')),
                    method=value.get('method'),
                    grid={key: item for key, item in (value.get('grid') or {}).items() if key != 'axes'},
                    particles={key: item for key, item in (value.get('particles') or {}).items() if 'particles.' + key not in files})
    signature = _digest(identity)
    _atomic(target, dict(manifest_path=str(path), manifest_sha256=manifest_sha256, files=current, data_signature=signature))
    return signature


def _discrete(root, manifest_path, document=None, *, verify_data=False):
    path = Path(manifest_path)
    path = Path(_normal((path if path.is_absolute() else Path(root) / path).resolve()))
    value = _read(path)
    if value.get('schema_version') != 'particraft-discretization/v1' or value.get('units') != 'm':
        raise ValueError('所引用的文件不是实际完成的正交离散清单。')
    files = list((value.get('grid', {}).get('axes') or {}).values())
    if len(files) != 3:
        raise ValueError('离散清单缺少完整的网格轴文件，未登记为完成。')
    if value.get('particles'):
        files.append(value['particles'].get('positions', ''))
    for relative in files:
        target = (path.parent / relative).resolve()
        if not relative or not target.is_relative_to(path.parent.resolve()) or not _path(target).is_file():
            raise ValueError('离散完整数据缺失或超出产物目录，未用预览替代。')
    source = value.get('source') or {}
    refs = dict(document=source.get('document'), objects=source.get('objects') or [])
    signature = source.get('geometry_signature')
    identities = source.get('geometry_identities')
    provenance = 'verified' if signature else 'unknown'
    # Older genuine worker receipts contain the exact same canonical BREP
    # fingerprints. Keep the captured placement-bearing BREP, not file saves.
    expected = source.get('shape_fingerprints') or {}
    if not signature and expected:
        provenance = 'shape_fingerprints'
    freshness, reasons = _discrete_geometry_freshness(root, source, document)
    background = (source.get('grid_source') or {}).get('geometry_source')
    if isinstance(background, dict):
        background_status, background_reasons = _discrete_geometry_freshness(root, background, document)
        if background_status == 'stale' or freshness == 'current' and background_status == 'unknown':
            freshness, reasons = background_status, ['背景网格：' + reason for reason in background_reasons]
    manifest_sha256 = _file_hash(path)
    data_signature = _verified_data_signature(root, path, value, manifest_sha256, verify=verify_data)
    return dict(manifest_path=str(path), sha256=manifest_sha256, source=refs, data_signature=data_signature,
                current_source_geometry=_current_source_references(root, source, _document(root, document)),
                role=value.get('role') or source.get('role'),
                geometry_signature=signature, geometry_identities=identities, shape_fingerprints=expected,
                provenance=provenance, freshness=freshness, reasons=reasons,
                grid_geometry_source=background,
                particles=bool(value.get('particles')), particle_count=(value.get('particles') or {}).get('count'),
                cell_count=(value.get('grid') or {}).get('cell_count'))


def _discrete_slot(item):
    source = item.get('source') or {}
    return (source.get('document'), tuple(sorted(source.get('objects') or [])),
            'particles' if item.get('particles') else 'grid', item.get('role'))


def _coalesce_discrete(items):
    """Declared order updates the same stage slot; it is not a new branch."""
    slots, older = {}, []
    for item in items:
        slot = _discrete_slot(item)
        previous = slots.get(slot)
        if previous and _discrete_identity(previous) != _discrete_identity(item):
            older.append(previous)
        slots[slot] = item
    return list(slots.values()), older


def _unique_discrete(items, exclude=()):
    seen = {_discrete_identity(item) for item in exclude}
    result = []
    for item in items:
        identity = _discrete_identity(item)
        if identity not in seen:
            seen.add(identity)
            result.append(item)
    return result


def _discrete_identity(item):
    if item.get('data_signature'):
        return ('data', item['data_signature'])
    return ('manifest', item.get('manifest_path'), item.get('sha256'))


def _stage_data(analysis, stage):
    parameters = analysis.get('parameters') or {}
    numerical = {'solver', 'output', 'simulation', 'time', 'numerics'}
    discrete = {'grid', 'mesh', 'particles'}
    data = {key: value for key, value in parameters.items()
            if (key in numerical if stage == 'solver_settings' else key not in numerical | discrete)}
    if stage == 'physics' and analysis.get('relations'):
        data = dict(parameters=data, relations=_relation_semantics(analysis['relations']))
    return data


def _geometry_semantics(sources):
    """Compare native identities, never saves, labels or display metadata."""
    values = [dict(document=item.get('document'), objects=sorted(item.get('objects') or []),
                   signature=item.get('signature')) for item in sources or []]
    return sorted(values, key=_digest)


def _relation_semantics(relations):
    values = []
    for item in relations or []:
        value = {key: value for key, value in item.items() if key not in {'label', 'source_geometry'}}
        value['source_geometry'] = _geometry_semantics(item.get('source_geometry', []))
        values.append(value)
    return sorted(values, key=_digest)


def _remember_stage_versions(previous, value):
    history = list(previous.get('stage_history') or [])
    for stage in ('physics', 'solver_settings'):
        old, current = _stage_data(previous, stage), _stage_data(value, stage)
        if old and _digest(old) != _digest(current):
            identity = _digest(old)
            if not any(item.get('stage') == stage and item.get('sha256') == identity for item in history):
                history.append(dict(stage=stage, sha256=identity, data=old,
                                    recorded_at=previous.get('updated_at')))
    value['stage_history'] = history
    return value


def register_analysis(root, args, document=None):
    analysis_id = _identifier(args.get('analysis_id') or 'analysis-' + uuid4().hex)
    target = _base(root) / 'analyses' / (analysis_id + '.json')
    previous = _read(target)
    if 'discretization_manifests' in args:
        upgraded = []
        for item in previous.get('discretizations', []):
            try:
                if not item.get('data_signature') and _file_hash(item['manifest_path']) == item.get('sha256'):
                    item = _discrete(root, item['manifest_path'], document, verify_data=True)
            except (OSError, ValueError):
                pass
            upgraded.append(item)
        previous = dict(previous, discretizations=upgraded)
    sources = geometry_sources(root, args.get('source_geometry', []), document) if 'source_geometry' in args else previous.get('geometry', [])
    requested = [_discrete(root, value, document, verify_data=True) for value in args['discretization_manifests']] if 'discretization_manifests' in args else previous.get('discretizations', [])
    discrete, replaced = _coalesce_discrete(requested)
    value = dict(previous, analysis_id=analysis_id, label=str(args['label']).strip(), geometry=sources,
                 discretizations=discrete, updated_at=time.time())
    value['discretization_history'] = _unique_discrete(
        list(previous.get('discretization_history') or []) + list(previous.get('discretizations') or []) + replaced,
        exclude=discrete)
    if 'relations' in args:
        value['relations'] = []
        for item in args['relations']:
            relation = dict(item)
            if not str(relation.get('label') or '').strip() or not isinstance(relation.get('kind'), str):
                raise ValueError('请为实际关系提供清楚的名称和类型。')
            relation['source_geometry'] = geometry_sources(root, relation.get('source_geometry', []), document)
            if not relation['source_geometry']:
                raise ValueError('关系需明确关联实际对象；未猜测接触双方。')
            value['relations'].append(relation)
    if not value['label']:
        raise ValueError('请给分析一个清楚的名称。')
    if 'parameters' in args:
        value['parameters'] = args['parameters']
        value['parameters_sha256'] = _digest(args['parameters'])
    _remember_stage_versions(previous, value)
    _atomic(target, value)
    tree = reconcile(root, document)
    return dict(ok=True, summary='分析及实际来源已登记；未改变几何、离散或启动计算。', analysis_id=analysis_id,
                analysis=value, engineering=tree)


def capture_validation(root, validation_id, envelope, analysis_id=None, document=None, *, imported_case=False):
    """Bind explicitly declared sources to the accepted immutable input now."""
    analysis = _read(_base(root) / 'analyses' / (_identifier(analysis_id) + '.json')) if analysis_id else {}
    if analysis_id and not analysis:
        raise ValueError('找不到该分析来源；请先登记真实分析，不会套用其他工况。')
    target = _base(root) / 'validations' / (_identifier(validation_id) + '.json')
    existing = _read(target)
    if existing:
        if existing.get('input_sha256') != _digest(envelope) or existing.get('analysis_id') != analysis_id:
            raise ValueError('该校验已有不同的冻结输入或分析来源，未覆盖历史关联。')
        return existing
    sources = analysis.get('geometry', [])
    # Refresh a plan's declared references at validation, so its previous
    # revision cannot be mislabeled as the newly validated model.
    if sources:
        sources = _freeze_geometry(root, geometry_sources(root, sources, document))
    discrete = [_discrete(root, item['manifest_path'], document, verify_data=True) for item in analysis.get('discretizations', [])]
    value = dict(validation_id=validation_id, analysis_id=analysis.get('analysis_id'), label=analysis.get('label'),
                 geometry=sources, discretizations=discrete, solver=envelope.get('solver'), profile=envelope.get('profile'),
                 relations=analysis.get('relations', []),
                 parameters_sha256=_digest(envelope.get('document', {}).get('parameters', {})),
                 input_sha256=_digest(envelope), captured_at=time.time())
    if imported_case:
        value['provenance'] = 'imported_solver_case'
    _atomic(target, value)
    if analysis:
        next_analysis = dict(analysis, geometry=sources, discretizations=discrete,
                        parameters_sha256=value['parameters_sha256'], updated_at=time.time(),
                        parameters=envelope.get('document', {}).get('parameters', {}))
        _remember_stage_versions(analysis, next_analysis)
        _atomic(_base(root) / 'analyses' / (analysis_id + '.json'), next_analysis)
    return value


def attach_validation_preview(root, validation_id, analysis_id, manifest_path, document):
    path = _base(root) / 'validations' / (_identifier(validation_id) + '.json')
    analysis_path = _base(root) / 'analyses' / (_identifier(analysis_id) + '.json')
    with _lock(root):
        validation = _read(path)
        analysis = _read(analysis_path)
        preview = _discrete(root, manifest_path, document, verify_data=True)
        for record, target in ((validation, path), (analysis, analysis_path)):
            current, _ = _coalesce_discrete([*record.get('discretizations', []), preview])
            _atomic(target, dict(record, discretizations=current))
    reconcile(root, document)


def capture_submission(root, validation_id, document=None, *, require_current_model=False):
    """Freeze once *before* HTTP; uncertain retries retain identical provenance."""
    path = _base(root) / 'submissions' / (_identifier(validation_id) + '.json')
    with _lock(root):
        existing = _read(path)
        value = _read(_base(root) / 'validations' / (validation_id + '.json'))
        if not value:
            value = dict(validation_id=validation_id, provenance='unknown', geometry=[], discretizations=[])
        current = _document(root, document)
        freshness, reasons = _source_freshness(root, value.get('geometry', []), current)
        if require_current_model and not _frozen_model_is_current(root, value, current):
            raise ValueError('当前模型与校验时的来源不一致，请保存模型后重新校验。')
        if existing:
            return existing
        value = dict(value, submission_freshness=freshness, submission_reasons=reasons)
        value['snapshot_sha256'] = _digest(value)
        _atomic(path, value)
    return value


def bind_job(root, job_id, validation_id):
    target = _base(root) / 'jobs' / (_identifier(job_id) + '.json')
    existing = _read(target)
    if existing:
        if existing.get('validation_id') != validation_id:
            raise ValueError('真实作业已绑定不同的冻结输入，未覆盖历史来源。')
        return existing
    snapshot = capture_submission(root, validation_id)
    value = dict(job_id=job_id, validation_id=validation_id, snapshot=snapshot, recorded_at=time.time())
    _atomic(target, value)
    return value


def register_artifact(root, args):
    path = Path(args['path']).expanduser()
    path = (path if path.is_absolute() else Path(root) / path).resolve()
    if not _path(path).is_file():
        raise ValueError('成果文件尚不存在，未登记为已完成。')
    job_id = args.get('job_id')
    state = _read(Path(root) / '.solver-integration/state.json')
    if job_id and job_id not in state.get('jobs', {}):
        raise ValueError('该作业未登记在本对话，未将成果归入其他工程。')
    value = dict(path=str(path), label=str(args['label']).strip(), job_id=job_id,
                 category=args.get('category') or '交付文件', sha256=_file_hash(path), size=_path(path).stat().st_size,
                 mtime_ns=_path(path).stat().st_mtime_ns)
    if not value['label']:
        raise ValueError('请给成果一个清楚的名称。')
    artifact_id = _digest(dict(path=str(path), job_id=job_id))[:24]
    _atomic(_base(root) / 'artifacts' / (artifact_id + '.json'), value)
    return dict(ok=True, summary='已登记真实成果及来源摘要。', artifact_id=artifact_id, artifact=value,
                engineering=reconcile(root))


def _records(root, folder):
    return [_read(path) for path in sorted(_path(_base(root) / folder).glob('*.json'))]


def _catalogs(root):
    records = {}
    for path in _path(Path(root) / '.particraft/results').glob('*/*/*/catalog.json'):
        catalog = _read(path)
        job_id = catalog.get('job_id')
        if job_id and (job_id not in records or path.stat().st_mtime_ns > records[job_id][0]):
            records[job_id] = (path.stat().st_mtime_ns, _normal(path), catalog)
    return records


def _readonly_result_sources(root):
    """Project the public reader's admitted ledger, never infer job ownership.

    Kept stdlib-only for the native Python process. These checks mirror the
    existing readonly panel admission; uncached navigation reauthenticates via
    ResultReader rather than trusting a catalog or a handwritten tree action.
    """
    root = Path(root).resolve()
    folder = root / '.particraft/result-sources'
    def digest(value):
        return isinstance(value, str) and len(value) == 64 and all(c in '0123456789abcdef' for c in value)
    def text(value):
        return isinstance(value, str) and bool(value.strip())
    sources = []
    for path in sorted(_path(folder).glob('*.json')):
        source = _read(path)
        job_id = source.get('job_id')
        if not text(job_id) or path.name != hashlib.sha256(job_id.encode()).hexdigest() + '.json':
            continue
        manifest_path = folder / path.with_suffix('.manifest.json').name
        try:
            # resolve() follows links/junctions; an ordinary lexical prefix
            # cannot authorize files from another project's result ledger.
            if not all(Path(_normal(item)).resolve().is_relative_to(root) and _path(item).is_file()
                       for item in (path, manifest_path)):
                continue
            if (not isinstance(source.get('manifest_path'), str)
                    or Path(_normal(source['manifest_path'])).resolve() != manifest_path.resolve()):
                continue
        except (OSError, ValueError, RuntimeError):
            continue
        manifest = _read(manifest_path)
        provenance = manifest.get('provenance')
        solver, profile = source.get('solver'), source.get('profile')
        datasets = manifest.get('datasets')
        if (source.get('schema') != 'particraft-readonly-result-source/v1'
                or source.get('read_only') is not True or source.get('job_status') != 'succeeded'
                or not text(source.get('workspace_id')) or source.get('geometry_association') != 'unbound'
                or not digest(source.get('manifest_revision')) or not digest(source.get('input_digest'))
                or not isinstance(solver, dict) or not all(text(solver.get(k)) for k in ('id', 'version', 'build'))
                or not isinstance(profile, dict) or not all(text(profile.get(k)) for k in ('id', 'version'))
                or not digest(profile.get('schema_sha256')) or not isinstance(provenance, dict)
                or manifest.get('job_id') != job_id or manifest.get('complete') is not True
                or manifest.get('revision') != source['manifest_revision']
                or provenance.get('input_digest') != source['input_digest']
                or provenance.get('solver') != solver or provenance.get('profile') != profile
                or not isinstance(datasets, list) or not datasets
                or not all(isinstance(item, dict) and text(item.get('id')) for item in datasets)):
            continue
        sources.append(dict(source, manifest_path=_normal(manifest_path.resolve()), ledger_path=_normal(path)))
    selected = _read(folder / 'current.json').get('job_id')
    return sorted(sources, key=lambda value: value['job_id'] == selected)


def _job_status(root, job_id, saved, snapshot, state):
    receipt = _read(_base(root) / 'job-status' / (_identifier(job_id) + '.json'))
    actual = receipt.get('job') or {}
    expected_solver = snapshot.get('solver') or state.get('solver')
    received_solver = receipt.get('solver')
    same_solver = not expected_solver
    if isinstance(expected_solver, dict) and isinstance(received_solver, dict):
        # Input envelopes also carry descriptor_revision; the installed solver
        # identity receipt historically has only id/version/build. Compare all
        # three stable identity fields without dropping an expected build.
        same_solver = all(expected_solver.get(key) == received_solver.get(key) for key in ('id', 'version', 'build'))
        if received_solver.get('descriptor_revision') is not None:
            same_solver = same_solver and received_solver['descriptor_revision'] == (
                expected_solver.get('descriptor_revision') or state.get('descriptor_revision'))
    try:
        newer = float(receipt.get('checked_at', 0)) >= float(saved.get('status_checked_at', 0))
    except (TypeError, ValueError):
        newer = False
    if (newer and receipt.get('job_id') == job_id and actual.get('job_id') == job_id
            and receipt.get('status') == actual.get('status') and isinstance(receipt.get('status'), str)
            and same_solver):
        return receipt['status']
    return saved.get('status', 'queued')


def _manifest_key(root, value):
    path = Path(_normal(value))
    return _normal((path if path.is_absolute() else Path(root) / path).resolve())


def _assigned_discretizations(root, analyses, bindings, jobs):
    records = [item for analysis in analyses.values()
               for item in list(analysis.get('discretizations') or []) + list(analysis.get('discretization_history') or [])]
    records += [item for job_id, binding in bindings.items() if job_id in jobs
                for item in (binding.get('snapshot') or {}).get('discretizations', [])]
    assigned, pending = set(), list(records)
    while pending:
        item = pending.pop()
        if not item.get('manifest_path'):
            continue
        path = _manifest_key(root, item['manifest_path'])
        if path in assigned:
            continue
        assigned.add(path)
        try:
            # A changed file cannot establish new historical dependencies.
            # Keep its direct ownership but don't silently follow replacement
            # contents as the input to an older computation.
            if item.get('sha256') and _file_hash(path) != item['sha256']:
                continue
            source = _read(path).get('source') or {}
            background = (source.get('grid_source') or {}).get('path')
            if background:
                pending.append(dict(manifest_path=background,
                                    sha256=(source.get('grid_source') or {}).get('manifest_sha256')))
        except OSError:
            continue
    return assigned


def _freshness(root, snapshot, analysis, document):
    if not snapshot or not snapshot.get('input_sha256'):
        return 'unknown', ['历史计算缺少冻结来源，未关联当前模型。']
    status, reasons = _source_freshness(root, snapshot.get('geometry', []), document, snapshot.get('discretizations', []))
    if analysis and _digest(_relation_semantics(analysis.get('relations', []))) != _digest(_relation_semantics(snapshot.get('relations', []))):
        return 'stale', ['当前分析的对象关系已调整。']
    for relation in snapshot.get('relations', []):
        relation_status, relation_reasons = _source_freshness(root, relation.get('source_geometry', []), document, snapshot.get('discretizations', []))
        if relation_status == 'stale':
            return relation_status, relation_reasons
    if analysis and _digest([dict(document=item.get('document'), objects=item.get('objects')) for item in analysis.get('geometry', [])]) != _digest([dict(document=item.get('document'), objects=item.get('objects')) for item in snapshot.get('geometry', [])]):
        return 'stale', ['当前分析的几何来源已调整。']
    if analysis and sorted(_lineage_discrete_identity(root, item) for item in analysis.get('discretizations', [])) != sorted(
            _lineage_discrete_identity(root, item) for item in snapshot.get('discretizations', [])):
        return 'stale', ['当前分析的离散方案已调整。']
    for discrete in snapshot.get('discretizations', []):
        try:
            current = _discrete(root, discrete['manifest_path'], document)
        except (OSError, ValueError):
            return 'stale', ['来源离散文件已不存在或无法核验。']
        if current['sha256'] != discrete['sha256'] or current['freshness'] == 'stale':
            return 'stale', ['来源离散或其几何已修改。']
        if discrete.get('data_signature') and current.get('data_signature') != discrete['data_signature']:
            return ('stale', ['来源离散的实际数组内容已修改。']) if current.get('data_signature') else (
                'unknown', ['来源离散数组的文件状态已变化，等待完整内容摘要核验。'])
    if analysis and analysis.get('parameters_sha256') and analysis['parameters_sha256'] != snapshot['parameters_sha256']:
        return 'stale', ['当前物理或求解设置已修改。']
    return status, reasons


def _lineage_discrete_identity(root, item):
    if item.get('data_signature'):
        return ('data', item['data_signature'])
    try:
        if _file_hash(item['manifest_path']) == item.get('sha256'):
            current = _discrete(root, item['manifest_path'])
            if current.get('data_signature'):
                return ('data', current['data_signature'])
    except (OSError, ValueError):
        pass
    return ('manifest', item.get('sha256') or '', item.get('manifest_path') or '')


def _discrete_node(root, discrete, parent, scope, document, current_slot=False):
    valid = True
    try:
        current = _discrete(root, discrete['manifest_path'], document)
        if current['sha256'] != discrete['sha256']:
            valid = False
            current.update(freshness='stale', reasons=['离散文件内容已变化，不能把当前文件当作原版本。'])
        elif discrete.get('data_signature') and current.get('data_signature') != discrete['data_signature']:
            valid = False
            current.update(freshness='stale' if current.get('data_signature') else 'unknown',
                           reasons=['离散数组内容或文件状态已变化，需要核对完整数据。'])
    except (OSError, ValueError):
        valid = False
        current = dict(freshness='unknown', reasons=['离散产物暂不可用。'])
    count = discrete.get('particle_count') if discrete.get('particles') else discrete.get('cell_count')
    action = (dict(type='show_discretization', manifest_path=discrete['manifest_path']) if valid else
              dict(type='details', section='discretization', manifest_path=discrete['manifest_path'], expected_sha256=discrete.get('sha256')))
    identity = dict(slot=_discrete_slot(discrete)) if current_slot else dict(path=discrete['manifest_path'], sha256=discrete.get('sha256'))
    return dict(id=scope + ':discrete:' + _digest(identity)[:16],
                parent=parent, kind='particles' if discrete.get('particles') else 'grid',
                label=('求解网格与初始物质点' if discrete.get('role') == 'solver_input_preview' and discrete.get('particles')
                       else '内部粒子' if discrete.get('particles') else '背景网格'),
                status=current['freshness'], detail='；'.join(current['reasons']) or (f'{count:,} 个' if isinstance(count, int) else ''),
                action=action, source=discrete['source'],
                current_source_geometry=current.get('current_source_geometry', []) if valid else [])


def _geometry_document_nodes(root, document):
    """Separate open native documents by identity, never by object labels."""
    documents = document.get('documents', [])
    if len(documents) < 2:
        return []
    candidates = []
    for item in documents:
        name = item.get('name')
        if not name or sum(other.get('name') == name for other in documents) != 1:
            continue
        source = dict(document=name)
        identity = dict(document=name)
        if item.get('path'):
            source['path'] = item['path']
            identity = dict(path=os.path.normcase(_manifest_key(root, item['path'])))
        if item.get('uid'):
            source['document_uid'] = item['uid']
            identity['document_uid'] = item['uid']
        candidates.append((identity, source, item.get('label') or name))
    nodes = []
    for identity, source, label in candidates:
        # Opening a native file twice can preserve its UID. Only that ambiguous
        # case also needs the actual, document-scoped native Name.
        if sum(other == identity for other, _, _ in candidates) > 1:
            identity = dict(identity, document=source['document'])
        nodes.append(dict(id='geometry-document:' + _digest(identity)[:24], parent='geometry',
                          kind='geometry_document', label=label, source=source, collapsed=True))
    return nodes


def reconcile(root: Path, document: dict | None = None) -> dict:
    root = Path(root).resolve()
    document = _document(root, document)
    state = _read(root / '.solver-integration/state.json')
    analyses = {item['analysis_id']: item for item in _records(root, 'analyses') if item.get('analysis_id')}
    bindings = {item['job_id']: item for item in _records(root, 'jobs') if item.get('job_id')}
    nodes = [dict(id='engineering-root', parent=None, kind='engineering', label='建模对话'),
             dict(id='geometry', parent='engineering-root', kind='geometry', label='几何与装配')]
    document_nodes = _geometry_document_nodes(root, document)
    nodes.extend(document_nodes)
    document_parents = {item['source']['document']: item['id'] for item in document_nodes}
    catalogs = _catalogs(root)
    jobs = state.get('jobs', {})
    owned_results = set()
    unbound = [key for key in jobs if not (bindings.get(key, {}).get('snapshot') or {}).get('analysis_id')]
    if unbound:
        analyses['unlinked-analysis'] = dict(analysis_id='unlinked-analysis', label='已有计算', geometry=[], discretizations=[])
    assigned = _assigned_discretizations(root, analyses, bindings, jobs)
    independent = []
    for path in _path(root / 'discretization').glob('*/manifest.json'):
        try:
            discrete = _discrete(root, path, document)
            if _manifest_key(root, discrete['manifest_path']) not in assigned:
                independent.append(discrete)
        except (OSError, ValueError):
            continue
    for analysis_id, analysis in sorted(analyses.items(), key=lambda item: (item[1].get('updated_at', 0), item[0])):
        parent = 'analysis:' + analysis_id
        status, reasons = _source_freshness(root, analysis.get('geometry', []), document, analysis.get('discretizations', []))
        nodes.append(dict(id=parent, parent='engineering-root', kind='analysis', label=analysis['label'],
                          status=status, detail='；'.join(reasons), source=analysis.get('geometry', []),
                          action=dict(type='details', analysis_id=analysis_id)))
        parameters = analysis.get('parameters') or {}
        def section_for(key):
            return ('discretization' if key in {'grid', 'mesh', 'particles'} else
                    'solver_settings' if key in {'solver', 'output', 'simulation', 'time', 'numerics'} else 'physics')
        sections = {section_for(key) for key in parameters}
        current_discrete, replaced_discrete = _coalesce_discrete(analysis.get('discretizations', []))
        frozen_discrete = [item for job_id, binding in bindings.items() if job_id in jobs
                           and (binding.get('snapshot') or {}).get('analysis_id') == analysis_id
                           for item in (binding.get('snapshot') or {}).get('discretizations', [])]
        old_discrete = _unique_discrete(list(analysis.get('discretization_history') or []) + replaced_discrete + frozen_discrete,
                                       exclude=current_discrete)
        if current_discrete or old_discrete:
            sections.add('discretization')
        if analysis.get('relations'):
            sections.add('physics')
        for category, label in [('discretization', '离散'), ('physics', '物理设置'), ('solver_settings', '求解设置')]:
            if category in sections:
                nodes.append(dict(id=parent + ':' + category, parent=parent, kind=category, label=label,
                                  action=dict(type='details', analysis_id=analysis_id, section=category)))
        for stage, label in [('physics', '此前工况'), ('solver_settings', '此前求解设置')]:
            versions = [item for item in analysis.get('stage_history', []) if item.get('stage') == stage]
            if not versions or stage not in sections:
                continue
            history_id = parent + ':' + stage + ':history'
            nodes.append(dict(id=history_id, parent=parent + ':' + stage, kind='history', label=label, collapsed=True))
            for version in versions:
                nodes.append(dict(id=history_id + ':' + version['sha256'][:16], parent=history_id, kind='stage_version',
                                  label='工况记录' if stage == 'physics' else '求解设置记录',
                                  action=dict(type='details', analysis_id=analysis_id, section=stage,
                                              version_sha256=version['sha256'])))
        for index, relation in enumerate(analysis.get('relations', [])):
            references = relation['source_geometry']
            relation_status, relation_reasons = _source_freshness(root, references, document, analysis.get('discretizations', []))
            current_references = _current_source_references(root, references, document)
            action = (dict(type='select_geometry', source_geometry=current_references) if current_references else
                      dict(type='details', analysis_id=analysis_id, section='physics'))
            if current_references and len({item['document'] for item in current_references}) == 1:
                action.update(document=current_references[0]['document'], objects=sorted({name for item in current_references for name in item['objects']}))
            nodes.append(dict(id=parent + ':relation:' + str(index), parent=parent + ':physics', kind='relation',
                              label=relation['label'], relation_kind=relation['kind'], status=relation_status,
                              detail='；'.join(relation_reasons), action=action, source=references))
        # Complete native parameters stay in the analysis record/details tool.
        # A parameter is not a modeling stage and never gets its own branch.
        discrete_history = parent + ':discretization:history'
        if old_discrete:
            nodes.append(dict(id=discrete_history, parent=parent + ':discretization', kind='history',
                              label='此前离散', collapsed=True))
        all_discrete = [(item, parent + ':discretization') for item in current_discrete]
        all_discrete += [(item, discrete_history) for item in old_discrete]
        for discrete, discrete_parent in all_discrete:
            nodes.append(_discrete_node(root, discrete, discrete_parent, parent, document,
                                        current_slot=discrete_parent == parent + ':discretization'))
        own_jobs = [key for key in jobs if ((bindings.get(key, {}).get('snapshot') or {}).get('analysis_id') == analysis_id
                                           or analysis_id == 'unlinked-analysis' and key in unbound)]
        if not own_jobs:
            continue
        calculations = parent + ':calculations'
        nodes.append(dict(id=calculations, parent=parent, kind='calculations', label='计算与结果'))
        own_jobs.sort(key=lambda key: bindings.get(key, {}).get('recorded_at', 0))
        history = calculations + ':history'
        if len(own_jobs) > 1:
            nodes.append(dict(id=history, parent=calculations, kind='history', label='历史计算', collapsed=True))
        for index, job_id in enumerate(own_jobs):
            saved = jobs[job_id]
            snapshot = (bindings.get(job_id) or {}).get('snapshot') or {}
            freshness, reasons = _freshness(root, snapshot, analysis, document)
            # An explicitly empty association is different from missing history
            # or a saved source whose current identity cannot be verified.
            association = (dict(engineering_association='unrecorded')
                           if 'analysis_id' in snapshot and snapshot['analysis_id'] is None
                           and snapshot.get('geometry') == [] and snapshot.get('discretizations') == [] else {})
            job_node = 'job:' + job_id
            node_parent = calculations if index == len(own_jobs) - 1 else history
            nodes.append(dict(id=job_node, parent=node_parent, kind='job', label=saved.get('title') or '计算任务',
                              status=_job_status(root, job_id, saved, snapshot, state), freshness=freshness, detail='；'.join(reasons), job_id=job_id,
                              geometry_snapshots=[item for item in snapshot.get('geometry', []) if item.get('snapshot_geometry_available')],
                              action=dict(type='details', job_id=job_id), **association))
            manifest_path = root / 'results' / job_id / 'result-manifest.json'
            catalog = catalogs.get(job_id)
            manifest = _read(manifest_path)
            if not manifest and catalog:
                manifest = _read(catalog[2].get('manifest_path', ''))
            if manifest.get('datasets'):
                owned_results.add((job_id, manifest.get('revision')))
                action = dict(type='show_result', job_id=job_id)
                if catalog:
                    action['catalog_path'] = catalog[1]
                nodes.append(dict(id=job_node + ':result', parent=job_node, kind='result', label='云图与结果',
                                  status=freshness, detail='；'.join(reasons), action=action, job_id=job_id,
                                  manifest_revision=manifest.get('revision'),
                                   geometry_snapshots=[item for item in snapshot.get('geometry', []) if item.get('snapshot_geometry_available')],
                                   **association))
    for source in _readonly_result_sources(root):
        job_id, revision = source['job_id'], source['manifest_revision']
        if (job_id, revision) in owned_results:
            continue
        # A historical source is a result reference, not a new job, analysis,
        # CAD snapshot or permission to mutate the originating workspace.
        nodes.append(dict(id='readonly-result:' + _digest([job_id, revision])[:24],
            parent='engineering-root', kind='result', label=source.get('title') or '只读历史结果',
            status=source['job_status'], read_only=True, geometry_association='unbound',
            detail='已核验的历史结果；未关联当前几何或离散。', job_id=job_id, manifest_revision=revision,
            source=source, action=dict(type='show_result', job_id=job_id, manifest_revision=revision,
                                       manifest_path=source['manifest_path'], read_only=True)))
    if independent:
        archive_id = 'unfiled-artifacts'
        for discrete in independent:
            value = _discrete_node(root, discrete, archive_id, archive_id, document)
            references = value.get('current_source_geometry') or []
            owners = {item['document'] for item in references}
            if value['status'] == 'current' and len(owners) == 1 and next(iter(owners)) in document_parents:
                value.update(parent=document_parents[next(iter(owners))], calculation_association='unbound')
            elif not any(item['id'] == archive_id for item in nodes):
                nodes.append(dict(id=archive_id, parent='engineering-root', kind='history', label='未归档成果', collapsed=True,
                                  detail='尚未关联分析的实际离散，保留供 Agent 整理，不自动作为新分析。'))
            nodes.append(value)
    artifact_records = _records(root, 'artifacts')
    bound_content = {(_manifest_key(root, item['path']), item.get('sha256')) for item in artifact_records
                     if item.get('path') and item.get('job_id') in jobs}
    for artifact in artifact_records:
        if not artifact.get('path'):
            continue
        job_id = artifact.get('job_id')
        if not job_id and (_manifest_key(root, artifact['path']), artifact.get('sha256')) in bound_content:
            continue
        parent = 'job:' + job_id if job_id in jobs else 'unfiled-artifacts'
        if parent == 'unfiled-artifacts' and not any(item['id'] == parent for item in nodes):
            nodes.append(dict(id=parent, parent='engineering-root', kind='history', label='未归档成果', collapsed=True,
                              detail='尚未声明分析或计算来源的实际文件，保留供 Agent 整理。'))
        job_snapshot = (bindings.get(job_id) or {}).get('snapshot') or {}
        job_analysis = analyses.get(job_snapshot.get('analysis_id'))
        freshness, source_reasons = _freshness(root, job_snapshot, job_analysis, document) if job_id in jobs else (
            'unknown', ['未声明或未核验计算来源。'])
        available = _path(artifact['path']).is_file()
        unchanged = available and _file_hash(artifact['path']) == artifact['sha256']
        detail = ('成果文件内容已更改，登记的原内容摘要保留。' if available and not unchanged else artifact.get('category')) or ''
        if source_reasons:
            detail = '；'.join([detail, *source_reasons]).strip('；')
        nodes.append(dict(id='artifact:' + _digest(dict(path=artifact['path'], job_id=job_id))[:24], parent=parent,
                          kind='artifact', label=artifact['label'], status=('current' if unchanged else 'stale') if available else 'unknown',
                          job_id=job_id if job_id in jobs else None, freshness=freshness, detail=detail,
                          action=dict(type='open_artifact', path=artifact['path']), source=artifact))
    value = dict(schema=SCHEMA, title='工程树', nodes=nodes)
    with _lock(root):
        target = _base(root) / 'tree.json'
        previous = _read(target)
        comparable = {key: item for key, item in previous.items() if key != 'revision'}
        if comparable == value:
            return previous
        value['revision'] = int(previous.get('revision', 0)) + 1
        _atomic(target, value)
    return value


def invoke(root, name, args):
    if name == 'get_engineering_state':
        analysis_id = args.get('analysis_id')
        full = None
        if analysis_id is not None:
            analysis_id = _identifier(analysis_id)
            full_path = _base(root) / 'analyses' / (analysis_id + '.json')
            full = _read(full_path)
            if not full or full.get('analysis_id') != analysis_id:
                raise ValueError('找不到该分析或其真实记录暂不可读取；未返回其他分析或最近工况。')
        records = []
        for path in sorted(_path(_base(root) / 'analyses').glob('*.json')):
            value = _read(path)
            if not value.get('analysis_id') or value['analysis_id'] != path.stem:
                continue
            current, _ = _coalesce_discrete(value.get('discretizations', []))
            records.append(dict(analysis_id=value['analysis_id'], label=value.get('label'), path=_normal(path),
                                stage_revisions=dict(geometry=_digest(_geometry_semantics(value.get('geometry', []))),
                                    discretization=_digest(sorted(_discrete_identity(item) for item in current)),
                                    physics=_digest(_stage_data(value, 'physics')),
                                    solver_settings=_digest(_stage_data(value, 'solver_settings'))),
                                current=dict(geometry_sources=len(value.get('geometry', [])),
                                    discrete_slots=len(current), relations=len(value.get('relations', [])),
                                    has_parameters=bool(value.get('parameters')),
                                    previous_discrete_versions=len(value.get('discretization_history', [])),
                                    previous_setting_versions=len(value.get('stage_history', [])))))
        result = dict(ok=True, summary='已按实际模型、离散、计算及成果整理工程树。', engineering=reconcile(root),
                      analysis_records=records)
        if full is not None:
            result.update(analysis=full, analysis_path=str(full_path.resolve()))
        return result
    if name == 'register_analysis_plan':
        return register_analysis(root, args)
    if name == 'register_engineering_artifact':
        return register_artifact(root, args)
    raise ValueError('未知工程管理操作。')
