"""HUB-052 regression tests: open-source host decoupling, public contract mirror,
dual-track closed solver capsule discovery, AST boundary audit, and multi-instance
agent loopback port/token isolation.
"""
from __future__ import annotations

import ast
import asyncio
import importlib.util
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from unittest.mock import patch

from jsonschema import Draft202012Validator
import pytest

from particraft_agent.websocket import (
    resolve_desktop_listen_port,
    resolve_desktop_local_token,
    serve_desktop,
)
from tianix_compute.protocol_gateway import ProtocolGateway
from tianix_solver_sdk.solver_discovery import (
    DEV_SOLVER_SOURCE_ENV,
    SOLVER_RELEASE_DIR_ENV,
    build_solver_subprocess_env,
    build_unified_solver_command,
    discover_unified_solver_entry,
    is_native_solver_executable,
    run_unified_solver_cli,
)

STUDIO_ROOT = Path(__file__).resolve().parents[3]
PUBLIC_CONTRACTS = STUDIO_ROOT / 'contracts' / 'solver_public'
FORBIDDEN_CLOSED_ROOTS = frozenset({'coupled_solver', 'mpmgpu', 'mpm', 'simhub', 'agent_interface'})


def _load_sync_module():
    script = STUDIO_ROOT / 'scripts' / 'sync-python-modules.py'
    spec = importlib.util.spec_from_file_location('_hub052_sync_python_modules', script)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_public_solver_contracts_mirror_complete_valid_and_zero_pyc():
    version_file = PUBLIC_CONTRACTS / 'VERSION'
    schema_file = PUBLIC_CONTRACTS / 'case.schema.json'
    sdk_init = PUBLIC_CONTRACTS / 'unified_mpm_sdk' / '__init__.py'
    udf_init = PUBLIC_CONTRACTS / 'particraft_udf_sdk' / '__init__.py'

    for path in (version_file, schema_file, sdk_init, udf_init):
        assert path.is_file(), f'Missing public contract artifact: {path}'

    version_text = version_file.read_text(encoding='utf-8').strip()
    assert version_text and len(version_text.split('.')) >= 3

    schema_doc = json.loads(schema_file.read_text(encoding='utf-8'))
    Draft202012Validator.check_schema(schema_doc)
    assert 'properties' in schema_doc and 'grid' in schema_doc['properties']

    for py_file in (sdk_init, udf_init):
        ast.parse(py_file.read_text(encoding='utf-8'), filename=str(py_file))

    stray_bytecode = list(PUBLIC_CONTRACTS.rglob('*.pyc')) + [
        p for p in PUBLIC_CONTRACTS.rglob('__pycache__') if p.is_dir()
    ]
    assert stray_bytecode == [], f'Found forbidden bytecode in contracts/solver_public: {stray_bytecode}'

    sibling_solver = STUDIO_ROOT.parent / 'unified-mpm-solver'
    if sibling_solver.is_dir():
        assert version_text == (sibling_solver / 'VERSION').read_text(encoding='utf-8').strip()
        assert schema_doc == json.loads(
            (sibling_solver / 'simhub' / 'schema' / 'case.schema.json').read_text(encoding='utf-8')
        )


def test_sync_python_modules_stages_sdks_without_sibling_solver(tmp_path: Path):
    sync_mod = _load_sync_module()

    # Pure open-source layout: NO sibling ../unified-mpm-solver directory exists!
    open_studio = tmp_path / 'open_dist' / 'frontend-studio'
    open_contracts = open_studio / 'contracts' / 'solver_public'
    (open_contracts / 'unified_mpm_sdk').mkdir(parents=True)
    (open_contracts / 'particraft_udf_sdk').mkdir(parents=True)
    (open_contracts / 'VERSION').write_text('1.9.13\n', encoding='utf-8')
    (open_contracts / 'case.schema.json').write_text('{"type": "object"}\n', encoding='utf-8')
    (open_contracts / 'unified_mpm_sdk' / '__init__.py').write_text('SDK_VERSION = "2.0.0"\n', encoding='utf-8')
    (open_contracts / 'particraft_udf_sdk' / '__init__.py').write_text(
        'from unified_mpm_sdk import SDK_VERSION\n', encoding='utf-8'
    )

    fake_site = open_studio / '.local' / 'runtime' / 'python' / 'Lib' / 'site-packages'
    fake_site.mkdir(parents=True)
    assert not (open_studio.parent / 'unified-mpm-solver').exists()

    staged = sync_mod.stage_public_solver_sdks(open_studio, fake_site)
    assert staged == ['unified_mpm_sdk', 'particraft_udf_sdk']
    assert (fake_site / 'unified_mpm_sdk' / '__init__.py').is_file()
    assert (fake_site / 'particraft_udf_sdk' / '__init__.py').is_file()
    assert list(fake_site.rglob('*.pyc')) == []


def test_sync_solver_public_contracts_refreshes_from_sibling_only_when_opted_in_and_strips_pyc(tmp_path: Path, monkeypatch):
    sync_mod = _load_sync_module()

    workspace = tmp_path / 'dev_ws'
    studio = workspace / 'frontend-studio'
    solver = workspace / 'unified-mpm-solver'
    (studio / 'contracts' / 'solver_public' / 'unified_mpm_sdk').mkdir(parents=True)
    (studio / 'contracts' / 'solver_public' / 'VERSION').write_text('1.9.16\n', encoding='utf-8')
    (studio / 'contracts' / 'solver_public' / 'unified_mpm_sdk' / '__init__.py').write_text('SDK_VERSION = "2.0.0"\n', encoding='utf-8')

    (solver / 'simhub' / 'schema').mkdir(parents=True)
    (solver / 'unified_mpm_sdk' / '__pycache__').mkdir(parents=True)
    (solver / 'particraft_udf_sdk').mkdir(parents=True)

    (solver / 'VERSION').write_text('1.9.99\n', encoding='utf-8')
    (solver / 'simhub' / 'schema' / 'case.schema.json').write_text('{"title": "Synced"}\n', encoding='utf-8')
    (solver / 'unified_mpm_sdk' / '__init__.py').write_text('SDK_VERSION = "2.1.0"\n', encoding='utf-8')
    (solver / 'unified_mpm_sdk' / '__pycache__' / '__init__.cpython-313.pyc').write_bytes(b'fake')
    (solver / 'particraft_udf_sdk' / '__init__.py').write_text('ALIAS = True\n', encoding='utf-8')

    # Without PARTICRAFT_DEV_SOLVER_SOURCE=1, sibling ../unified-mpm-solver MUST be ignored!
    monkeypatch.delenv('PARTICRAFT_DEV_SOLVER_SOURCE', raising=False)
    out_default = sync_mod.sync_solver_public_contracts(studio)
    assert (out_default / 'VERSION').read_text(encoding='utf-8').strip() == '1.9.16'
    assert (out_default / 'unified_mpm_sdk' / '__init__.py').read_text(encoding='utf-8').strip() == 'SDK_VERSION = "2.0.0"'

    # With PARTICRAFT_DEV_SOLVER_SOURCE=1 (or sync_from_sibling=True), sibling contracts are synced and stripped of .pyc
    monkeypatch.setenv('PARTICRAFT_DEV_SOLVER_SOURCE', '1')
    out_dir = sync_mod.sync_solver_public_contracts(studio)
    assert (out_dir / 'VERSION').read_text(encoding='utf-8').strip() == '1.9.99'
    assert json.loads((out_dir / 'case.schema.json').read_text(encoding='utf-8')) == {'title': 'Synced'}
    assert (out_dir / 'unified_mpm_sdk' / '__init__.py').read_text(encoding='utf-8').strip() == 'SDK_VERSION = "2.1.0"'
    assert (out_dir / 'particraft_udf_sdk' / '__init__.py').is_file()
    assert list(out_dir.rglob('*.pyc')) == []
    assert [p for p in out_dir.rglob('__pycache__') if p.is_dir()] == []


def test_dual_track_solver_discovery_priority_and_exe_command_builder(tmp_path: Path):
    repo_root = tmp_path / 'repo'
    studio = repo_root / '01_ws' / '1_dev' / 'frontend-studio'
    (studio / 'contracts' / 'solver_public').mkdir(parents=True)
    (studio / 'contracts' / 'solver_public' / 'VERSION').write_text('1.9.16\n', encoding='utf-8')

    # 0. Nothing present -> None (graceful pure open-host without capsule)
    assert discover_unified_solver_entry(env={}, studio_root=studio) is None
    missing_res = run_unified_solver_cli(['--version'], env={}, studio_root=studio)
    assert missing_res['ok'] is False
    assert missing_res['code'] == 'SOLVER_ENTRY_NOT_FOUND'
    assert missing_res['compatible_solver_version'] == '1.9.16'
    assert 'mpm-solver.exe' in missing_res['message']

    # 5. Sibling dev fallback ../unified-mpm-solver/main.py MUST be ignored by default!
    dev_main = studio.parent / 'unified-mpm-solver' / 'main.py'
    dev_main.parent.mkdir(parents=True)
    dev_main.write_text('print("dev")\n', encoding='utf-8')
    assert discover_unified_solver_entry(env={}, studio_root=studio) is None
    assert discover_unified_solver_entry(env={DEV_SOLVER_SOURCE_ENV: '0'}, studio_root=studio) is None
    # Opt-in PARTICRAFT_DEV_SOLVER_SOURCE=1 enables sibling dev source fallback
    found = discover_unified_solver_entry(env={DEV_SOLVER_SOURCE_ENV: '1'}, studio_root=studio)
    assert found == dev_main.resolve()
    assert not is_native_solver_executable(found)
    py_cmd = build_unified_solver_command(found, ['serve', '--port', '18789'], env={'PARTICRAFT_UNIFIED_PYTHON': 'C:/Py/python.exe'})
    assert py_cmd[:5] == ['C:/Py/python.exe', '-I', '-u', '-X', 'utf8']
    assert py_cmd[5] == str(found)

    # 4. Explicit PARTICRAFT_SOLVER_RELEASE_DIR beats dev main.py (supports both direct and mpm-solver-win64/ layout)
    rel_dir = tmp_path / 'solver_release'
    rel_exe = rel_dir / 'mpm-solver-win64' / 'mpm-solver.exe'
    rel_exe.parent.mkdir(parents=True)
    rel_exe.write_bytes(b'MZ')
    assert (
        discover_unified_solver_entry(
            env={SOLVER_RELEASE_DIR_ENV: str(rel_dir), DEV_SOLVER_SOURCE_ENV: '1'},
            studio_root=studio,
        )
        == rel_exe.resolve()
    )

    # 3. Packaged / .local runtime unified-solver/mpm-solver.exe beats PARTICRAFT_SOLVER_RELEASE_DIR
    pkg_rt = tmp_path / 'packaged' / 'resources' / 'runtime'
    pkg_exe = pkg_rt / 'unified-solver' / 'mpm-solver.exe'
    pkg_exe.parent.mkdir(parents=True)
    pkg_exe.write_bytes(b'MZ')
    assert (
        discover_unified_solver_entry(
            env={'PARTICRAFT_RUNTIME_ROOT': str(pkg_rt), SOLVER_RELEASE_DIR_ENV: str(rel_dir)},
            studio_root=studio,
        )
        == pkg_exe.resolve()
    )

    local_exe = studio / '.local' / 'runtime' / 'unified-solver' / 'mpm-solver.exe'
    local_exe.parent.mkdir(parents=True)
    local_exe.write_bytes(b'MZ')
    assert (
        discover_unified_solver_entry(
            env={SOLVER_RELEASE_DIR_ENV: str(rel_dir)},
            studio_root=studio,
        )
        == local_exe.resolve()
    )

    # 2. third_party/mpm-solver-win64/mpm-solver.exe beats .local/runtime capsule
    tp_exe = studio / 'third_party' / 'mpm-solver-win64' / 'mpm-solver.exe'
    tp_exe.parent.mkdir(parents=True)
    tp_exe.write_bytes(b'MZ')
    found_tp = discover_unified_solver_entry(env={SOLVER_RELEASE_DIR_ENV: str(rel_dir)}, studio_root=studio)
    assert found_tp == tp_exe.resolve()
    assert is_native_solver_executable(found_tp)
    exe_cmd = build_unified_solver_command(found_tp, ['serve', '--port', '18789'])
    assert exe_cmd == [str(found_tp), 'serve', '--port', '18789']
    assert not any('python' in part.lower() for part in exe_cmd)

    # 1. Explicit PARTICRAFT_UNIFIED_SOLVER_ENTRY wins when file exists; missing path falls through
    explicit_exe = tmp_path / 'custom' / 'mpm-solver.exe'
    explicit_exe.parent.mkdir(parents=True)
    explicit_exe.write_bytes(b'MZ')
    assert (
        discover_unified_solver_entry(
            env={'PARTICRAFT_UNIFIED_SOLVER_ENTRY': str(explicit_exe)},
            studio_root=studio,
        )
        == explicit_exe.resolve()
    )
    assert (
        discover_unified_solver_entry(
            env={'PARTICRAFT_UNIFIED_SOLVER_ENTRY': str(tmp_path / 'does-not-exist.exe')},
            studio_root=studio,
        )
        == tp_exe.resolve()
    )


def test_subprocess_env_strips_chromium_local_and_gateway_launches_exe_directly(tmp_path: Path, monkeypatch):
    env = build_solver_subprocess_env({'NO_PROXY': '<local>,example.com', 'no_proxy': '<local>;10.0.0.1'})
    for key in ('NO_PROXY', 'no_proxy'):
        assert '<local>' not in env[key]
        for host in ('127.0.0.1', 'localhost', '::1'):
            assert host in env[key]

    fake_exe = tmp_path / 'mpm-solver.exe'
    fake_exe.write_bytes(b'MZ')
    monkeypatch.setenv('PARTICRAFT_UNIFIED_SOLVER_ENTRY', str(fake_exe))
    monkeypatch.setenv('NO_PROXY', '<local>,corp.internal')
    monkeypatch.delenv('TIANIX_DISABLE_UPSTREAM_AUTOSTART', raising=False)

    gateway = ProtocolGateway(tmp_path / 'gw', 'http://127.0.0.1:19877', 'secret-token-value')
    captured = {}

    class _ExitedProc:
        returncode = 42

        def poll(self):
            return self.returncode

    def _fake_popen(cmd, **kwargs):
        captured['cmd'] = cmd
        captured['kwargs'] = kwargs
        return _ExitedProc()

    with patch('tianix_compute.protocol_gateway._port_accepting_tcp', return_value=False), \
         patch('tianix_compute.protocol_gateway.subprocess.Popen', side_effect=_fake_popen):
        ok = gateway._try_autostart_upstream()

    assert ok is False
    assert gateway._last_autostart_exit_code == 42
    assert captured['cmd'][0] == str(fake_exe.resolve())
    assert captured['cmd'][1] == 'serve'
    assert not any('python' in part.lower() for part in captured['cmd'])
    assert '<local>' not in captured['kwargs']['env']['NO_PROXY']
    assert captured['kwargs']['creationflags'] == getattr(subprocess, 'CREATE_NO_WINDOW', 0)


def test_start_dev_ps1_probes_binary_capsule_before_sibling_python():
    script_text = (STUDIO_ROOT / 'scripts' / 'start-dev.ps1').read_text(encoding='utf-8')
    idx_explicit = script_text.index('PARTICRAFT_UNIFIED_SOLVER_ENTRY')
    idx_tp = script_text.index(r'third_party\mpm-solver-win64\mpm-solver.exe')
    idx_rt = script_text.index(r'unified-solver\mpm-solver.exe')
    idx_rel = script_text.index('PARTICRAFT_SOLVER_RELEASE_DIR')
    idx_gate = script_text.index("PARTICRAFT_DEV_SOLVER_SOURCE -eq '1'")
    idx_dev = script_text.index(r'unified-mpm-solver\main.py')
    assert idx_explicit < idx_tp < idx_rt < idx_rel < idx_gate < idx_dev
    assert "-like '*.py'" in script_text
    assert 'tianix-agent.exe' not in script_text
    assert 'particraft_agent' in script_text


def test_host_packages_services_scripts_contain_zero_internal_release_dir_literal():
    forbidden = '03_' + '编译发布交付区_Releases'
    offenders: list[str] = []
    for root_name in ('packages', 'services', 'scripts'):
        base = STUDIO_ROOT / root_name
        if not base.is_dir():
            continue
        for path in sorted(base.rglob('*')):
            if not path.is_file() or any(p in ('__pycache__', '.pytest_cache', 'node_modules') for p in path.parts):
                continue
            if path.suffix.lower() not in ('.py', '.ps1', '.cjs', '.mjs', '.js', '.ts', '.json', '.md', '.yaml', '.yml'):
                continue
            text = path.read_text(encoding='utf-8', errors='ignore')
            if forbidden in text:
                offenders.append(path.relative_to(STUDIO_ROOT).as_posix())
    assert offenders == [], f'Found forbidden internal release directory literal in: {offenders}'


def test_host_sources_ast_zero_closed_solver_imports():
    violations: list[str] = []
    scan_roots = list((STUDIO_ROOT / 'packages').glob('*/src')) + list((STUDIO_ROOT / 'services').glob('*/src'))
    assert scan_roots, 'Expected host package src directories'

    for src_dir in scan_roots:
        for py_file in sorted(src_dir.rglob('*.py')):
            tree = ast.parse(py_file.read_text(encoding='utf-8-sig'), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split('.', 1)[0]
                        if top in FORBIDDEN_CLOSED_ROOTS:
                            violations.append(f'{py_file.relative_to(STUDIO_ROOT)}:{node.lineno} import {alias.name}')
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    top = node.module.split('.', 1)[0]
                    if top in FORBIDDEN_CLOSED_ROOTS:
                        violations.append(f'{py_file.relative_to(STUDIO_ROOT)}:{node.lineno} from {node.module}')
    assert violations == [], f'Forbidden closed-source imports in open host layer: {violations}'


def test_particraft_agent_dynamic_port_and_multi_instance_isolation(tmp_path: Path, monkeypatch):
    # Port resolution precedence: explicit --port > PARTICRAFT_AGENT_PORT > 0
    assert resolve_desktop_listen_port(None, {}) == 0
    assert resolve_desktop_listen_port(None, {'PARTICRAFT_AGENT_PORT': '42345'}) == 42345
    assert resolve_desktop_listen_port(43456, {'PARTICRAFT_AGENT_PORT': '42345'}) == 43456
    with pytest.raises(ValueError):
        resolve_desktop_listen_port(-1, {})
    with pytest.raises(ValueError):
        resolve_desktop_listen_port(None, {'PARTICRAFT_AGENT_PORT': 'not-a-port'})

    # Token resolution precedence: PARTICRAFT_AGENT_LOCAL_TOKEN > PARTICRAFT_SERVER_SECRET_KEY
    tok_a = 'a' * 40
    tok_b = 'b' * 40
    assert resolve_desktop_local_token({'PARTICRAFT_SERVER_SECRET_KEY': tok_b}) == tok_b
    assert resolve_desktop_local_token({'PARTICRAFT_AGENT_LOCAL_TOKEN': tok_a, 'PARTICRAFT_SERVER_SECRET_KEY': tok_b}) == tok_a
    with pytest.raises(ValueError):
        resolve_desktop_local_token({'PARTICRAFT_SERVER_SECRET_KEY': 'too-short'})

    # Launch two concurrent real particraft_agent WebSocket servers on two distinct free loopback ports
    # with distinct secrets (one via PARTICRAFT_AGENT_LOCAL_TOKEN, one via PARTICRAFT_SERVER_SECRET_KEY + PARTICRAFT_AGENT_PORT)
    def _free_port() -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(('127.0.0.1', 0))
            return int(sock.getsockname()[1])

    port_a = _free_port()
    port_b = _free_port()
    assert port_a != port_b

    base_env = os.environ.copy()
    base_env.pop('PARTICRAFT_AGENT_LOCAL_TOKEN', None)
    base_env.pop('PARTICRAFT_SERVER_SECRET_KEY', None)
    base_env.pop('PARTICRAFT_AGENT_PORT', None)

    agent_pythonpath = os.pathsep.join(
        [
            str(STUDIO_ROOT / 'services' / 'particraft-agent' / 'src'),
            str(STUDIO_ROOT / 'packages' / 'solver-sdk' / 'src'),
            str(STUDIO_ROOT / '.local' / 'runtime' / 'python' / 'Lib' / 'site-packages'),
        ]
    )
    if base_env.get('PYTHONPATH'):
        agent_pythonpath = agent_pythonpath + os.pathsep + base_env['PYTHONPATH']
    base_env['PYTHONPATH'] = agent_pythonpath

    env_a = dict(base_env, PARTICRAFT_AGENT_LOCAL_TOKEN=tok_a, PARTICRAFT_AGENT_ORIGIN='null')
    env_b = dict(base_env, PARTICRAFT_SERVER_SECRET_KEY=tok_b, PARTICRAFT_AGENT_PORT=str(port_b), PARTICRAFT_AGENT_ORIGIN='null')

    proc_a = subprocess.Popen(
        [sys.executable, '-B', '-X', 'utf8', '-m', 'particraft_agent',
         '--websocket', '--state-dir', str(tmp_path / 'inst_a'), '--port', str(port_a)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env=env_a, text=True, encoding='utf-8',
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )
    proc_b = subprocess.Popen(
        [sys.executable, '-B', '-X', 'utf8', '-m', 'particraft_agent',
         '--websocket', '--state-dir', str(tmp_path / 'inst_b')],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env=env_b, text=True, encoding='utf-8',
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )
    try:
        line_a = proc_a.stdout.readline()
        line_b = proc_b.stdout.readline()
        assert line_a, proc_a.stderr.read()
        assert line_b, proc_b.stderr.read()
        assert json.loads(line_a)['port'] == port_a
        assert json.loads(line_b)['port'] == port_b

        async def _verify_isolation():
            from websockets.asyncio.client import connect
            from websockets.exceptions import InvalidStatus

            async with connect(f'ws://127.0.0.1:{port_a}/acp/{tok_a}', origin='null') as ws_a, \
                       connect(f'ws://127.0.0.1:{port_b}/acp/{tok_b}', origin='null') as ws_b:
                await ws_a.send(json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': 1}}))
                await ws_b.send(json.dumps({'jsonrpc': '2.0', 'id': 2, 'method': 'initialize', 'params': {'protocolVersion': 1}}))
                resp_a = json.loads(await asyncio.wait_for(ws_a.recv(), timeout=5))
                resp_b = json.loads(await asyncio.wait_for(ws_b.recv(), timeout=5))
                assert resp_a.get('id') == 1 and 'result' in resp_a
                assert resp_b.get('id') == 2 and 'result' in resp_b

            # Cross-instance token MUST be rejected with HTTP 403
            with pytest.raises(InvalidStatus) as exc_info:
                async with connect(f'ws://127.0.0.1:{port_a}/acp/{tok_b}', origin='null'):
                    pass
            assert exc_info.value.response.status_code == 403

        asyncio.run(_verify_isolation())
    finally:
        for proc in (proc_a, proc_b):
            try:
                if proc.stdin:
                    proc.stdin.write('\n')
                    proc.stdin.flush()
                    proc.stdin.close()
                proc.wait(timeout=5)
            except Exception:
                proc.kill()
                proc.wait(timeout=5)
