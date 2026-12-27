"""Asynchronous, project-owned engineering-tree navigation.

Only the public solver API prepares data. Native Qt never performs HTTP on its
UI thread, and a slow response cannot reclaim a different active conversation.
"""
from __future__ import annotations

from pathlib import Path
import re
import time

from . import native_geometry


def refresh(root: Path) -> dict:
    """Read registered job status without mutating MCP submission state."""
    from . import engineering, integration_tools
    root = root.resolve()
    state = integration_tools._load(root)
    jobs = sorted(state.get('jobs', {}))
    target = root / '.particraft/engineering'
    errors, pending = [], 0
    client = None
    for job_id in jobs:
        try:
            engineering._identifier(job_id)
            path = target / 'job-status' / (job_id + '.json')
            saved = state['jobs'][job_id]
            binding = native_geometry.read_json(target / 'jobs' / (job_id + '.json'))
            saved_status = engineering._job_status(root, job_id, saved, binding.get('snapshot') or {}, state)
            manifest_path = root / 'results' / job_id / 'result-manifest.json'
            manifest = native_geometry.read_json(manifest_path)
            manifest_present = manifest.get('job_id') == job_id
            if saved_status in integration_tools.TERMINAL and (saved_status != 'succeeded' or manifest_present):
                continue
            if not state.get('workspace_id'):
                raise ValueError('计算工作区来源尚未确认。')
            if client is None:
                client, _ = integration_tools._client(root)
            value = client.job(job_id)
            if value.get('job_id') != job_id:
                raise ValueError('计算状态的任务身份不一致。')
            actual = value['status']
            native_geometry.atomic_json(path, dict(job_id=job_id, status=actual, job=value,
                checked_at=time.time(), solver=state.get('solver')))
            if actual not in integration_tools.TERMINAL:
                pending += 1
            elif actual == 'succeeded':
                if not manifest_present:
                    manifest = client.results(job_id)
                    if manifest.get('job_id') != job_id:
                        raise ValueError('结果清单的任务身份不一致。')
                    native_geometry.atomic_json(manifest_path, manifest)
        except Exception as error:
            pending += 1
            errors.append(dict(job_id=job_id, error=str(error)))
    summary = dict(ok=not errors, checked_at=time.time(), registry_jobs=jobs,
                   pending_count=pending, errors=errors)
    try:
        engineering.reconcile(root)
    except (OSError, ValueError, RuntimeError) as error:
        summary['projection_error'] = str(error)
    native_geometry.atomic_json(target / 'status-refresh.json', summary)
    return summary


def _context(root, base, request, *, check_navigation=True):
    navigation = native_geometry.read_json(base / 'engineering-navigation.json')
    if check_navigation and navigation and navigation.get('request_id') != request.get('request_id'):
        raise ValueError('已选择其他视图，本次较早的结果跳转已停止。')
    engine = native_geometry.read_json(base / 'engine.json')
    if engine.get('runtime_base'):
        physical = native_geometry.read_json(Path(engine['runtime_base']) / 'engine.json')
        if physical.get('runtime_id') != engine.get('runtime_id'):
            raise ValueError('原生视口已更新，本次跳转已停止。')
        engine = physical
    if (request.get('runtime_id') != engine.get('runtime_id') or request.get('pid') != engine.get('pid')
            or not native_geometry.engine_process_alive(engine)
            or Path(request.get('directory') or '').resolve() != root
            or Path(engine.get('active_directory') or '').resolve() != root):
        raise ValueError('当前对话或原生视口已切换，本次跳转已停止。')
    return engine


def invoke(root: Path, args: dict) -> dict:
    root = root.resolve()
    request_id = args.get('request_id')
    if not isinstance(request_id, str) or not re.fullmatch(r'(?:[a-f0-9]{32}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})', request_id):
        raise ValueError('工程树跳转引用无效。')
    base = native_geometry.provider_paths(root, 'native')
    receipt = base / 'engineering-request-results' / (request_id + '.json')
    old = native_geometry.read_json(receipt)
    if old.get('request_id') == request_id and old.get('finished'):
        return old
    request = native_geometry.read_json(base / 'engineering-requests' / (request_id + '.json'))
    if request.get('request_id') != request_id or request.get('schema') != 'particraft-engineering-request/v1':
        raise ValueError('找不到当前工程树的真实跳转请求。')
    def finish(value):
        pending = bool(value.get('pending'))
        value = dict(value, status='running' if pending else ('completed' if value.get('ok') else 'failed'),
                     request_id=request_id, finished=not pending, directory=str(root),
                     runtime_id=request.get('runtime_id'), pid=request.get('pid'))
        native_geometry.atomic_json(receipt, value)
        return value
    try:
        if (request.get('action') or {}).get('type') == 'read_result_original':
            cancelled = base / 'engineering-request-results' / (request_id + '.cancel.json')
            if cancelled.is_file():
                raise ValueError('原始帧读取已超时或取消，未重新执行。')
            _context(root, base, request, check_navigation=False)
            from . import full_results
            value = full_results.materialize_original(root, request['action'])
            if cancelled.is_file():
                raise ValueError('原始帧读取已超时或取消，缓存保留且未请求显示。')
            _context(root, base, request, check_navigation=False)
            return finish(value)
        _context(root, base, request)
        action = request.get('action') or {}
        if action.get('type') != 'show_result':
            raise ValueError('该工程节点没有可加载的云图；请使用其实际文件或详情入口。')
        from . import integration_tools, native_results, engineering
        state = integration_tools._load(root)
        job_id = action.get('job_id')
        projection = engineering.reconcile(root)
        node = next((item for item in projection.get('nodes', []) if item.get('id') == request.get('node_id')), None)
        if node is None and job_id in state.get('jobs', {}) and request.get('node_id') == f'job:{job_id}:result':
            client, _ = integration_tools._client(root)
            manifest = client.results(job_id)
            if manifest.get('job_id') != job_id or not manifest.get('datasets'):
                raise ValueError('该作业尚无可查看的结果帧。')
            native_geometry.atomic_json(root / 'results' / job_id / 'result-manifest.json', manifest)
            projection = engineering.reconcile(root)
            node = next((item for item in projection.get('nodes', []) if item.get('id') == request['node_id']), None)
        if node is None or (node.get('action') or {}).get('job_id') != job_id:
            raise ValueError('结果节点已变化，请从当前工程树重新选择。')
        read_only = node.get('read_only') is True
        if read_only:
            # Only the coherent ledger projected by engineering can authorize
            # this path. Neither a requested job id nor read_only=True alone
            # grants access, and the exact manifest revision stays frozen.
            if action != node.get('action'):
                raise ValueError('只读结果来源已变化，请从当前工程树重新选择。')
        elif not isinstance(job_id, str) or job_id not in state.get('jobs', {}):
            raise ValueError('该计算不属于当前对话，未加载其他项目的结果。')
        native_geometry.atomic_json(receipt, dict(ok=True, status='running', pending=True, finished=False, request_id=request_id,
            summary='正在准备真实结果，当前画面保持不变。', directory=str(root),
            runtime_id=request.get('runtime_id'), pid=request.get('pid')))
        command_path = base / 'commands' / (request_id + '.json')
        command = native_geometry.read_json(command_path)
        displayed_path = base / 'command-results' / (request_id + '.json')
        displayed = native_geometry.read_json(displayed_path)
        if displayed.get('request_id') == request_id:
            return finish(dict(displayed, job_id=job_id))
        if (command.get('request_id') == request_id and command.get('action') == 'load_results'
                and command.get('engineering_request') and command.get('catalog_path')):
            path = Path(command['catalog_path'])
        else:
            if read_only:
                client, _, actual_job, source = integration_tools._result_context(root, action)
                if (actual_job != job_id or not source or source.get('manifest_revision') != action['manifest_revision']):
                    raise ValueError('只读结果身份与工程节点不一致。')
            else:
                client, _ = integration_tools._client(root)
            display_args = {key: action[key] for key in (
                'dataset_id', 'sample_id', 'frame_index', 'field_id', 'component') if key in action}
            restored = None
            if request.get('restore_result'):
                restore = request['restore_result']
                old_path = Path(restore['catalog_path']).resolve()
                if not old_path.is_relative_to((root / '.particraft/results').resolve()):
                    raise ValueError('待更新的显示缓存不属于当前工程。')
                restored = native_geometry.read_json(old_path)
                if (restored.get('job_id') != job_id or not restored.get('manifest_revision')
                        or (action.get('manifest_revision') and restored['manifest_revision'] != action['manifest_revision'])):
                    raise ValueError('旧显示缓存与已授权的结果来源不一致。')
                restored_sample = next((sample for sample in restored.get('samples', [])
                                        if sample['id'] == restore['sample_id']), None)
                dataset = restored['dataset']
                if restored.get('layers'):
                    dataset = next((layer['catalog']['dataset'] for layer in restored['layers']
                                    if layer['dataset_id'] == restore.get('dataset_id')), dataset)
                if (restored_sample is None
                        or restore['field_id'] not in {field['id'] for field in dataset['fields']}):
                    raise ValueError('待恢复的真实帧或字段与旧缓存来源不一致。')
                display_args = dict(dataset_id=dataset['id'], field_id=restore['field_id'],
                                    component=restore.get('component', restored.get('component', 'magnitude')))
                if restored.get('layers'):
                    display_args['restore_coordinates'] = restored_sample['coordinates']
                else:
                    display_args['sample_id'] = restored_sample['id']
                if not read_only:
                    original_results = client.results
                    client.results = lambda key: original_results(key, revision=restored['manifest_revision'])
            path, catalog, _ = native_results.prepare(root, display_args, client, job_id)
            if restored is not None:
                if catalog.get('manifest_revision') != restored['manifest_revision']:
                    raise ValueError('全量更新返回了另一结果版本，未替换旧结果。')
                if restored.get('visual_scene'):
                    catalog['visual_scene'] = restored['visual_scene']
                    path = path.parent / ('catalog-visual-' + catalog['visual_scene']['sha256'] + '.json')
                    native_geometry.atomic_json(path, catalog)
            _context(root, base, request)
            native_geometry.atomic_json(command_path,
                dict(action='load_results', request_id=request_id, catalog_path=str(path), engineering_request=True))
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            _context(root, base, request)
            displayed = native_geometry.read_json(displayed_path)
            if displayed.get('request_id') == request_id:
                return finish(dict(displayed, job_id=job_id, catalog_path=str(path)))
            time.sleep(.05)
        return finish(dict(ok=False, pending=True, job_id=job_id, catalog_path=str(path),
                           summary='结果已准备，原生视口仍在载入；未把等待状态标为显示成功。'))
    except Exception as error:
        return finish(dict(ok=False, pending=False, error=str(error), summary=str(error)))
