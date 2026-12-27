"""Host display indexes over registered originals; never ResultManifest edits.

PVD supplies time/phase and immutable artifact references. Only the selected
VTU header is read; other frames are decoded and checked when requested.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import posixpath
import subprocess
import xml.etree.ElementTree as ET


def _ref(artifact):
    return {key: artifact[key] for key in ('artifact_id', 'sha256')}


def _id(pvd, artifact, time, phase):
    raw = json.dumps([_ref(pvd), _ref(artifact), time, phase], sort_keys=True, separators=(',', ':'))
    return 'vtu-' + hashlib.sha256(raw.encode()).hexdigest()[:24]


def same_time(left, right):
    """Same physical time using the installed public pose reader tolerance."""
    return (set(left) == set(right) == {'time'} and isinstance(left['time'], (int, float))
            and isinstance(right['time'], (int, float))
            and math.isclose(left['time'], right['time'], rel_tol=1e-10, abs_tol=1e-10))


def discover(client, manifest, directory, asset_loader):
    """Metadata only: no VTU downloads, numeric reads or filename time guesses."""
    artifacts = manifest.get('artifacts', [])
    pvds = [item for item in artifacts if PurePosixPath(item.get('display_name', '')).suffix.lower() == '.pvd']
    if not pvds: return dict(sources=[], issues=[])
    effective = (manifest.get('provenance') or {}).get('effective_parameters')
    if not effective: return dict(sources=[], issues=['PVD缺少公开有效参数，无法核对材料相。'])
    parameters = client.artifact_json(effective).get('parameters', {})
    enabled = [phase for key, phase in (('particles', 'solid'), ('water', 'water'))
               if parameters.get(key, {}).get('enabled') is True]
    by_name = {}
    for artifact in artifacts: by_name.setdefault(artifact.get('display_name'), []).append(artifact)
    sources, issues, seen = {}, [], set()
    for pvd in pvds:
        previous_sources, previous_seen = deepcopy(sources), set(seen)
        try:
            path = asset_loader(client, pvd, Path(directory) / 'pvd', '.pvd')
            raw = Path(path).read_bytes()
            if b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper(): raise ValueError('PVD不支持DTD或实体声明。')
            document = ET.fromstring(raw)
            if document.tag != 'VTKFile' or document.get('type') != 'Collection': raise ValueError('PVD不是VTK Collection。')
            for item in document.findall('./Collection/DataSet'):
                time = float(item.attrib['timestep'])
                relative = item.attrib['file']
                if not math.isfinite(time): raise ValueError('PVD时间不是有限数值。')
                if '\\' in relative or ':' in relative or PurePosixPath(relative).is_absolute(): raise ValueError('PVD引用不是相对登记资产。')
                target = posixpath.normpath(posixpath.join(str(PurePosixPath(pvd['display_name']).parent), relative))
                matches = by_name.get(target, [])
                if target.startswith('../') or len(matches) != 1: raise ValueError('PVD引用缺失或不唯一。')
                if PurePosixPath(target).suffix.lower() != '.vtu' or item.get('part', '0') != '0':
                    raise ValueError('当前完整源读取器支持单份VTU，不支持PVTU或multipart。')
                group = item.get('group', '')
                phase = group if group in ('solid', 'water') else enabled[0] if len(enabled) == 1 else 'points'
                if group in ('solid', 'water') and group not in enabled: raise ValueError('PVD材料相与公开有效参数不一致。')
                artifact = matches[0]
                identity = (phase, time, artifact['artifact_id'])
                if identity in seen: continue
                seen.add(identity)
                source = sources.setdefault(phase, dict(id='vtu:' + phase, kind='host-derived-pvd-vtu',
                    phase=phase, format_id='mpm.native.vtu', server_manifest_revision=manifest['revision'],
                    job_id=manifest['job_id'], samples=[]))
                if any(value['coordinates']['time'] == time for value in source['samples']):
                    raise ValueError('同一材料相/时间存在多个VTU，未猜测multipart语义。')
                source['samples'].append(dict(id=_id(pvd, artifact, time, phase), coordinates=dict(time=time),
                    artifact=_ref(artifact), source_pvd=_ref(pvd)))
        except (ValueError, KeyError, ET.ParseError) as error:
            sources, seen = previous_sources, previous_seen
            issues.append(str(error))
    for source in sources.values(): source['samples'].sort(key=lambda item: item['coordinates']['time'])
    return dict(sources=list(sources.values()), issues=issues)


def metadata(path, phase, published_fields, directory, solver_id=None):
    from .full_results import runtime_helper
    from .native_geometry import atomic_json
    helper, installation = runtime_helper(solver_id)
    request = dict(source_path=str(path), phase=phase, published_fields=published_fields,
                   installation=str(installation))
    key = hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()
    request_path = Path(directory) / 'metadata' / (key + '.json')
    atomic_json(request_path, request)
    sub_env = dict(os.environ)
    for blas_key in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS'):
        sub_env.setdefault(blas_key, '1')
    result = subprocess.run([helper['python'], '-I', '-X', 'utf8', helper['worker'], '--metadata',
        str(request_path)], capture_output=True, text=True, encoding='utf8', env=sub_env,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode: raise ValueError('公开VTU元数据读取失败：' + (result.stderr or result.stdout)[-2000:])
    return json.loads(result.stdout)


def prepare(client, manifest, dataset, ordered, args, directory, asset_loader):
    """Select a distinct display source, retaining published datasets verbatim."""
    from .full_results import UNIFIED_SOLVER, UNIFIED_SNAPSHOT

    requested = args.get('source_format', 'auto')
    solver = (manifest.get('provenance') or {}).get('solver') or manifest.get('solver') or {}
    if solver.get('id') == UNIFIED_SOLVER and requested in ('auto', UNIFIED_SNAPSHOT):
        return dataset, ordered, None, []
    if requested not in ('auto', 'mpm.native.npz', 'mpm.native.vtu'): raise ValueError('未知的结果来源格式。')
    if requested == 'mpm.native.npz':
        for sample in ordered:
            if not any(r.get('format_id') == requested for r in sample['representations']):
                raise ValueError('所选序列没有公开NPZ来源。')
        return dataset, ordered, None, []
    # Explicit preview budgets retain the existing published preview contract.
    if requested == 'auto' and args.get('display_budget') is not None: return dataset, ordered, None, []
    already_vtu = all(any(r.get('format_id') == 'mpm.native.vtu' for r in item['representations']) for item in ordered)
    if already_vtu: return dataset, ordered, None, []
    found = discover(client, manifest, directory, asset_loader)
    requested_id = str(args.get('dataset_id', ''))
    phase = requested_id[4:] if requested_id.startswith('vtu:') else dataset['id']
    candidate = next((item for item in found['sources'] if item['phase'] == phase), None)
    if candidate is None:
        if requested == 'mpm.native.vtu' or str(args.get('dataset_id', '')).startswith('vtu:'):
            raise ValueError('没有可核对的该材料相完整VTU来源。' + '；'.join(found['issues']))
        return dataset, ordered, None, found['issues']
    if args.get('display_budget') is not None: raise ValueError('派生VTU完整源暂不提供服务器预览；可完整显示或显式选择NPZ预览。')
    selected_id = args.get('sample_id')
    if selected_id and not any(item['id'] == selected_id for item in candidate['samples']):
        original = next((item for item in ordered if item['id'] == selected_id), None)
        matches = [item for item in candidate['samples'] if original and same_time(item['coordinates'], original['coordinates'])]
        if len(matches) != 1: raise ValueError('所引用公开样本没有唯一同时间的完整VTU来源。')
        selected_id = matches[0]['id']
    index = args.get('frame_index', len(candidate['samples']) - 1)
    if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(candidate['samples']): raise ValueError('完整VTU帧序号越界。')
    chosen = next((item for item in candidate['samples'] if item['id'] == selected_id), None) if selected_id else candidate['samples'][index]
    if chosen is None: raise ValueError('样本不属于所选完整VTU来源。')
    path = asset_loader(client, chosen['artifact'], Path(directory) / 'originals', '.vtu')
    solver = (manifest.get('provenance') or {}).get('solver') or manifest.get('solver') or {}
    header = metadata(path, candidate['phase'], dataset['fields'], directory, solver.get('id'))
    fields = header['fields']
    field_id = args.get('field_id')
    if (requested == 'auto' and not requested_id.startswith('vtu:') and field_id
            and not any(field['id'] == field_id for field in fields)):
        # Auto can select a real compatible published representation, but may
        # not trade a full source for an output-strided subset without saying
        # so. Match physical time, never equal frame numbers across cadences.
        originals = [sample for sample in ordered if same_time(sample.get('coordinates', {}), chosen['coordinates'])
                     and field_id in sample.get('field_ids', [])]
        if len(originals) == 1:
            representations = [representation for representation in originals[0]['representations']
                if representation.get('format_id') == 'mpm.native.npz' and not representation.get('lossy')
                and field_id in representation.get('field_ids', originals[0]['field_ids'])]
            counts = [representation.get('metadata', {}).get('entity_count') for representation in representations]
            # Existing mixed-format sequences retain their explicit source
            # contract; all-NPZ published sequences are unambiguous here.
            npz_sequence = all(sample.get('representations') and all(
                representation.get('format_id') == 'mpm.native.npz' for representation in sample['representations'])
                for sample in ordered)
            original_id = args.get('sample_id')
            original_index = args.get('frame_index', len(ordered)-1)
            original_selected = next((sample for sample in ordered if sample['id'] == original_id), None) if original_id else (
                ordered[original_index] if type(original_index) is int and 0 <= original_index < len(ordered) else None)
            if (npz_sequence and original_selected == originals[0] and len(representations) == 1
                    and type(counts[0]) is int and counts[0] == header['entity_count']):
                return dataset, ordered, None, found['issues'] + [
                    '完整VTU未保存所选场；已选择同物理时刻、同完整点数的公开NPZ原始场，保留真实来源身份。']
            if representations:
                raise ValueError('完整VTU未保存所选场；公开NPZ含该场，但尚未核对为同完整点数的来源。'
                                 '可显式选择source_format=mpm.native.npz，或选择完整VTU实际保存的场；未静默改场或抽样。')
    result = []
    for entry in candidate['samples']:
        sample = dict(id=entry['id'], coordinates=entry['coordinates'], field_ids=[field['id'] for field in fields],
            field_availability='verified-selected-header' if entry['id'] == chosen['id'] else 'verify-on-selected-read',
            topology_revision=hashlib.sha256(json.dumps(entry, sort_keys=True).encode()).hexdigest(),
            representations=[dict(format_id='mpm.native.vtu', format_version='1.0.0', lossy=False,
                artifact=entry['artifact'], metadata=dict(source_pvd=entry['source_pvd'], phase=candidate['phase'],
                    **(dict(entity_count=header['entity_count']) if entry['id'] == chosen['id'] else {})))])
        poses = [item for item in ordered if same_time(item.get('coordinates', {}), entry['coordinates'])
                 and any(r.get('format_id') == 'mpm.native.npz' for r in item.get('representations', []))]
        if len(poses) == 1:
            sample['pose_source'] = dict(dataset={key: dataset[key] for key in ('id', 'fields')}, sample=poses[0],
                representation=next(r for r in poses[0]['representations'] if r.get('format_id') == 'mpm.native.npz'))
        result.append(sample)
    source = dict(candidate, selected_sample_id=chosen['id'], metadata_source=chosen['artifact'],
        metadata_path=str(path),
        published_fields=dataset['fields'],
        field_metadata_scope='Selected VTU header; other frames are verified only when read',
        server_dataset_id=dataset['id'], original_requested_sample_id=args.get('sample_id'))
    return dict(id=candidate['id'], label=dataset.get('label', dataset['id']) + ' · 完整VTU源',
                fields=fields, axes=dataset.get('axes', [])), result, source, found['issues']


def validate(client, manifest, request, directory, asset_loader):
    """Re-establish owned PVD and selected-header bindings before lazy fetch."""
    source = request['display_source']
    if source.get('server_manifest_revision') != manifest['revision'] or source.get('job_id') != manifest['job_id']:
        raise ValueError('完整显示源与真实作业版本不一致。')
    found = discover(client, manifest, directory, asset_loader)
    candidate = next((item for item in found['sources'] if item['id'] == source.get('id')), None)
    if candidate is None or candidate['samples'] != source.get('samples'): raise ValueError('完整显示源与登记PVD引用不一致。')
    if source.get('metadata_source') not in [item['artifact'] for item in candidate['samples']]:
        raise ValueError('字段元数据不是登记PVD中的真实VTU来源。')
    entry = next((item for item in candidate['samples'] if item['id'] == request['sample']['id']), None)
    if entry is None or request['representation']['artifact'] != entry['artifact'] or request['sample']['coordinates'] != entry['coordinates']:
        raise ValueError('完整显示样本不是登记PVD中的真实资产/时间。')
    path = asset_loader(client, source['metadata_source'], Path(directory) / 'originals', '.vtu')
    published = next((item for item in manifest['datasets'] if item['id'] == source['server_dataset_id']), None)
    if published is None or published['fields'] != source.get('published_fields'):
        raise ValueError('完整显示来源的公开字段身份已变化。')
    solver = (manifest.get('provenance') or {}).get('solver') or manifest.get('solver') or {}
    header = metadata(path, candidate['phase'], published['fields'], directory, solver.get('id'))
    actual_fields = {field['id']: field for field in header['fields']}
    fields = request.get('source_fields', request['dataset']['fields'])
    visible = request['dataset']['fields']
    # Adding supported derived fields must not invalidate already frozen
    # catalogs. Each retained descriptor still has to match its real source.
    if (request['dataset']['id'] != candidate['id'] or len({field['id'] for field in fields}) != len(fields)
            or any(actual_fields.get(field['id']) != field for field in fields)):
        raise ValueError('完整显示字段与已核对VTU头不一致。')
    if len({field['id'] for field in visible}) != len(visible) or any(field not in fields for field in visible):
        raise ValueError('完整显示字段与已核对VTU头不一致。')
    return entry
