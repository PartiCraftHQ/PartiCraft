"""Full-resolution local presentation of SHA-verified public original assets.

The installed public CPU SDK/VTK runs in a separate interpreter. Catalogs hold
no credentials; only the requested sample and field are decoded on demand.
"""
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import subprocess

from . import native_geometry

UNIFIED_SOLVER = 'mpm.unified.implicit'
UNIFIED_SNAPSHOT = 'mpm.unified.snapshot.npz'
FULL_FORMATS = ('mpm.native.vtu', 'mpm.native.npz', UNIFIED_SNAPSHOT)


def frame_path(directory, sample_id, field_id):
    return Path(directory) / 'frames' / hashlib.sha256(sample_id.encode()).hexdigest() / (hashlib.sha256(field_id.encode()).hexdigest() + '.json')


def runtime_helper(solver_id=None):
    runtime = native_geometry.runtime_root()
    lock_path = runtime / 'mpm-runtime.lock.json'
    if not lock_path.is_file():
        raise ValueError('缺少产品捆绑的全量结果读取环境。')
    lock = json.loads(lock_path.read_text(encoding='utf-8-sig'))
    from tianix_solver_sdk.distribution import preprocessing_only
    installation = (runtime / 'result-reader/reader.json' if preprocessing_only() or solver_id in ('mpm.implicit.solid', UNIFIED_SOLVER)
                    else runtime / 'solvers' / lock['directory'] / 'installation.json')
    if not installation.is_file():
        raise ValueError('缺少产品捆绑的全量结果读取环境。')
    installed = json.loads(installation.read_text(encoding='utf-8'))
    if installed.get('solver') != lock.get('solver'):
        raise ValueError('全量结果读取器与已安装的默认求解器身份不一致。')
    worker_module = 'tianix_solver_mcp.full_result_worker'
    worker_spec = importlib.util.find_spec(worker_module)
    helper = dict(python=str(runtime / 'python/python.exe'), worker_module=worker_module)
    worker_origin = getattr(worker_spec, 'origin', None) if worker_spec is not None else None
    if isinstance(worker_origin, str) and worker_origin.endswith('.py') and Path(worker_origin).is_file():
        helper['worker'] = worker_origin
    if not Path(helper['python']).is_file() or worker_spec is None:
        raise ValueError('缺少产品捆绑的全量结果读取环境。')
    return helper, installation


def configure(client, manifest, dataset, ordered, selected, directory, asset_loader, rigid_scene=None, root=None,
              display_source=None, source_format=None, display_fields=None):
    solver = (manifest.get('provenance') or {}).get('solver') or manifest.get('solver') or {}
    helper, installation = runtime_helper(solver.get('id'))
    locate = getattr(client, 'local_artifact_location', None)
    if locate is None and solver.get('id') != 'mpm.implicit.solid':
        from .result_sources import local_original_reader
        local = local_original_reader(client, manifest)
        if local is not None: locate = local.local_artifact_location
    topo_artifact = next((a for a in manifest.get('artifacts', [])
                          if a.get('role') == 'static-topology' or str(a.get('display_name', '')).replace('\\', '/').endswith('static_topology.npz')), None)
    topo_ref = {k: topo_artifact[k] for k in ('artifact_id', 'sha256')} if topo_artifact else None
    topo_path = (locate(topo_ref) if locate else None) if topo_ref else None
    if topo_ref and (topo_path is None or not Path(topo_path).is_file()):
        topo_path = asset_loader(client, topo_ref, directory / 'originals', '.npz')
    for sample in ordered:
        representations = [r for r in sample.get('representations', [])
                           if r.get('format_id') in FULL_FORMATS and not r.get('lossy')
                           and (r['format_id'] != UNIFIED_SNAPSHOT or solver.get('id') == UNIFIED_SOLVER)
                           and (source_format in (None, 'auto') or r.get('format_id') == source_format)]
        # Prefer the lossless VTU when both are published; no preview limit is
        # changed and original solver-owned files remain immutable.
        representation = next((r for r in representations if r['format_id'] == 'mpm.native.vtu'), None)
        representation = representation or next(iter(representations), None)
        if representation is None or representation.get('format_version') != '1.0.0':
            raise ValueError('该样本没有受支持的公开无损粒子表示，无法全量显示。')
        reference = representation['artifact']
        source = locate(reference) if locate else None
        if sample['id'] == selected['id']:
            if display_source and reference == display_source.get('metadata_source'):
                source = Path(display_source['metadata_path'])
            else:
                source = asset_loader(client, reference, directory / 'originals', '.vtu' if representation['format_id'].endswith('.vtu') else '.npz')
        request = dict(schema='particraft-full-result-source/v1', job_id=manifest['job_id'], manifest_revision=manifest['revision'],
                       dataset={key: dataset[key] for key in ('id', 'fields')}, sample=sample, representation=representation,
                       source_path=str(source) if source is not None else None, installation=str(installation),
                       cache_directory=str(directory), rigid_scene=rigid_scene,
                       solver_id=solver.get('id'), **helper)
        if display_fields is not None:
            request['source_fields'] = dataset['fields']
            request['dataset'] = dict(id=dataset['id'], fields=display_fields)
        if display_source is not None: request['display_source'] = display_source
        if topo_ref is not None:
            request['topology_source'] = dict(artifact=topo_ref, source_path=str(topo_path) if topo_path is not None else None)
        if rigid_scene and sample.get('pose_source'):
            pose = dict(sample['pose_source'])
            reference = pose['representation']['artifact']
            path = locate(reference) if locate else None
            if sample['id'] == selected['id']:
                path = asset_loader(client, reference, directory / 'originals', '.npz')
            request['pose_source'] = dict(pose, source_path=str(path) if path is not None else None)
        if root is not None:
            request['fetch_bridge'] = dict(directory=str(Path(root).resolve()),
                base=str(native_geometry.provider_paths(Path(root), 'native')))
        native_geometry.atomic_json(directory / 'sources' / (hashlib.sha256(sample['id'].encode()).hexdigest() + '.json'), request)
    return helper


def materialize_original(root, action):
    """Authenticated read of one exact frozen original; never changes a view."""
    from . import integration_tools, native_results, result_sources
    root = Path(root).resolve()
    path = Path(action.get('source_request', '')).resolve()
    allowed = (root / '.particraft/results').resolve()
    if not path.is_relative_to(allowed):
        raise ValueError('原始结果读取请求不属于当前工程。')
    request = json.loads(native_geometry.fs_path(path).read_text(encoding='utf-8'))
    cache = Path(request.get('cache_directory', '')).resolve()
    sample_id, job_id, revision = action.get('sample_id'), action.get('job_id'), action.get('manifest_revision')
    expected_path = cache / 'sources' / (hashlib.sha256(str(sample_id).encode()).hexdigest() + '.json')
    if (request.get('schema') != 'particraft-full-result-source/v1' or path != expected_path
            or not cache.is_relative_to(allowed) or (request.get('fetch_bridge') or {}).get('directory') != str(root)
            or request.get('job_id') != job_id or request.get('manifest_revision') != revision
            or (request.get('sample') or {}).get('id') != sample_id):
        raise ValueError('原始结果读取请求的作业、版本或样本来源不一致。')
    base = native_geometry.provider_paths(root, 'native')
    def current_catalog():
        view = native_geometry.read_json(base / 'result-view.json')
        current_path = Path(view.get('catalog_path') or '').resolve()
        current = native_geometry.read_json(current_path)
        if current.get('layers'):
            from .full_result_worker import layer_source_catalog
            current_path, current = layer_source_catalog(current_path, current, request, path)
        if (current_path.parent != cache or current.get('job_id') != job_id
                or current.get('manifest_revision') != revision or current.get('display_mode') != 'full'
                or (current.get('dataset') or {}).get('id') != request['dataset']['id']):
            raise ValueError('当前结果目录或冻结来源已切换，较早的原始帧读取已停止。')
        selection = action.get('read_selection')
        if selection:
            selection_path = Path(selection.get('path') or '').resolve()
            if (selection_path != cache / 'read-selection.json'
                    or native_geometry.read_json(selection_path).get('token') != selection.get('token')):
                raise ValueError('已选择其他帧或字段，较早的原始帧读取已取消。')
    current_catalog()
    state = integration_tools._load(root)
    historical = native_geometry.read_json(result_sources._path(root, job_id))
    if job_id not in state.get('jobs', {}) and not (
            historical.get('job_id') == job_id and historical.get('manifest_revision') == revision
            and historical.get('read_only') is True):
        raise ValueError('当前对话没有该作业的已授权结果来源。')
    client, _, actual_job, source = integration_tools._result_context(root,
        dict(job_id=job_id, manifest_revision=revision))
    if actual_job != job_id or (source is not None and source.get('manifest_revision') != revision):
        raise ValueError('已认证结果台账与请求版本不一致。')
    manifest = client.results(job_id, revision=revision)
    frozen = native_geometry.read_json(cache / 'manifest.json')
    if (manifest.get('job_id') != job_id or manifest.get('revision') != revision
            or manifest.get('provenance') != frozen.get('provenance')
            or frozen.get('job_id') != job_id or frozen.get('revision') != revision):
        raise ValueError('公开结果清单与冻结作业、版本或来源不一致。')
    if request.get('display_source'):
        from . import display_sources
        display_sources.validate(client, manifest, request, cache.parent / 'dsi', native_results._asset)
        sample = request['sample']
        pose = request.get('pose_source')
        if pose:
            dataset = next((d for d in manifest.get('datasets', []) if d.get('id') == pose['dataset']['id']), None)
            candidates = native_results.samples(client, dataset) if dataset else []
            actual_pose = next((s for s in candidates if s == pose['sample']), None)
            if (dataset is None or pose['dataset'] != {key: dataset[key] for key in ('id', 'fields')}
                    or actual_pose is None or pose['representation'] not in actual_pose['representations']
                    or pose['representation'].get('format_id') not in ('mpm.native.npz', UNIFIED_SNAPSHOT)
                    or not math.isclose(actual_pose['coordinates']['time'], sample['coordinates']['time'], rel_tol=1e-10, abs_tol=1e-10)):
                raise ValueError('完整VTU的独立刚体姿态来源与同作业同时间的公开NPZ不一致。')
    else:
        dataset = next((d for d in manifest.get('datasets', []) if d.get('id') == request['dataset']['id']), None)
        source_fields = request.get('source_fields', request['dataset']['fields'])
        visible = request['dataset']['fields']
        if (dataset is None or source_fields != dataset['fields']
                or len({field['id'] for field in visible}) != len(visible)
                or any(field not in source_fields for field in visible)):
            raise ValueError('原始结果读取数据集与公开清单不一致。')
        sample = next((s for s in native_results.samples(client, dataset) if s.get('id') == sample_id), None)
    representation = request.get('representation') or {}
    if (sample != request['sample'] or representation not in (sample or {}).get('representations', [])
            or representation.get('lossy') or representation.get('format_id') not in FULL_FORMATS
            or representation.get('format_version') != '1.0.0'
            or action.get('field_id') not in (sample or {}).get('field_ids', [])):
        raise ValueError('原始结果帧、字段或无损资产引用与公开清单不一致。')
    current_catalog()
    source_path = native_results._asset(client, representation['artifact'], cache / 'originals',
        '.vtu' if representation['format_id'] == 'mpm.native.vtu' else '.npz')
    pose_path = None
    if request.get('pose_source'):
        pose_path = native_results._asset(client, request['pose_source']['representation']['artifact'], cache / 'originals', '.npz')
    topo_dl = None
    if request.get('topology_source'):
        t_ref = request['topology_source'].get('artifact') or {}
        if not any(a.get('artifact_id') == t_ref.get('artifact_id') and a.get('sha256') == t_ref.get('sha256')
                   for a in manifest.get('artifacts', [])):
            raise ValueError('静态拓扑资产与公开清单不一致。')
        topo_dl = native_results._asset(client, t_ref, cache / 'originals', '.npz')
    current_catalog()
    if json.loads(native_geometry.fs_path(path).read_text(encoding='utf-8')) != request:
        raise ValueError('原始结果读取请求已更新，未覆盖较新的来源。')
    request['source_path'] = str(source_path)
    if pose_path is not None: request['pose_source']['source_path'] = str(pose_path)
    if topo_dl is not None: request['topology_source']['source_path'] = str(topo_dl)
    native_geometry.atomic_json(path, request)
    return dict(ok=True, source_path=str(source_path), source_artifact=representation['artifact'],
                job_id=job_id, manifest_revision=revision, sample_id=sample_id,
                source_request=str(path), pose_source_path=str(pose_path) if pose_path is not None else None,
                display_requested=False)


def ensure(request_path, field_id):
    request_path = Path(request_path)
    fs_req = native_geometry.fs_path(request_path)
    request = json.loads(fs_req.read_text(encoding='utf-8'))
    output = frame_path(request['cache_directory'], request['sample']['id'], field_id)
    fs_out = native_geometry.fs_path(output)
    if fs_out.is_file():
        cached = json.loads(fs_out.read_text(encoding='utf-8'))
        if cached.get('source_artifact') == request['representation']['artifact'] and cached.get('display_mode') == 'full':
            return cached
    worker_script = request.get('worker')
    worker_module = request.get('worker_module') or 'tianix_solver_mcp.full_result_worker'
    env = {key: os.environ[key] for key in ('PATH', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'USERPROFILE', 'LOCALAPPDATA', 'PYTHONDONTWRITEBYTECODE') if key in os.environ}
    for blas_key in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS'):
        env.setdefault(blas_key, '1')
    if isinstance(worker_script, str) and worker_script and not request.get('worker_module'):
        cmd = [request['python'], '-I', '-X', 'utf8', worker_script, str(request_path), field_id]
    else:
        pkg_spec = importlib.util.find_spec('tianix_solver_mcp')
        pkg_locations = list(getattr(pkg_spec, 'submodule_search_locations', None) or []) if pkg_spec is not None else []
        pkg_parent = str(Path(pkg_locations[0]).resolve().parent) if pkg_locations else ''
        if pkg_parent and 'site-packages' not in pkg_parent.lower():
            env['PYTHONNOUSERSITE'] = '1'
            env['PYTHONPATH'] = pkg_parent
            cmd = [request['python'], '-X', 'utf8', '-m', str(worker_module), str(request_path), field_id]
        else:
            cmd = [request['python'], '-I', '-X', 'utf8', '-m', str(worker_module), str(request_path), field_id]
    result = subprocess.run(cmd,
                            capture_output=True, text=True, encoding='utf-8', errors='replace',
                            env=env,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode:
        from tianix_solver_sdk.error_sanitize import sanitize_public_error_text

        rc = int(result.returncode)
        rc_hex = f'0x{rc & 0xFFFFFFFF:08X}'
        raw_detail = ((result.stderr or '').strip() or (result.stdout or '').strip())[-2500:]
        detail = sanitize_public_error_text(raw_detail)
        suffix = f'：{detail}' if detail else ''
        raise ValueError(f'全量结果读取失败（exit={rc} / {rc_hex}）{suffix}')
    if not fs_out.is_file():
        raise ValueError('全量结果读取器未交付所选真实帧。')
    return json.loads(fs_out.read_text(encoding='utf-8'))
