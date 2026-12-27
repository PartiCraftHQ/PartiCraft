from hashlib import sha256
from io import BytesIO

import pytest

from tianix_solver_mcp import cuda_setup


class Response(BytesIO):
    def __init__(self, body, status=200, headers=None):
        super().__init__(body)
        self.status = status
        self.headers = headers or {}


def test_cuda_download_pauses_then_resumes_at_the_saved_byte(monkeypatch, tmp_path):
    payload = b'actual package fixture' * 30_000
    item = ('example/package.whl', sha256(payload).hexdigest(), len(payload))
    requests = []

    def open_response(request, **_):
        offset = request.get_header('Range')
        requests.append(offset)
        if not offset:
            return Response(payload)
        start = int(offset.removeprefix('bytes=').removesuffix('-'))
        return Response(payload[start:], 206, {'Content-Range': f'bytes {start}-{len(payload) - 1}/{len(payload)}'})

    monkeypatch.setattr(cuda_setup, 'urlopen', open_response)

    def pause_after_first_chunk(downloaded):
        if downloaded:
            raise cuda_setup.SetupPaused()

    with pytest.raises(cuda_setup.SetupPaused):
        cuda_setup.download_wheel(item, tmp_path, pause_after_first_chunk)

    saved = (tmp_path / 'package.part').stat().st_size
    assert 0 < saved < len(payload)
    assert not (tmp_path / 'package.whl').exists()
    result = cuda_setup.download_wheel(item, tmp_path, lambda _: None)
    assert result.read_bytes() == payload
    assert requests == [None, f'bytes={saved}-']


def test_cuda_download_handles_servers_that_ignore_ranges(monkeypatch, tmp_path):
    payload = b'full package fixture'
    item = ('example/package.whl', sha256(payload).hexdigest(), len(payload))
    (tmp_path / 'package.part').write_bytes(payload[:5])
    monkeypatch.setattr(cuda_setup, 'urlopen', lambda *_args, **_kwargs: Response(payload))

    result = cuda_setup.download_wheel(item, tmp_path, lambda _: None)
    assert result.read_bytes() == payload


def test_cuda_download_never_publishes_a_corrupt_archive(monkeypatch, tmp_path):
    payload = b'package fixture'
    item = ('example/package.whl', sha256(payload).hexdigest(), len(payload))
    monkeypatch.setattr(cuda_setup, 'urlopen', lambda *_args, **_kwargs: Response(bytes(len(payload))))

    with pytest.raises(ValueError, match='checksum or length mismatch'):
        cuda_setup.download_wheel(item, tmp_path, lambda _: None)
    assert not (tmp_path / 'package.whl').exists()


def test_replace_json_retries_transient_sharing_violation_and_cleans_temp(monkeypatch, tmp_path):
    target = tmp_path / 'task.json'
    real_replace = cuda_setup.os.replace
    attempts = 0

    def flaky_replace(src, dst):
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            err = PermissionError(13, 'sharing violation')
            err.winerror = 32
            raise err
        return real_replace(src, dst)

    monkeypatch.setattr(cuda_setup.os, 'replace', flaky_replace)
    monkeypatch.setattr(cuda_setup.time, 'sleep', lambda *_: None)

    cuda_setup._replace_json(target, {'state': 'running', 'downloaded': 42})
    assert attempts == 3
    assert list(tmp_path.iterdir()) == [target]
    assert '"state": "running"' in target.read_text(encoding='utf-8')


def test_probe_strips_external_cuda_root_from_child_env(monkeypatch, tmp_path):
    runtime = tmp_path / 'cuda-runtime'
    runtime.mkdir()
    captured = {}

    class FakeChild:
        returncode = 0

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def communicate(self, **_):
            return ('', '')

        def poll(self):
            return 0

    def fake_popen(args, **kwargs):
        captured['args'] = args
        captured['env'] = kwargs['env']
        return FakeChild()

    monkeypatch.setenv('PARTICRAFT_CUDA_ROOT', str(tmp_path / 'other-cuda-root'))
    monkeypatch.setattr(cuda_setup.subprocess, 'Popen', fake_popen)

    monkeypatch.setenv('PARTICRAFT_RUNTIME_CACHE_DIR', str(tmp_path))
    cuda_setup.probe(runtime)
    assert captured['env']['PARTICRAFT_RUNTIME_CACHE_DIR'] == str(tmp_path)
    assert 'PARTICRAFT_CUDA_ROOT' not in captured['env']


def test_ascii_runtime_path_passthrough_and_non_ascii_junction(monkeypatch, tmp_path):
    monkeypatch.delenv('PARTICRAFT_RUNTIME_CACHE_DIR', raising=False)
    ascii_dir = tmp_path / 'ascii_runtime'
    ascii_dir.mkdir()
    if str(ascii_dir).isascii():
        assert cuda_setup.ascii_runtime_path(ascii_dir) == ascii_dir.resolve()
        monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'localappdata'))

    if cuda_setup.os.name == 'nt':
        unicode_dir = tmp_path / '中文路径'
        unicode_dir.mkdir()
        alias = cuda_setup.ascii_runtime_path(unicode_dir)
        try:
            assert str(alias).isascii()
            assert alias.resolve() == unicode_dir.resolve()
        finally:
            if alias != unicode_dir and alias.exists():
                alias.rmdir()


def test_sitecustomize_activates_external_cuda_root_for_subprocess(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path

    repo = Path(__file__).resolve().parents[3]
    packaging_dir = repo / 'packaging' / 'windows'

    cuda_root = tmp_path / '数据目录' / 'cuda'
    runtime_name = 'cuda12-' + ('a' * 32)
    runtime_dir = cuda_root / runtime_name
    (runtime_dir / 'nvidia' / 'cuda_runtime' / 'bin').mkdir(parents=True)
    (runtime_dir / 'nvidia' / 'cuda_nvrtc' / 'bin').mkdir(parents=True)
    (runtime_dir / 'cupy.py').write_text("VALUE = 'from_external_cuda'\n", encoding='utf-8')
    (cuda_root / 'active').write_text(runtime_name, encoding='ascii')

    env = dict(os.environ)
    env['PARTICRAFT_CUDA_ROOT'] = str(cuda_root)
    env['PYTHONPATH'] = str(packaging_dir)
    if str(tmp_path).isascii():
        env['LOCALAPPDATA'] = str(tmp_path / 'localappdata')

    proc = subprocess.run(
        [sys.executable, '-B', '-c', "import os, cupy; print(cupy.VALUE, os.environ.get('CUPY_CACHE_IN_MEMORY'))"],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc.stdout.strip() == 'from_external_cuda 1'


def test_default_shared_cuda_root_and_9_wheel_manifest(monkeypatch, tmp_path):
    custom_dir = tmp_path / 'custom-shared-cuda'
    monkeypatch.setenv('PARTICRAFT_SHARED_CUDA_DIR', str(custom_dir))
    assert cuda_setup.default_shared_cuda_root() == custom_dir

    monkeypatch.delenv('PARTICRAFT_SHARED_CUDA_DIR', raising=False)
    fake_appdata = tmp_path / 'Roaming'
    monkeypatch.setenv('APPDATA', str(fake_appdata))
    assert cuda_setup.default_shared_cuda_root() == fake_appdata / 'Tianix' / 'shared-cuda'

    assert len(cuda_setup.WHEELS) == 9
    assert sum(size for _, _, size in cuda_setup.WHEELS) == 1_647_316_656
    assert all('curand' not in path.lower() for path, _, _ in cuda_setup.WHEELS)
    assert [mid for mid, _ in cuda_setup.DEFAULT_MIRRORS] == [
        'pypi-global', 'aliyun-cn', 'tencent-cn', 'tsinghua-cn',
    ]


def test_probe_mirrors_sorts_by_latency_and_keeps_custom_first(monkeypatch):
    import time
    from urllib.error import HTTPError

    delays = {
        'files.pythonhosted.org': 0.08,
        'mirrors.aliyun.com': 0.01,
        'mirrors.cloud.tencent.com': 'fail',
        'pypi.tuna.tsinghua.edu.cn': 0.04,
    }

    def fake_open(request, *, timeout):
        host = cuda_setup.urlsplit(request.full_url).hostname
        spec = delays[host]
        if spec == 'fail':
            raise HTTPError(request.full_url, 503, 'Unavailable', {}, None)
        time.sleep(spec)
        return Response(b'', status=200)

    monkeypatch.setattr(cuda_setup, '_open_url', fake_open)
    monkeypatch.delenv('PARTICRAFT_PYPI_MIRROR', raising=False)

    ranked = cuda_setup.probe_mirrors(sample_path='sample.whl', timeout=1.0)
    ids = [mid for mid, _ in ranked]
    assert ids[0] == 'aliyun-cn'
    assert ids[1] == 'tsinghua-cn'
    assert ids[2] == 'pypi-global'
    assert ids[3] == 'tencent-cn'

    monkeypatch.setenv('PARTICRAFT_PYPI_MIRROR', 'https://corp.mirror.internal/pypi')
    ranked_custom = cuda_setup.probe_mirrors(sample_path='sample.whl', timeout=1.0)
    assert ranked_custom[0] == ('custom', 'https://corp.mirror.internal/pypi')


def test_cross_mirror_range_failover_preserves_partial_bytes_and_verifies_sha256(monkeypatch, tmp_path):
    from urllib.error import HTTPError

    payload = b'0123456789ABCDEF' * 10_000
    item = ('ab/cd/test_pkg-1.0.whl', sha256(payload).hexdigest(), len(payload))
    mirrors = [
        ('mirror-a', 'https://a.example.test/packages'),
        ('mirror-b', 'https://b.example.test/packages'),
        ('mirror-c', 'https://c.example.test/packages'),
    ]
    seen_requests = []
    seen_mirrors = []

    class TruncatingResponse(BytesIO):
        status = 200
        headers = {}

        def read1(self, n=-1):
            data = super().read1(n)
            if not data:
                raise ConnectionResetError('simulated disconnect mid-stream')
            return data

    def fake_open(request, *, timeout):
        url = request.full_url
        rng = request.get_header('Range')
        seen_requests.append((url, rng))
        if 'a.example.test' in url:
            # Deliver first 65536 bytes then reset connection mid-stream
            return TruncatingResponse(payload[:65536])
        if 'b.example.test' in url:
            # Mirror B is rate-limited
            raise HTTPError(url, 429, 'Too Many Requests', {}, None)
        # Mirror C resumes seamlessly from saved byte offset via HTTP 206
        assert rng == 'bytes=65536-'
        return Response(
            payload[65536:],
            status=206,
            headers={'Content-Range': f'bytes 65536-{len(payload) - 1}/{len(payload)}'},
        )

    monkeypatch.setattr(cuda_setup, '_open_url', fake_open)
    monkeypatch.setattr(cuda_setup.time, 'sleep', lambda *_: None)

    wheel = cuda_setup.download_wheel(
        item,
        tmp_path,
        lambda _offset: None,
        mirrors=mirrors,
        on_mirror=lambda mid, host: seen_mirrors.append((mid, host)),
    )
    assert wheel.read_bytes() == payload
    assert [m[0] for m in seen_mirrors] == ['mirror-a', 'mirror-b', 'mirror-c']
    assert seen_requests[0][1] is None
    assert seen_requests[1][1] == 'bytes=65536-'
    assert seen_requests[2][1] == 'bytes=65536-'


def test_stage_runtime_flattens_dlls_headers_and_prunes_unused_cupy_pyds(tmp_path):
    from zipfile import ZipFile

    cupy_whl = tmp_path / 'cupy_cuda12x-13.6.0-cp313-cp313-win_amd64.whl'
    with ZipFile(cupy_whl, 'w') as zf:
        zf.writestr('cupy/__init__.py', '__version__ = "13.6.0"\n')
        zf.writestr('cupy_backends/cuda/libs/cublas.cp313-win_amd64.pyd', b'keep-cublas')
        zf.writestr('cupy_backends/cuda/libs/cudnn.cp313-win_amd64.pyd', b'drop-cudnn')
        zf.writestr('cupy_backends/cuda/libs/cutensor.cp313-win_amd64.pyd', b'drop-cutensor')
        zf.writestr('cupy_backends/cuda/libs/curand.cp313-win_amd64.pyd', b'drop-curand')
        zf.writestr('cupy_cuda12x-13.6.0.dist-info/METADATA', 'Name: cupy-cuda12x\nVersion: 13.6.0\n')

    nv_whl = tmp_path / 'nvidia_cublas_cu12-12.9.2.10-py3-none-win_amd64.whl'
    with ZipFile(nv_whl, 'w') as zf:
        zf.writestr('nvidia/cublas/bin/cublas64_12.dll', b'dll-cublas')
        zf.writestr('nvidia/cublas/bin/cublasLt64_12.dll', b'dll-cublaslt')
        zf.writestr('nvidia/cublas/include/cublas_v2.h', b'// cublas header')
        zf.writestr('nvidia/cublas/include/nppi_filtering.h', b'// skip nppi')
        zf.writestr('nvidia/cublas/include/npps_support.h', b'// skip npps')
        zf.writestr('nvidia/cublas/lib/cublas.lib', b'skip-static-lib')
        zf.writestr('nvidia_cublas_cu12-12.9.2.10.dist-info/METADATA', 'Name: nvidia-cublas-cu12\nVersion: 12.9.2.10\n')

    runtime = tmp_path / 'staged-runtime'
    runtime.mkdir()
    cuda_setup._stage_runtime_from_wheels([cupy_whl, nv_whl], runtime)

    assert (runtime / 'site-packages' / 'cupy' / '__init__.py').is_file()
    assert (runtime / 'site-packages' / 'cupy_backends' / 'cuda' / 'libs' / 'cublas.cp313-win_amd64.pyd').is_file()
    assert not (runtime / 'site-packages' / 'cupy_backends' / 'cuda' / 'libs' / 'cudnn.cp313-win_amd64.pyd').exists()
    assert not (runtime / 'site-packages' / 'cupy_backends' / 'cuda' / 'libs' / 'cutensor.cp313-win_amd64.pyd').exists()
    assert not (runtime / 'site-packages' / 'cupy_backends' / 'cuda' / 'libs' / 'curand.cp313-win_amd64.pyd').exists()
    assert (runtime / 'cuda' / 'bin' / 'cublas64_12.dll').read_bytes() == b'dll-cublas'
    assert (runtime / 'cuda' / 'bin' / 'cublasLt64_12.dll').read_bytes() == b'dll-cublaslt'
    assert (runtime / 'cuda' / 'include' / 'cublas_v2.h').read_bytes() == b'// cublas header'
    assert not (runtime / 'cuda' / 'include' / 'nppi_filtering.h').exists()
    assert not (runtime / 'cuda' / 'include' / 'npps_support.h').exists()
    assert not (runtime / 'site-packages' / 'nvidia').exists()
    assert (runtime / 'site-packages' / 'cupy_cuda12x-13.6.0.dist-info' / 'METADATA').is_file()


def test_submit_solver_job_returns_cuda_setup_required_when_local_cuda_missing(monkeypatch, tmp_path):
    from tianix_solver_mcp import integration_tools as tools
    from tianix_solver_sdk.integration import SolverIntegrationClient

    class LocalSpyClient(SolverIntegrationClient):
        def __init__(self):
            super().__init__('http://127.0.0.1:18788', 'local-token', workspace_id='ws-local')
            self.submit_called = False

        def submit(self, validation_id, key, title=None):
            self.submit_called = True
            return {'job_id': 'job-should-not-run', 'status': 'queued'}

    client = LocalSpyClient()
    state = {
        'workspace_id': 'ws-local',
        'validation_id': 'val-ready-1',
        'validations': {'val-ready-1': {'input_path': str(tmp_path / 'case.json'), 'solver': {'id': 'mpm.unified.implicit'}}},
    }
    tools._save(tmp_path, state)
    monkeypatch.setattr(tools, '_client', lambda root: (client, tools._load(root)))
    monkeypatch.setenv('PARTICRAFT_LOCAL_SOLVER', 'mpm.unified.implicit')
    monkeypatch.setenv('PARTICRAFT_SHARED_CUDA_DIR', str(tmp_path / 'empty-shared-cuda'))
    monkeypatch.delenv('TIANIX_SOLVER_URL', raising=False)
    monkeypatch.setattr(cuda_setup, 'status', lambda _root: 'missing')

    res = tools.invoke(tmp_path, 'submit_solver_job', {'validation_id': 'val-ready-1', 'title': '溃坝算例'})
    assert res['ok'] is False
    assert res['status'] == 'cuda_setup_required'
    assert res['code'] == 'CUDA_RUNTIME_MISSING'
    assert res['cuda_status'] == 'missing'
    assert res['download_size_mb'] == 1571
    assert res['action_tool'] == 'configure_compute_environment'
    assert res['action_args'] == {'action': 'setup_cuda'}
    assert client.submit_called is False

    # Remote TIANIX_SOLVER_URL must bypass local CUDA gate
    monkeypatch.setenv('TIANIX_SOLVER_URL', 'https://solver.remote.example')
    assert tools._check_local_cuda_for_submission(client, 'val-ready-1') is None


@pytest.fixture
def private_base(tmp_path):
    import ctypes

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    api = ctypes.WinDLL('advapi32', use_last_error=True)
    sid = cuda_setup._token_sid(api, kernel)
    # pytest may inherit OWNER RIGHTS or shared sandbox grants under TEMP.
    if str(tmp_path).isascii():
        yield cuda_setup._prepare_cache(api, kernel, tmp_path / 'private', sid, protected=True)
    else:
        import tempfile
        from pathlib import Path

        windows = ctypes.create_unicode_buffer(32768)
        assert 0 < kernel.GetWindowsDirectoryW(windows, len(windows)) < len(windows)
        base = Path(windows.value) / 'Temp' / f'PartiCraft-Runtime-{sid}'
        cuda_setup._prepare_cache(api, kernel, base, sid, protected=True)
        with tempfile.TemporaryDirectory(dir=base) as directory:
            yield cuda_setup._prepare_cache(api, kernel, Path(directory) / 'private', sid, protected=True)


@pytest.mark.skipif(cuda_setup.os.name != 'nt', reason='Windows directory junctions')
def test_ascii_runtime_explicit_and_collision(monkeypatch, tmp_path, private_base):
    import _winapi
    from concurrent.futures import ThreadPoolExecutor

    runtime = tmp_path / '共享计算'
    runtime.mkdir()
    cache = private_base / 'cache'
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    monkeypatch.setenv('PARTICRAFT_RUNTIME_CACHE_DIR', 'relative')
    with pytest.raises(RuntimeError, match='PARTICRAFT_RUNTIME_CACHE_DIR'):
        cuda_setup.ascii_runtime_path(runtime)
    redirect = private_base / 'redirect'
    _winapi.CreateJunction(str(tmp_path), str(redirect))
    monkeypatch.setenv('PARTICRAFT_RUNTIME_CACHE_DIR', str(redirect / 'unwanted'))
    with pytest.raises(RuntimeError, match='reparse'):
        cuda_setup.ascii_runtime_path(runtime)
    assert not (tmp_path / 'unwanted').exists()
    redirect.rmdir()
    monkeypatch.setenv('PARTICRAFT_RUNTIME_CACHE_DIR', str(cache))
    with ThreadPoolExecutor(6) as pool:
        aliases = list(pool.map(cuda_setup.ascii_runtime_path, [runtime] * 12))
    alias = aliases[0]
    assert len(set(aliases)) == 1 and alias.parent == cache
    assert alias.lstat().st_reparse_tag == cuda_setup.stat.IO_REPARSE_TAG_MOUNT_POINT and alias.samefile(runtime)
    alias.rmdir()
    _winapi.CreateJunction(str(tmp_path), str(alias))
    with pytest.raises(RuntimeError, match='junction'):
        cuda_setup.ascii_runtime_path(runtime)
    assert alias.samefile(tmp_path)
    alias.rmdir()
    alias.mkdir()
    with pytest.raises(RuntimeError, match='junction'):
        cuda_setup.ascii_runtime_path(runtime)


@pytest.mark.skipif(cuda_setup.os.name != 'nt', reason='Windows token and DACL')
def test_ascii_runtime_fallback(monkeypatch, tmp_path):
    import os
    from pathlib import Path

    monkeypatch.delenv('PARTICRAFT_RUNTIME_CACHE_DIR', raising=False)
    runtime = tmp_path / '中文项目'
    runtime.mkdir()
    for key in ('LOCALAPPDATA', 'TEMP', 'TMP', 'APPDATA', 'USERPROFILE'):
        monkeypatch.setenv(key, str(runtime))
    monkeypatch.setenv('PUBLIC', str(tmp_path))
    monkeypatch.setattr(cuda_setup, '_ascii_base', lambda p: None)
    alias = cuda_setup.ascii_runtime_path(runtime)
    try:
        assert alias.parent.parent == Path(os.environ['SystemRoot']) / 'Temp'
        assert alias.parent.name.startswith('PartiCraft-Runtime-S-1-')
        assert alias.lstat().st_reparse_tag == cuda_setup.stat.IO_REPARSE_TAG_MOUNT_POINT and alias.samefile(runtime)
        assert cuda_setup.ascii_runtime_path(runtime) == alias
        assert not (tmp_path / 'Documents').exists()
    finally:
        alias.rmdir()


@pytest.mark.skipif(cuda_setup.os.name != 'nt', reason='Windows ACL')
def test_ascii_runtime_denied_and_shared(monkeypatch, tmp_path, private_base):
    import os
    from pathlib import Path

    runtime = tmp_path / '中文'
    runtime.mkdir()
    windows = Path(os.environ['SystemRoot'])
    monkeypatch.setenv('PARTICRAFT_RUNTIME_CACHE_DIR', str(windows / 'Temp'))
    with pytest.raises(RuntimeError, match='PARTICRAFT_RUNTIME_CACHE_DIR'):
        cuda_setup.ascii_runtime_path(runtime)
    monkeypatch.delenv('PARTICRAFT_RUNTIME_CACHE_DIR')
    monkeypatch.setenv('LOCALAPPDATA', str(windows / 'System32' / 'kernel32.dll'))
    monkeypatch.setenv('TEMP', str(private_base))
    alias = cuda_setup.ascii_runtime_path(runtime)
    assert alias.parent == private_base / 'PartiCraft' / 'Runtime'
    monkeypatch.setenv('LOCALAPPDATA', str(private_base))
    monkeypatch.delenv('TEMP')
    assert cuda_setup.ascii_runtime_path(runtime) == alias


def test_selected_solver_cuda_without_host_cupy(monkeypatch, tmp_path):
    from tianix_solver_mcp import integration_tools as tools
    from tianix_solver_sdk.integration import SolverIntegrationClient

    client = SolverIntegrationClient('http://127.0.0.1:18788', 'local-token', workspace_id='ws-local')
    for key in ('TIANIX_SOLVER_URL', 'SOLVER_API_URL', 'PARTICRAFT_RUNTIME_ROOT', 'CUDA_PATH', 'UNIFIED_CUDA_BIN'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv('PARTICRAFT_SHARED_CUDA_DIR', str(tmp_path / 'empty'))
    monkeypatch.setenv('MPM_STUDIO_BRIDGE_URL', 'http://localhost:1234')
    monkeypatch.setattr(cuda_setup, 'device_status', lambda: 'supported')
    monkeypatch.setattr(cuda_setup, '_bundled_cuda_versions', lambda: None)
    entry = tmp_path / 'engine' / 'mpm-solver.exe'
    dlls = entry.parent / 'cuda' / 'bin'
    dlls.mkdir(parents=True)
    entry.touch()
    monkeypatch.setenv('PARTICRAFT_UNIFIED_SOLVER_ENTRY', str(entry))
    import os
    from cuda_pe_fixture import dll_image
    from tianix_solver_sdk import solver_discovery

    monkeypatch.setattr(solver_discovery, 'detect_nvidia_driver_status', lambda: 'supported')
    monkeypatch.setenv('PATH', '')
    cudart = dlls / 'cudart64_12.dll'
    nvrtc = dlls / 'nvrtc64_120_0.dll'
    cudart.touch()
    gate = tools._check_local_cuda_for_submission
    assert gate(client)['code'] == 'CUDA_RUNTIME_MISSING'
    nvrtc.touch()
    root = tmp_path / 'empty'

    def rejected():
        assert not cuda_setup.quick_diagnosis(root)['ready']
        assert cuda_setup.status(root) == 'missing'
        assert gate(client)['code'] == 'CUDA_RUNTIME_MISSING'

    rejected()
    cudart.write_bytes(dll_image())
    for invalid in (b'MZ' + bytes(510), dll_image()[:150] + b'\x02\x00' + dll_image()[152:]):
        nvrtc.write_bytes(invalid)
        rejected()
    nvrtc.unlink()
    rt = tmp_path / 'rt'
    other = rt / 'unified-solver' / 'cuda' / 'bin'
    other.mkdir(parents=True)
    (other / nvrtc.name).write_bytes(dll_image())
    monkeypatch.setenv('PARTICRAFT_RUNTIME_ROOT', str(rt))
    rejected()
    (other / cudart.name).write_bytes(dll_image())
    rejected()  # A different engine's complete bundle cannot satisfy the selected engine.
    (other / cudart.name).unlink()
    monkeypatch.setenv('UNIFIED_CUDA_BIN', str(dlls))
    monkeypatch.setenv('CUDA_PATH', str(other.parent))
    monkeypatch.setenv('PATH', str(dlls) + os.pathsep + str(other))
    rejected()
    (other / cudart.name).write_bytes(dll_image())
    assert cuda_setup.quick_diagnosis(root)['source'] == 'system_cuda'
    assert gate(client) is None
    monkeypatch.delenv('CUDA_PATH')
    monkeypatch.delenv('UNIFIED_CUDA_BIN')
    assert cuda_setup.quick_diagnosis(root)['source'] == 'path_cuda'
    assert gate(client) is None
    monkeypatch.setenv('PATH', '')
    nvrtc.write_bytes(dll_image())
    assert cuda_setup.quick_diagnosis(root)['source'] == 'bundled_cuda'
    assert gate(client) is None
    assert cuda_setup.status(tmp_path / 'empty') == 'ready'
    shared = root / ('cuda12-' + 'a' * 32)
    shared_bin = shared / 'cuda' / 'bin'
    shared_bin.mkdir(parents=True)
    (root / 'active').write_text(shared.name)
    for dll in (cudart, nvrtc):
        (shared_bin / dll.name).write_bytes(dll_image())
    assert cuda_setup.quick_diagnosis(root)['source'] == 'shared_cuda'

    def failed_probe(runtime):
        raise OSError('probe failed')

    monkeypatch.setattr(cuda_setup, 'probe', failed_probe)
    assert gate(client)['code'] == 'CUDA_RUNTIME_MISSING'
    monkeypatch.setattr(cuda_setup, 'device_status', lambda: 'driver-outdated')
    assert cuda_setup.status(tmp_path / 'empty') == 'driver-outdated'
    monkeypatch.setenv('SOLVER_API_URL', 'https://remote.example')
    monkeypatch.setattr(cuda_setup, 'status', lambda *_: pytest.fail('remote probe'))
    assert gate(client) is None


def test_active_nvidia_components_are_one_install(monkeypatch, tmp_path):
    import os
    from cuda_pe_fixture import dll_image
    from tianix_solver_sdk import solver_discovery as sdk

    runtime = tmp_path / ('cuda12-' + 'a' * 32)
    (tmp_path / 'active').write_text(runtime.name)
    first = runtime / 'nvidia/cuda_runtime/bin'
    second = runtime / 'nvidia/cuda_nvrtc/bin'
    first.mkdir(parents=True)
    second.mkdir(parents=True)
    monkeypatch.setattr(sdk, 'resolve_ascii_runtime_alias', lambda path, **kw: path)
    monkeypatch.setattr(cuda_setup, 'ascii_runtime_path', lambda path: path)
    (first / 'cudart64_12.dll').write_bytes(dll_image())
    alt = second / 'nvrtc64_120_0.alt.dll'
    alt.write_bytes(dll_image())
    assert not sdk.inject_shared_cuda_env({}, shared_root=tmp_path)
    assert not cuda_setup.activate_runtime(tmp_path, env={}, update_os_environ=False)
    alt.rename(second / 'nvrtc64_120_0.dll')
    assert not sdk._has_cuda12_runtime_dlls([first, second])
    a, b = {}, {}
    assert sdk.inject_shared_cuda_env(a, shared_root=tmp_path)
    assert cuda_setup.activate_runtime(tmp_path, env=b, update_os_environ=False)
    assert a['PATH'] == b['PATH'] == os.pathsep.join(map(str, (first, second)))


def test_dynamic_disk_plan_accounts_for_valid_partial_corrupt_and_offline_wheels(tmp_path, monkeypatch):
    monkeypatch.delenv('PARTICRAFT_CUDA_WHEEL_DIR', raising=False)
    large = b'x' * 100
    small = b'y' * 41
    monkeypatch.setattr(cuda_setup, 'WHEELS', (
        ('a/large.whl', sha256(large).hexdigest(), len(large)),
        ('b/small.whl', sha256(small).hexdigest(), len(small)),
    ))
    plan = cuda_setup._download_plan
    assert plan(tmp_path) == (141, True)
    (tmp_path / 'large.whl').write_bytes(b'z' * 100)
    assert plan(tmp_path) == (141, True)
    (tmp_path / 'large.whl').write_bytes(large)
    (tmp_path / 'small.part').write_bytes(small[:10])
    assert plan(tmp_path) == (31, True)
    offline = tmp_path / 'offline'
    offline.mkdir()
    (offline / 'small.whl').write_bytes(small)
    monkeypatch.setenv('PARTICRAFT_CUDA_WHEEL_DIR', str(offline))
    assert plan(tmp_path) == (41, False)
    monkeypatch.delenv('PARTICRAFT_CUDA_WHEEL_DIR')
    (tmp_path / 'small.part').write_bytes(small)
    assert plan(tmp_path) == (0, False)
    (tmp_path / 'small.part').write_bytes(b'z' * 41)
    assert plan(tmp_path) == (41, True)


def test_install_rejects_insufficient_disk_before_mirrors_and_skips_ready(tmp_path, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(cuda_setup, 'status', lambda root: 'ready')
    monkeypatch.setattr(cuda_setup.shutil, 'disk_usage', lambda root: pytest.fail('unexpected disk probe'))
    assert cuda_setup.install(tmp_path) == 'ready'
    monkeypatch.setattr(cuda_setup, 'status', lambda root: 'missing')
    monkeypatch.setattr(cuda_setup, 'probe_mirrors', lambda: pytest.fail('unexpected network probe'))
    monkeypatch.setattr(cuda_setup.shutil, 'disk_usage', lambda root: SimpleNamespace(free=1024**3))
    monkeypatch.delenv('PARTICRAFT_CUDA_WHEEL_DIR', raising=False)
    assert cuda_setup.CUDA_STAGING_BYTES == 2_434_599_576
    required = 1_647_316_656 + 2_434_599_576 + 256 * 1024**2
    assert round(required / 1024**3, 2) == 4.05
    with pytest.raises(RuntimeError, match=rf'需要 {required / 1024**3:.2f} GiB.*当前剩余 1.00 GiB'):
        cuda_setup.install(tmp_path)


@pytest.mark.parametrize('missing', [0, 30_472])
def test_install_budgets_full_staging_even_if_only_smallest_wheel_missing(tmp_path, monkeypatch, missing):
    from types import SimpleNamespace

    monkeypatch.delenv('PARTICRAFT_CUDA_WHEEL_DIR', raising=False)
    monkeypatch.setattr(cuda_setup, 'status', lambda root: 'missing')
    monkeypatch.setattr(cuda_setup, 'matches_digest', lambda path, size, digest: size != missing)
    monkeypatch.setattr(cuda_setup, 'probe_mirrors', lambda: pytest.fail('unexpected network probe'))
    monkeypatch.setattr(cuda_setup, 'download_wheel', lambda *a, **kw: pytest.fail('unexpected download'))
    required = 2_434_599_576 + missing + 256 * 1024**2
    monkeypatch.setattr(cuda_setup.shutil, 'disk_usage', lambda root: SimpleNamespace(free=required - 1))
    with pytest.raises(RuntimeError, match=f'{required:,}'):
        cuda_setup.install(tmp_path)


def test_install_checks_relocated_cache_and_staging_on_their_own_volumes(monkeypatch):
    from types import SimpleNamespace

    root = SimpleNamespace(stat=lambda: SimpleNamespace(st_dev=1))
    cache = SimpleNamespace(stat=lambda: SimpleNamespace(st_dev=2))
    reserve = 256 * 1024**2
    root.free = 2_434_599_576 + reserve
    cache.free = 1_647_316_656 + reserve
    monkeypatch.setattr(cuda_setup.shutil, 'disk_usage', lambda path: path)
    cuda_setup._check_install_plan(root, cache, 1_647_316_656)
    for volume in (root, cache):
        volume.free -= 1
        with pytest.raises(RuntimeError, match=f'{volume.free + 1:,}'):
            cuda_setup._check_install_plan(root, cache, 1_647_316_656)
        volume.free += 1


def test_cached_wheels_need_space_for_all_staged_files_only(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from zipfile import ZipFile

    wheel = tmp_path / 'cached.whl'
    with ZipFile(wheel, 'w') as archive:
        archive.writestr('nvidia/library/bin/test.dll', b'x' * 500)
        archive.writestr('cupy/data', b'y' * 400)
        archive.writestr('nvidia/library/bin/curand.dll', b'z' * 800)
    runtime = tmp_path / 'runtime'
    usage = SimpleNamespace(free=cuda_setup.CUDA_INSTALL_RESERVE_BYTES + 899)
    monkeypatch.setattr(cuda_setup.shutil, 'disk_usage', lambda root: usage)
    with pytest.raises(RuntimeError, match='磁盘可用空间不足'):
        cuda_setup._stage_runtime_from_wheels([wheel], runtime)
    assert not (runtime / 'cuda/bin/test.dll').exists()
    usage.free += 1
    cuda_setup._stage_runtime_from_wheels([wheel], runtime)
    assert (runtime / 'cuda/bin/test.dll').stat().st_size == 500
