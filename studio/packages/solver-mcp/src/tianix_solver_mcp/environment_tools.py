"""AI Agent tools for inspecting and configuring GPU rendering and compute environments."""
from __future__ import annotations

import json
import os
from pathlib import Path
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener, urlopen

from tianix_solver_sdk.integration import normalize_loopback_url
from tianix_solver_sdk.solver_discovery import inject_shared_cuda_env
from . import cuda_setup, environment_check

_LOOPBACK_HOSTS = frozenset({'127.0.0.1', 'localhost', '::1'})
_NO_PROXY_OPENER = build_opener(ProxyHandler({}))


def _is_remote_url(raw_url: str | None) -> bool:
    if not raw_url or not raw_url.strip():
        return False
    host = (urlsplit(raw_url.strip()).hostname or '').lower()
    return bool(host) and host not in _LOOPBACK_HOSTS


GRAPHICS_BACKENDS = ('auto', 'd3d11', 'vulkan', 'gl', 'swiftshader')
RENDER_QUALITY_PRESETS = ('auto', 'performance', 'balanced', 'quality')

ENVIRONMENT_TOOLS = [
    (
        'get_environment_capabilities',
        '查询本机 GPU 列表、WebGL 渲染状态及本地 CUDA 12 / 远程求解器能力（缺 CUDA 时须先告知并询问用户）。',
        {
            'type': 'object',
            'properties': {},
            'required': [],
            'additionalProperties': False,
        },
    ),
    (
        'configure_compute_environment',
        '查询或配置计算环境（status/recheck/setup_cuda/pause_cuda）；严禁未经用户同意调用 setup_cuda，下载自检后热激活无需重启。',
        {
            'type': 'object',
            'properties': {
                'action': {
                    'type': 'string',
                    'enum': ['status', 'recheck', 'setup_cuda', 'pause_cuda'],
                    'default': 'status',
                },
                'wait_seconds': {
                    'type': 'number',
                    'minimum': 0,
                    'maximum': 30,
                    'default': 0,
                },
            },
            'required': [],
            'additionalProperties': False,
        },
    ),
    (
        'configure_gpu_rendering',
        '配置三维视口 GPU 渲染后端、画质预设（保留 100% 显示粒子）与实时 view_settings。',
        {
            'type': 'object',
            'properties': {
                'graphics_backend': {
                    'type': 'string',
                    'enum': list(GRAPHICS_BACKENDS),
                },
                'render_quality_preset': {
                    'type': 'string',
                    'enum': list(RENDER_QUALITY_PRESETS),
                },
                'prefer_high_performance_gpu': {
                    'type': 'boolean',
                },
                'view_settings': {
                    'type': 'object',
                    'properties': {
                        'appearance': {'type': 'string', 'enum': ['field', 'water']},
                        'lighting': {'type': 'boolean'},
                        'shadows': {'type': 'boolean'},
                        'particleShape': {
                            'type': 'string',
                            'enum': ['sphere', 'disc', 'cube', 'square', 'diamond', 'ring'],
                        },
                        'particleScale': {'type': 'number', 'minimum': 0.25, 'maximum': 4},
                        'particleOutline': {'type': 'boolean'},
                        'backgroundStyle': {
                            'type': 'string',
                            'enum': ['solid', 'gradient', 'studio', 'grid'],
                        },
                        'background': {'type': 'string', 'pattern': '^#[0-9a-fA-F]{6}$'},
                        'followTheme': {'type': 'boolean'},
                        'perspective': {'type': 'boolean'},
                        'dimensions': {'type': 'boolean'},
                        'geometryStyle': {
                            'type': 'string',
                            'enum': [
                                'by_material',
                                'by_geometry',
                                'by_modeling',
                                'uniform',
                            ],
                        },
                        'cadBackgroundStyle': {
                            'type': 'string',
                            'enum': ['solid', 'gradient', 'studio', 'grid'],
                        },
                        'showEdges': {'type': 'boolean'},
                        'particleSizeScale': {'type': 'number', 'minimum': 0.4, 'maximum': 3},
                    },
                    'additionalProperties': False,
                },
                'apply_restart': {
                    'type': 'boolean',
                    'default': False,
                },
            },
            'required': [],
            'additionalProperties': False,
        },
    ),
]

ENVIRONMENT_TOOL_NAMES = frozenset(name for name, _, _ in ENVIRONMENT_TOOLS)


def _conversation_context(project_root: Path | None, metadata: dict | None) -> dict:
    context: dict = {}
    if project_root is not None:
        context['directory'] = str(project_root)
        session_id = (metadata or {}).get('agent-session-id')
        if not session_id:
            conv_file = project_root / 'conversation.json'
            if conv_file.is_file():
                try:
                    session_id = json.loads(conv_file.read_text(encoding='utf8')).get('sessionId')
                except (OSError, ValueError):
                    session_id = None
        if session_id:
            context['sessionId'] = session_id
    return context


def _post_bridge(route: str, payload: dict) -> dict:
    url = normalize_loopback_url((os.environ.get('MPM_STUDIO_BRIDGE_URL') or '').strip())
    token = (os.environ.get('MPM_STUDIO_BRIDGE_TOKEN') or '').strip()
    if not url or not token:
        raise RuntimeError('DESKTOP_BRIDGE_UNAVAILABLE')
    request = Request(
        url.rstrip('/') + route,
        data=json.dumps(payload).encode('utf-8'),
        headers={
            'Authorization': f'Bearer {token}',
            'Content-Type': 'application/json',
        },
        method='POST',
    )
    try:
        host = (urlsplit(request.full_url).hostname or '').lower()
        opener = _NO_PROXY_OPENER.open if host in _LOOPBACK_HOSTS else urlopen
        with opener(request, timeout=25) as response:
            return json.load(response)
    except HTTPError as exc:
        try:
            err_body = json.load(exc)
            message = err_body.get('error') or str(exc)
        except Exception:
            message = str(exc)
        raise ValueError(message) from exc
    except URLError as exc:
        raise ValueError(f'无法连接 PartiCraft 桌面桥接服务：{exc.reason}') from exc


def _cuda_root() -> Path:
    return cuda_setup.default_shared_cuda_root()


def _download_size_mb() -> int:
    return round(sum(item[2] for item in cuda_setup.WHEELS) / (1024 * 1024))


def _cuda_missing_guidance_fields(cuda_status: str | None, cuda_root: Path) -> dict:
    if cuda_status not in ('missing', 'runtime-error'):
        return {}
    size_mb = _download_size_mb()
    return {
        'error_code': 'cuda_runtime_missing',
        'code': 'CUDA_RUNTIME_MISSING',
        'download_size_mb': size_mb,
        'shared_cuda_dir': str(cuda_root),
        'requires_user_confirmation': True,
        'restart_required': False,
        'action_tool': 'configure_compute_environment',
        'action_args': {'action': 'setup_cuda'},
        'setup_guidance': (
            f'检测到 NVIDIA GPU 但缺少本地/共享 CUDA 12 运行时（预计下载约 {size_mb / 1000:.2f} GB 至 {cuda_root}，'
            '跨版本永久共享）。请先告知用户并询问“是否需要我立即协助下载并配置共享 CUDA 12 运行时？”，'
            '获得用户明确同意后再调用 configure_compute_environment(action="setup_cuda")；下载完成后立即热生效，无需重启软件。'
        ),
    }


def _notify_compute_gateway_runtime_refresh(*, restart_upstream: bool = True) -> dict | None:
    raw_url = (os.environ.get('SOLVER_API_URL') or '').strip()
    token = (os.environ.get('SOLVER_API_KEY') or '').strip()
    if not raw_url or not token or _is_remote_url(raw_url):
        return None
    base = normalize_loopback_url(raw_url).rstrip('/')
    request = Request(
        base + '/compute/v1/runtime/refresh',
        data=json.dumps({'restart_upstream': bool(restart_upstream)}).encode('utf-8'),
        headers={
            'Authorization': f'Bearer {token}',
            'Content-Type': 'application/json',
        },
        method='POST',
    )
    try:
        with _NO_PROXY_OPENER.open(request, timeout=10) as response:
            parsed = json.load(response)
            return parsed if isinstance(parsed, dict) else None
    except (HTTPError, URLError, OSError, ValueError):
        return None


def hot_activate_cuda_runtime(cuda_root: Path | None = None, *, restart_upstream: bool = True) -> dict:
    """Hot-activate shared CUDA in the current process and refresh local compute gateway with zero restart."""
    root = cuda_root or _cuda_root()
    runtime_info = None
    try:
        runtime_info = cuda_setup.activate_runtime(root, update_os_environ=True)
    except (OSError, RuntimeError):
        runtime_info = None
    if runtime_info is None:
        try:
            runtime_info = inject_shared_cuda_env(os.environ, shared_root=root, update_os_environ=True)
        except (OSError, RuntimeError):
            runtime_info = None
    gateway_resp = _notify_compute_gateway_runtime_refresh(restart_upstream=restart_upstream)
    return {
        'hot_activated': bool(runtime_info is not None or (gateway_resp and gateway_resp.get('cuda_active'))),
        'runtime': runtime_info,
        'gateway_refreshed': bool(gateway_resp and gateway_resp.get('ok')),
        'gateway_upstream_ready': bool(gateway_resp and gateway_resp.get('upstream_ready')),
        'restart_required': False,
    }


def _normalize_cuda_setup_task(raw: object) -> dict | None:
    if not isinstance(raw, dict):
        return None
    task = dict(raw)
    downloaded = task.get('downloaded')
    total = task.get('total')
    if isinstance(downloaded, (int, float)) and isinstance(total, (int, float)) and total > 0:
        downloaded_int = int(downloaded)
        total_int = int(total)
        percent = task.get('percent')
        if not isinstance(percent, (int, float)):
            percent = round(min(100.0, max(0.0, (downloaded_int / total_int) * 100.0)), 1)
        task['downloaded'] = downloaded_int
        task['total'] = total_int
        task['percent'] = float(percent)
    else:
        task.setdefault('downloaded', 0)
        task.setdefault('total', sum(item[2] for item in cuda_setup.WHEELS))
        task.setdefault('percent', 0.0)
    task.setdefault('activeMirror', None)
    task.setdefault('mirrorUrl', None)
    return task


def _read_cuda_setup_task(root: Path | None = None) -> dict | None:
    task_file = (root or _cuda_root()) / 'task.json'
    if not task_file.is_file():
        return None
    try:
        data = json.loads(task_file.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return _normalize_cuda_setup_task(data)


def _task_progress_fields(task: dict | None) -> dict:
    if not task:
        return {}
    return {
        'activeMirror': task.get('activeMirror'),
        'mirrorUrl': task.get('mirrorUrl'),
        'downloaded': task.get('downloaded'),
        'total': task.get('total'),
        'percent': task.get('percent'),
    }


def _format_gpu_list(adapters: list[dict]) -> str:
    if not adapters:
        return '未检测到显卡适配器'
    parts = []
    for item in adapters:
        name = item.get('name') or 'Unknown GPU'
        vendor = item.get('vendorName') or 'Unknown'
        suffix = '软件渲染' if item.get('isSoftware') else vendor
        if item.get('active'):
            suffix = f'{suffix}, 当前激活'
        parts.append(f'{name} ({suffix})')
    return '；'.join(parts)


def _offline_capabilities() -> dict:
    cuda_root = _cuda_root()
    cuda_info = cuda_setup.inspect_environment(cuda_root)
    cuda_task = _read_cuda_setup_task(cuda_root)
    adapters = cuda_info.get('gpuAdapters') or cuda_setup.list_windows_gpu_adapters()
    cuda_status = cuda_info.get('status') or 'check-failed'
    remote_url = os.environ.get('TIANIX_SOLVER_URL') or os.environ.get('SOLVER_API_URL')
    remote_key = os.environ.get('TIANIX_SOLVER_KEY') or os.environ.get('SOLVER_API_KEY')
    remote_configured = bool(_is_remote_url(remote_url) and remote_key)
    try:
        graphics_status = environment_check.graphics_status()
    except RuntimeError:
        graphics_status = 'missing'
    results_status = environment_check.result_status()
    local_cuda_supported = cuda_status in ('ready', 'missing', 'runtime-error')
    hot_info = hot_activate_cuda_runtime(cuda_root, restart_upstream=False) if cuda_status == 'ready' else None
    missing_fields = _cuda_missing_guidance_fields(cuda_status, cuda_root)
    total_ram, available_ram = environment_check._system_memory_bytes()
    return {
        'ok': True,
        'source': 'local_probe',
        'gpu_adapters': adapters,
        'system_resources': {
            'cpu_cores': os.cpu_count() or 1,
            'total_ram_bytes': total_ram,
            'available_ram_bytes': available_ram,
        },
        'graphics_rendering': {
            'status': graphics_status,
            'results_reader': results_status,
            'vendor_agnostic_webgl': True,
            'active_backend': 'auto',
            'configured_backend': 'auto',
            'render_quality_preset': 'auto',
            'prefer_high_performance_gpu': True,
            'restart_required': False,
            'note': '三维模型与后处理渲染基于 WebGL，兼容 NVIDIA、AMD、Intel 显卡及 CPU 软件渲染，且不区分显卡品牌。',
        },
        'compute_environment': {
            'cuda_status': cuda_status,
            'cuda_versions': cuda_info.get('versions') or {},
            'local_cuda_supported': local_cuda_supported,
            'local_cuda_ready': cuda_status == 'ready',
            'remote_solver_configured': remote_configured,
            'shared_cuda_dir': str(cuda_root),
            'cuda_setup_task': cuda_task,
            'restart_required': False,
            **({'hot_activated': bool(hot_info and hot_info.get('hot_activated'))} if hot_info else {}),
            **_task_progress_fields(cuda_task),
            **missing_fields,
            'non_nvidia_note': (
                None
                if local_cuda_supported or cuda_status in ('driver-unavailable', 'driver-outdated')
                else '当前设备不含支持 CUDA 的 NVIDIA GPU，无法使用本地 CUDA 加速求解；可正常使用 WebGL 三维/后处理渲染，求解计算将使用 CPU 或远程求解器。'
            ),
        },
        'summary': (
            f'已探测显卡：{_format_gpu_list(adapters)}。'
            f'本地 CUDA 状态：{cuda_status}；'
            f'远程求解器：{"已配置" if remote_configured else "未配置"}。'
            + (f' {missing_fields["setup_guidance"]}' if missing_fields else '')
        ),
    }


def get_environment_capabilities(project_root: Path | None = None, metadata: dict | None = None) -> dict:
    if (os.environ.get('MPM_STUDIO_BRIDGE_URL') or '').strip():
        data = _post_bridge('/environment-capabilities', _conversation_context(project_root, metadata))
        report = data.get('report') or {}
        gpu_state = data.get('gpuRenderState') or report.get('gpuRenderState') or {}
        graphics_details = report.get('graphicsDetails') or {}
        adapters = report.get('gpuAdapters') or []
        compute_summary = report.get('computeSummary') or {}
        system_info = report.get('systemInfo') or {}
        cuda_status = report.get('cuda', 'check-failed')
        cuda_setup_task = _normalize_cuda_setup_task(data.get('cudaSetup'))
        cuda_root = _cuda_root()
        hot_info = hot_activate_cuda_runtime(cuda_root, restart_upstream=False) if cuda_status == 'ready' else None
        missing_fields = _cuda_missing_guidance_fields(cuda_status, cuda_root)
        return {
            'ok': True,
            'source': 'studio_bridge',
            'gpu_adapters': adapters,
            'system_resources': {
                'cpu_cores': system_info.get('cpuCores') or os.cpu_count() or 1,
                'total_ram_bytes': system_info.get('totalRamBytes', 0),
                'available_ram_bytes': system_info.get('availableRamBytes', 0),
                'free_disk_bytes': report.get('freeDiskBytes'),
                'low_disk_warning': bool(system_info.get('lowDiskWarning')),
            },
            'graphics_rendering': {
                'status': report.get('graphics', 'unchecked'),
                'precision_cad_ready': bool(report.get('precisionCadReady')),
                'results_reader': report.get('results', 'missing'),
                'webgl': graphics_details.get('webgl', 'unknown'),
                'webgl2': graphics_details.get('webgl2', 'unknown'),
                'vulkan': graphics_details.get('vulkan'),
                'vendor_agnostic_webgl': True,
                'active_backend': gpu_state.get('activeGraphicsBackend', graphics_details.get('activeBackend', 'auto')),
                'configured_backend': gpu_state.get('graphicsBackend', graphics_details.get('configuredBackend', 'auto')),
                'render_quality_preset': gpu_state.get('renderQualityPreset', 'auto'),
                'prefer_high_performance_gpu': gpu_state.get('preferHighPerformanceGpu', True),
                'restart_required': bool(gpu_state.get('restartRequired', False)),
                'note': '三维前处理与后处理均使用浏览器 WebGL 渲染，原生支持 NVIDIA、AMD、Intel 及无独显设备，切换流畅度预设不会缩减粒子总数。',
            },
            'compute_environment': {
                'edition': compute_summary.get('edition', 'full'),
                'solver_status': report.get('solver', 'not-configured'),
                'cuda_status': cuda_status,
                'cuda_versions': report.get('cudaVersions') or {},
                'local_cuda_supported': bool(compute_summary.get('localCudaSupported')),
                'local_cuda_ready': bool(compute_summary.get('localCudaReady', cuda_status == 'ready')),
                'remote_solver_configured': bool(compute_summary.get('remoteConfigured')),
                'shared_cuda_dir': str(cuda_root),
                'cuda_setup_task': cuda_setup_task,
                'restart_required': False,
                **({'hot_activated': bool(hot_info and hot_info.get('hot_activated'))} if hot_info else {}),
                **_task_progress_fields(cuda_setup_task),
                **missing_fields,
                'non_nvidia_note': (
                    None
                    if cuda_status in ('ready', 'missing', 'runtime-error', 'driver-unavailable', 'driver-outdated')
                    else '未检测到支持 CUDA 的 NVIDIA 显卡：本地 CUDA 求解器不可用，可使用 CPU 或远程求解器；三维模型与后处理 GPU 渲染仍可正常工作。'
                ),
            },
            'summary': (
                f'显卡：{_format_gpu_list(adapters)}；'
                f'WebGL2：{graphics_details.get("webgl2", report.get("graphics", "unknown"))}，'
                f'图形后端：{gpu_state.get("graphicsBackend", "auto")}（当前运行 {gpu_state.get("activeGraphicsBackend", "auto")}），'
                f'流畅度预设：{gpu_state.get("renderQualityPreset", "auto")}；'
                f'CUDA 状态：{cuda_status}，求解器：{report.get("solver", "not-configured")}。'
                + (f' {missing_fields["setup_guidance"]}' if missing_fields else '')
            ),
        }
    return _offline_capabilities()


def configure_compute_environment(
    args: dict | None = None,
    project_root: Path | None = None,
    metadata: dict | None = None,
) -> dict:
    args = args or {}
    action = args.get('action', 'status')
    if action not in ('status', 'recheck', 'setup_cuda', 'pause_cuda'):
        raise ValueError(f'不支持的计算环境操作：{action}')
    wait_raw = args.get('wait_seconds', 0)
    try:
        wait_seconds = min(30.0, max(0.0, float(wait_raw or 0)))
    except (TypeError, ValueError):
        wait_seconds = 0.0

    cuda_root = _cuda_root()
    if (os.environ.get('MPM_STUDIO_BRIDGE_URL') or '').strip():
        payload = {**_conversation_context(project_root, metadata), 'action': action}
        data = _post_bridge('/configure-compute', payload)
        if action == 'status' and wait_seconds > 0:
            deadline = time.monotonic() + wait_seconds
            while time.monotonic() < deadline:
                task_obj = data.get('cudaSetup') if isinstance(data.get('cudaSetup'), dict) else None
                task_state = task_obj.get('state') if task_obj else None
                cur_cuda = (data.get('report') or {}).get('cuda', data.get('status'))
                if cur_cuda == 'ready' or task_state not in ('running', 'pausing'):
                    break
                time.sleep(min(1.0, max(0.1, deadline - time.monotonic())))
                data = _post_bridge('/configure-compute', payload)
        report = data.get('report') or {}
        cuda_status = report.get('cuda', data.get('status'))
        ok = data.get('ok', True)
        cuda_setup_task = _normalize_cuda_setup_task(data.get('cudaSetup'))
        task_completed = bool(cuda_setup_task and cuda_setup_task.get('state') == 'completed')
        hot_info = None
        if cuda_status == 'ready' or task_completed:
            hot_info = hot_activate_cuda_runtime(cuda_root, restart_upstream=True)
            if task_completed and cuda_status != 'ready':
                cuda_status = 'ready'
        missing_fields = _cuda_missing_guidance_fields(cuda_status, cuda_root) if action in ('status', 'recheck') else {}
        summary = data.get('summary')
        if not summary:
            if cuda_status == 'ready':
                summary = (
                    f'CUDA 12 运行时已就绪并完成热激活（求解器={report.get("solver", "ready")}），'
                    '无需重启 PartiCraft，可直接继续校验与提交求解。'
                )
            elif action == 'recheck':
                summary = f'已完成计算与渲染环境重检：CUDA={cuda_status}，求解器={report.get("solver", "unknown")}，WebGL={report.get("graphics", "unknown")}。'
            else:
                summary = f'计算环境状态：CUDA={cuda_status}，求解器={report.get("solver", "unknown")}。'
        elif action == 'setup_cuda' and ok and cuda_status != 'ready':
            summary = f'{summary.rstrip("。")}；下载与自检完成后将自动热生效，无需重启软件（可用 configure_compute_environment(action="status", wait_seconds=15) 跟踪进度）。'
        return {
            'ok': ok,
            'action': action,
            'status': 'ready' if task_completed else data.get('status', cuda_status),
            'cuda_status': cuda_status,
            'cuda_versions': report.get('cudaVersions') or {},
            'cuda_setup_task': cuda_setup_task,
            'shared_cuda_dir': str(cuda_root),
            'restart_required': False,
            'hot_activated': bool(hot_info and hot_info.get('hot_activated')),
            'gateway_refreshed': bool(hot_info and hot_info.get('gateway_refreshed')),
            **_task_progress_fields(cuda_setup_task),
            **missing_fields,
            'solver_status': report.get('solver'),
            'gpu_adapters': report.get('gpuAdapters') or [],
            'summary': summary,
        }

    cuda_info = cuda_setup.inspect_environment(cuda_root)
    cuda_task = _read_cuda_setup_task(cuda_root)
    cuda_status = cuda_info.get('status', 'check-failed')
    if action == 'setup_cuda':
        if cuda_status == 'unsupported':
            return {
                'ok': False,
                'action': action,
                'status': 'unsupported',
                'cuda_status': cuda_status,
                'gpu_adapters': cuda_info.get('gpuAdapters') or [],
                'restart_required': False,
                'summary': '当前设备未检测到支持 CUDA 的 NVIDIA 显卡，无法配置本地 CUDA 求解加速；三维模型与后处理 WebGL GPU 渲染无需 CUDA 即可正常工作。',
            }
        if cuda_status == 'driver-unavailable':
            return {
                'ok': False,
                'action': action,
                'status': 'driver-unavailable',
                'cuda_status': cuda_status,
                'gpu_adapters': cuda_info.get('gpuAdapters') or [],
                'restart_required': False,
                'summary': '检测到 NVIDIA 显卡但驱动（nvcuda.dll）不可用，请先安装或更新 NVIDIA 驱动。',
            }
        if cuda_status == 'driver-outdated':
            return {
                'ok': False,
                'action': action,
                'status': 'driver-outdated',
                'cuda_status': cuda_status,
                'gpu_adapters': cuda_info.get('gpuAdapters') or [],
                'restart_required': False,
                'summary': '当前 NVIDIA 驱动版本不支持 CUDA 12.x（需要 R525+ 驱动），请先更新驱动后再配置本地 CUDA 运行时。',
            }
        if cuda_status == 'ready':
            hot_info = hot_activate_cuda_runtime(cuda_root, restart_upstream=True)
            return {
                'ok': True,
                'action': action,
                'status': 'ready',
                'cuda_status': 'ready',
                'cuda_versions': cuda_info.get('versions') or {},
                'cuda_setup_task': cuda_task,
                'shared_cuda_dir': str(cuda_root),
                'hot_activated': bool(hot_info.get('hot_activated')),
                'gateway_refreshed': bool(hot_info.get('gateway_refreshed')),
                'restart_required': False,
                **_task_progress_fields(cuda_task),
                'gpu_adapters': cuda_info.get('gpuAdapters') or [],
                'summary': '共享 CUDA 12 运行时已就绪并已热生效，无需重启软件，可直接开始校验与求解。',
            }
        try:
            install_result = cuda_setup.install(cuda_root, reconfigure=(cuda_status == 'runtime-error'))
        except Exception as exc:
            return {
                'ok': False,
                'action': action,
                'status': 'failed',
                'cuda_status': cuda_status,
                'shared_cuda_dir': str(cuda_root),
                'restart_required': False,
                'error': str(exc),
                'summary': f'下载或校验共享 CUDA 12 运行时失败：{exc}',
            }
        if install_result == 'ready':
            hot_info = hot_activate_cuda_runtime(cuda_root, restart_upstream=True)
            refreshed_info = cuda_setup.inspect_environment(cuda_root)
            refreshed_task = _read_cuda_setup_task(cuda_root)
            return {
                'ok': True,
                'action': action,
                'status': 'ready',
                'cuda_status': 'ready',
                'cuda_versions': refreshed_info.get('versions') or {},
                'cuda_setup_task': refreshed_task,
                'shared_cuda_dir': str(cuda_root),
                'hot_activated': bool(hot_info.get('hot_activated')),
                'gateway_refreshed': bool(hot_info.get('gateway_refreshed')),
                'restart_required': False,
                **_task_progress_fields(refreshed_task),
                'gpu_adapters': refreshed_info.get('gpuAdapters') or [],
                'summary': '共享 CUDA 12 运行时已下载、校验通过并立即热生效，无需重启软件，可直接继续校验与提交求解。',
            }
        return {
            'ok': False,
            'action': action,
            'status': str(install_result),
            'cuda_status': str(install_result),
            'shared_cuda_dir': str(cuda_root),
            'restart_required': False,
            'summary': f'未能完成本地 CUDA 12 运行时配置，当前状态：{install_result}。',
        }
    if action == 'pause_cuda':
        return {
            'ok': True,
            'action': action,
            'status': 'idle',
            'cuda_setup_task': cuda_task,
            'restart_required': False,
            **_task_progress_fields(cuda_task),
            'summary': '当前未连接桌面后台任务管理器，无运行中的 CUDA 下载任务可暂停。',
        }
    hot_info = hot_activate_cuda_runtime(cuda_root, restart_upstream=False) if cuda_status == 'ready' else None
    missing_fields = _cuda_missing_guidance_fields(cuda_status, cuda_root)
    summary = (
        f'本地计算环境探测：CUDA={cuda_status}，显卡：{_format_gpu_list(cuda_info.get("gpuAdapters") or [])}。'
    )
    if cuda_status == 'ready':
        summary += ' 共享 CUDA 12 运行时已热激活，无需重启软件即可直接求解。'
    elif missing_fields:
        summary += ' ' + missing_fields['setup_guidance']
    return {
        'ok': True,
        'action': action,
        'status': cuda_status,
        'cuda_status': cuda_status,
        'cuda_versions': cuda_info.get('versions') or {},
        'cuda_setup_task': cuda_task,
        'shared_cuda_dir': str(cuda_root),
        'hot_activated': bool(hot_info and hot_info.get('hot_activated')),
        'gateway_refreshed': bool(hot_info and hot_info.get('gateway_refreshed')),
        'restart_required': False,
        **_task_progress_fields(cuda_task),
        **missing_fields,
        'gpu_adapters': cuda_info.get('gpuAdapters') or [],
        'summary': summary,
    }


def configure_gpu_rendering(
    args: dict | None = None,
    project_root: Path | None = None,
    metadata: dict | None = None,
) -> dict:
    args = args or {}
    if 'graphics_backend' in args and args['graphics_backend'] not in GRAPHICS_BACKENDS:
        raise ValueError(f'无效的 graphics_backend：{args["graphics_backend"]}')
    if 'render_quality_preset' in args and args['render_quality_preset'] not in RENDER_QUALITY_PRESETS:
        raise ValueError(f'无效的 render_quality_preset：{args["render_quality_preset"]}')

    if not (os.environ.get('MPM_STUDIO_BRIDGE_URL') or '').strip():
        return {
            'ok': False,
            'status': 'desktop_bridge_unavailable',
            'summary': '当前未连接 PartiCraft 桌面桥接服务，无法写入或热更新 GPU 渲染配置与视口参数；请通过 PartiCraft 桌面端发起对话。',
        }

    payload = {**_conversation_context(project_root, metadata)}
    for key in (
        'graphics_backend',
        'render_quality_preset',
        'prefer_high_performance_gpu',
        'view_settings',
        'apply_restart',
    ):
        if key in args and args[key] is not None:
            payload[key] = args[key]

    data = _post_bridge('/configure-gpu-rendering', payload)
    gpu_state = data.get('gpuRenderState') or {}
    applied_view = data.get('appliedViewSettings') or {}
    restart_required = bool(gpu_state.get('restartRequired'))
    restart_requested = bool(data.get('restartRequested'))

    parts = [
        f'当前 GPU 渲染配置：图形后端={gpu_state.get("graphicsBackend", "auto")}（运行中={gpu_state.get("activeGraphicsBackend", "auto")}），'
        f'流畅度预设={gpu_state.get("renderQualityPreset", "auto")}（不缩减粒子数），'
        f'高性能 GPU 优选={"开启" if gpu_state.get("preferHighPerformanceGpu", True) else "关闭"}。'
    ]
    if applied_view:
        parts.append(f'已即时更新视口参数：{", ".join(applied_view.keys())}。')
    if restart_requested:
        parts.append('已触发重启 PartiCraft 以应用新的图形后端。')
    elif restart_required:
        parts.append('图形后端改动将在下次重启 PartiCraft 后生效。')

    return {
        'ok': bool(data.get('ok', True)),
        'gpu_render_state': gpu_state,
        'applied_view_settings': applied_view,
        'restart_required': restart_required,
        'restart_requested': restart_requested,
        'summary': ' '.join(parts),
    }


def invoke(name: str, args: dict | None, project_root: Path | None = None, metadata: dict | None = None) -> dict:
    if name == 'get_environment_capabilities':
        return get_environment_capabilities(project_root, metadata)
    if name == 'configure_compute_environment':
        return configure_compute_environment(args, project_root, metadata)
    if name == 'configure_gpu_rendering':
        return configure_gpu_rendering(args, project_root, metadata)
    raise ValueError(f'未知的环境配置工具：{name}')
