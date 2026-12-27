"""Public result assets -> stable local display cache -> existing CAD viewport.

Numerical field interpretation remains in the selected solver's negotiated
point-cloud representation. This adapter never guesses NPZ keys or frame names.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import math
import os
from pathlib import Path
import threading
import time
from uuid import uuid4

from . import native_geometry
from . import visual_results
from . import temporal_preview
from . import rigid_results
from . import full_results
from . import display_sources

_PREFETCH = ThreadPoolExecutor(max_workers=2, thread_name_prefix='result-asset-cache')
_PENDING = {}
_LOCK = threading.Lock()


def _hash(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def _read(path):
    return json.loads(native_geometry.fs_path(path).read_text(encoding='utf-8'))


def samples(client, dataset):
    """Resolve the authoritative complete index, including indices >128 frames."""
    index = dataset['sample_index']
    values = index.get('inline') or []
    if len(values) != index['count']:
        if not index.get('artifact'):
            raise ValueError('结果清单缺少完整样本索引，未把前128帧当作全部结果。')
        document = client.artifact_json(index['artifact'])
        values = document.get('samples', [])
    if len(values) != index['count'] or len({item['id'] for item in values}) != len(values):
        raise ValueError('结果样本索引的数量或身份不一致。')
    return values


class SnapshotView:
    """One authenticated manifest and one resolution of each index per independent view request."""

    def __init__(self, client, job_id, manifest):
        self.client = client
        self.original = manifest
        self.manifest = dict(manifest, datasets=[])
        self.job_id = job_id
        for dataset in manifest.get('datasets', []):
            if dataset.get('id') in ('solid', 'water', 'rigid_surface'):
                ordered = samples(client, dataset)
                if any(not any(rep.get('format_id') == full_results.UNIFIED_SNAPSHOT
                               and rep.get('format_version') == '1.0.0' and not rep.get('lossy')
                               for rep in item.get('representations', [])) for item in ordered):
                    raise ValueError('结果样本缺少受支持的无损快照。')
                dataset = dict(dataset, sample_index=dict(dataset['sample_index'], inline=ordered))
            self.manifest['datasets'].append(dataset)

    def results(self, job_id, revision=None):
        if job_id != self.job_id or (revision is not None and revision != self.manifest.get('revision')):
            raise ValueError('请求的作业或版本与展示清单不一致。')
        return self.manifest

    def __getattr__(self, name):
        return getattr(self.client, name)


def snapshot_view(client, job_id, args):
    from . import precision_cad, result_sources

    revision = args.get('manifest_revision')
    if revision is not None:
        if isinstance(client, (SnapshotView, result_sources.PinnedResults, result_sources.ResultReader)):
            client.results(job_id, revision=revision)
        else:
            client = result_sources.PinnedResults(client, job_id, revision)

    if (isinstance(client, SnapshotView) or args.get('appearance_path')
            or args.get('source_format', 'auto') not in ('auto', full_results.UNIFIED_SNAPSHOT)
            or str(args.get('dataset_id', '')).startswith('vtu:')
            or not precision_cad.independent() or not precision_cad.available()):
        return client
    manifest = result_sources.read_manifest(client, job_id)
    solver = (manifest.get('provenance') or {}).get('solver') or manifest.get('solver') or {}
    if solver.get('id') != full_results.UNIFIED_SOLVER:
        return client
    return SnapshotView(client, job_id, manifest)


def _asset(client, reference, directory, suffix):
    digest = reference['sha256']
    if len(digest) != 64 or any(ch not in '0123456789abcdef' for ch in digest):
        raise ValueError('结果资产缺少可核对的SHA-256。')
    reusable = getattr(client, 'local_artifact', None)
    source = reusable(reference) if reusable else None
    if source is not None:
        return source
    target = directory / (digest[:24] + suffix)
    fs_target = native_geometry.fs_path(target)
    fs_target.parent.mkdir(parents=True, exist_ok=True)
    def verified():
        with fs_target.open('rb') as stream:
            return hashlib.file_digest(stream, 'sha256').hexdigest() == digest

    if fs_target.is_file() and verified():
        return target
    client.download_artifact(reference['artifact_id'], fs_target, sha256=digest)
    if not verified():
        raise ValueError('下载的结果资产摘要不匹配。')
    return target


def decoded_display_cache(frame, directory):
    """Binary cache of the negotiated JSON, never of private solver arrays.

    Parsing all fields in a large JSON on the host's Python thread stalls Qt.
    Do that once here; the viewport then loads only positions and its selected
    field. Original representations, precision and field metadata are retained.
    """
    import numpy as np
    existing = frame.get('decoded_point_cloud_path')
    if existing and native_geometry.fs_path(existing).is_file() and hashlib.sha256(native_geometry.fs_path(existing).read_bytes()).hexdigest() == frame.get('decoded_point_cloud_sha256'):
        return frame
    raw = native_geometry.fs_path(frame['point_cloud_path']).read_bytes()
    if hashlib.sha256(raw).hexdigest() != frame['point_cloud_sha256']:
        raise ValueError('原始显示资产摘要不一致，未生成二进制显示缓存。')
    cloud = json.loads(raw.decode('utf8'))
    metadata = {key: value for key, value in cloud.items() if key not in {'positions', 'fields'}}
    arrays = dict(positions=np.asarray(cloud['positions'], dtype=np.float64))
    mapping, remaining = {}, {}
    for field_id, value in cloud['fields'].items():
        try:
            values = np.asarray(value)
        except (TypeError, ValueError):
            remaining[field_id] = value
            continue
        if values.dtype.kind not in 'biuf':
            remaining[field_id] = value
            continue
        key = 'field_' + str(len(mapping))
        mapping[field_id], arrays[key] = key, values
    header = dict(schema='particraft-decoded-point-cloud/v1', source_sha256=frame['point_cloud_sha256'],
                  cloud=metadata, field_arrays=mapping, other_fields=remaining)
    arrays['_metadata'] = np.asarray(json.dumps(header, ensure_ascii=False))
    folder = directory / 'decoded'
    native_geometry.fs_path(folder).mkdir(parents=True, exist_ok=True)
    temporary = native_geometry.fs_path(folder / (uuid4().hex[:12] + '.tmp'))
    target = folder / (frame['point_cloud_sha256'][:24] + '.npz')
    fs_target = native_geometry.fs_path(target)
    try:
        with temporary.open('wb') as stream:
            np.savez(stream, **arrays)
        digest = hashlib.sha256(temporary.read_bytes()).hexdigest()
        os.replace(temporary, fs_target)
    finally:
        temporary.unlink(missing_ok=True)
    frame.update(decoded_point_cloud_path=str(target), decoded_point_cloud_sha256=digest)
    return frame


def _frame(client, job_id, dataset, sample, directory, budget, save_source=False, max_bytes=8388608, rigid_scene=None,
           *, revision=None):
    if revision is None:
        from .result_sources import read_manifest
        revision = read_manifest(client, job_id)['revision']

    def matches(receipt):
        return (isinstance(receipt, dict) and receipt.get('manifest_revision') == revision
                and receipt.get('job_id', job_id) == job_id and receipt.get('dataset_id') == dataset['id']
                and receipt.get('sample_id') == sample['id']
                and isinstance(receipt.get('representation'), dict)
                and isinstance(receipt['representation'].get('artifact'), dict))

    target = directory / 'frames' / (_hash(sample['id'])[:24] + '.json')
    def source_assets():
        assets = []
        if save_source:
            for item in sample.get('representations', []):
                if item.get('format_id') == 'mpm.native.npz':
                    source_path = _asset(client, item['artifact'], directory / 'assets', '.npz')
                    assets.append(dict(**item['artifact'], path=str(source_path), format_id=item['format_id']))
        return assets
    if native_geometry.fs_path(target).is_file():
        value = _read(target)
        asset = native_geometry.fs_path(value.get('point_cloud_path', ''))
        if (value.get('status') == 'ready' and matches(value.get('preview'))
                and value.get('sample_id') == sample['id'] and value.get('coordinates') == sample['coordinates']
                and value.get('point_cloud_sha256') == value['preview']['representation']['artifact'].get('sha256')
                and asset.is_file()
                and hashlib.sha256(asset.read_bytes()).hexdigest() == value.get('point_cloud_sha256')):
            decoded_before = (value.get('decoded_point_cloud_path'), value.get('decoded_point_cloud_sha256'))
            decoded_display_cache(value, directory)
            if decoded_before != (value.get('decoded_point_cloud_path'), value.get('decoded_point_cloud_sha256')):
                native_geometry.atomic_json(target, value)
            if save_source:
                value['source_assets'] = source_assets()
                native_geometry.atomic_json(target, value)
            if rigid_scene and 'rigid_poses' not in value:
                value['rigid_poses'] = rigid_results.frame_poses(client, sample, rigid_scene, directory, _asset, value.get('source_assets', []))
                native_geometry.atomic_json(target, value)
            return value
    field_ids = [item['id'] for item in dataset['fields'] if item['id'] in sample['field_ids']]
    if not field_ids:
        raise ValueError('所选结果样本没有可显示的场；没有用零值补齐。')
    preview = client.preview(job_id, dict(dataset_id=dataset['id'], sample_id=sample['id'],
        field_ids=field_ids, accepted_formats=[dict(id='mpm.point-cloud.json', version='1.0.0')],
        budget=dict(max_entities=budget, max_bytes=max_bytes),
        preferences=dict(manifest_revision=revision), required_features=[]))
    if not matches(preview):
        raise ValueError('点集预览回执与所选作业、清单版本或样本不一致。')
    representation = preview['representation']
    if (representation['format_id'], representation['format_version']) != ('mpm.point-cloud.json', '1.0.0'):
        raise ValueError('求解服务没有返回协商的点集格式，原始结果仍保留。')
    cloud_path = _asset(client, representation['artifact'], directory / 'assets', '.json')
    cloud = _read(cloud_path)
    # The unified SDK binds the three-array JSON by its artifact digest and
    # supplies identity and field IDs in the versioned preview receipt.
    compact = (set(cloud) == {'positions', 'entity_ids', 'fields'}
               and representation.get('semantics') == 'point-cloud-preview'
               and set(representation.get('field_ids', [])) == set(field_ids) == set(cloud['fields'])
               and len(cloud['entity_ids']) == preview['display_count'])
    if not compact and (cloud.get('format') != 'mpm.point-cloud.json' or cloud.get('version') != '1.0.0'
                        or cloud.get('dataset_id') != dataset['id'] or cloud.get('sample_id') != sample['id']
                        or cloud.get('manifest_revision', revision) != revision or cloud.get('job_id', job_id) != job_id):
        raise ValueError('点集资产与清单中的数据集或样本身份不匹配。')
    if len(cloud.get('positions', [])) != preview['display_count']:
        raise ValueError('结果显示点数与公共预览回执不一致。')
    value = dict(status='ready', sample_id=sample['id'], coordinates=sample['coordinates'],
                 topology_revision=sample.get('topology_revision'), preview=preview,
                 point_cloud_path=str(cloud_path), point_cloud_sha256=representation['artifact']['sha256'],
                 source_assets=source_assets())
    if rigid_scene:
        value['rigid_poses'] = rigid_results.frame_poses(client, sample, rigid_scene, directory, _asset, value['source_assets'])
    decoded_display_cache(value, directory)
    native_geometry.atomic_json(target, value)
    return value


def _prefetch(client, job_id, dataset, ordered, directory, budget, max_bytes, rigid_scene=None, sequence=None, revision=None):
    for sample in ordered:
        try:
            _frame(client, job_id, dataset, sample, directory, budget, max_bytes=max_bytes,
                   rigid_scene=rigid_scene, revision=revision)
        except Exception as error:
            # A failed frame remains an explicit failed frame. Never repeat a
            # preceding image under its time coordinate or fabricate zeros.
            target = directory / 'frames' / (_hash(sample['id'])[:24] + '.json')
            native_geometry.atomic_json(target, dict(status='failed', sample_id=sample['id'], error=str(error)))
    if sequence is not None:
        try:
            frames = [_read(directory / 'frames' / (_hash(s['id'])[:24] + '.json')) for s in sequence]
            ranges = temporal_preview.sequence_ranges(frames, job_id, revision, dataset['id'])
        except Exception as error:
            ranges = dict(status='failed', error=str(error))
        native_geometry.atomic_json(directory / 'sequence-ranges.json', ranges)


def normalize_color_range(value):
    """Presentation bounds only; never clamp or rewrite numerical result values."""
    if value == 'auto': return 'auto'
    if not isinstance(value, dict) or set(value) != {'min', 'max'}:
        raise ValueError('色标范围应为auto或包含min/max的对象。')
    lower, upper = value['min'], value['max']
    try:
        valid = (all(not isinstance(x, bool) and isinstance(x, (int, float)) and math.isfinite(x)
                     for x in (lower, upper)) and math.isfinite(upper - lower) and upper > lower)
    except (OverflowError, TypeError, ValueError):
        valid = False
    if not valid: raise ValueError('色标上下限应为有限数值，且上限须大于下限。')
    return dict(min=lower, max=upper)


def _display_fields(dataset, requested=None, solver_id=None):
    """Filter presentation only; original fields and rendering arrays stay intact."""
    fields = dataset.get('fields', [])
    if solver_id == full_results.UNIFIED_SOLVER:
        from tianix_solver_sdk.result_fields import default_result_field
        return [f for f in fields if f['id'] == requested or default_result_field(dataset['id'], f)]
    # The policy belongs to the MPM presenter, not other solvers' open schemas.
    if solver_id not in {'mpm', 'mpm.partitioned.solid-water'}:
        return fields
    common = [('displacement', 'displacement_m', 'displacement_magnitude'),
              ('velocity', 'velocity_m_per_s', 'velocity_magnitude', 'speed_m_per_s')]
    groups = dict(solid=[*common, ('stress', 'stress_voigt_Pa'), ('strain', 'strain_voigt'),
        ('plastic_strain', 'equivalent_plastic_strain', 'epbar', 'equivalent_plastic_deviatoric_strain',
         'epdev', 'plastic_volumetric_strain', 'epv')], water=[*common, ('pressure', 'total_pressure_Pa')])
    ids = {field['id'] for field in fields}
    selected = {requested}
    for phase, quantities in groups.items():
        for variants in quantities:
            chosen = next((phase + '.' + name for name in variants if phase + '.' + name in ids), None)
            if chosen: selected.add(chosen)
    return [field for field in fields if field['id'] in selected]


def _prepare_single(root: Path, args: dict, client, job_id: str, manifest=None, *, inherited_field=False):
    root = root.resolve()
    requested_color_range = normalize_color_range(args['color_range']) if 'color_range' in args else None
    if manifest is None:
        from .result_sources import read_manifest
        manifest = read_manifest(client, job_id, args.get('manifest_revision'))
    if manifest.get('job_id') != job_id:
        raise ValueError('结果清单的作业身份不一致。')
    revision = manifest.get('revision', '')
    if len(revision) != 64 or any(ch not in '0123456789abcdef' for ch in revision):
        raise ValueError('结果清单缺少可核对的版本摘要。')
    requested = args.get('dataset_id')
    published_id = requested[4:] if isinstance(requested, str) and requested.startswith('vtu:') else requested
    spatial = [dataset for dataset in manifest.get('datasets', []) if any(
        field.get('association', {}).get('spatial') for field in dataset.get('fields', []))]
    dataset = next((item for item in spatial if item['id'] == published_id), None) if requested else next(iter(spatial), None)
    if dataset is None and isinstance(requested, str) and requested.startswith('vtu:'):
        dataset = next(iter(spatial), None)
    if dataset is None:
        raise ValueError('未找到所选的空间结果数据集；时程表格不能伪装成粒子云图。')
    ordered = samples(client, dataset)
    if not ordered:
        raise ValueError('该数据集尚未输出真实结果帧。')
    index_directory = root / '.particraft' / 'results' / _hash(job_id)[:10] / revision[:12] / 'dsi'
    dataset, ordered, display_source, source_issues = display_sources.prepare(
        client, manifest, dataset, ordered, args, index_directory, _asset)
    if display_source and args.get('sample_id'):
        args = dict(args, sample_id=display_source['selected_sample_id'])
    index_only = isinstance(client, SnapshotView)
    frame_index = args.get('frame_index', 0 if index_only else len(ordered) - 1)
    if isinstance(frame_index, bool) or not isinstance(frame_index, int) or not 0 <= frame_index < len(ordered):
        raise ValueError('请选择结果清单中的实际帧序号。')
    selected = next((item for item in ordered if item['id'] == args['sample_id']), None) if args.get('sample_id') else ordered[frame_index]
    if selected is None:
        raise ValueError('所选样本不在完整结果清单中。')
    solver_id = (manifest.get('provenance', {}).get('solver') or manifest.get('solver') or {}).get('id')
    field_id = args.get('field_id')
    # Only a saved default can expire when a sparse sample lacks that field.
    if inherited_field and field_id not in selected['field_ids']:
        field_id = None
    visible_fields = _display_fields(dataset, field_id, solver_id)
    if solver_id == full_results.UNIFIED_SOLVER and not field_id and not any(
            f['id'] in selected['field_ids'] for f in visible_fields):
        # Old geometry-only rigid frames can lack both motion vectors.
        visible_fields = [f for f in dataset['fields'] if f['id'].rsplit('.', 1)[-1] == 'position']
    visible_ids = {item['id'] for item in visible_fields}
    available = [item for item in visible_fields if item['id'] in selected['field_ids']]
    if not field_id:
        ds_clean = dataset['id'].removeprefix('vtu:')
        quantity = 'displacement' if ds_clean == 'solid' else ('contact_normal_traction_pa' if ds_clean == 'rigid_surface' else 'pressure')
        if solver_id == full_results.UNIFIED_SOLVER:
            if ds_clean in ('rigid', 'rigid_surface'):
                quantity = 'displacement'
            order = [quantity, 'displacement', 'velocity', 'position']
        else:
            order = [quantity]
        field_id = next((item['id'] for quantity in order for item in available
                        if item.get('semantics', {}).get('quantity') == quantity
                        or item['id'].rsplit('.', 1)[-1] in (quantity, quantity + '_m', quantity + '_magnitude')),
                       available[0]['id'] if available else None)
    if not any(item['id'] == field_id for item in available):
        raise ValueError('所选场在当前样本中不存在；未静默换场或补零。')
    budget = args.get('display_budget')
    if budget is not None and (isinstance(budget, bool) or not isinstance(budget, int) or budget < 1):
        raise ValueError('显示预算应为正整数；它不改变完整计算结果。')
    requested_budget = budget
    if budget is not None:
        limits = client.protocol().get('limits', {})
        if limits.get('max_preview_entities'):
            budget = min(budget, limits['max_preview_entities'])
        max_bytes = limits.get('max_preview_bytes', 8388608)
        budget = temporal_preview.safe_budget(dataset, budget, max_bytes)
    else:
        max_bytes = None
    component = args.get('component', 'magnitude')
    suffix = 'full-v1' if budget is None else f'{budget}-stable-v2-{revision}'
    if visible_fields != dataset['fields'] or solver_id == full_results.UNIFIED_SOLVER:
        suffix += '-fields-' + _hash(json.dumps(sorted(visible_ids)))[:12]
    if budget is None and args.get('source_format') == 'mpm.native.npz': suffix += '-npz'
    if solver_id == full_results.UNIFIED_SOLVER:
        suffix += '-unified-v2-' + _hash(json.dumps([field_id, component]))[:12]
    if index_only:
        suffix += '-index'
    dir_leaf = _hash(dataset['id'] + ':' + suffix)[:12] + ('-full-v1' if budget is None else '-prev')
    directory = root / '.particraft' / 'results' / _hash(job_id)[:10] / manifest['revision'][:12] / dir_leaf
    native_geometry.fs_path(directory).mkdir(parents=True, exist_ok=True)
    native_geometry.atomic_json(directory / 'manifest.json', client.original if index_only else manifest)
    native_geometry.atomic_json(directory / 'sample-index.json', dict(samples=ordered))
    rigid_scene = None if index_only else rigid_results.prepare_geometry(client, manifest, directory, _asset)
    rigid_diagnostics = None
    if solver_id == full_results.UNIFIED_SOLVER and rigid_scene and rigid_scene['items']:
        rigid_ds = next((d for d in manifest.get('datasets', []) if d.get('id') == 'rigid_surface'), None)
        if rigid_ds is None:
            rigid_diagnostics = dict(status='unavailable', code='RIGID_POSE_UNAVAILABLE', shapes_displayed=False,
                geometry_source=rigid_scene['source'], message='当前粒子快照未附带可用的逐帧刚体姿态。')
            rigid_scene = None
        elif dataset['id'].removeprefix('vtu:') != 'rigid_surface':
            r_samples = samples(client, rigid_ds)
            pose_attached = []
            pose_ok = True
            for item in ordered:
                match_s = next((rs for rs in r_samples if display_sources.same_time(rs['coordinates'], item['coordinates'])), None)
                rep = next((r for r in (match_s or {}).get('representations', []) if r.get('format_id') == full_results.UNIFIED_SNAPSHOT), None)
                if match_s is None or rep is None:
                    pose_ok = False
                    break
                pose_attached.append(dict(item, pose_source=dict(
                    dataset={k: rigid_ds[k] for k in ('id', 'fields')},
                    sample=match_s,
                    representation=rep,
                )))
            if pose_ok:
                sel_idx = ordered.index(selected)
                ordered = pose_attached
                selected = ordered[sel_idx]
            else:
                rigid_diagnostics = dict(status='unavailable', code='RIGID_POSE_UNAVAILABLE', shapes_displayed=False,
                    geometry_source=rigid_scene['source'], message='部分帧缺少对应的刚体姿态快照；已省略接触外形。')
                rigid_scene = None
    # A fully VTU-only sequence has real particle fields but no NPZ body poses
    # supported by this presenter. Omit optional contact shapes for this view;
    # never infer their current placement from the initial scene or particles.
    if (rigid_scene and rigid_scene['items'] and all(
            any(r.get('format_id') == 'mpm.native.vtu' for r in item.get('representations', []))
            and not any(r.get('format_id') == 'mpm.native.npz' for r in item.get('representations', []))
            and not item.get('pose_source')
            for item in ordered)):
        rigid_diagnostics = dict(status='unavailable', code='RIGID_POSE_UNAVAILABLE',
            shapes_displayed=False, geometry_source=rigid_scene['source'],
            message='所选VTU结果序列没有当前显示器支持的公开逐帧刚体姿态；已省略接触外形，粒子结果仍按真实公开数据显示。')
        rigid_scene = None
    sampled_dataset = dict(dataset, fields=visible_fields) if solver_id == full_results.UNIFIED_SOLVER else dataset
    if index_only:
        selected_frame = dict(coordinates=selected['coordinates'], source_assets=[])
    elif budget is None:
        full_results.configure(client, manifest, dataset, ordered, selected, directory, _asset, rigid_scene, root=root,
                               display_source=display_source, source_format=args.get('source_format'), display_fields=visible_fields)
        selected_frame = full_results.ensure(directory / 'sources' / (_hash(selected['id']) + '.json'), field_id)
    else:
        selected_frame = _frame(client, job_id, sampled_dataset, selected, directory, budget, save_source=True,
                                max_bytes=max_bytes, rigid_scene=rigid_scene, revision=revision)
    actual_source_format = (full_results.UNIFIED_SNAPSHOT if index_only else 'mpm.point-cloud.json' if budget is not None else
        _read(directory / 'sources' / (_hash(selected['id']) + '.json')).get('representation', {}).get('format_id'))
    catalog = dict(source_format=actual_source_format, schema='particraft-native-result-cache/v1', job_id=job_id, manifest_revision=manifest['revision'],
                   manifest_path=str(directory / 'manifest.json'), dataset={**dataset, 'fields': visible_fields}, units='m',
                   samples=[dict(id=sample['id'], coordinates=sample['coordinates'], field_ids=[fid for fid in sample['field_ids'] if fid in visible_ids],
                                 **(dict(field_availability=sample['field_availability']) if 'field_availability' in sample else {}),
                                 cache_path=str(full_results.frame_path(directory, sample['id'], field_id) if budget is None
                                                else directory / 'frames' / (_hash(sample['id'])[:24] + '.json')),
                                 **(dict(full_source_request=str(directory / 'sources' / (_hash(sample['id']) + '.json'))) if budget is None else {}))
                            for sample in ordered], selected_sample_id=selected['id'], selected_field_id=field_id,
                   component=component, display_mode='full' if budget is None else 'sampled',
                   display_budget_explicit=budget is not None,
                   display_budget=budget, requested_display_budget=requested_budget,
                   rigid_scene=rigid_scene, sequence_ranges_path=str(directory / 'sequence-ranges.json') if budget is not None else None,
                   source_provenance=manifest.get('provenance'),
                   result_source=getattr(client, 'source', None),
                   note='Public solver representations; display cache only. Original numeric assets are not modified.')
    if index_only:
        catalog['display_mode'] = 'on_demand'
        for row in catalog['samples']:
            row.pop('full_source_request', None)
            row.pop('cache_path', None)
    if display_source: catalog['display_source'] = display_source
    if source_issues: catalog['warnings'] = source_issues
    if rigid_diagnostics:
        catalog['rigid_diagnostics'] = rigid_diagnostics
        catalog.setdefault('warnings', []).append(rigid_diagnostics['message'])
        selected_frame['rigid_diagnostics'] = rigid_diagnostics
        native_geometry.atomic_json(Path(catalog['samples'][ordered.index(selected)]['cache_path']), selected_frame)
    if solver_id == full_results.UNIFIED_SOLVER:
        # Cache availability and the complete selectable directory are distinct.
        catalog['available_fields'] = dataset['fields']
        for row, sample in zip(catalog['samples'], ordered):
            row['available_field_ids'] = sample['field_ids']
    if args.get('appearance_path'):
        catalog['visual_scene'] = visual_results.prepare(root, args['appearance_path'], manifest, dataset, ordered, directory)
    path = directory / ('catalog-visual-' + catalog['visual_scene']['sha256'][:24] + '.json' if catalog.get('visual_scene') else 'catalog.json')
    native_geometry.atomic_json(path, catalog)
    key = str(directory)
    with _LOCK:
        pending = _PENDING.get(key)
        if budget is not None and (pending is None or pending.done()):
            _PENDING[key] = _PREFETCH.submit(_prefetch, client, job_id, sampled_dataset,
                [item for item in ordered if item['id'] != selected['id']], directory, budget, max_bytes, rigid_scene, ordered, revision)
    return path, catalog, selected_frame


def layer_options(patch):
    """Validate presentation changes separately from immutable result identities."""
    allowed = {'dataset_id', 'visible', 'coloring', 'field_id', 'component', 'color_range'}
    if not isinstance(patch, dict) or set(patch) - allowed or not isinstance(patch.get('dataset_id'), str):
        raise ValueError('图层需要实际dataset_id及受支持的显示选项。')
    if 'visible' in patch and type(patch['visible']) is not bool:
        raise ValueError('图层visible应为布尔值。')
    if patch.get('coloring', 'scalar') not in ('scalar', 'solid'):
        raise ValueError('图层coloring应为scalar或solid（关闭标量着色）。')
    if 'field_id' in patch and (not isinstance(patch['field_id'], str) or not patch['field_id']):
        raise ValueError('图层字段应为真实字段ID。')
    if 'color_range' in patch: normalize_color_range(patch['color_range'])
    return patch


def _snapshot_time(coords):
    value = coords.get('time', coords.get('time_s'))
    if (type(value) not in (int, float) or not math.isfinite(value) or value < 0
            or value != coords.get('time_s', value)):
        raise ValueError('快照需要可核实的物理时间。')
    return value


def _indexed_timeline(layers):
    # Indexed snapshots retain exact physical times, including close but distinct samples.
    by_time = {}
    steps = {}
    empty = {layer['dataset_id']: None for layer in layers}
    for layer in layers:
        key = layer['dataset_id']
        for index, sample in enumerate(layer['catalog']['samples']):
            time = _snapshot_time(sample['coordinates'])
            step = sample['coordinates'].get('step')
            if step is not None and steps.setdefault(time, step) != step:
                raise ValueError('同一时刻存在不同物理步，无法唯一对齐图层。')
            row = by_time.setdefault(time, empty.copy())
            if row[key] is not None:
                raise ValueError('同一数据集存在重复的物理时间，无法唯一选择样本。')
            row[key] = index
    return [dict(id='time-' + _hash(float(t).hex())[:24], coordinates={'time': t}, layer_indices=by_time[t])
            for t in sorted(by_time)]


def physical_timeline(layers):
    """Union of saved physical times; never zip different sample indices."""
    times = []
    for layer in layers:
        local_times = []
        for sample in layer['catalog']['samples']:
            coordinates = sample.get('coordinates', {})
            value = coordinates.get('time')
            if (set(coordinates) != {'time'} or isinstance(value, bool)
                    or not isinstance(value, (int, float)) or not math.isfinite(value)):
                raise ValueError('多图层同步需要各样本唯一、有限的物理时间。')
            if any(display_sources.same_time({'time': value}, {'time': old}) for old in local_times):
                raise ValueError('同一数据集存在重复或无法区分的物理时间。')
            local_times.append(value)
            times.append(value)
    unique = []
    for value in sorted(times):
        if not unique or not display_sources.same_time({'time': value}, {'time': unique[-1]}): unique.append(value)
    timeline = []
    for value in unique:
        indices = {}
        for layer in layers:
            matches = [i for i, sample in enumerate(layer['catalog']['samples'])
                       if display_sources.same_time(sample['coordinates'], {'time': value})]
            if len(matches) > 1: raise ValueError('物理时间匹配不唯一。')
            indices[layer['dataset_id']] = matches[0] if matches else None
        timeline.append(dict(id='time-' + _hash(float(value).hex())[:24], coordinates={'time': value}, layer_indices=indices))
    return timeline


def _previous_layer_view(root, job_id, revision):
    current = view_state(root) or {}
    if not current:
        saved = native_geometry.read_json(native_geometry.provider_paths(root, 'native') / 'result-view.json')
        if saved.get('catalog_path'): current = dict(catalog_path=saved['catalog_path'])
    if not current.get('catalog_path'): return {}, {}
    path = Path(current['catalog_path']).resolve()
    if not path.is_relative_to((root / '.particraft/results').resolve()):
        raise ValueError('已显示图层目录不属于当前对话。')
    previous = native_geometry.read_json(path)
    if previous.get('job_id') != job_id or previous.get('manifest_revision') != revision: return {}, {}
    saved = native_geometry.read_json(path.with_suffix('.view.json'))
    if saved.get('binding') == [job_id, revision, str(path)] and not current.get('layer_settings'):
        current = dict(current, layer_settings=saved.get('layers', []), dataset_id=saved.get('dataset_id'),
                       sample_id=saved.get('selected_sample_id'))
    if not current.get('coordinates'):
        sample_id = current.get('sample_id') or previous.get('selected_sample_id')
        sample = next((s for s in previous.get('samples', []) if s['id'] == sample_id), {})
        current['coordinates'] = sample.get('coordinates')
    if current.get('dataset_id') and previous.get('layers'):
        chosen = next((l for l in previous['layers'] if l['dataset_id'] == current['dataset_id']), None)
        if chosen: previous = dict(previous, dataset=chosen['catalog']['dataset'])
    return current, previous


def prepare(root: Path, args: dict, client, job_id: str):
    root = root.resolve()
    # Validate request-only presentation options before any remote/cache work.
    if 'color_range' in args: normalize_color_range(args['color_range'])
    patches = args.get('layers', [])
    if not isinstance(patches, list): raise ValueError('layers应为图层修改数组。')
    patches = [layer_options(patch) for patch in patches]
    if len({p['dataset_id'] for p in patches}) != len(patches): raise ValueError('同一图层不能重复修改。')
    from .result_sources import read_manifest
    manifest = read_manifest(client, job_id, args.get('manifest_revision'))
    spatial = [d for d in manifest.get('datasets', []) if any(f.get('association', {}).get('spatial') for f in d.get('fields', []))]
    if len(spatial) < 2 and not args.get('layers'):
        return _prepare_single(root, args, client, job_id, manifest=manifest)
    if manifest.get('job_id') != job_id: raise ValueError('结果清单的作业身份不一致。')
    # Pass this frozen response to every child, retaining the authenticated
    # client's normal local-original lookup and on-demand transport.
    current, previous = _previous_layer_view(root, job_id, manifest.get('revision'))
    saved = {layer['dataset_id']: dict(layer) for layer in previous.get('layers', [])}
    for settings in current.get('layer_settings', []) if previous else []:
        if settings.get('dataset_id') in saved: saved[settings['dataset_id']].update(settings)
    if previous and not saved:
        saved[previous['dataset']['id']] = dict(catalog=previous, field_id=current.get('field_id') or previous['selected_field_id'],
            component=current.get('component', previous.get('component', 'magnitude')), visible=True, coloring='scalar')
    known = {d['id'] for d in spatial}
    for patch in patches:
        if patch['dataset_id'].removeprefix('vtu:') not in known: raise ValueError('图层不在当前真实空间数据集中。')
    primary = args.get('dataset_id') or (previous.get('dataset') or {}).get('id')
    if args.get('field_id') and not args.get('dataset_id'):
        matches = [d['id'] for d in spatial if any(f['id'] == args['field_id'] for f in d['fields'])]
        if len(matches) != 1: raise ValueError('字段所属图层不唯一，请指定dataset_id。')
        primary = matches[0]
    primary = primary or spatial[0]['id']
    if primary.removeprefix('vtu:') not in known: raise ValueError('所选图层不在当前结果中。')
    layers, frames = [], {}
    indexed = isinstance(client, SnapshotView)

    def same_time(left, right):
        if indexed:
            return _snapshot_time(left) == _snapshot_time(right)
        return display_sources.same_time(left, right)

    target_time = args.get('restore_coordinates')
    if target_time is None and not any(k in args for k in ('frame', 'frame_index', 'sample_id')):
        target_time = current.get('coordinates')
    # Resolve the active layer's time first, then select matching physical
    # samples of the other layers for preparation (never equal frame indices).
    preparation_order = sorted(spatial, key=lambda d: d['id'] != primary.removeprefix('vtu:'))
    for dataset in preparation_order:
        published = dataset['id']
        old = saved.get(published) or saved.get('vtu:' + published) or {}
        child = old.get('catalog') or {}
        options = {key: args[key] for key in ('display_budget', 'source_format') if key in args}
        if child:
            if 'source_format' not in options and child.get('source_format') in full_results.FULL_FORMATS:
                options['source_format'] = child['source_format']
        default_vis = False if (published == 'rigid_surface' and primary.removeprefix('vtu:') != 'rigid_surface'
                                and any(a.get('role') == 'static-topology' for a in manifest.get('artifacts', []))) else True
        selection = dict(visible=old.get('visible', default_vis), coloring=old.get('coloring', 'scalar'),
                         component=old.get('component', child.get('component', 'magnitude')))
        if old.get('field_id') or child.get('selected_field_id'): selection['field_id'] = old.get('field_id') or child['selected_field_id']
        if 'color_range' in old: selection['color_range'] = old['color_range']
        patch = next((p for p in patches if p['dataset_id'].removeprefix('vtu:') == published), {})
        selection.update({key: value for key, value in patch.items() if key != 'dataset_id'})
        options.update(dataset_id=patch.get('dataset_id') or child.get('dataset', {}).get('id') or published,
                       **{key: selection[key] for key in ('field_id', 'component') if key in selection})
        if target_time:
            matches = [s for s in samples(client, dataset) if same_time(s['coordinates'], target_time)]
            if len(matches) == 1: options['sample_id'] = matches[0]['id']
        if published == primary.removeprefix('vtu:'):
            options['dataset_id'] = primary
            options.update({key: args[key] for key in ('field_id', 'component', 'frame_index', 'sample_id', 'appearance_path', 'color_range') if key in args})
            if 'frame' in args:
                count = len(samples(client, dataset))
                options['frame_index'] = 0 if args['frame'] == 'first' else count - 1 if args['frame'] == 'last' else args['frame']
            if 'color_range' in args: selection['color_range'] = args['color_range']
        if indexed and options.get('field_id') != old.get('field_id') and 'component' not in patch:
            if published != primary.removeprefix('vtu:') or 'component' not in args:
                options['component'] = 'magnitude'
        inherited = indexed and 'field_id' not in patch and not (
            published == primary.removeprefix('vtu:') and args.get('field_id'))
        path, catalog, frame = _prepare_single(root, options, client, job_id, manifest=manifest,
                                               inherited_field=inherited)
        if target_time is None and published == primary.removeprefix('vtu:'): target_time = frame['coordinates']
        selection.update(dataset_id=catalog['dataset']['id'], field_id=catalog['selected_field_id'], component=catalog['component'])
        layers.append(dict(selection, catalog_path=str(path), catalog=catalog))
        frames[selection['dataset_id']] = frame
    layers.sort(key=lambda layer: next(i for i, d in enumerate(spatial) if d['id'] == layer['dataset_id'].removeprefix('vtu:')))
    chosen = next(l for l in layers if l['dataset_id'].removeprefix('vtu:') == primary.removeprefix('vtu:'))
    timeline = _indexed_timeline(layers) if indexed else physical_timeline(layers)
    coordinates = frames[chosen['dataset_id']]['coordinates']
    if 'restore_coordinates' in args:
        coordinates = args['restore_coordinates']
    elif not any(key in args for key in ('frame', 'frame_index', 'sample_id')) and current.get('coordinates') and previous:
        coordinates = current['coordinates']
    selected = next((s for s in timeline if same_time(s['coordinates'], coordinates)), None)
    if selected is None: raise ValueError('请求的物理时刻不在真实结果时间轴中。')
    catalog = dict(chosen['catalog'], layers=layers, samples=timeline,
                   selected_sample_id=selected['id'], selected_field_id=chosen['field_id'], component=chosen['component'],
                   sequence_ranges_path=None)
    # Immutable per-request catalog: late native loads cannot see a later edit.
    path = Path(chosen['catalog_path']).parent.parent / 'layers' / (uuid4().hex + '.json')
    native_geometry.atomic_json(path, catalog)
    frame = dict(frames[chosen['dataset_id']], coordinates=selected['coordinates'])
    frame['source_assets'] = [asset for value in frames.values() if same_time(value['coordinates'], selected['coordinates'])
                             for asset in value['source_assets']]
    frame['preview'] = dict(source_count=None, display_count=None, reduction={'method': 'per-layer', 'range_scope': 'per-layer'})
    return path, catalog, frame


def view_state(root: Path) -> dict | None:
    """Read view errors/pending only from the proven live current-project host."""
    base = native_geometry.provider_paths(root, 'native')
    value = native_geometry.read_json(base / 'result-state.json')
    engine = native_geometry.read_json(base / 'engine.json')
    if engine.get('runtime_base'):
        physical = native_geometry.read_json(Path(engine['runtime_base']) / 'engine.json')
        if physical.get('runtime_id') == engine.get('runtime_id'):
            engine = physical
    if not native_geometry.engine_process_alive(engine): return None
    if Path(value.get('directory', '')).resolve() != root.resolve():
        return None
    if Path(engine.get('active_directory', str(root))).resolve() != root.resolve():
        return None
    if value.get('runtime_id') != engine.get('runtime_id') or value.get('pid') != engine.get('pid'):
        return None
    return value


def active(root: Path) -> dict | None:
    """Only the actually applied, live current-project result can route capture."""
    value = view_state(root)
    if (value and value.get('available') and value.get('enabled') and value.get('sample_id')
            and not value.get('error')):
        return value
    return None


EXPORT_TERMINAL = ('exported', 'failed', 'cancelled', 'interrupted')
PREVIEW_BASE_FRAME_INTERVAL_MS = 180.0
MIN_PREVIEW_FRAME_INTERVAL_MS = 30.0
GIF_TICK_MS = 10
GIF_TIMING_CONTRACT = 'S2-GIF-TIMING-V1'

_TIME_UNIT_TO_MS: dict[str, float] = {
    's': 1000.0,
    'sec': 1000.0,
    'secs': 1000.0,
    'second': 1000.0,
    'seconds': 1000.0,
    'ms': 1.0,
    'msec': 1.0,
    'millisecond': 1.0,
    'milliseconds': 1.0,
    'us': 0.001,
    'µs': 0.001,
    'μs': 0.001,
    'usec': 0.001,
    'microsecond': 0.001,
    'microseconds': 0.001,
    'min': 60000.0,
    'mins': 60000.0,
    'minute': 60000.0,
    'minutes': 60000.0,
    'h': 3600000.0,
    'hr': 3600000.0,
    'hrs': 3600000.0,
    'hour': 3600000.0,
    'hours': 3600000.0,
}


def _round_10ms(ms: float) -> int:
    """Half-up 10ms quantization matching JS Math.round(ms / 10) * 10 on non-negative values."""
    return int(math.floor(float(ms) / 10.0 + 0.5)) * 10


def _resolve_time_unit_ms(time_unit: str | None) -> tuple[str, float]:
    if time_unit is None or (isinstance(time_unit, str) and not time_unit.strip()):
        return 's', 1000.0
    if not isinstance(time_unit, str):
        raise ValueError('time_unit 必须为字符串。')
    cleaned = time_unit.strip()
    if cleaned in _TIME_UNIT_TO_MS:
        return cleaned, _TIME_UNIT_TO_MS[cleaned]
    lowered = cleaned.lower()
    if lowered in _TIME_UNIT_TO_MS:
        return lowered, _TIME_UNIT_TO_MS[lowered]
    raise ValueError(f'不支持的时间单位 time_unit: {time_unit!r}。')


def _extract_axes_time_unit(container: dict) -> str | None:
    if isinstance(container.get('time_unit'), str) and container['time_unit'].strip():
        return container['time_unit'].strip()
    axes = container.get('axes')
    if not isinstance(axes, list) and isinstance(container.get('dataset'), dict):
        axes = container['dataset'].get('axes')
    if isinstance(axes, list):
        for axis in axes:
            if isinstance(axis, dict) and (axis.get('id') == 'time' or axis.get('kind') == 'time'):
                unit = axis.get('unit')
                if isinstance(unit, str) and unit.strip():
                    return unit.strip()
    return None


def _extract_sample_times(frames_or_times) -> tuple[int, list[float] | None, str | None]:
    if isinstance(frames_or_times, int) and not isinstance(frames_or_times, bool):
        if frames_or_times < 1:
            raise ValueError('GIF 帧数量必须为正整数。')
        return frames_or_times, None, None
    inferred_unit: str | None = None
    if isinstance(frames_or_times, dict):
        inferred_unit = _extract_axes_time_unit(frames_or_times)
        raw_seq = frames_or_times.get('samples')
        if raw_seq is None:
            raw_seq = frames_or_times.get('frames')
        items = list(raw_seq or ())
    else:
        items = list(frames_or_times or ())
    count = len(items)
    if count < 1:
        raise ValueError('GIF 至少需要 1 帧有效图像或样本。')
    extracted: list[float] = []
    for item in items:
        raw_t = None
        if isinstance(item, dict):
            if inferred_unit is None:
                if isinstance(item.get('time_unit'), str) and item['time_unit'].strip():
                    inferred_unit = item['time_unit'].strip()
                elif isinstance(item.get('units'), dict) and isinstance(item['units'].get('time'), str):
                    inferred_unit = item['units']['time'].strip()
            coords = item.get('coordinates')
            if isinstance(coords, dict) and 'time' in coords:
                raw_t = coords.get('time')
            elif 'time' in item:
                raw_t = item.get('time')
            elif 't' in item:
                raw_t = item.get('t')
        elif not isinstance(item, bool) and isinstance(item, (int, float)):
            raw_t = item
        if isinstance(raw_t, bool) or not isinstance(raw_t, (int, float)) or not math.isfinite(float(raw_t)):
            return count, None, inferred_unit
        extracted.append(float(raw_t))
    return count, extracted, inferred_unit


def _normalize_sample_indices(
    source_count: int,
    *,
    sample_indices=None,
    max_frames: int | None = 120,
) -> list[int]:
    if sample_indices is not None:
        indices = list(sample_indices)
        if not indices:
            raise ValueError('sample_indices 不能为空。')
        normalized: list[int] = []
        for idx in indices:
            if isinstance(idx, bool) or not isinstance(idx, int) or not 0 <= idx < source_count:
                raise ValueError('sample_indices 必须为 [0, N-1] 范围内的整数下标。')
            if normalized and idx <= normalized[-1]:
                raise ValueError('sample_indices 必须严格递增。')
            normalized.append(idx)
        if source_count == 1:
            return [0]
        if normalized[0] != 0 or normalized[-1] != source_count - 1:
            raise ValueError('多帧抽样下标必须包含首帧 0 与末帧 N-1。')
        return normalized
    if max_frames is not None and source_count > max_frames:
        if max_frames == 1:
            return [source_count - 1]
        deduped: list[int] = []
        for idx in range(max_frames):
            s_idx = int(math.floor(idx * (source_count - 1) / (max_frames - 1) + 0.5))
            if not deduped or s_idx > deduped[-1]:
                deduped.append(s_idx)
        if deduped[0] != 0:
            deduped.insert(0, 0)
        if deduped[-1] != source_count - 1:
            deduped[-1] = source_count - 1
        return deduped
    return list(range(source_count))


def compute_gif_frame_schedule(
    frames_or_times,
    *,
    speed: float = 1.0,
    fps: float | None = None,
    total_duration_s: float | None = None,
    max_frames: int | None = 120,
    sample_indices=None,
    timing_mode: str = 'preview',
    time_unit: str | None = None,
) -> dict:
    """Compute GIF89a 10ms-quantized per-frame delays under cross-stack contract S2-GIF-TIMING-V1."""
    if isinstance(speed, bool) or not isinstance(speed, (int, float)) or not math.isfinite(speed) or not 0.1 <= float(speed) <= 10.0:
        raise ValueError('播放倍速 speed 应在 0.1 至 10.0 倍之间。')
    if timing_mode not in ('preview', 'physical'):
        raise ValueError('timing_mode 应为 preview 或 physical。')
    if fps is not None and (isinstance(fps, bool) or not isinstance(fps, (int, float)) or not math.isfinite(fps) or float(fps) <= 0):
        raise ValueError('fps 必须为正有限数值。')
    if total_duration_s is not None and (
        isinstance(total_duration_s, bool) or not isinstance(total_duration_s, (int, float)) or not math.isfinite(total_duration_s) or float(total_duration_s) <= 0
    ):
        raise ValueError('total_duration_s 必须为正有限数值。')
    if max_frames is not None and (isinstance(max_frames, bool) or not isinstance(max_frames, int) or max_frames < 1):
        raise ValueError('max_frames 必须为正整数或 None。')

    source_count, times, inferred_unit = _extract_sample_times(frames_or_times)
    effective_unit_str, unit_ms = _resolve_time_unit_ms(time_unit if time_unit is not None else inferred_unit)
    speed_f = float(speed)
    base_step_ms = max(MIN_PREVIEW_FRAME_INTERVAL_MS, PREVIEW_BASE_FRAME_INTERVAL_MS / speed_f)
    selected_indices = _normalize_sample_indices(source_count, sample_indices=sample_indices, max_frames=max_frames)
    kept_count = len(selected_indices)

    if source_count == 1 or kept_count == 1:
        single_ms = max(GIF_TICK_MS, _round_10ms(base_step_ms))
        return dict(
            contract=GIF_TIMING_CONTRACT,
            source_frame_count=source_count,
            encoded_frame_count=1,
            selected_indices=selected_indices,
            durations_ms=[single_ms],
            total_duration_ms=single_ms,
            transition_span_ms=0,
            timing_basis='single_frame',
            time_unit=effective_unit_str,
            speed=speed_f,
        )

    sampled_times: list[float] | None = None
    if times is not None:
        candidate = [times[idx] for idx in selected_indices]
        if (
            all(math.isfinite(val) for val in candidate)
            and all(candidate[i + 1] >= candidate[i] for i in range(kept_count - 1))
            and (candidate[-1] - candidate[0]) > 0.0
        ):
            sampled_times = candidate

    if total_duration_s is not None:
        total_span_ms = float(total_duration_s) * 1000.0 / speed_f
        hold_step_ms = total_span_ms / float(source_count - 1)
        basis = 'explicit_duration'
    elif fps is not None:
        fps_step_ms = 1000.0 / (float(fps) * speed_f)
        total_span_ms = float(source_count - 1) * fps_step_ms
        hold_step_ms = fps_step_ms
        basis = 'explicit_fps'
    elif timing_mode == 'physical' and sampled_times is not None:
        total_span_ms = (sampled_times[-1] - sampled_times[0]) * unit_ms / speed_f
        hold_step_ms = total_span_ms / float(source_count - 1)
        basis = 'physical_realtime'
    else:
        total_span_ms = float(source_count - 1) * base_step_ms
        hold_step_ms = base_step_ms
        basis = 'preview_proportional_physical_time' if sampled_times is not None else 'preview_uniform_cadence'

    if sampled_times is not None:
        s0 = sampled_times[0]
        s_span = sampled_times[-1] - s0
        ideal_times = [total_span_ms * ((s_m - s0) / s_span) for s_m in sampled_times]
    else:
        denom = float(source_count - 1)
        ideal_times = [total_span_ms * (float(k_m) / denom) for k_m in selected_indices]
    ideal_times.append(total_span_ms + hold_step_ms)

    q_ticks = [_round_10ms(t_val) for t_val in ideal_times]
    durations_ms = [max(GIF_TICK_MS, q_ticks[m + 1] - q_ticks[m]) for m in range(kept_count)]
    return dict(
        contract=GIF_TIMING_CONTRACT,
        source_frame_count=source_count,
        encoded_frame_count=kept_count,
        selected_indices=selected_indices,
        durations_ms=durations_ms,
        total_duration_ms=int(sum(durations_ms)),
        transition_span_ms=int(q_ticks[kept_count - 1] - q_ticks[0]),
        timing_basis=basis,
        time_unit=effective_unit_str,
        speed=speed_f,
    )


def _encode_native_gif_frame(item):
    from PIL import Image
    import numpy as np

    if isinstance(item, Image.Image):
        img = item.convert('RGB')
    elif isinstance(item, (str, Path)):
        with Image.open(item) as opened:
            img = opened.convert('RGB')
    else:
        arr = np.asarray(item)
        if arr.dtype != np.uint8:
            arr = np.clip(arr, 0, 255).astype(np.uint8)
        img = Image.fromarray(arr).convert('RGB')
    return img.quantize(colors=256, dither=Image.Dither.NONE)


def _insert_bounded_gif_slot(slots: list[tuple[int, object]], idx: int, q_img, cap: int | None) -> None:
    if cap is None or len(slots) < cap:
        slots.append((idx, q_img))
        return
    if cap == 1:
        q_img.close()
        return
    best_k = 1
    best_span = (slots[2][0] if cap > 2 else idx) - slots[0][0]
    for k in range(2, cap):
        next_idx = idx if k == cap - 1 else slots[k + 1][0]
        span = next_idx - slots[k - 1][0]
        if span < best_span:
            best_span = span
            best_k = k
    _, evicted = slots.pop(best_k)
    evicted.close()
    slots.append((idx, q_img))


def save_gif_animation(
    images,
    output: str | Path,
    *,
    frames_or_times=None,
    speed: float = 1.0,
    fps: float | None = None,
    total_duration_s: float | None = None,
    max_frames: int | None = 120,
    sample_indices=None,
    timing_mode: str = 'preview',
    time_unit: str | None = None,
    loop: int = 0,
) -> dict:
    """Encode a sequence of PIL Images / numpy arrays / image paths to GIF with accurate frame delays."""
    from PIL import Image

    if images is None:
        raise ValueError('save_gif_animation 至少需要 1 帧图像。')

    if isinstance(images, (list, tuple)):
        raw_items = images
        if not raw_items:
            raise ValueError('save_gif_animation 至少需要 1 帧图像。')
        timing_input = frames_or_times if frames_or_times is not None else len(raw_items)
        schedule = compute_gif_frame_schedule(
            timing_input,
            speed=speed,
            fps=fps,
            total_duration_s=total_duration_s,
            max_frames=max_frames,
            sample_indices=sample_indices,
            timing_mode=timing_mode,
            time_unit=time_unit,
        )
        if len(raw_items) == schedule['source_frame_count']:
            chosen_items = [raw_items[idx] for idx in schedule['selected_indices']]
        elif sample_indices is not None and len(raw_items) == schedule['encoded_frame_count']:
            chosen_items = raw_items
        else:
            raise ValueError('frames_or_times 长度必须与输入图像帧数一致。')
        pil_frames: list[Image.Image] = [_encode_native_gif_frame(item) for item in chosen_items]
    else:
        if frames_or_times is not None:
            timing_input = (
                list(frames_or_times)
                if not isinstance(frames_or_times, (int, dict))
                else frames_or_times
            )
            schedule = compute_gif_frame_schedule(
                timing_input,
                speed=speed,
                fps=fps,
                total_duration_s=total_duration_s,
                max_frames=max_frames,
                sample_indices=sample_indices,
                timing_mode=timing_mode,
                time_unit=time_unit,
            )
            wanted = set(schedule['selected_indices'])
            kept_count = int(schedule['encoded_frame_count'])
            stored: dict[int, Image.Image] = {}
            total_seen = 0
            for idx, item in enumerate(images):
                total_seen = idx + 1
                if idx in wanted or (sample_indices is not None and idx < kept_count):
                    stored[idx] = _encode_native_gif_frame(item)
            if total_seen == 0:
                raise ValueError('save_gif_animation 至少需要 1 帧图像。')
            if total_seen == schedule['source_frame_count']:
                chosen_keys = list(schedule['selected_indices'])
            elif sample_indices is not None and total_seen == schedule['encoded_frame_count']:
                chosen_keys = list(range(kept_count))
            else:
                for img in stored.values():
                    img.close()
                raise ValueError('frames_or_times 长度必须与输入图像帧数一致。')
            used_keys = set(chosen_keys)
            pil_frames = [stored[k] for k in chosen_keys]
            for k, img in stored.items():
                if k not in used_keys:
                    img.close()
        elif sample_indices is not None:
            req_indices = [int(i) for i in sample_indices]
            wanted = set(req_indices)
            kept_count = len(req_indices)
            stored = {}
            total_seen = 0
            for idx, item in enumerate(images):
                total_seen = idx + 1
                if idx in wanted or idx < kept_count:
                    stored[idx] = _encode_native_gif_frame(item)
            if total_seen == 0:
                raise ValueError('save_gif_animation 至少需要 1 帧图像。')
            timing_n = max(total_seen, (max(req_indices) + 1) if req_indices else total_seen)
            schedule = compute_gif_frame_schedule(
                timing_n,
                speed=speed,
                fps=fps,
                total_duration_s=total_duration_s,
                max_frames=max_frames,
                sample_indices=sample_indices,
                timing_mode=timing_mode,
                time_unit=time_unit,
            )
            if total_seen == schedule['source_frame_count']:
                chosen_keys = list(schedule['selected_indices'])
            elif total_seen == schedule['encoded_frame_count']:
                chosen_keys = list(range(schedule['encoded_frame_count']))
            else:
                for img in stored.values():
                    img.close()
                raise ValueError('frames_or_times 长度必须与输入图像帧数一致。')
            used_keys = set(chosen_keys)
            pil_frames = [stored[k] for k in chosen_keys]
            for k, img in stored.items():
                if k not in used_keys:
                    img.close()
        else:
            cap = int(max_frames) if (max_frames is not None and int(max_frames) >= 1) else None
            slots: list[tuple[int, Image.Image]] = []
            total_seen = 0
            for idx, item in enumerate(images):
                total_seen = idx + 1
                q_img = _encode_native_gif_frame(item)
                _insert_bounded_gif_slot(slots, idx, q_img, cap)
            if total_seen == 0:
                raise ValueError('save_gif_animation 至少需要 1 帧图像。')
            kept_indices = [i for i, _ in slots]
            pil_frames = [img for _, img in slots]
            schedule = compute_gif_frame_schedule(
                total_seen,
                speed=speed,
                fps=fps,
                total_duration_s=total_duration_s,
                max_frames=max_frames,
                sample_indices=kept_indices,
                timing_mode=timing_mode,
                time_unit=time_unit,
            )

    target = Path(output)
    if target.suffix.lower() != '.gif':
        target = target.with_suffix('.gif')
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f'.{target.stem}-{uuid4().hex[:10]}.gif')
    try:
        pil_frames[0].save(
            temporary,
            format='GIF',
            save_all=True,
            append_images=pil_frames[1:],
            duration=schedule['durations_ms'],
            loop=int(loop),
        )
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)

    return dict(
        path=str(target.resolve()),
        width=pil_frames[0].width,
        height=pil_frames[0].height,
        **schedule,
    )


def register_export(root, request_id, **values):
    """Immutable request identity, separate from the native/workflow authority receipt."""
    folder = root / '.particraft' / 'exports'
    folder.mkdir(parents=True, exist_ok=True)
    if not folder.resolve().is_relative_to(root.resolve()):
        raise ValueError('导出任务记录不在当前对话内。')
    target = folder / (request_id + '.json')
    temporary = folder / (request_id + '.tmp')
    temporary.write_text(json.dumps(dict(request_id=request_id, directory=str(root.resolve()), **values),
                                    ensure_ascii=False), encoding='utf8')
    os.replace(temporary, target)


def export_status(root: Path, request_id: str, wait_seconds=0, workflow=None) -> dict:
    """Wait on an owned export, never on arbitrary paths or generic Python tasks."""
    import re
    if not isinstance(request_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', request_id):
        raise ValueError('请提供视频导出返回的有效 request_id。')
    wait = float(wait_seconds)
    if isinstance(wait_seconds, bool) or not math.isfinite(wait) or not 0 <= wait <= 30:
        raise ValueError('查询等待时间应在0至30秒之间。')
    record = root / '.particraft' / 'exports' / (request_id + '.json')
    if not record.is_file() or not record.resolve().is_relative_to(root.resolve()):
        return dict(ok=False, status='unknown_request', finished=False, request_id=request_id,
                    summary='当前对话没有该视频导出任务，未启动新的导出。')
    task = _read(record)
    if task.get('directory') != str(root.resolve()) or task.get('request_id') != request_id:
        raise ValueError('导出任务与当前对话身份不一致。')
    common = {key: task[key] for key in ('request_id', 'job_id', 'manifest_revision', 'file',
        'format', 'speed', 'resolution', 'revision') if key in task}
    common.update(task_kind='result_export', terminal_statuses=list(EXPORT_TERMINAL))
    if task['backend'] == 'native':
        common['status_path'] = str(native_geometry.provider_paths(root, 'native') / 'command-results' / (request_id + '.json'))
    deadline = time.monotonic() + wait
    while True:
        progress = None
        if task['backend'] == 'native':
            base = native_geometry.provider_paths(root, 'native')
            result = native_geometry.read_json(base / 'command-results' / (request_id + '.json'))
            if result and any(result.get(key) != task.get(key) for key in
                    ('request_id', 'directory', 'runtime_id', 'pid', 'job_id', 'manifest_revision')):
                raise ValueError('原生导出回执的项目、作业、修订或进程身份不一致。')
            if not result.get('finished'):
                engine = native_geometry.read_json(base / 'engine.json')
                if engine and (engine.get('runtime_id') != task.get('runtime_id') or
                               engine.get('pid') != task.get('pid') or not native_geometry.engine_process_alive(engine)):
                    result = dict(ok=False, status='interrupted', finished=True,
                                  error='原导出进程已结束或替换，未重新导出，也未把已有部分文件当作成功。')
                else:
                    view = view_state(root)
                    candidate = (view or {}).get('export') or {}
                    if candidate.get('path') == task.get('path') and (view or {}).get('runtime_id') == task.get('runtime_id'):
                        progress = candidate
        else:
            state = workflow() if workflow else {}
            receipt = state.get('resultExportReceipt') or {}
            result = receipt if receipt.get('revision') == task['revision'] else {}
            if not result and (state.get('resultExport') or {}).get('revision', 0) > task['revision']:
                result = dict(ok=False, status='interrupted', error='旧导出已被新请求替换，未推断旧任务成功。')
        status = result.get('status', 'pending')
        finished = status in EXPORT_TERMINAL
        if result.get('finished') and not finished:
            raise ValueError('导出回执没有受支持的真实终态。')
        if finished or time.monotonic() >= deadline:
            metadata = {key: result[key] for key in ('error', 'width', 'height', 'frame_count',
                'source_sample_count', 'encoded_frame_count', 'duration_seconds', 'timing_basis',
                'timing_warning', 'validation', 'display_range', 'data_range', 'color_range_binding',
                'layers', 'layer_settings') if key in result}
            return dict(**common, **metadata, ok=status not in ('failed', 'cancelled', 'interrupted'),
                        status=status, finished=finished, timed_out=not finished and wait > 0,
                        progress=progress, summary='已读取视频导出的真实状态。')
        time.sleep(min(.1, max(0, deadline - time.monotonic())))


def export_video(root: Path, args: dict) -> dict:
    """Request the live native viewport; never substitute the legacy renderer."""
    import math
    current = active(root)
    if current is None:
        raise ValueError('请先在当前原生视口打开真实计算结果。')
    fmt = str(args.get('format') or '').lower()
    speed = args.get('speed', 1.)
    if (fmt not in ('mp4', 'gif', 'webm') or isinstance(speed, bool)
            or not isinstance(speed, (int, float)) or not math.isfinite(speed) or not .1 <= speed <= 10):
        raise ValueError('请选择 MP4、GIF 或 WebM，播放速度应在0.1到10倍之间。')
    resolution = str(args.get('resolution') or 'source')
    if resolution not in ('source', '1080', '720', '480'):
        raise ValueError('请选择当前视口、1080p、720p或480p。')
    folder = root / 'reports'
    folder.mkdir(exist_ok=True)
    if not folder.resolve().is_relative_to(root.resolve()):
        raise ValueError('当前成果文件夹位于项目外，请核对保存位置。')
    name = str(args.get('filename') or '结果动画')
    if Path(name).name != name or '/' in name or '\\' in name or len(name) > 100:
        raise ValueError('导出名称请使用单个文件名。')
    name = name[:-len(Path(name).suffix)] if Path(name).suffix.lower() in ('.mp4', '.gif', '.webm') else name
    target = folder / (name + '.' + fmt)
    index = 2
    while target.exists():
        target = folder / (name + '-' + str(index) + '.' + fmt)
        index += 1
    base = native_geometry.provider_paths(root, 'native')
    request_id = uuid4().hex
    wait = float(args.get('wait_seconds', 30))
    if isinstance(args.get('wait_seconds'), bool) or not math.isfinite(wait) or not 0 <= wait <= 30:
        raise ValueError('查询等待时间应在0至30秒之间。')
    register_export(root, request_id, backend='native', job_id=current['job_id'],
        manifest_revision=current['manifest_revision'], runtime_id=current.get('runtime_id'), pid=current.get('pid'),
        path=str(target), file=str(target.relative_to(root)).replace('\\', '/'), format=fmt, speed=speed, resolution=resolution)
    native_geometry.atomic_json(base / 'commands' / (request_id + '.json'), dict(
        action='export_results', request_id=request_id, path=str(target), format=fmt, speed=speed,
        resolution=resolution, job_id=current['job_id'], manifest_revision=current['manifest_revision'],
        directory=str(root.resolve()), runtime_id=current.get('runtime_id'), pid=current.get('pid')))
    return export_status(root, request_id, wait)


def cancel_export(root: Path, args: dict) -> dict:
    """Cancel only an owned export request, through the native command lane."""
    import re
    target_id = args.get('request_id')
    if not isinstance(target_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', target_id):
        raise ValueError('请提供视频导出返回的有效 request_id。')
    root = root.resolve()
    base = native_geometry.provider_paths(root, 'native')
    target_path = base / 'command-results' / (target_id + '.json')
    target = native_geometry.read_json(target_path)
    common = dict(request_id=target_id, status_path=str(target_path))
    if (target.get('action') != 'export_results' or target.get('request_id') != target_id
            or target.get('directory') != str(root)):
        return dict(ok=False, status='unknown_request', cancelled=False, cancel_requested=False,
                    summary='当前对话没有该视频导出请求，未取消任何操作。', **common)
    if target.get('finished'):
        return dict(ok=True, status='already_finished', export_status=target.get('status'),
                    cancelled=target.get('status') == 'cancelled', cancel_requested=False,
                    summary='该视频导出已经结束，保留原终态，未执行新的取消。', **common)
    current = active(root)
    if (current is None or target.get('runtime_id') != current.get('runtime_id')
            or target.get('pid') != current.get('pid')):
        return dict(ok=False, status='unavailable', cancelled=False, cancel_requested=False,
                    summary='该导出的原生运行环境当前不可用，未取消其他操作。', **common)
    cancel_id = uuid4().hex
    receipt = base / 'command-results' / (cancel_id + '.json')
    native_geometry.atomic_json(base / 'commands' / (cancel_id + '.json'), dict(
        action='cancel_result_export', request_id=cancel_id, export_request_id=target_id,
        directory=str(root), runtime_id=current.get('runtime_id'), pid=current.get('pid'),
        job_id=current['job_id'], manifest_revision=current['manifest_revision'], created_at=time.time()))
    common.update(cancel_request_id=cancel_id, cancel_status_path=str(receipt))
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        result = native_geometry.read_json(receipt)
        if result.get('finished'):
            if result.get('ok') and result.get('status') == 'cancel_requested':
                terminal = native_geometry.read_json(target_path)
                if terminal.get('finished'):
                    return dict(ok=True, status='cancelled' if terminal.get('status') == 'cancelled' else 'already_finished',
                                export_status=terminal.get('status'), cancelled=terminal.get('status') == 'cancelled',
                                cancel_requested=True, summary='该视频导出的最终状态已记录。', **common)
            return dict({key: value for key, value in result.items() if key not in
                         ('request_id', 'export_request_id', 'status_path', 'cancel_status_path', 'cancel_request_id')}, **common)
        time.sleep(.05)
    return dict(ok=True, status='pending', cancelled=False, cancel_requested=False,
                summary='指定导出的取消指令已排队，原生回执尚未确认；未宣称导出已取消。', **common)


def _activate_result_context(root: Path, engine: dict, deadline: float):
    """Use the native save/restore protocol, without a modeling task or HWND.

    start_engine registers the conversation and adopts the shared process; it
    deliberately does not select its active context. The ordinary reload
    control goes through activate_project, including preservation of the old
    conversation and restoration of the target's documents/result view.
    """
    root = root.resolve()
    runtime = engine.get('runtime_base')
    if not engine.get('runtime_id') or not runtime:
        if not native_geometry.engine_process_alive(engine):
            raise ValueError('原生视图进程已停止；完整计算结果和缓存仍保留。')
        if Path(engine.get('active_directory') or root).resolve() != root:
            raise ValueError('当前原生运行环境不能恢复此对话，完整结果和缓存仍保留。')
        return engine, None
    shared = Path(runtime)
    expected = engine.get('runtime_id'), engine.get('pid')
    def physical_state():
        actual = native_geometry.read_json(shared / 'engine.json')
        if ((actual.get('runtime_id'), actual.get('pid')) != expected
                or not native_geometry.engine_process_alive(actual)):
            raise ValueError('原生视图运行进程已变化；完整计算结果和缓存仍保留。')
        return actual
    actual = physical_state()
    previous_error = actual.get('error') if actual.get('status') == 'error' else None
    if actual.get('status') == 'ready' and Path(actual.get('active_directory') or '').resolve() == root:
        return actual, None
    registered = native_geometry.read_json(shared / 'projects.json').get('items', [])
    if str(root) not in {str(Path(item).resolve()) for item in registered}:
        raise ValueError('原生结果视图尚未注册当前对话，未向其他对话发送显示命令。')
    current = native_geometry.read_json(shared / 'control.json')
    if current.get('quit'):
        return actual, dict(ok=False, reason='native_quitting', error='原生视图正在退出，完整结果和缓存仍保留。')
    request_id = uuid4().hex
    # Context activation does not fabricate desktop ownership or visibility.
    # The authenticated panel independently supplies its own bounds and HWND.
    native_geometry.atomic_json(shared / 'control.json', dict(
        directory=str(root), visible=False, reload=True, request_id=request_id))
    while True:
        actual = physical_state()
        current = native_geometry.read_json(shared / 'control.json')
        if (current.get('quit') or (current.get('request_id') != request_id
                and Path(current.get('directory') or '').resolve() != root)):
            return actual, dict(ok=True, status='superseded', display_requested=False,
                context_request_id=request_id, summary='较新的原生查看操作已替代此次请求，结果缓存仍保留。')
        if actual.get('status') == 'error' and (actual.get('error') != previous_error or time.monotonic() >= deadline):
            return actual, dict(ok=False, reason='native_context_restore_failed', context_request_id=request_id,
                error=actual.get('error') or '原生对话保存或恢复失败，原有模型和结果均已保留。')
        if actual.get('status') == 'ready' and Path(actual.get('active_directory') or '').resolve() == root:
            return actual, None
        if time.monotonic() >= deadline:
            return actual, dict(ok=True, pending=True, display_requested=False, context_request_id=request_id,
                summary='真实结果已缓存，原生视图正在保存并恢复当前对话；就绪后可继续显示，无需重新计算。')
        time.sleep(.05)


def indexed_sample(catalog, sample_id):
    """Resolve a saved layer-union coordinate to its exact published sample."""
    matches = [s for s in catalog['samples'] if s['id'] == sample_id]
    if len(matches) != 1:
        raise ValueError('已登记的样本无法唯一定位。')
    row = matches[0]
    if not catalog.get('layers'):
        return row
    dataset_id = catalog['dataset']['id']
    index = row.get('layer_indices', {}).get(dataset_id)
    layers = [l['catalog'] for l in catalog['layers'] if l['dataset_id'] == dataset_id]
    if len(layers) != 1 or type(index) is not int or not 0 <= index < len(layers[0]['samples']):
        raise ValueError('所选相在该物理时刻没有快照。')
    sample = layers[0]['samples'][index]
    if _snapshot_time(row['coordinates']) != _snapshot_time(sample['coordinates']):
        raise ValueError('已登记的时间轴与所选相的样本不一致。')
    return sample


def indexed_selection(root, args, client, job_id):
    """Resolve a unified snapshot selection without starting the legacy viewport."""
    from . import precision_cad
    path, catalog, _ = prepare(root, args, client, job_id)
    guard = getattr(client, 'view_guard', None)
    if guard is not None:
        guard()
    sample = indexed_sample(catalog, catalog['selected_sample_id'])
    fields = precision_cad.indexed_display_fields(args, catalog)
    if not catalog.get('layers'):
        # Keep the engineering catalog.json cache separate from the
        # registered view, just as for a multi-layer request.
        path = path.parent.parent / 'layers' / (uuid4().hex + '.json')
        native_geometry.atomic_json(path, catalog)
    return dict(catalog_path=str(path), selected_coordinates=sample['coordinates'],
                selected_sample_id=sample['id'], dataset_id=catalog['dataset']['id'],
                field_id=catalog['selected_field_id'], _indexed_fields=fields)


def show(root: Path, args: dict, client, job_id: str) -> dict:
    try:
        wait = float(args.get('wait_seconds', 3))
    except (TypeError, ValueError) as error:
        raise ValueError('显示等待时间应为有限数值。') from error
    if not math.isfinite(wait) or wait < 0 or wait > 30:
        raise ValueError('显示等待时间应在0到30秒之间；不限制计算任务。')
    if isinstance(client, SnapshotView):
        return dict(ok=True, status='indexed', applied=False, pending=False,
                    **indexed_selection(root, args, client, job_id))
    path, catalog, frame = prepare(root, args, client, job_id)
    guard = getattr(client, 'view_guard', None)
    if guard is not None:
        guard()
    return show_prepared(root, args, path, catalog, frame, wait)


def show_prepared(root, args, path, catalog, frame, wait=3):
    root = root.resolve()
    job_id = catalog['job_id']
    presentation = {key: catalog[key] for key in ('warnings', 'rigid_diagnostics') if key in catalog}
    if catalog.get('layers'):
        selected = next(s for s in catalog['samples'] if s['id'] == catalog['selected_sample_id'])
        presentation['layers'] = []
        for layer in catalog['layers']:
            index = selected['layer_indices'][layer['dataset_id']]
            child = layer['catalog']
            presentation['layers'].append(dict(job_id=child['job_id'], manifest_revision=child['manifest_revision'],
                dataset_id=layer['dataset_id'], sample_id=child['samples'][index]['id'] if index is not None else None,
                coordinates=selected['coordinates'], visible=layer['visible'], coloring=layer['coloring'],
                field_id=layer['field_id'], component=layer['component'],
                status='missing' if index is None else 'ready' if layer['visible'] else 'hidden'))
    if catalog.get('display_source'):
        presentation['display_source'] = {key: catalog['display_source'][key] for key in (
            'id', 'kind', 'server_manifest_revision', 'server_dataset_id', 'selected_sample_id',
            'metadata_source', 'field_metadata_scope')}
        presentation['display_source'].update(selected_coordinates=frame['coordinates'],
            selected_frame_index=next(i for i, sample in enumerate(catalog['samples']) if sample['id'] == catalog['selected_sample_id']))
    if frame.get('rigid_pose_source'): presentation['rigid_pose_source'] = frame['rigid_pose_source']
    try:
        engine = native_geometry.start_engine(root)
    except ValueError as error:
        if '运行环境未准备完成' not in str(error):
            raise
        engine = dict(status='error', reason='missing_runtime', error=str(error))
    base = native_geometry.provider_paths(root, 'native')
    # A cold native process publishes its capabilities once the Qt bridge is
    # ready. Never queue an unknown command into an older live user runtime.
    ready_deadline = time.monotonic() + wait
    while engine.get('status') == 'starting' and time.monotonic() < ready_deadline:
        time.sleep(.05)
        engine = native_geometry.task_result(root).get('engine') or {}
    engine = native_geometry.engine_startup_state(engine)
    if engine.get('status') in ('error', 'stopped'):
        return dict(ok=False, status='failed', pending=False, reason=engine.get('reason') or 'native_engine_stopped',
                    error=engine.get('error') or '原生视图进程已停止；完整结果缓存仍保留。',
                    summary=engine.get('error') or '原生视图进程已停止；完整结果缓存仍保留。',
                    catalog_path=str(path), source_assets=frame['source_assets'], **presentation)
    if not engine.get('result_viewer'):
        if engine.get('status') == 'starting' and native_geometry.engine_process_alive(engine):
            return dict(ok=True, status='queued', pending=True, display_requested=False,
                        summary='真实结果已缓存，原生界面仍在启动，尚未请求显示。',
                        wait_condition='native_engine_ready', startup_deadline_seconds=30,
                        startup_identity={key: engine.get(key) for key in ('runtime_id', 'pid', 'started_at')},
                        catalog_path=str(path), source_assets=frame['source_assets'], **presentation)
        return dict(ok=False, error='当前原生视图尚不支持结果图层。请正常保存并重新打开内置几何界面后重试显示；无需重新计算。',
                    catalog_path=str(path), source_assets=frame['source_assets'], **presentation)
    engine, context = _activate_result_context(root, engine, ready_deadline)
    if context is not None:
        return dict(context, catalog_path=str(path), source_assets=frame['source_assets'], **presentation)
    request_id = uuid4().hex
    response = dict(job_id=job_id, manifest_revision=catalog['manifest_revision'], dataset_id=catalog['dataset']['id'],
                    sample_id=catalog['selected_sample_id'], field_id=catalog['selected_field_id'],
                    component=catalog.get('component', 'magnitude'),
                    source_count=frame['preview']['source_count'], display_count=frame['preview']['display_count'],
                    reduction=frame['preview']['reduction'], catalog_path=str(path),
                    source_assets=frame['source_assets'], request_id=request_id, **presentation)
    request = dict(response, directory=str(root), runtime_id=engine.get('runtime_id'),
                   pid=engine.get('pid'), created_at=time.time())
    native_geometry.atomic_json(base / 'display-requests' / (request_id + '.json'), request)
    native_geometry.atomic_json(base / 'result-request.json', request)
    native_geometry.atomic_json(base / 'commands' / (request_id + '.json'),
        dict(action='load_results', request_id=request_id, catalog_path=str(path),
             **(dict(color_range=normalize_color_range(args['color_range'])) if 'color_range' in args else {})))
    return display_status(root, request_id, max(0, ready_deadline - time.monotonic()))


def display_status(root: Path, request_id: str, wait_seconds=0) -> dict:
    """Observe one display request without loading it again or changing its host.

    The immutable request is the source identity. Neither a late ACK nor the
    previously applied scene may supply a different job/version to this query.
    """
    import re
    if not isinstance(request_id, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,128}', request_id):
        raise ValueError('结果显示请求标识无效。')
    wait = float(wait_seconds)
    if not math.isfinite(wait) or not 0 <= wait <= 30:
        raise ValueError('显示状态等待时间应为 0 至 30 秒。')
    root = root.resolve()
    base = native_geometry.provider_paths(root, 'native')
    request = native_geometry.read_json(base / 'display-requests' / (request_id + '.json'))
    if request.get('request_id') != request_id or request.get('directory') != str(root):
        return dict(ok=False, status='unknown_request', request_id=request_id,
                    summary='当前对话没有该结果显示请求，未改变任何视图。')
    receipt = base / 'command-results' / (request_id + '.json')
    status_path = base / 'display-requests' / (request_id + '.status.json')
    deadline = time.monotonic() + wait
    keys = ('request_id', 'directory', 'runtime_id', 'pid', 'job_id', 'manifest_revision', 'dataset_id', 'sample_id', 'field_id', 'component')
    catalog = native_geometry.read_json(Path(request['catalog_path'])) if request.get('catalog_path') else {}
    fields = (catalog.get('dataset') or {}).get('fields') or []
    names = next((field.get('components') or [] for field in fields if field.get('id') == request.get('field_id')), [])
    def component(value):
        part = value.get('component')
        if not names or part in (None, 'magnitude') or isinstance(part, bool): return part
        try:
            index = names.index(part) if isinstance(part, str) and part in names else int(part)
            if 0 <= index < len(names): return names[index] if len(names) > 1 else 'magnitude'
        except (ValueError, TypeError):
            pass
        return part
    def scene_matches(value):
        return (all(value.get(k) == request.get(k) for k in keys[4:-1])
                and component(value) == component(request)
                and (not request.get('layers') or (len(value.get('layers', [])) == len(request['layers']) and all(
                    any(all(actual.get(k) == expected.get(k) for k in expected) for actual in value.get('layers', []))
                    for expected in request['layers']))))
    while True:
        engine = native_geometry.read_json(base / 'engine.json')
        if engine.get('runtime_base'):
            physical = native_geometry.read_json(Path(engine['runtime_base']) / 'engine.json')
            if physical.get('runtime_id') == engine.get('runtime_id'): engine = physical
        ack = native_geometry.read_json(receipt)
        live = view_state(root) or {}
        latest = native_geometry.read_json(base / 'result-request.json')
        status, condition, error = 'queued', 'native_command_ack', None
        if latest.get('request_id') != request_id:
            status, condition = 'superseded', None
        elif (engine.get('runtime_id'), engine.get('pid')) != (request.get('runtime_id'), request.get('pid')):
            status, condition, error = 'failed', None, '原生运行环境已改变，请恢复视图后重新选择结果。'
        elif engine.get('status') == 'error' or not native_geometry.engine_process_alive(engine):
            status, condition, error = 'failed', None, engine.get('error') or '原生结果进程已停止，结果缓存仍保留。'
        elif Path(engine.get('active_directory') or root).resolve() != root:
            status, condition = 'background_conversation', 'activate_conversation'
        elif ack.get('request_id') == request_id and all(ack.get(k) == request.get(k) for k in ('directory', 'runtime_id', 'pid')):
            if ack.get('reason') == 'superseded':
                status, condition = 'superseded', None
            elif ack.get('ok') is False:
                status, condition, error = 'failed', None, ack.get('error') or '真实结果显示失败。'
            elif scene_matches(ack) and not ack.get('pending') and ack.get('available'):
                status, condition = 'applied', None
            else:
                status, condition = 'loading', 'matching_scene_applied'
        elif live.get('pending'):
            status, condition = 'loading', 'matching_scene_applied'
        host, host_ack = (native_geometry.read_json(base / name) for name in ('host.json', 'host-ack.json'))
        if status in ('queued', 'loading', 'applied'):
            if host.get('visibility_reason') == 'owner_minimized':
                status, condition = 'owner_minimized', 'restore_owner_window'
            elif host.get('parent') and not host.get('visible'):
                status, condition = 'pane_collapsed', 'expand_model_panel'
            elif (host.get('request_id') and host_ack.get('request_id') == host['request_id']
                  and host_ack.get('reason') == 'owner_minimized'):
                status, condition = 'owner_minimized', 'restore_owner_window'
            elif (host.get('parent') and host.get('visible') and (host_ack.get('request_id') != host.get('request_id')
                  or not host_ack.get('hosted') or host_ack.get('parent') != host.get('parent')
                  or (request.get('runtime_id') and (host_ack.get('runtime_id') != request['runtime_id']
                      or Path(host_ack.get('active_directory') or '').resolve() != root)))):
                status, condition = 'awaiting_viewport', 'matching_host_ack'
            elif status == 'applied':
                if live.get('available') and not live.get('pending') and not scene_matches(live):
                    status, condition = 'superseded', None
                elif not live or live.get('pending') or live.get('presentation_ready') is False:
                    status, condition = 'loading', 'matching_scene_applied'
        pending = condition is not None
        value = dict(request, ok=error is None, status=status, pending=pending, applied=status == 'applied',
                     summary=error or ('真实结果图层已应用；可截取当前视图核对画面。' if status == 'applied'
                         else '较新的显示请求已替代本次请求。' if status == 'superseded'
                         else '结果显示尚未确认；按本请求等待条件查询，无需重复加载。'),
                     wait_condition=condition, status_path=str(status_path), receipt_path=str(receipt),
                     query=dict(request_id=request_id, max_wait_seconds=30),
                     timed_out=pending and time.monotonic() >= deadline)
        if error: value['error'] = error
        if status == 'applied' and request.get('layers') and scene_matches(live):
            value.update(layers=live['layers'], layer_settings=live.get('layer_settings', []),
                         source_count=live.get('total_count'), display_count=live.get('displayed_count'))
        native_geometry.atomic_json(status_path, value)
        if not pending or status in ('pane_collapsed', 'owner_minimized', 'background_conversation') or time.monotonic() >= deadline:
            return value
        time.sleep(.05)


def control_motion(root, args):
    state = active(root)
    if not state: raise ValueError('当前没有已显示的运动预览。')
    catalog = _read(Path(state['catalog_path']))
    if catalog.get('display_mode') != 'kinematic': raise ValueError('当前显示的不是独立运动预览。')
    index = args.get('frame', state['frame_index'])
    index = 0 if index == 'first' else len(catalog['samples']) - 1 if index == 'last' else index
    if type(index) is not int or not 0 <= index < len(catalog['samples']): raise ValueError('运动预览帧超出范围。')
    if 'playing' in args and type(args['playing']) is not bool: raise ValueError('playing 应为布尔值。')
    base = native_geometry.provider_paths(root, 'native')
    request_id = uuid4().hex
    native_geometry.atomic_json(base / 'commands' / (request_id + '.json'), dict(action='motion_view',
        request_id=request_id, preview_id=catalog['job_id'], manifest_revision=catalog['manifest_revision'],
        frame=index, **(dict(playing=args['playing']) if 'playing' in args else {})))
    receipt = base / 'command-results' / (request_id + '.json')
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if receipt.is_file(): return _read(receipt)
        time.sleep(.05)
    return dict(ok=True, pending=True, request_id=request_id, preview_id=catalog['job_id'])
