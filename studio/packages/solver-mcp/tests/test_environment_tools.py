import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

PACKAGE_SRC = Path(__file__).resolve().parents[1] / 'src'
if str(PACKAGE_SRC) not in sys.path:
    sys.path.insert(0, str(PACKAGE_SRC))

from tianix_solver_mcp import environment_tools, studio_mcp  # noqa: E402
from tianix_solver_mcp.studio_adapter import StudioAdapter  # noqa: E402
from tianix_solver_mcp.studio_tool_contracts import ENVIRONMENT_TOOL_NAMES, SOLVER_INDEPENDENT_TOOL_NAMES  # noqa: E402


class MockBridgeServer:
    def __init__(self, cuda_status='unsupported'):
        self.calls = []
        self.cuda_status = cuda_status
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args, **kwargs):
                pass

            def do_POST(self):
                length = int(self.headers.get('Content-Length') or '0')
                body = json.loads(self.rfile.read(length).decode('utf-8') or '{}')
                outer.calls.append((self.path, self.headers.get('Authorization'), body))
                if self.path == '/environment-capabilities':
                    payload = {
                        'report': {
                            'graphics': 'hardware',
                            'precisionCadReady': True,
                            'results': 'ready',
                            'solver': 'remote-ready',
                            'cuda': outer.cuda_status,
                            'gpuAdapters': [
                                {'name': 'AMD Radeon RX 7800 XT', 'vendorName': 'AMD', 'active': True, 'isSoftware': False}
                            ],
                            'graphicsDetails': {
                                'webgl': 'enabled',
                                'webgl2': 'enabled',
                                'activeBackend': 'auto',
                                'configuredBackend': 'auto',
                                'restartRequired': False,
                            },
                            'computeSummary': {
                                'edition': 'preprocessing',
                                'localCudaSupported': outer.cuda_status in ('ready', 'missing', 'runtime-error'),
                                'localCudaReady': outer.cuda_status == 'ready',
                                'remoteConfigured': True,
                            },
                        },
                        'gpuRenderState': {
                            'graphicsBackend': 'auto',
                            'renderQualityPreset': 'auto',
                            'preferHighPerformanceGpu': True,
                            'activeGraphicsBackend': 'auto',
                            'restartRequired': False,
                        },
                        'cudaSetup': None,
                    }
                elif self.path == '/configure-compute':
                    action = body.get('action', 'status')
                    if action == 'setup_cuda' and outer.cuda_status == 'unsupported':
                        payload = {
                            'ok': False,
                            'action': action,
                            'status': 'unsupported',
                            'report': {'cuda': 'unsupported', 'solver': 'remote-ready', 'gpuAdapters': []},
                            'summary': 'Non-NVIDIA GPU detected; local CUDA unsupported.',
                        }
                    else:
                        payload = {
                            'ok': True,
                            'action': action,
                            'status': 'running' if action == 'setup_cuda' else outer.cuda_status,
                            'report': {'cuda': outer.cuda_status, 'solver': 'remote-ready', 'gpuAdapters': []},
                            'cudaSetup': {'id': 'task-1', 'state': 'running'} if action == 'setup_cuda' else None,
                        }
                elif self.path == '/configure-gpu-rendering':
                    backend = body.get('graphics_backend', 'auto')
                    preset = body.get('render_quality_preset', 'auto')
                    payload = {
                        'ok': True,
                        'gpuRenderState': {
                            'graphicsBackend': backend,
                            'renderQualityPreset': preset,
                            'preferHighPerformanceGpu': body.get('prefer_high_performance_gpu', True),
                            'activeGraphicsBackend': 'auto',
                            'restartRequired': backend != 'auto',
                        },
                        'appliedViewSettings': body.get('view_settings') or {},
                        'restartRequested': bool(body.get('apply_restart')) and backend != 'auto',
                    }
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                raw = json.dumps(payload).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.server.shutdown()
        self.server.server_close()

    @property
    def url(self):
        host, port = self.server.server_address
        return f'http://{host}:{port}'


class EnvironmentToolsTests(unittest.TestCase):
    def test_environment_tools_are_solver_independent(self):
        self.assertEqual(
            set(ENVIRONMENT_TOOL_NAMES),
            {'get_environment_capabilities', 'configure_compute_environment', 'configure_gpu_rendering'},
        )
        self.assertTrue(ENVIRONMENT_TOOL_NAMES.issubset(SOLVER_INDEPENDENT_TOOL_NAMES))

    def test_bridge_capabilities_and_non_nvidia_compute_configure(self):
        with MockBridgeServer(cuda_status='unsupported') as bridge, mock.patch.dict(
            os.environ,
            {'MPM_STUDIO_BRIDGE_URL': bridge.url, 'MPM_STUDIO_BRIDGE_TOKEN': 'secret-token'},
            clear=False,
        ):
            adapter = StudioAdapter()
            caps = adapter.invoke('get_environment_capabilities', {})
            self.assertTrue(caps['ok'])
            self.assertEqual(caps['gpu_adapters'][0]['vendorName'], 'AMD')
            self.assertTrue(caps['graphics_rendering']['vendor_agnostic_webgl'])
            self.assertFalse(caps['compute_environment']['local_cuda_supported'])

            setup_res = adapter.invoke('configure_compute_environment', {'action': 'setup_cuda'})
            self.assertFalse(setup_res['ok'])
            self.assertEqual(setup_res['status'], 'unsupported')

            gpu_res = adapter.invoke(
                'configure_gpu_rendering',
                {
                    'graphics_backend': 'vulkan',
                    'render_quality_preset': 'performance',
                    'prefer_high_performance_gpu': True,
                    'view_settings': {'appearance': 'water', 'backgroundStyle': 'studio'},
                    'apply_restart': False,
                },
            )
            self.assertTrue(gpu_res['ok'])
            self.assertTrue(gpu_res['restart_required'])
            self.assertFalse(gpu_res['restart_requested'])
            self.assertEqual(gpu_res['gpu_render_state']['renderQualityPreset'], 'performance')
            self.assertEqual(gpu_res['applied_view_settings'], {'appearance': 'water', 'backgroundStyle': 'studio'})

    def test_studio_mcp_exposes_environment_tools_even_in_independent_precision_cad_mode(self):
        def frame(obj):
            raw = json.dumps(obj).encode('utf-8')
            return f'Content-Length: {len(raw)}\r\n\r\n'.encode('ascii') + raw

        with tempfile.TemporaryDirectory() as tmp:
            sdk_src = PACKAGE_SRC.parents[1] / 'solver-sdk' / 'src'
            py_path = os.pathsep.join(
                p for p in (str(PACKAGE_SRC), str(sdk_src), os.environ.get('PYTHONPATH', '')) if p
            )
            env = {
                **os.environ,
                'PYTHONPATH': py_path,
                'PARTICRAFT_CAD_INDEPENDENT': '1',
                'TIANIX_DATA_DIR': tmp,
                'TIANIX_PROJECTS_DIR': tmp,
            }
            requests = (
                frame({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}}),
                frame({'jsonrpc': '2.0', 'method': 'notifications/initialized'}),
                frame({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list', 'params': {}}),
            )
            proc = subprocess.run(
                [
                    sys.executable,
                    '-c',
                    f'import sys; sys.path.insert(0, {str(PACKAGE_SRC)!r}); '
                    'from tianix_solver_mcp import studio_mcp; studio_mcp.main()',
                ],
                input=b''.join(requests),
                capture_output=True,
                env=env,
                timeout=20,
                check=True,
            )
            stdout = proc.stdout.decode('utf-8', errors='replace')
            for name in ENVIRONMENT_TOOL_NAMES:
                self.assertIn(name, stdout)

    def test_offline_capabilities_uses_shared_cuda_root_and_exposes_mirror_progress(self):
        with tempfile.TemporaryDirectory() as tmp:
            shared = Path(tmp) / 'shared-cuda'
            shared.mkdir()
            (shared / 'task.json').write_text(
                json.dumps({
                    'id': 'cuda-task-1',
                    'state': 'running',
                    'phase': 'downloading',
                    'activeMirror': 'aliyun-cn',
                    'mirrorUrl': 'mirrors.aliyun.com',
                    'downloaded': 823_658_328,
                    'total': 1_647_316_656,
                }),
                encoding='utf-8',
            )
            env_patch = {
                'PARTICRAFT_SHARED_CUDA_DIR': str(shared),
                'MPM_STUDIO_BRIDGE_URL': '',
                'MPM_STUDIO_BRIDGE_TOKEN': '',
            }
            with mock.patch.dict(os.environ, env_patch, clear=False), mock.patch.object(
                environment_tools.cuda_setup,
                'inspect_environment',
                return_value={'status': 'missing', 'versions': {}, 'gpuAdapters': []},
            ) as inspect_mock:
                caps = environment_tools.get_environment_capabilities()
                inspect_mock.assert_called_once_with(shared)
                comp = caps['compute_environment']
                self.assertEqual(comp['shared_cuda_dir'], str(shared))
                self.assertEqual(comp['activeMirror'], 'aliyun-cn')
                self.assertEqual(comp['downloaded'], 823_658_328)
                self.assertEqual(comp['total'], 1_647_316_656)
                self.assertEqual(comp['percent'], 50.0)

                status_res = environment_tools.configure_compute_environment({'action': 'status'})
                self.assertEqual(status_res['activeMirror'], 'aliyun-cn')
                self.assertEqual(status_res['percent'], 50.0)


if __name__ == '__main__':
    unittest.main()
